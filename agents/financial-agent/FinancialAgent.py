import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from struct import error as StructError
from uuid import UUID

import duckdb
import uvicorn
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill, DataPart, Part
from a2a.utils import new_agent_text_message
from deltalake.exceptions import DeltaError, TableNotFoundError
from pydantic import BaseModel, Field, ValidationError
from sqlglot.errors import SqlglotError
from xlrd import XLRDError
from xlrd.compdoc import CompDocError

from journal_entries import import_statements, parse_statement, read_journal_entries
from journal_query import generate_sql, query_markdown
from xls_markdown import MarkdownLimitExceeded, markdown_cell, table_row, xls_to_markdown

PORT = 9997
QUERY_JOURNAL_ENTRIES = "query_journal_entries"
READ_ATTACHED_FILE = "read_attached_file"
IMPORT_ATTACHED_FILE = "import_attached_file"
MAX_MARKDOWN_BYTES = 256 * 1024
MAX_XLS_BYTES = 25 * 1024 * 1024
WORKBOOK_ERRORS = (
    XLRDError, CompDocError, StructError, ValueError, IndexError, AssertionError, OverflowError,
)


def attachment_path(directory: Path, file_id: UUID) -> Path | None:
    matches = list(directory.glob(f"{file_id}--*"))
    if len(matches) == 1 and not matches[0].is_symlink() and matches[0].is_file():
        return matches[0]
    return None


class AttachmentReference(BaseModel):
    file_id: UUID


class ReadAttachmentRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=256)
    attachments: list[AttachmentReference] = Field(min_length=1, max_length=10)

LIST_ACCOUNTING_ENTRIES = "list_accounting_entries"
ACCOUNTING_COMMANDS = {LIST_ACCOUNTING_ENTRIES, "list accounting entries"}
ACCOUNTING_TITLE = "Journal entries"


class FinancialAgent:
    def invoke(self, message: str) -> str:
        if message.strip().casefold() not in ACCOUNTING_COMMANDS:
            return f"Supported command: {LIST_ACCOUNTING_ENTRIES}"

        response, _ = self.list_accounting_entries()
        return response

    def list_accounting_entries(self) -> tuple[str, dict | None]:
        root = os.getenv("ERMES_FINANCIAL_DATA_ROOT")
        if not root:
            return "Journal storage is unavailable.", None

        try:
            table = read_journal_entries(Path(root))
        except TableNotFoundError:
            return "There are no entries in `journal_entries` yet.", None
        except (DeltaError, OSError, ValueError):
            logging.getLogger(__name__).exception("Could not read journal_entries")
            return "Could not read `journal_entries`.", None

        if table.num_rows == 0:
            return "There are no entries in `journal_entries` yet.", None

        columns = table.column_names
        rows = [
            ["" if value is None else str(value) for value in (row[column] for column in columns)]
            for row in table.to_pylist()
        ]
        width = len(columns)
        markdown = "\n".join([
            ACCOUNTING_TITLE,
            "",
            table_row(columns, width),
            table_row(["---"] * width, width),
            *(table_row(row, width) for row in rows),
        ])
        return markdown, {
            "format": "table",
            "title": ACCOUNTING_TITLE,
            "columns": columns,
            "rows": rows,
        }

    def query_journal_entries(self, question: str) -> str:
        root = os.getenv("ERMES_FINANCIAL_DATA_ROOT")
        model_url = os.getenv("LLAMA_BASE_URL")
        if not root or not model_url:
            return "Journal queries are unavailable."
        if not question.strip():
            return "Enter a question about your journal entries."

        try:
            table = read_journal_entries(Path(root))
        except TableNotFoundError:
            return "There are no entries in `journal_entries` yet."
        except (DeltaError, OSError, ValueError):
            logging.getLogger(__name__).exception("Could not read journal_entries")
            return "Could not read `journal_entries`."

        try:
            sql = generate_sql(question, model_url)
            if not isinstance(sql, str):
                raise ValueError("Expected SQL text")
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return "Could not translate the question into SQL."

        try:
            return query_markdown(table, sql)
        except (ValueError, SqlglotError, duckdb.Error):
            return "Could not run a supported journal query. Try specifying the dates, filters, or totals you want."

    def read_attached_file(self, request: ReadAttachmentRequest) -> str:
        root = os.getenv("ERMES_ATTACHMENT_ROOT")
        if not root:
            return "Attachment storage is unavailable."

        directory = Path(root) / sha256(request.session_id.encode()).hexdigest()
        remaining = MAX_MARKDOWN_BYTES
        sections = []
        for index, attachment in enumerate(request.attachments, start=1):
            prefix = f"{attachment.file_id}--"
            try:
                path = attachment_path(directory, attachment.file_id)
                if path is None:
                    return f"Attachment {index} is unavailable."
                name = path.name.removeprefix(prefix)
                is_xls = path.suffix.casefold() == ".xls"
                limit = MAX_XLS_BYTES if is_xls else remaining
                with path.open("rb") as file:
                    data = file.read(limit + 1)
            except OSError:
                return f"Attachment {index} could not be read."

            if is_xls:
                if len(data) > MAX_XLS_BYTES:
                    return f"Attachment {index} exceeds the 25 MiB workbook limit."
                try:
                    markdown = xls_to_markdown(data, remaining)
                except MarkdownLimitExceeded:
                    return "Reading attachments supports up to 256 KiB of text in total."
                except WORKBOOK_ERRORS:
                    return f"Attachment {index} could not be opened as an Excel .xls workbook."

                remaining -= len(markdown.encode("utf-8"))
                sections.append(f"## Attachment {index} — {markdown_cell(name)}\n\n{markdown}")
                continue

            if len(data) > remaining:
                return "Reading attachments supports up to 256 KiB of text in total."
            remaining -= len(data)
            try:
                contents = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                return f"Attachment {index} must be UTF-8 text."
            if any(ord(character) < 32 and character not in "\t\r\n" for character in contents):
                return f"Attachment {index} must be UTF-8 text."

            literal = f"{name}\n\n{contents}"
            longest_run = max((len(run) for run in re.findall(r"~+", literal)), default=0)
            fence = "~" * max(3, longest_run + 1)
            sections.append(f"## Attachment {index}\n\n{fence}text\n{literal}\n{fence}")

        return "\n\n".join(sections)

    def import_attached_file(self, request: ReadAttachmentRequest) -> str:
        attachment_root = os.getenv("ERMES_ATTACHMENT_ROOT")
        journal_root = os.getenv("ERMES_FINANCIAL_DATA_ROOT")
        if not attachment_root or not journal_root:
            return "Journal import storage is unavailable."

        directory = Path(attachment_root) / sha256(request.session_id.encode()).hexdigest()
        imported_at = datetime.now(timezone.utc)
        statements = {}
        for index, attachment in enumerate(request.attachments, start=1):
            try:
                path = attachment_path(directory, attachment.file_id)
                if path is None:
                    return f"Attachment {index} is unavailable."
                if path.suffix.casefold() != ".xls":
                    return f"Attachment {index} must be an Excel .xls bank statement."
                with path.open("rb") as file:
                    data = file.read(MAX_XLS_BYTES + 1)
            except OSError:
                return f"Attachment {index} could not be read."

            if len(data) > MAX_XLS_BYTES:
                return f"Attachment {index} exceeds the 25 MiB workbook limit."
            key = f"financial-workbook:{sha256(data).hexdigest()}"
            if key in statements:
                continue
            try:
                statements[key] = parse_statement(data, imported_at)
            except WORKBOOK_ERRORS:
                return (
                    f"Attachment {index} could not be imported. "
                    "Expected account details and bank movements with valid dates and amounts."
                )

        try:
            imported, skipped = import_statements(Path(journal_root), statements)
        except (DeltaError, OSError):
            logging.getLogger(__name__).exception("Could not write journal_entries")
            return "Could not save the import to `journal_entries`."

        duplicate_count = len(request.attachments) - len(statements) + skipped
        response = f"Imported **{imported}** movements into `journal_entries`."
        if duplicate_count:
            response += f" Skipped **{duplicate_count}** duplicate attachments."
        return response

    def build_a2a_server(self) -> A2AStarletteApplication:
        skill = AgentSkill(
            id=LIST_ACCOUNTING_ENTRIES,
            name="List accounting entries",
            description="Lists imported journal entries from the Delta table.",
            tags=["accounting", "finance"],
            examples=[LIST_ACCOUNTING_ENTRIES, "list accounting entries"],
        )
        read_attachment_skill = AgentSkill(
            id=READ_ATTACHED_FILE,
            name="Read attached file",
            description="Returns uploaded UTF-8 text and legacy Excel .xls workbooks as Markdown.",
            tags=["attachments", "files"],
            examples=["Read the attached file"],
        )
        import_attachment_skill = AgentSkill(
            id=IMPORT_ATTACHED_FILE,
            name="Import attached file",
            description="Imports Excel bank movements into the journal_entries Delta table.",
            tags=["attachments", "accounting", "import"],
            examples=["Import attached file", "Importa el fitxer adjunt"],
        )
        query_skill = AgentSkill(
            id=QUERY_JOURNAL_ENTRIES,
            name="Query journal entries",
            description="Filters or summarizes imported journal entries using a read-only SQL query.",
            tags=["accounting", "finance", "sql"],
            examples=["Llista els assentaments comptables de novembre"],
        )
        card = AgentCard(
            name="Financial Agent",
            description="Reads accounting entries and imports bank statement attachments.",
            url=os.getenv("FINANCIAL_AGENT_URL", f"http://localhost:{PORT}/"),
            version="1.0.0",
            default_input_modes=["text", "application/json"],
            default_output_modes=["text"],
            capabilities=AgentCapabilities(streaming=False),
            skills=[skill, read_attachment_skill, import_attachment_skill, query_skill],
        )
        return A2AStarletteApplication(
            agent_card=card,
            http_handler=DefaultRequestHandler(
                agent_executor=FinancialAgentExecutor(self),
                task_store=InMemoryTaskStore(),
            ),
        )


class FinancialAgentExecutor(AgentExecutor):
    def __init__(self, agent: FinancialAgent):
        self.agent = agent

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        attachment_handlers = {
            READ_ATTACHED_FILE: self.agent.read_attached_file,
            IMPORT_ATTACHED_FILE: self.agent.import_attached_file,
        }
        if context.message is not None:
            for part in context.message.parts:
                if not isinstance(part.root, DataPart):
                    continue
                skill = part.root.data.get("skill")
                if skill == QUERY_JOURNAL_ENTRIES:
                    result = await asyncio.to_thread(
                        self.agent.query_journal_entries, context.get_user_input()
                    )
                    await event_queue.enqueue_event(new_agent_text_message(result))
                    return
                if not isinstance(skill, str) or skill not in attachment_handlers:
                    continue
                try:
                    request = ReadAttachmentRequest.model_validate(part.root.data)
                except ValidationError:
                    result = "Invalid attachment request."
                else:
                    result = await asyncio.to_thread(attachment_handlers[skill], request)
                await event_queue.enqueue_event(new_agent_text_message(result))
                return

        command = context.get_user_input()
        if command.strip().casefold() in ACCOUNTING_COMMANDS:
            result, table = await asyncio.to_thread(self.agent.list_accounting_entries)
        else:
            result = self.agent.invoke(command)
            table = None

        message = new_agent_text_message(result)
        if table is not None:
            message.parts.append(Part(root=DataPart(data=table)))
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("The accounting entries listing completes immediately.")


if __name__ == "__main__":
    uvicorn.run(FinancialAgent().build_a2a_server().build(), host="0.0.0.0", port=PORT)

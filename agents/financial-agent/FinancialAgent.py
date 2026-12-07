import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from struct import error as StructError
from typing import Annotated
from uuid import UUID

import uvicorn
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill, DataPart, Part
from a2a.utils import new_agent_text_message
from deltalake.exceptions import DeltaError
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from xlrd import XLRDError
from xlrd.compdoc import CompDocError

from bank_account_query import BankAccountFilters
from categories import CategoryRequest, ParentCategoryNotFound, add_category
from data_selection_client import (
    DataSelection,
    DataSelectionError,
    DataSelectionTableMissing,
    assign_journal_category,
    assign_journal_category_by_record_id,
    auto_categorize_journal_entries,
    select_data,
)
from financial_entry import FIELDS as FINANCIAL_ENTRY_FIELDS, entry_turn
from journal_entries import InvalidMovement, import_statements, new_import, parse_statement
from journal_query import category_distribution_sql, category_totals_sql, generate_sql
from xls_markdown import MarkdownLimitExceeded, markdown_cell, table_row, xls_to_markdown

PORT = 9997
ADD_CATEGORY = "add_category"
AUTO_CATEGORIZE_JOURNAL_ENTRIES = "auto_categorize_journal_entries"
ASSIGN_JOURNAL_CATEGORY = "assign_journal_category"
ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID = "assign_journal_category_by_record_id"
LIST_CATEGORIES = "list_categories"
CATEGORY_LIST_COMMANDS = {LIST_CATEGORIES, "list categories"}
QUERY_JOURNAL_ENTRIES = "query_journal_entries"
QUERY_BANK_ACCOUNTS = "query_bank_accounts"
JOURNAL_CATEGORY_DISTRIBUTION = "journal_category_distribution"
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


class JournalSelectionRequest(BaseModel):
    selection_id: UUID


class AssignJournalCategoryRequest(JournalSelectionRequest):
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AssignJournalRecordCategoryRequest(BaseModel):
    record_id: UUID
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ReadAttachmentRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=256)
    attachments: list[AttachmentReference] = Field(min_length=1, max_length=10)

LIST_ACCOUNTING_ENTRIES = "list_accounting_entries"
ACCOUNTING_COMMANDS = {LIST_ACCOUNTING_ENTRIES, "list accounting entries"}
ACCOUNTING_TITLE = "Journal entries"


def render_table(selection: DataSelection, title: str | None = None) -> tuple[str, dict]:
    columns = selection.columns
    rows = [["" if value is None else value for value in row] for row in selection.rows]
    width = len(columns)
    lines = [title, ""] if title else []
    lines.extend([
        table_row(columns, width),
        table_row(["---"] * width, width),
        *(table_row(row, width) for row in rows),
    ])
    if selection.truncated:
        lines.extend(["", f"Showing the first {len(rows)} rows. Narrow the query to see more."])
    return "\n".join(lines), {
        "format": "table",
        "title": title,
        "columns": columns,
        "rows": rows,
        "selection_id": selection.id,
        "truncated": selection.truncated,
    }


class FinancialAgent:
    def invoke(self, message: str) -> str:
        command = message.strip().casefold()
        if command in ACCOUNTING_COMMANDS:
            return self.list_accounting_entries()[0]
        if command in CATEGORY_LIST_COMMANDS:
            return self.list_categories()[0]
        return f"Supported commands: {LIST_ACCOUNTING_ENTRIES}, {LIST_CATEGORIES}."

    def list_accounting_entries(self) -> tuple[str, dict | None]:
        return self.list_selection(
            "SELECT * FROM journal_entries", ACCOUNTING_TITLE,
            "There are no entries in `journal_entries` yet.",
        )

    def list_categories(self) -> tuple[str, dict | None]:
        return self.list_selection(
            "SELECT * FROM categories ORDER BY sort_order, name, id", "Categories",
            "There are no categories yet.",
        )

    def query_bank_accounts(self, filters: BankAccountFilters) -> tuple[str, dict | None]:
        return self.list_selection(
            filters.to_sql(), "Comptes bancaris",
            "No hi ha comptes bancaris que coincideixin amb la consulta.",
        )

    def query_patrimony(self, view: str) -> tuple[str, dict | None]:
        asset_columns = (
            "a.asset_id, a.alias, a.description, a.asset_type, a.status, "
            "a.institution_id, a.currency, a.external_code"
        )
        queries = {
            "assets": ("SELECT * FROM assets ORDER BY alias", "Actius"),
            "liabilities": ("SELECT * FROM liabilities ORDER BY name", "Passius"),
            "brokerage": (
                f"SELECT {asset_columns}, i.account_code, b.* "
                "FROM brokerage_investment_accounts b JOIN investment_accounts i "
                "ON b.investment_account_id = i.investment_account_id "
                "JOIN assets a ON i.asset_id = a.asset_id ORDER BY a.alias",
                "Comptes de valors",
            ),
            "managed": (
                f"SELECT {asset_columns}, i.account_code, m.* "
                "FROM managed_investment_accounts m JOIN investment_accounts i "
                "ON m.investment_account_id = i.investment_account_id "
                "JOIN assets a ON i.asset_id = a.asset_id ORDER BY a.alias",
                "Carteres gestionades",
            ),
        }
        query, title = queries[view]
        return self.list_selection(query, title, "No hi ha registres per mostrar.")

    def list_selection(self, query: str, title: str, empty_message: str) -> tuple[str, dict | None]:
        try:
            selection = select_data(query)
        except DataSelectionTableMissing:
            return empty_message, None
        except DataSelectionError:
            logging.getLogger(__name__).exception("Could not retrieve %s from MCP", title)
            return f"Could not read {title.lower()}.", None
        text, table = render_table(selection, title)
        return (text if selection.rows else empty_message), table

    def add_category(self, request: CategoryRequest) -> str:
        root = os.getenv("ERMES_FINANCIAL_DATA_ROOT")
        if not root:
            return "Category storage is unavailable."

        try:
            category_id = add_category(Path(root), request)
        except ParentCategoryNotFound:
            return "The parent category does not exist."
        except (DeltaError, OSError, ValueError):
            logging.getLogger(__name__).exception("Could not write categories")
            return "Could not save the category."

        return f"Added category with ID `{category_id}`."

    def assign_journal_category(self, request: AssignJournalCategoryRequest) -> str:
        try:
            assignment = assign_journal_category(str(request.selection_id), request.category)
        except DataSelectionError as exc:
            return str(exc)
        label = "entry" if assignment.updated_rows == 1 else "entries"
        return f'Assigned category "{assignment.category_name}" to {assignment.updated_rows} journal {label}.'

    def assign_journal_category_by_record_id(self, request: AssignJournalRecordCategoryRequest) -> str:
        try:
            assignment = assign_journal_category_by_record_id(str(request.record_id), request.category)
        except DataSelectionError as exc:
            return str(exc)
        return f'He assignat la categoria «{assignment.category_name}» a l’assentament `{request.record_id}`.'

    def auto_categorize_journal_entries(self, request: JournalSelectionRequest) -> str:
        try:
            result = auto_categorize_journal_entries(str(request.selection_id))
        except DataSelectionError as exc:
            return str(exc)
        response = (
            f"Categorized **{result.updated_rows}** journal entries. "
            f"Already categorized: **{result.already_categorized_rows}**. "
            f"No matching rule: **{result.unmatched_rows}**. "
            f"Conflicts: **{result.conflicting_rows}**."
        )
        if result.skipped_inference_rules:
            response += f" Skipped **{result.skipped_inference_rules}** rules that require inference."
        return response

    def query_journal_entries(
        self, question: str, *, record_id: str | None = None,
    ) -> tuple[str, dict | None]:
        if record_id is not None:
            try:
                identifier = UUID(record_id)
            except (ValueError, TypeError, AttributeError):
                return "Supply a valid journal entry record ID.", None
            sql = f"SELECT * FROM journal_entries WHERE record_id = '{identifier}'"
        else:
            model_url = os.getenv("LLAMA_BASE_URL")
            if not model_url:
                return "Journal queries are unavailable.", None
            if not question.strip():
                return "Enter a question about your journal entries.", None
            try:
                sql = generate_sql(question, model_url)
                if not isinstance(sql, str):
                    raise ValueError("Expected SQL text")
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                return "Could not translate the question into SQL.", None

        try:
            selection = select_data(sql)
        except DataSelectionTableMissing:
            return "There are no entries in `journal_entries` yet.", None
        except DataSelectionError:
            return (
                "Could not run a supported journal query. Try specifying the dates, filters, or totals you want.",
                None,
            )
        text, table = render_table(selection)
        return (text if selection.rows else "No matching journal entries."), table

    def journal_category_distribution(
        self, question: str, *, selection_id: str | None = None,
    ) -> tuple[str, dict | None]:
        if selection_id is not None:
            try:
                selection = select_data(category_totals_sql(), selection_id=selection_id)
            except DataSelectionError:
                return "Torna a seleccionar els assentaments comptables abans d’agrupar-los.", None
            text, table = render_table(selection, "Journal entries by category")
            table.pop("selection_id")
            return (text if selection.rows else "No matching journal entries."), table

        model_url = os.getenv("LLAMA_BASE_URL")
        if not model_url:
            return "Journal category distribution is unavailable.", None
        try:
            sql = category_distribution_sql(question, model_url)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return "Could not determine the date range. Try specifying the dates explicitly.", None
        text, table = self.list_selection(
            sql, "Journal entries by category", "No matching journal entries.",
        )
        if table is not None:
            table.pop("selection_id")
        return text, table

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
        statements = []
        errors = []
        for index, attachment in enumerate(request.attachments, start=1):
            record = new_import(datetime.now(timezone.utc))
            rows, error = self.prepare_import(directory, attachment, record)
            if error:
                record.update(
                    status="failed", completed_at=datetime.now(timezone.utc), error_message=error,
                )
                errors.append(f"Attachment {index} {error}")
            statements.append((record, rows))

        try:
            imported, duplicate_count, duplicate_rows = import_statements(Path(journal_root), statements)
        except (DeltaError, OSError):
            logging.getLogger(__name__).exception("Could not save attachment imports")
            return "Could not finish saving the attachment imports. Check `data_imports` for their status."

        if errors:
            return "\n".join(errors)
        response = f"Imported **{imported}** movements into `journal_entries`."
        if duplicate_count:
            response += f" Skipped **{duplicate_count}** duplicate attachments."
        if duplicate_rows:
            response += f" Skipped **{duplicate_rows}** duplicate movements."
        return response

    @staticmethod
    def prepare_import(
        directory: Path, attachment: AttachmentReference, record: dict,
    ) -> tuple[list[dict], str | None]:
        try:
            path = attachment_path(directory, attachment.file_id)
            if path is None:
                return [], "is unavailable."
            record["file_name"] = path.name.split("--", 1)[1]
            with path.open("rb") as file:
                data = file.read(MAX_XLS_BYTES + 1)
        except OSError:
            return [], "could not be read."

        if len(data) > MAX_XLS_BYTES:
            return [], "exceeds the 25 MiB workbook limit."
        record["file_hash"] = sha256(data).hexdigest()
        if path.suffix.casefold() != ".xls":
            return [], "must be an Excel .xls bank statement."
        error = "could not be imported. Expected account details and bank movements with valid dates and amounts."
        try:
            rows = parse_statement(data, record["created_at"])
        except InvalidMovement as exc:
            record.update(
                source_scope=", ".join(sorted(exc.accounts)),
                total_records=exc.total_records,
                rejected_records=1,
            )
            return [], error
        except WORKBOOK_ERRORS:
            return [], error

        accounts = sorted({row["account_number"] for row in rows})
        record.update(source_scope=", ".join(accounts), total_records=len(rows))
        return rows, None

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
        bank_accounts_skill = AgentSkill(
            id=QUERY_BANK_ACCOUNTS,
            name="Query bank accounts",
            description=(
                "Lists the registered bank accounts. The optional filters object supports exact matches "
                "on record_id, iban, account_holder, bank_name, bic, currency, account_type, alias, and is_active."
            ),
            tags=["banking", "finance"],
            examples=["Digues quins comptes bancaris tinc", "Mostra els comptes actius en EUR"],
        )
        add_category_skill = AgentSkill(
            id=ADD_CATEGORY,
            name="Add category",
            description=(
                "Creates a journal category. Send a data part with skill, name, and type "
                "(INCOME or EXPENSE). Optional fields are parent_id, description, is_active, and sort_order."
            ),
            tags=["accounting", "finance", "categories"],
            examples=["Add an expense category named Groceries", "Afegeix una categoria de despeses"],
        )
        distribution_skill = AgentSkill(
            id=JOURNAL_CATEGORY_DISTRIBUTION,
            name="Journal entries by category",
            description=(
                "Shows journal entry counts and total amounts by category and currency. "
                "Optionally filters by operation date; defaults to all dates."
            ),
            tags=["accounting", "finance", "categories"],
            examples=[
                "Digues quina distribució d'assentaments comptables tinc per categoria aquest novembre",
                "Quina distribució d'assentaments comptables per categoria he tingut del 16 al 23 de novembre?",
            ],
        )
        assign_journal_category_skill = AgentSkill(
            id=ASSIGN_JOURNAL_CATEGORY,
            name="Assign a category to selected journal entries",
            description="Assigns an existing category by name or ID to the journal rows in a saved selection.",
            tags=["accounting", "finance", "categories"],
            examples=["Assign category Groceries to the previous selection"],
        )
        assign_record_category_skill = AgentSkill(
            id=ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID,
            name="Assign a category to a journal entry by record ID",
            description="Resolves an existing category by name or ID and assigns it to a single journal entry.",
            tags=["accounting", "finance", "categories"],
        )
        auto_categorize_skill = AgentSkill(
            id=AUTO_CATEGORIZE_JOURNAL_ENTRIES,
            name="Automatically categorize selected journal entries",
            description="Applies published deterministic category rules to a saved journal selection.",
            tags=["accounting", "finance", "categories"],
            examples=["Categoritza automàticament els assentaments comptables de l’última selecció"],
        )
        list_categories_skill = AgentSkill(
            id=LIST_CATEGORIES,
            name="List categories",
            description="Lists active and inactive journal categories in display order.",
            tags=["accounting", "finance", "categories"],
            examples=["List categories", "Llista les categories"],
        )
        card = AgentCard(
            name="Financial Agent",
            description="Reads accounting entries, manages categories, and imports bank statement attachments.",
            url=os.getenv("FINANCIAL_AGENT_URL", f"http://localhost:{PORT}/"),
            version="1.0.0",
            default_input_modes=["text", "application/json"],
            default_output_modes=["text"],
            capabilities=AgentCapabilities(streaming=False),
            skills=[
                skill, read_attachment_skill, import_attachment_skill, query_skill, bank_accounts_skill,
                add_category_skill, list_categories_skill, assign_journal_category_skill, assign_record_category_skill,
                auto_categorize_skill, distribution_skill,
                AgentSkill(id="financial_entry", name="Enter financial records",
                           description="Collects and confirms a financial record draft.", tags=["finance"]),
                AgentSkill(id="query_patrimony", name="Query patrimony",
                           description="Lists assets, liabilities, and investment accounts.", tags=["finance"]),
            ],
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
                if skill == "financial_entry":
                    kind = part.root.data.get("kind")
                    draft = part.root.data.get("draft")
                    if not isinstance(kind, str) or kind not in FINANCIAL_ENTRY_FIELDS or (
                        draft is not None and not isinstance(draft, dict)
                    ):
                        await self.enqueue_result(event_queue, "Indica un tipus de registre financer vàlid.")
                        return
                    result, update = await asyncio.to_thread(entry_turn, kind, context.get_user_input(), draft)
                    await self.enqueue_result(event_queue, result, update)
                    return
                if skill == "query_patrimony":
                    view = part.root.data.get("view")
                    if view not in ("assets", "liabilities", "brokerage", "managed"):
                        await self.enqueue_result(event_queue, "Indica una consulta de patrimoni vàlida.")
                        return
                    result, table = await asyncio.to_thread(self.agent.query_patrimony, view)
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == LIST_CATEGORIES:
                    result, table = await asyncio.to_thread(self.agent.list_categories)
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == ADD_CATEGORY:
                    try:
                        request = CategoryRequest.model_validate(part.root.data)
                    except ValidationError:
                        result = (
                            "Invalid category request. Supply a name and type (INCOME or EXPENSE), "
                            "and valid optional fields."
                        )
                    else:
                        result = await asyncio.to_thread(self.agent.add_category, request)
                    await self.enqueue_result(event_queue, result)
                    return
                if skill == AUTO_CATEGORIZE_JOURNAL_ENTRIES:
                    try:
                        request = JournalSelectionRequest.model_validate(part.root.data)
                    except ValidationError:
                        result = "Supply a valid journal selection ID."
                    else:
                        result = await asyncio.to_thread(self.agent.auto_categorize_journal_entries, request)
                    await self.enqueue_result(event_queue, result)
                    return
                if skill == ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID:
                    try:
                        request = AssignJournalRecordCategoryRequest.model_validate(part.root.data)
                    except ValidationError:
                        result = "Indica un UUID d’assentament vàlid i el nom o ID d’una categoria."
                    else:
                        result = await asyncio.to_thread(self.agent.assign_journal_category_by_record_id, request)
                    await self.enqueue_result(event_queue, result)
                    return
                if skill == ASSIGN_JOURNAL_CATEGORY:
                    try:
                        request = AssignJournalCategoryRequest.model_validate(part.root.data)
                    except ValidationError:
                        result = "Supply a valid selection ID and an existing category name or ID."
                    else:
                        result = await asyncio.to_thread(self.agent.assign_journal_category, request)
                    await self.enqueue_result(event_queue, result)
                    return
                if skill == QUERY_BANK_ACCOUNTS:
                    try:
                        filters = BankAccountFilters.model_validate(part.root.data.get("filters", {}))
                    except ValidationError:
                        await self.enqueue_result(event_queue, "Indica filtres de comptes bancaris vàlids.")
                        return
                    result, table = await asyncio.to_thread(self.agent.query_bank_accounts, filters)
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == QUERY_JOURNAL_ENTRIES:
                    result, table = await asyncio.to_thread(
                        self.agent.query_journal_entries,
                        context.get_user_input(),
                        record_id=part.root.data.get("record_id"),
                    )
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == JOURNAL_CATEGORY_DISTRIBUTION:
                    result, table = await asyncio.to_thread(
                        self.agent.journal_category_distribution, context.get_user_input(),
                        selection_id=part.root.data.get("selection_id"),
                    )
                    await self.enqueue_result(event_queue, result, table)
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
        elif command.strip().casefold() in CATEGORY_LIST_COMMANDS:
            result, table = await asyncio.to_thread(self.agent.list_categories)
        else:
            result = self.agent.invoke(command)
            table = None

        await self.enqueue_result(event_queue, result, table)

    @staticmethod
    async def enqueue_result(event_queue: EventQueue, result: str, table: dict | None = None) -> None:
        message = new_agent_text_message(result)
        if table is not None:
            message.parts.append(Part(root=DataPart(data=table)))
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("Financial agent requests do not support cancellation.")


if __name__ == "__main__":
    uvicorn.run(FinancialAgent().build_a2a_server().build(), host="0.0.0.0", port=PORT)

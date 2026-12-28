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
from budget_tasks import BudgetTasks, FinancialHandler
from a2a.types import AgentCapabilities, AgentCard, AgentExtension, DataPart, Part
from a2a.utils import new_agent_text_message
from deltalake.exceptions import DeltaError
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from xlrd import XLRDError
from xlrd.compdoc import CompDocError

from bank_account_query import BankAccountFilters
from category_manager import manager
from categories import CategoryRequest
from data_selection_client import (
    assign_journal_categories,
    assign_journal_category_subset,
    DataSelection,
    DataSelectionError,
    DataSelectionTableMissing,
    assign_journal_category_by_selection,
    assign_journal_category_by_record_id,
    auto_categorize_journal_entries,
    select_data,
)
from agent_skills import (
    PATRIMONY_VIEWS,
    AGENT_SKILLS,
    SKILL_METADATA,
    ACCOUNTING_COMMANDS,
    ACCOUNTING_TITLE,
    MANAGE_CATEGORIES,
    ADD_CATEGORY,
    CREATE_BUDGET, EDIT_BUDGET, LIST_BUDGETS, MONTHLY_OVERVIEW, MONTHLY_PLANNER,
    CREATE_FINANCIAL_GOAL,
    LIST_FINANCIAL_GOALS_WITH_STATUS,
    ASSIGN_JOURNAL_CATEGORY_BY_SELECTION,
    ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID,
    AUTO_CATEGORIZE_JOURNAL_ENTRIES,
    CATEGORY_LIST_COMMANDS,
    EDIT_FINANCIAL_RECORD,
    FINANCIAL_ENTRY,
    IMPORT_ATTACHED_FILE,
    JOURNAL_CATEGORY_DISTRIBUTION,
    LIST_ACCOUNTING_ENTRIES,
    LIST_CATEGORIES,
    QUERY_BANK_ACCOUNTS,
    QUERY_JOURNAL_ENTRIES,
    QUERY_PATRIMONY,
    READ_ATTACHED_FILE,
)
import monthly
import goal_projection
import simulations
import planning_workspace as planning_ui
import plan_workspace as plans
import baseline_workspace as baselines
import monitoring_workspace as monitoring
from budgets import list_budgets
from financial_entry_budgets import budget_turn
from financial_entry_goals import goal_turn
from financial_goals import list_goals
from financial_entry import ENTRY_KINDS, edit_turn, entry_turn
from journal_entries import InvalidMovement, import_statements, new_import, parse_statement
from journal_query import category_distribution_sql, category_totals_sql, generate_sql, journal_list_sql, local_date
from selection_resolver import CONSUMERS, GROUP, SelectionError, resolve
from xls_markdown import MarkdownLimitExceeded, markdown_cell, table_row, xls_to_markdown


PORT = 9997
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


class AssignJournalSelectionCategoryRequest(JournalSelectionRequest):
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CategoryChange(BaseModel):
    key: UUID
    previous: str
    value: UUID
    label: str = Field(min_length=1, max_length=160)


class WorkspaceChanges(BaseModel):
    handle: UUID
    changes: list[CategoryChange] = Field(min_length=1, max_length=200)


class WorkspaceSubset(BaseModel):
    value: UUID
    handle: UUID
    keys: list[UUID] = Field(min_length=1, max_length=200)
    label: str = Field(min_length=1, max_length=160)


def journal_editor(table):
    if (table.get("result_kind") != "journal_rows" or not table.get("rows") or table.get("truncated")
            or table.get("source_truncated") or not {"record_id", "category_name", "category_id"} <= set(table.get("columns", []))):
        return None
    try:
        choices = select_data("SELECT id, name FROM categories WHERE is_active = TRUE ORDER BY sort_order, name, id")
    except DataSelectionError:
        return None
    if not choices.rows or choices.truncated:
        return None
    return dict(column="category_name", value_column="category_id", key="record_id", skill=ASSIGN_JOURNAL_CATEGORY_BY_SELECTION,
                argument="category", choices=[dict(value=value, label=name) for value, name in choices.rows])


class AssignJournalRecordCategoryRequest(BaseModel):
    record_id: UUID
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def explicit_entry_edit(message: str, category: str | None) -> dict | None:
    """Recover a misrouted single-entry edit. Never apply ambiguous IDs to a selection."""
    ids = re.findall(r"\b[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}\b", message, re.I)
    if not ids:
        return None
    if not isinstance(category, str) or not category.strip():
        raise ValueError("Missing category")
    if len(ids) == 1 and ids[0].lower() == category.lower():
        if re.search(rf"\b(?:assentament|journal entry|asiento)\s+{ids[0]}\b", message, re.I):
            raise ValueError("Entry UUID used as category")
        return None
    if category not in message:
        raise ValueError("Category must be copied verbatim")
    if len(ids) > 1 and not (len(ids) == 2 and ids[1].lower() == category.lower()):
        raise ValueError("Ambiguous journal entries")
    if not re.fullmatch(
        rf"\s*(?:canvia l['’]assentament|cambia el asiento|set the category of journal entry)"
        rf"\s+{ids[0]}\s+(?:a la categor[ií]a|to)\s+{re.escape(category)}[.?!]?\s*", message, re.I,
    ):
        raise ValueError("Unverified entry edit")
    return {"record_id": ids[0], "category": category}


class ReadAttachmentRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=256)
    attachments: list[AttachmentReference] = Field(min_length=1, max_length=10)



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
        "result_kind": selection.result_kind,
        "source_truncated": selection.source_truncated,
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
        result, table = manager()
        if table is not None:
            return result, table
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
            "institutions": (
                "SELECT intitution_id, short_name, official_name FROM intitutions ORDER BY short_name, intitution_id",
                "Institucions",
            ),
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
        return self.list_selection(query, title, "No hi ha institucions registrades." if view == "institutions" else "No hi ha registres per mostrar.")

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

    def assign_journal_category_by_selection(self, request: AssignJournalSelectionCategoryRequest) -> str:
        try:
            assignment = assign_journal_category_by_selection(str(request.selection_id), request.category)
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
        self, question: str, *, record_id: str | None = None, selection_id: str | None = None,
    ) -> tuple[str, dict | None]:
        sql = journal_list_sql(question)
        # An exact list request contains no ID, even if the planner supplied one.
        if sql is None and record_id is not None:
            try:
                identifier = UUID(record_id)
            except (ValueError, TypeError, AttributeError):
                return "Supply a valid journal entry record ID.", None
            sql = f"SELECT * FROM journal_entries WHERE record_id = '{identifier}'"
        if sql is None:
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
            selection = select_data(sql, selection_id=selection_id) if selection_id else select_data(sql)
        except DataSelectionTableMissing:
            return "There are no entries in `journal_entries` yet.", None
        except DataSelectionError:
            if selection_id:
                return "Torna a seleccionar els assentaments comptables.", None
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
            return (text if selection.rows else "No matching journal entries."), table

        model_url = os.getenv("LLAMA_BASE_URL")
        if not model_url:
            return "Journal category distribution is unavailable.", None
        try:
            sql = category_distribution_sql(question, model_url)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return "Could not determine the date range. Try specifying the dates explicitly.", None
        return self.list_selection(
            sql, "Journal entries by category", "No matching journal entries.",
        )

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
        tasks = BudgetTasks(Path(os.environ["ERMES_FINANCIAL_DATA_ROOT"]))
        card = AgentCard(
            name="Financial Agent",
            description="Reads accounting entries, manages categories, and imports bank statement attachments.",
            url=os.getenv("FINANCIAL_AGENT_URL", f"http://localhost:{PORT}/"),
            version="1.0.0",
            default_input_modes=["text", "application/json"],
            default_output_modes=["text"],
            capabilities=AgentCapabilities(streaming=False, extensions=[
                AgentExtension(uri="urn:ermes:activities:v1", params={"activities": [{
                    "version": 1, "type": "financial.category_management", "locale": "ca",
                    "label": "Categories", "description": "Gestiona les categories del diari.",
                    "skills": [LIST_CATEGORIES, MANAGE_CATEGORIES, ADD_CATEGORY],
                    "workspaces": ["financial.category_manager"], "icon": "list",
                }, {
                    "version": 1, "type": "financial.budget_monitoring", "locale": "ca",
                    "label": "Finances mensuals", "description": "Compara imports previstos i registrats.",
                    "skills": [MONTHLY_OVERVIEW, QUERY_JOURNAL_ENTRIES], "workspaces": ["monthly_overview"],
                }, {
                    "version": 1, "type": goal_projection.ACTIVITY, "locale": "ca",
                    "label": "Projeccions", "description": "Simula un objectiu financer.",
                    "skills": [LIST_FINANCIAL_GOALS_WITH_STATUS, goal_projection.SKILL, simulations.LIST, simulations.WRITE, planning_ui.READ, planning_ui.WRITE, plans.READ, plans.WRITE, baselines.READ],
                    "workspaces": ["financial.goal_list", "financial.goal_projection", "financial.projection_configurations", "financial.resource_management", "financial.allocation_validation", "financial.plan_management", "financial.plan_editor", "financial.approved_baseline"], "icon": "table",
                }, {
                    "version": 1, "type": monitoring.ACTIVITY, "locale": "ca",
                    "label": "Seguiment financer", "description": "Compara observacions i expectatives aprovades.",
                    "skills": [monitoring.READ, monitoring.WRITE], "workspaces": ["financial.plan_monitoring"], "icon": "table",
                }, {
                    "version": 1, "type": "financial.budget_planning", "locale": "ca",
                    "label": "Pressupost mensual", "description": "Planifica les despeses per categoria.",
                    "skills": [MONTHLY_PLANNER, EDIT_BUDGET], "workspaces": ["monthly_plan"],
                }, {
                    "version": 1, "type": "financial.transactions", "locale": "ca",
                    "label": "Gestió de moviments", "description": "Consulta els moviments del diari.",
                    "skills": [QUERY_JOURNAL_ENTRIES, LIST_CATEGORIES, ASSIGN_JOURNAL_CATEGORY_BY_SELECTION],
                    "workspaces": ["journal"], "icon": "table",
                }]}),
                AgentExtension(uri="urn:ermes:skills:v1", params=SKILL_METADATA),
                AgentExtension(uri="urn:ermes:interaction:v1", params={"skills": {
                    CREATE_BUDGET: {"mode": "multi_turn", "supports_resume": True,
                                    "supports_cancel": True, "supports_modification": True},
                }}),
            ]),
            skills=AGENT_SKILLS,
        )
        return A2AStarletteApplication(
            agent_card=card,
            http_handler=FinancialHandler(
                agent_executor=FinancialAgentExecutor(self, tasks),
                task_store=tasks,
            ),
        )


class FinancialAgentExecutor(AgentExecutor):
    def __init__(self, agent: FinancialAgent, tasks: BudgetTasks):
        self.tasks = tasks
        self.agent = agent

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.current_task:
            await self.budget_input(context, event_queue)
            return
        attachment_handlers = {
            READ_ATTACHED_FILE: self.agent.read_attached_file,
            IMPORT_ATTACHED_FILE: self.agent.import_attached_file,
        }
        if context.message is not None:
            for part in context.message.parts:
                if not isinstance(part.root, DataPart):
                    continue
                skill = part.root.data.get("skill")
                form = part.root.data.get("workspace_form")
                if skill in (goal_projection.SKILL, simulations.LIST, simulations.WRITE, planning_ui.READ, planning_ui.WRITE, plans.READ, plans.WRITE, baselines.READ, monitoring.READ, monitoring.WRITE):
                    try:
                        result, table = await asyncio.to_thread(
                            monitoring.run if skill in (monitoring.READ, monitoring.WRITE) else baselines.run if skill == baselines.READ else plans.run if skill in (plans.READ, plans.WRITE) else planning_ui.run if skill in (planning_ui.READ, planning_ui.WRITE) else goal_projection.run,
                            context.get_user_input(), form, local_date(), skill)
                    except (ValueError, KeyError, TypeError, OSError, DataSelectionError) as exc:
                        result = str(exc) if isinstance(exc, ValueError) else "Revisa l’accés i torna a obrir la projecció."
                        table = None
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == MANAGE_CATEGORIES:
                    result, table = await asyncio.to_thread(manager, form)
                    await self.enqueue_result(event_queue, result, table)
                    return
                if form is not None:
                    try:
                        form = monthly.verify(form, skill)
                    except (ValueError, KeyError, TypeError, OSError):
                        await self.enqueue_result(event_queue, "Acció de l’espai no autoritzada.")
                        return
                if skill in (MONTHLY_OVERVIEW, MONTHLY_PLANNER) or (form and skill == EDIT_BUDGET):
                    saved = None
                    try:
                        root = Path(os.environ["ERMES_FINANCIAL_DATA_ROOT"])
                        if form:
                            saved = await asyncio.to_thread(monthly.save_month, root, form)
                        result, table = await asyncio.to_thread(
                            monthly.report, root, form["period"] if form else context.get_user_input(),
                            skill != MONTHLY_OVERVIEW, saved=saved,
                        )
                    except (DeltaError, OSError, KeyError, ValueError, TypeError) as exc:
                        result = str(exc) if isinstance(exc, ValueError) else "Revisa l’estat del pressupost."
                        if saved:
                            result = f"Esborrany desat · {saved[0]}. No s’ha pogut actualitzar la vista."
                        table = None
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == EDIT_FINANCIAL_RECORD:
                    draft = part.root.data.get("draft")
                    if draft is not None and not isinstance(draft, dict):
                        await self.enqueue_result(event_queue, "Indica un esborrany d’edició vàlid.")
                        return
                    result, update = await asyncio.to_thread(edit_turn, context.get_user_input(), draft)
                    await self.enqueue_result(event_queue, result, update)
                    return
                if skill == CREATE_BUDGET:
                    await self.budget_input(context, event_queue)
                    return
                if skill in (EDIT_BUDGET, LIST_BUDGETS):
                    try:
                        root = Path(os.environ["ERMES_FINANCIAL_DATA_ROOT"])
                        if skill == LIST_BUDGETS:
                            result, update = await asyncio.to_thread(list_budgets, root)
                        else:
                            draft = part.root.data.get("draft")
                            if draft is not None and not isinstance(draft, dict):
                                raise ValueError("Invalid budget draft")
                            result, update = await asyncio.to_thread(
                                budget_turn, root, context.get_user_input(), draft, skill == EDIT_BUDGET,
                            )
                    except (DeltaError, OSError, KeyError, TypeError, ValueError):
                        result, update = "No he pogut processar els pressupostos.", None
                    await self.enqueue_result(event_queue, result, update)
                    return
                if skill in (CREATE_FINANCIAL_GOAL, LIST_FINANCIAL_GOALS_WITH_STATUS):
                    try:
                        root = Path(os.environ["ERMES_FINANCIAL_DATA_ROOT"])
                        if skill == CREATE_FINANCIAL_GOAL:
                            draft = part.root.data.get("draft")
                            if draft is not None and not isinstance(draft, dict):
                                raise ValueError("Invalid goal draft")
                            result, update = await asyncio.to_thread(goal_turn, root, context.get_user_input(), draft)
                        else:
                            result, update = await asyncio.to_thread(
                                list_goals, root, local_date(), interactive=part.root.data.get("workspace_edit_v1") is True)
                    except (DeltaError, OSError, KeyError, TypeError, ValueError):
                        result, update = "No he pogut processar els objectius financers.", None
                    await self.enqueue_result(event_queue, result, update)
                    return
                if skill == FINANCIAL_ENTRY:
                    kind = part.root.data.get("kind", "unclassified")
                    draft = part.root.data.get("draft")
                    if not isinstance(kind, str) or kind not in ENTRY_KINDS or (
                        draft is not None and not isinstance(draft, dict)
                    ):
                        await self.enqueue_result(event_queue, "Indica un tipus de registre financer vàlid.")
                        return
                    result, update = await asyncio.to_thread(entry_turn, kind, context.get_user_input(), draft)
                    await self.enqueue_result(event_queue, result, update)
                    return
                if skill == QUERY_PATRIMONY:
                    view = part.root.data.get("view")
                    if view not in PATRIMONY_VIEWS:
                        await self.enqueue_result(event_queue, "Indica una consulta de patrimoni vàlida.")
                        return
                    result, table = await asyncio.to_thread(self.agent.query_patrimony, view)
                    await self.enqueue_result(event_queue, result, table)
                    return
                if not isinstance(skill, str):
                    continue
                data = part.root.data
                if skill == ASSIGN_JOURNAL_CATEGORY_BY_SELECTION and "workspace_subset" in data:
                    try:
                        raw = data["workspace_subset"]
                        ref = resolve(skill, "selecció", data)
                        if "changes" in raw:
                            batch = WorkspaceChanges.model_validate(raw)
                            if ref.handle != batch.handle or len({c.key for c in batch.changes}) != len(batch.changes):
                                raise ValueError
                            assignment = await asyncio.to_thread(
                                assign_journal_categories, str(ref.handle),
                                [c.model_dump(mode="json") for c in batch.changes],
                            )
                            counts = ", ".join(f"«{c.category_name}» ({c.updated_rows})" for c in assignment.categories)
                            result = f"Assentaments actualitzats: {assignment.updated_rows}. {counts}."
                        else:
                            subset = WorkspaceSubset.model_validate(raw)
                            if ref.handle != subset.handle or len(set(subset.keys)) != len(subset.keys):
                                raise ValueError
                            assignment = await asyncio.to_thread(
                                assign_journal_category_subset, str(ref.handle), str(subset.value),
                                list(map(str, subset.keys)), subset.label,
                            )
                            result = (f"Categoria «{assignment.category_name}» aplicada. "
                                      f"Assentaments actualitzats: {assignment.updated_rows}.")
                    except (KeyError, TypeError, ValueError, SelectionError):
                        result = "Selecció no vàlida. Torna a consultar els assentaments."
                    except DataSelectionError as exc:
                        result = f"No s’ha confirmat el canvi. {exc} Revisa els assentaments abans de repetir-lo."
                    await self.enqueue_result(event_queue, result)
                    return
                if not form and skill in CONSUMERS and GROUP.search(context.get_user_input()):
                    skill = JOURNAL_CATEGORY_DISTRIBUTION
                if skill == ASSIGN_JOURNAL_CATEGORY_BY_SELECTION:
                    try:
                        edit = explicit_entry_edit(context.get_user_input(), data.get("category"))
                    except ValueError:
                        await self.enqueue_result(event_queue, "Indica un únic assentament i la categoria.")
                        return
                    if edit:
                        data = edit
                        skill = ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID

                # Resolve only after the actual operation is known.
                ref = None
                if not form and skill in CONSUMERS:
                    try:
                        ref = resolve(skill, context.get_user_input(), data)
                    except SelectionError as exc:
                        await self.enqueue_result(event_queue, str(exc))
                        return
                    if ref:
                        data = {**data, "selection_id": str(ref.handle)}
                if skill == LIST_ACCOUNTING_ENTRIES and ref is None:
                    result, table = await asyncio.to_thread(self.agent.list_accounting_entries)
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
                        await self.enqueue_result(event_queue, "Revisa el nom, el tipus i la categoria superior.")
                        return
                    result, table = await asyncio.to_thread(manager, request=request)
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill == AUTO_CATEGORIZE_JOURNAL_ENTRIES:
                    try:
                        request = JournalSelectionRequest.model_validate(data)
                    except ValidationError:
                        result = "Supply a valid journal selection ID."
                    else:
                        result = await asyncio.to_thread(self.agent.auto_categorize_journal_entries, request)
                    await self.enqueue_result(event_queue, result)
                    return
                if skill == ASSIGN_JOURNAL_CATEGORY_BY_RECORD_ID:
                    try:
                        request = AssignJournalRecordCategoryRequest.model_validate(data)
                    except ValidationError:
                        result = "Indica un UUID d’assentament vàlid i el nom o ID d’una categoria."
                    else:
                        result = await asyncio.to_thread(self.agent.assign_journal_category_by_record_id, request)
                    await self.enqueue_result(event_queue, result)
                    return
                if skill == ASSIGN_JOURNAL_CATEGORY_BY_SELECTION:
                    try:
                        request = AssignJournalSelectionCategoryRequest.model_validate(data)
                    except ValidationError:
                        result = "Supply a valid selection ID and an existing category name or ID."
                    else:
                        result = await asyncio.to_thread(self.agent.assign_journal_category_by_selection, request)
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
                if skill in (LIST_ACCOUNTING_ENTRIES, QUERY_JOURNAL_ENTRIES, JOURNAL_CATEGORY_DISTRIBUTION):
                    query = self.agent.journal_category_distribution
                    kwargs = {}
                    if skill != JOURNAL_CATEGORY_DISTRIBUTION:
                        query = self.agent.query_journal_entries
                        kwargs["record_id"] = data.get("record_id")
                    if form and skill == QUERY_JOURNAL_ENTRIES:
                        try:
                            sql = monthly.category_sql(form["period"], form["key"])
                            result, table = render_table(await asyncio.to_thread(select_data, sql))
                        except (DataSelectionError, ValueError):
                            result, table = "No s’han pogut consultar els moviments.", None
                    else:
                        result, table = await asyncio.to_thread(
                            query, context.get_user_input(), selection_id=str(ref.handle) if ref else None, **kwargs,
                        )
                    if skill == QUERY_JOURNAL_ENTRIES and table and table.get("selection_id"):
                        table["urn:ermes:workspace:v1"] = {
                            "version": 1, "activity": "financial.transactions", "type": "journal", "scope": str(ref.handle) if ref else "ledger",
                            "title": "Moviments del diari", "short_title": "Diari", "result_ref": str(table["selection_id"]),
                            "partial": bool(table.get("truncated") or table.get("source_truncated") or (ref and ref.truncated)),
                            "description": "Consulta parcial" if table.get("truncated") or table.get("source_truncated")
                            or (ref and ref.truncated) else "Resultat de la consulta",
                            "ttl_s": 60, "components": [
                                {"type": "metric", "label": "Files visibles", "value": str(len(table["rows"]))},
                                {"type": "table"}, {"type": "actions"},
                            ],
                        }
                        if data.get("workspace_edit_v1") is True and not ref:
                            editor = await asyncio.to_thread(journal_editor, table)
                            if editor:
                                table["urn:ermes:table-editor:v1"] = editor
                        # This reads the entire category catalog, never a filtered selection.
                        table["urn:ermes:offers:v1"] = [{
                            "version": 1, "locale": "ca", "label": "Llista totes les categories",
                            "agent": "financial", "skill": LIST_CATEGORIES, "arguments": {}, "requires": [],
                            "result_ref": str(table["selection_id"]), "contract_version": "1.0.0",
                            "policy": "read", "confirmation": False, "ttl_s": 60,
                            "invalidate_on": ["turn", "result", "contract"],
                        }] if table.get("rows") else []
                    # The router renders titled tables instead of the accompanying text.
                    if table is not None and (table.get("source_truncated") or (ref and ref.truncated)):
                        notice = "Resultat parcial. Només inclou els assentaments retinguts de la selecció."
                        table["title"] = f"{table.get('title') or ''} {notice}".strip()
                        result = f"{notice}\n{result}"
                    await self.enqueue_result(event_queue, result, table)
                    return
                if skill not in attachment_handlers:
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

    async def budget_input(self, context: RequestContext, event_queue: EventQueue):
        message = context.message
        task = await asyncio.to_thread(
            self.tasks.turn, context.task_id, context.context_id, message.message_id,
            context.get_user_input(), (message.metadata or {}).get("ermes.interaction_id"),
            initial=context.current_task is None,
        )
        await event_queue.enqueue_event(task)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = await asyncio.to_thread(
            self.tasks.turn, context.task_id, context.context_id,
            "cancel:" + context.task_id, "", None, cancel=True,
        )
        await event_queue.enqueue_event(task)


if __name__ == "__main__":
    uvicorn.run(FinancialAgent().build_a2a_server().build(), host="0.0.0.0", port=PORT)

import asyncio
import os

from anyio import BrokenResourceError, ClosedResourceError
from httpx import HTTPError
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.exceptions import McpError
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel


class DataSelectionError(RuntimeError):
    pass


class DataSelectionTableMissing(DataSelectionError):
    pass


class SelectionMetadata(BaseModel):
    id: str


class DataSelection(SelectionMetadata):
    result_kind: str | None = None
    source_truncated: bool = False
    columns: list[str]
    rows: list[list[str | None]]
    truncated: bool


class CategoryAssignment(BaseModel):
    updated_rows: int
    category_name: str


class CategoryBatch(BaseModel):
    updated_rows: int
    categories: list[CategoryAssignment]


def assign_journal_categories(selection_id: str, changes: list[dict]) -> CategoryBatch:
    return update_journal_categories("assign_journal_categories", {
        "selection_id": selection_id, "changes": changes,
    }, CategoryBatch)


class AutomaticCategoryAssignment(BaseModel):
    updated_rows: int
    already_categorized_rows: int
    unmatched_rows: int
    conflicting_rows: int
    skipped_inference_rules: int


def _check_result(result: CallToolResult, error: str) -> None:
    if result.isError:
        if any(
            isinstance(part, TextContent) and "A requested financial table does not exist yet." in part.text
            for part in result.content
        ):
            raise DataSelectionTableMissing
        raise DataSelectionError(error)


async def _request_selection(url: str, query: str, selection_id: str | None) -> DataSelection:
    async with asyncio.timeout(15):
        async with streamablehttp_client(url) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                arguments = {"query": query}
                if selection_id is not None:
                    arguments["selection_id"] = selection_id
                result = await session.call_tool("create_data_selection", arguments)
                if not result.isError:
                    selection = SelectionMetadata.model_validate(result.structuredContent)
                    result = await session.call_tool(
                        "get_data_from_selection", {"selection_id": selection.id}
                    )
    _check_result(result, "MCP could not create or retrieve the financial data selection")
    return DataSelection.model_validate(result.structuredContent)


def select_data(query: str, *, selection_id: str | None = None) -> DataSelection:
    url = os.getenv("MCP_SERVER_URL")
    if not url:
        raise DataSelectionError("MCP_SERVER_URL is not configured")
    try:
        return asyncio.run(_request_selection(url, query, selection_id))
    except (
        OSError, HTTPError, McpError, ValueError,
        BrokenResourceError, ClosedResourceError, ExceptionGroup,
    ) as exc:
        raise DataSelectionError("Could not retrieve a financial data selection from MCP") from exc


async def _call_data_tool(url: str, tool: str, arguments: dict) -> dict:
    async with asyncio.timeout(30):
        async with streamablehttp_client(url) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool(tool, arguments)
    if result.isError:
        message = next((part.text for part in result.content if isinstance(part, TextContent)), None)
        raise DataSelectionError(message or "MCP could not save the requested change.")
    return result.structuredContent or {}


def assign_journal_category_by_selection(selection_id: str, category: str) -> CategoryAssignment:
    return update_journal_categories(
        "assign_journal_category_by_selection", {"selection_id": selection_id, "category": category}, CategoryAssignment,
    )


def assign_journal_category_subset(selection_id: str, category: str, record_ids: list[str],
                                   expected_name: str) -> CategoryAssignment:
    return update_journal_categories("assign_journal_category_subset", {
        "selection_id": selection_id, "category": category, "record_ids": record_ids,
        "expected_name": expected_name,
    }, CategoryAssignment)


def assign_journal_category_by_record_id(record_id: str, category: str) -> CategoryAssignment:
    return update_journal_categories(
        "assign_journal_category_by_record_id",
        {"record_id": record_id, "category": category},
        CategoryAssignment,
    )


def auto_categorize_journal_entries(selection_id: str) -> AutomaticCategoryAssignment:
    return update_journal_categories(
        "auto_categorize_journal_entries", {"selection_id": selection_id}, AutomaticCategoryAssignment,
    )


def update_journal_categories[T: BaseModel](tool: str, arguments: dict, result_model: type[T]) -> T:
    url = os.getenv("MCP_SERVER_URL")
    if not url:
        raise DataSelectionError("Journal category assignment is unavailable.")
    try:
        return result_model.model_validate(asyncio.run(_call_data_tool(url, tool, arguments)))
    except (
        OSError, HTTPError, McpError, ValueError,
        BrokenResourceError, ClosedResourceError, ExceptionGroup,
    ) as exc:
        raise DataSelectionError("Could not complete the journal category assignment.") from exc


def check_financial_record(kind: str, fields: dict) -> None:
    call_financial_record_tool("check_financial_record", kind, fields, "valid")


def create_financial_record(kind: str, fields: dict) -> None:
    call_financial_record_tool("create_financial_record", kind, fields, "saved")


def call_financial_record_tool(tool: str, kind: str, fields: dict, expected: str) -> None:
    result = call_financial_data_tool(tool, {"kind": kind, "fields": fields})
    if result.get(expected) is not True:
        raise DataSelectionError("El servei de dades no ha confirmat l’operació.")


def call_financial_data_tool(tool: str, arguments: dict) -> dict:
    url = os.getenv("MCP_SERVER_URL")
    if not url:
        raise DataSelectionError("El servei de dades no està disponible.")
    try:
        return asyncio.run(_call_data_tool(url, tool, arguments))
    except (
        OSError, HTTPError, McpError, ValueError,
        BrokenResourceError, ClosedResourceError, ExceptionGroup,
    ) as exc:
        raise DataSelectionError("No s’ha pogut connectar amb el servei de dades.") from exc

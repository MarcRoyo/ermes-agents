import io
import re
from collections.abc import Iterator
from datetime import time
from html import escape

import xlrd
from xlrd.sheet import Cell, Sheet


BANK_COLUMNS = ("f. operativa", "concepto", "f. valor", "importe", "saldo")


class MarkdownLimitExceeded(Exception):
    pass


def markdown_cell(value: str) -> str:
    value = " ".join(value.splitlines()).strip()
    return re.sub(r"([\\|`*_~#\[\]])", r"\\\1", escape(value, quote=False))


def cell_text(cell: Cell, datemode: int) -> str:
    if cell.ctype == xlrd.XL_CELL_DATE:
        value = xlrd.xldate_as_datetime(cell.value, datemode)
        if 0 <= cell.value < 1:
            return value.time().isoformat()
        return value.date().isoformat() if value.time() == time.min else value.isoformat(sep=" ")
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        return str(int(cell.value)) if cell.value.is_integer() else str(cell.value)
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if cell.value else "FALSE"
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERROR!")
    return str(cell.value)


def sheet_rows(sheet: Sheet, datemode: int) -> Iterator[tuple[list[Cell], list[str]]]:
    for index in range(sheet.nrows):
        cells = sheet.row(index)
        values = [cell_text(cell, datemode) for cell in cells]
        while values and not values[-1].strip():
            values.pop()
        if values and any(value.strip() for value in values):
            yield cells, values


def split_statement(
    rows: Iterator[tuple[list[Cell], list[str]]],
) -> tuple[list[list[str]], list[str] | None]:
    preamble = []
    headings = None
    for _, values in rows:
        if tuple(" ".join(value.casefold().split()) for value in values[:5]) == BANK_COLUMNS:
            headings = values
            break
        preamble.append(values)
        # The bank's headers appear near the top. Keep a bounded lookahead.
        if len(preamble) == 16:
            break
    return preamble, headings


def worksheet_lines(sheet: Sheet, datemode: int) -> Iterator[str]:
    yield f"### {markdown_cell(sheet.name)}"
    yield ""
    rows = sheet_rows(sheet, datemode)
    preamble, headings = split_statement(rows)

    if headings is None:
        if not preamble:
            yield "Empty worksheet."
            return
        columns = [xlrd.colname(index) for index in range(sheet.ncols)]
        yield table_row(columns, len(columns))
        yield table_row(["---"] * len(columns), len(columns))
        for values in preamble:
            yield table_row(values, len(columns))
        for _, values in rows:
            yield table_row(values, len(columns))
        return

    fields = []
    for values in preamble:
        if len(values) == 2 and values[0].strip().endswith(":"):
            fields.append(values)
        else:
            yield markdown_cell(" ".join(values))
            yield ""

    if fields:
        yield "#### Account details"
        yield ""
        yield "| Field | Value |"
        yield "| --- | --- |"
        for label, value in fields:
            yield table_row([label.rstrip().removesuffix(":"), value], 2)
        yield ""

    yield "#### Account movements"
    yield ""
    yield table_row(headings, len(headings))
    yield table_row(["---"] * len(headings), len(headings))
    for cells, values in rows:
        for column in (3, 4):
            if column < len(values) and cells[column].ctype == xlrd.XL_CELL_NUMBER:
                values[column] = f"{cells[column].value:.2f}"
        yield table_row(values, len(headings))


def table_row(values: list[str], width: int) -> str:
    columns = [markdown_cell(value) for value in values[:width]]
    columns.extend([""] * (width - len(columns)))
    return "| " + " | ".join(columns) + " |"


def xls_to_markdown(data: bytes, byte_limit: int) -> str:
    lines = []
    with xlrd.open_workbook(
        file_contents=data, logfile=io.StringIO(), on_demand=True, ragged_rows=True
    ) as workbook:
        for index in range(workbook.nsheets):
            for line in worksheet_lines(workbook.sheet_by_index(index), workbook.datemode):
                byte_limit -= len(line.encode("utf-8")) + 1
                if byte_limit < 0:
                    raise MarkdownLimitExceeded
                lines.append(line)
            lines.append("")
            byte_limit -= 1
            workbook.unload_sheet(index)
    return "\n".join(lines).rstrip() or "Empty workbook."

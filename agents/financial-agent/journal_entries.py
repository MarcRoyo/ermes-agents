import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, flock
from pathlib import Path

import pyarrow as pa
import xlrd
from deltalake import DeltaTable, write_deltalake
from deltalake.transaction import CommitProperties, Transaction

from xls_markdown import BANK_COLUMNS, split_statement, sheet_rows


JOURNAL_SCHEMA = pa.schema([
    ("operation_date", pa.date32()),
    ("description", pa.string()),
    ("value_date", pa.date32()),
    ("amount", pa.decimal128(20, 2)),
    ("balance", pa.decimal128(20, 2)),
    ("reference_1", pa.string()),
    ("reference_2", pa.string()),
    ("account_number", pa.string()),
    ("currency", pa.string()),
    ("account_holder", pa.string()),
    ("imported_at", pa.timestamp("us", tz="UTC")),
])
MOVEMENT_COLUMNS = BANK_COLUMNS + ("referencia 1", "referencia 2")
ACCOUNT_FIELDS = {
    "cuenta": "account_number",
    "divisa": "currency",
    "titular": "account_holder",
}


def statement_date(value: str):
    if "/" in value:
        return datetime.strptime(value, "%d/%m/%Y").date()
    return datetime.fromisoformat(value).date()


def statement_amount(value: str) -> Decimal:
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    amount = Decimal(value)
    cents = amount.quantize(Decimal("0.01"))
    if not amount.is_finite() or amount != cents or abs(cents) >= Decimal("1e18"):
        raise ValueError("Invalid monetary value")
    return cents


def parse_statement(data: bytes, imported_at: datetime) -> list[dict]:
    entries = []
    with xlrd.open_workbook(
        file_contents=data, logfile=io.StringIO(), on_demand=True, ragged_rows=True,
    ) as workbook:
        for index in range(workbook.nsheets):
            rows = sheet_rows(workbook.sheet_by_index(index), workbook.datemode)
            preamble, headings = split_statement(rows)
            if not preamble and headings is None:
                continue
            if headings is None or tuple(" ".join(value.casefold().split()) for value in headings) != MOVEMENT_COLUMNS:
                raise ValueError("Expected a bank movement table with references")

            metadata = {}
            for values in preamble:
                field = ACCOUNT_FIELDS.get(values[0].strip().removesuffix(":").strip().casefold())
                if field and len(values) == 2 and values[1].strip():
                    metadata[field] = values[1].strip()
            if len(metadata) != len(ACCOUNT_FIELDS):
                raise ValueError("Missing account details")

            for _, values in rows:
                if not 5 <= len(values) <= 7:
                    raise ValueError("Unexpected bank movement row")
                operation_date, description, value_date, amount, balance, ref1, ref2 = (
                    values + [""] * (7 - len(values))
                )
                try:
                    entries.append({
                        "operation_date": statement_date(operation_date.strip()),
                        "description": description.strip(),
                        "value_date": statement_date(value_date.strip()),
                        "amount": statement_amount(amount.strip()),
                        "balance": statement_amount(balance.strip()),
                        "reference_1": ref1.strip() or None,
                        "reference_2": ref2.strip() or None,
                        "imported_at": imported_at,
                        **metadata,
                    })
                except (InvalidOperation, ValueError) as exc:
                    raise ValueError("Invalid movement date or amount") from exc
            workbook.unload_sheet(index)
    if not entries:
        raise ValueError("No bank movements found")
    return entries


def read_journal_entries(root: Path) -> pa.Table:
    return DeltaTable(str(root / "journal_entries")).to_pyarrow_table()


def import_statements(root: Path, statements: dict[str, list[dict]]) -> tuple[int, int]:
    root.mkdir(parents=True, exist_ok=True)
    path = str(root / "journal_entries")

    # Serialize the check and commit across agent processes sharing this volume.
    with (root / ".journal_entries.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        table = DeltaTable(path) if DeltaTable.is_deltatable(path) else None
        pending = {
            key: rows for key, rows in statements.items()
            if table is None or table.transaction_version(key) is None
        }
        imported = sum(len(rows) for rows in pending.values())
        if pending:
            # Record workbook fingerprints atomically with the rows.
            write_deltalake(
                path,
                pa.Table.from_pylist(
                    [row for rows in pending.values() for row in rows],
                    schema=JOURNAL_SCHEMA,
                ),
                mode="append",
                commit_properties=CommitProperties(
                    app_transactions=[Transaction(key, 1) for key in pending],
                ),
            )
        return imported, len(statements) - len(pending)

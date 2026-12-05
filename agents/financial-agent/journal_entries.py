import io
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, flock
from hashlib import sha256
from pathlib import Path
from secrets import randbits
from uuid import UUID

import pyarrow as pa
import xlrd
from deltalake import DeltaTable, write_deltalake
from deltalake.transaction import CommitProperties, Transaction

from bank_accounts import refresh_journal_balances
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
    ("category_id", pa.string()),
    ("category_name", pa.string()),
    ("record_fingerprint", pa.string()),
    ("record_id", pa.string()),
    ("import_id", pa.string()),
])
IMPORT_SCHEMA = pa.schema([
    ("import_id", pa.string()),
    ("target_table", pa.string()),
    ("source_system", pa.string()),
    ("source_scope", pa.string()),
    ("file_name", pa.string()),
    ("file_hash", pa.string()),
    ("status", pa.string()),
    ("total_records", pa.int64()),
    ("inserted_records", pa.int64()),
    ("duplicate_records", pa.int64()),
    ("rejected_records", pa.int64()),
    ("conflicting_records", pa.int64()),
    ("created_at", pa.timestamp("us", tz="UTC")),
    ("completed_at", pa.timestamp("us", tz="UTC")),
    ("error_message", pa.string()),
])
FINGERPRINT_FIELDS = (
    "operation_date", "description", "value_date", "amount", "balance",
    "reference_1", "reference_2", "account_number",
)
MOVEMENT_COLUMNS = BANK_COLUMNS + ("referencia 1", "referencia 2")
ACCOUNT_FIELDS = {
    "cuenta": "account_number",
    "divisa": "currency",
    "titular": "account_holder",
}


class InvalidMovement(ValueError):
    def __init__(self, total_records: int, accounts: set[str]):
        self.total_records = total_records
        self.accounts = accounts
        super().__init__("Invalid bank movement row")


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
    return cents.copy_abs() if cents.is_zero() else cents


def parse_statement(data: bytes, imported_at: datetime) -> list[dict]:
    entries = []
    accounts = set()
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

            accounts.add(metadata["account_number"])
            for _, values in rows:
                if not 5 <= len(values) <= 7:
                    raise InvalidMovement(len(entries) + 1, accounts)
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
                    raise InvalidMovement(len(entries) + 1, accounts) from exc
            workbook.unload_sheet(index)
    if not entries:
        raise ValueError("No bank movements found")
    return entries


def movement_fingerprint(row: dict) -> str:
    values = [row[field] for field in FINGERPRINT_FIELDS]
    payload = json.dumps(values, default=str, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def existing_fingerprints(journal: DeltaTable | None) -> set[str]:
    if journal is None:
        return set()
    dataset = journal.to_pyarrow_dataset()
    columns = list(FINGERPRINT_FIELDS)
    if "record_fingerprint" in dataset.schema.names:
        columns.append("record_fingerprint")
    return {
        row.get("record_fingerprint") or movement_fingerprint(row)
        for batch in dataset.to_batches(columns=columns)
        for row in batch.to_pylist()
    }


def uuid7(created_at: datetime) -> str:
    # Python 3.13 lacks uuid.uuid7. Set the RFC 9562 timestamp, version, and variant.
    milliseconds = int(created_at.timestamp() * 1000)
    value = (milliseconds << 80) | (7 << 76) | (randbits(12) << 64)
    value |= (2 << 62) | randbits(62)
    return str(UUID(int=value))


def new_import(created_at: datetime) -> dict:
    return {
        "import_id": uuid7(created_at),
        "target_table": "journal_entries",
        "source_system": "bank_statement",
        "status": "running",
        "total_records": 0,
        "inserted_records": 0,
        "duplicate_records": 0,
        "rejected_records": 0,
        "conflicting_records": 0,
        "created_at": created_at,
    }


def finish_imports(root: Path, audit: DeltaTable, journal: DeltaTable | None) -> None:
    running = audit.to_pyarrow_table(
        columns=["import_id", "source_scope"], filters=[("status", "=", "running")],
    )
    committed_ids = set()
    accounts = set()
    for record in running.to_pylist():
        import_id = record["import_id"]
        if journal is not None and journal.transaction_version(import_id) is not None:
            committed_ids.add(import_id)
            if record["source_scope"]:
                accounts.update(record["source_scope"].split(", "))
    if journal is not None:
        refresh_journal_balances(root, journal, accounts)

    for import_id in running.column("import_id").to_pylist():
        committed = import_id in committed_ids
        completed_at = datetime.now(timezone.utc).isoformat()
        updates = {
            "inserted_records": "total_records - duplicate_records" if committed else "0",
            "status": "'completed'" if committed else "'failed'",
            "completed_at": f"CAST('{completed_at}' AS TIMESTAMP)",
        }
        if not committed:
            updates["error_message"] = "'Could not save the import to journal_entries.'"
        audit.update(
            predicate=f"import_id = '{UUID(import_id)}' AND status = 'running'",
            updates=updates,
        )


def import_statements(root: Path, statements: list[tuple[dict, list[dict]]]) -> tuple[int, int, int]:
    root.mkdir(parents=True, exist_ok=True)
    path = str(root / "journal_entries")
    audit_path = str(root / "data_imports")

    # Serialize duplicate detection, writes, and recovery across agent processes.
    with (root / ".journal_entries.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        journal = DeltaTable(path) if DeltaTable.is_deltatable(path) else None
        if DeltaTable.is_deltatable(audit_path):
            finish_imports(root, DeltaTable(audit_path), journal)

        invalid_batch = any(record["status"] == "failed" for record, _ in statements)
        pending = []
        seen = set()
        duplicate_files = 0
        duplicate_accounts = set()
        for record, rows in statements:
            if record["status"] == "failed":
                continue
            key = f"financial-workbook:{record['file_hash']}"
            if invalid_batch:
                record.update(
                    status="cancelled",
                    completed_at=datetime.now(timezone.utc),
                    error_message="Another attachment in this request failed validation.",
                )
            elif key in seen or (journal is not None and journal.transaction_version(key) is not None):
                record.update(
                    status="duplicate", duplicate_records=len(rows),
                    completed_at=datetime.now(timezone.utc),
                )
                duplicate_files += 1
                duplicate_accounts.update(row["account_number"] for row in rows)
            else:
                record["source_scope"] = ", ".join(sorted({row["account_number"] for row in rows}))
                pending.append((record, key, rows))
                seen.add(key)

        inserted_rows = []
        duplicate_rows = 0
        if pending:
            fingerprints = existing_fingerprints(journal)
            inserted_at = datetime.now(timezone.utc)
            for record, _, rows in pending:
                for row in rows:
                    fingerprint = movement_fingerprint(row)
                    if fingerprint in fingerprints:
                        record["duplicate_records"] += 1
                        continue
                    fingerprints.add(fingerprint)
                    inserted_rows.append({
                        **row,
                        "record_fingerprint": fingerprint,
                        "record_id": uuid7(inserted_at),
                        "import_id": record["import_id"],
                    })
                duplicate_rows += record["duplicate_records"]

        if journal is not None:
            refresh_journal_balances(root, journal, duplicate_accounts)

        write_deltalake(
            audit_path,
            pa.Table.from_pylist([record for record, _ in statements], schema=IMPORT_SCHEMA),
            mode="append",
        )
        if not pending:
            return 0, duplicate_files, 0

        # The journal commit records both fingerprints and import IDs. Recovery can
        # determine the outcome even if the process stops between Delta commits.
        transactions = [
            Transaction(app_id, 1)
            for record, key, _ in pending
            for app_id in (key, record["import_id"])
        ]
        try:
            write_deltalake(
                path,
                pa.Table.from_pylist(inserted_rows, schema=JOURNAL_SCHEMA),
                mode="append",
                schema_mode="merge",
                commit_properties=CommitProperties(app_transactions=transactions),
            )
        finally:
            journal = DeltaTable(path) if DeltaTable.is_deltatable(path) else None
            finish_imports(root, DeltaTable(audit_path), journal)
        return len(inserted_rows), duplicate_files, duplicate_rows

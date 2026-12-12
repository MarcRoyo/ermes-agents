from datetime import date, datetime, timezone
from fcntl import LOCK_EX, flock
from pathlib import Path

import pyarrow as pa
from deltalake import DeltaTable
from deltalake.schema import Field, PrimitiveType


ACCOUNT_SCHEMA = pa.schema([
    pa.field("record_id", pa.string(), nullable=False),
    pa.field("iban", pa.string(), nullable=False),
    pa.field("account_holder", pa.string(), nullable=False),
    ("asset_id", pa.string()),
    ("institution_id", pa.string()),
    ("bank_name", pa.string()),
    ("bic", pa.string()),
    ("currency", pa.string()),
    ("account_type", pa.string()),
    ("alias", pa.string()),
    pa.field("is_active", pa.bool_(), nullable=False),
    ("last_journal_entry_balance", pa.decimal128(20, 2)),
])


def normalize_iban(value: str) -> str:
    return "".join(value.split()).upper()


def ensure_balance_column(accounts: DeltaTable) -> None:
    if "last_journal_entry_balance" not in accounts.schema().to_arrow().names:
        accounts.alter.add_columns(
            Field("last_journal_entry_balance", PrimitiveType("decimal(20,2)"), nullable=True)
        )


def ensure_account_columns(accounts: DeltaTable) -> None:
    ensure_balance_column(accounts)
    names = accounts.schema().to_arrow().names
    missing = [
        Field(name, PrimitiveType("string"), nullable=True)
        for name in ("asset_id", "institution_id") if name not in names
    ]
    if missing:
        accounts.alter.add_columns(missing)


def refresh_journal_balances(root: Path, journal: DeltaTable, account_numbers: set[str]) -> None:
    if not account_numbers:
        return
    path = str(root / "bank_accounts")
    with (root / ".bank_accounts.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        if not DeltaTable.is_deltatable(path):
            return
        accounts = DeltaTable(path)
        ensure_balance_column(accounts)

        requested = {normalize_iban(number) for number in account_numbers}
        ibans = {
            normalize_iban(iban): iban
            for iban in accounts.to_pyarrow_table(columns=["iban"])["iban"].to_pylist()
            if normalize_iban(iban) in requested
        }
        if not ibans:
            return

        latest = {}
        dataset = journal.to_pyarrow_dataset()
        columns = ["account_number", "operation_date", "value_date", "balance", "imported_at"]
        if "record_id" in dataset.schema.names:
            columns.append("record_id")
        for batch in dataset.to_batches(columns=columns):
            for row in batch.to_pylist():
                iban = normalize_iban(row["account_number"] or "")
                if iban not in ibans or row["operation_date"] is None:
                    continue
                order = (
                    row["operation_date"],
                    row["value_date"] or date.min,
                    row["imported_at"] or datetime.min.replace(tzinfo=timezone.utc),
                    row.get("record_id") or "",
                )
                if iban not in latest or order > latest[iban][0]:
                    latest[iban] = order, row["balance"]

        if latest:
            balances = pa.table({
                "iban": pa.array([ibans[iban] for iban in latest], type=pa.string()),
                "last_journal_entry_balance": pa.array(
                    [balance for _, balance in latest.values()],
                    type=ACCOUNT_SCHEMA.field("last_journal_entry_balance").type,
                ),
            })
            accounts.merge(
                balances, "account.iban = movement.iban",
                source_alias="movement", target_alias="account",
            ).when_matched_update(
                updates={"last_journal_entry_balance": "movement.last_journal_entry_balance"},
                predicate="account.last_journal_entry_balance IS DISTINCT FROM movement.last_journal_entry_balance",
            ).execute()

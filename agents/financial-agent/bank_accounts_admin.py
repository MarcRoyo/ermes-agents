import argparse
import json
import os
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import UUID, uuid4

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError


from bank_accounts import ACCOUNT_SCHEMA, ensure_balance_column, normalize_iban


def load_accounts(file_path: Path, schema_path: Path) -> list[dict]:
    document = json.loads(file_path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    # Legacy JSON imports did not supply the ID generated for their Delta row.
    accounts = document.get("accounts") if isinstance(document, dict) else None
    if isinstance(accounts, list):
        for account in accounts:
            if isinstance(account, dict) and "record_id" not in account:
                account["record_id"] = str(uuid4())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(document)

    accounts = []
    ibans = set()
    for index, account in enumerate(document["accounts"]):
        row = {key: value.strip() if isinstance(value, str) else value for key, value in account.items()}
        iban = normalize_iban(row["iban"])
        if iban in ibans:
            raise ValueError(f"Duplicate IBAN at accounts[{index}].iban.")
        ibans.add(iban)
        row["iban"] = iban
        for key in ("bic", "currency"):
            if key in row:
                row[key] = row[key].upper()
        row.setdefault("is_active", True)
        accounts.append(row)
    return accounts


def import_accounts(financial_root: Path, accounts: list[dict]) -> tuple[int, int]:
    financial_root.mkdir(parents=True, exist_ok=True)
    path = str(financial_root / "bank_accounts")
    with (financial_root / ".bank_accounts.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        exists = DeltaTable.is_deltatable(path)
        existing_ibans = set()
        existing_ids = set()
        if exists:
            table = DeltaTable(path)
            ensure_balance_column(table)
            existing = table.to_pyarrow_table(columns=["iban", "record_id"])
            existing_ibans = set(existing["iban"].to_pylist())
            existing_ids = set(existing["record_id"].to_pylist())
        new_rows = [
            {**account, "record_id": str(UUID(account["record_id"])) if "record_id" in account else str(uuid4())}
            for account in accounts
            if account["iban"] not in existing_ibans
        ]
        new_ids = [row["record_id"] for row in new_rows]
        if len(set(new_ids)) != len(new_ids) or existing_ids.intersection(new_ids):
            raise ValueError("El record_id del compte bancari ja existeix.")
        if new_rows or not exists:
            write_deltalake(path, pa.Table.from_pylist(new_rows, schema=ACCOUNT_SCHEMA), mode="append")
    return len(new_rows), len(accounts) - len(new_rows)

def apply_bank_update(root: Path, update: dict, *, locked: bool = False) -> None:
    if not locked:
        with (root / ".bank_accounts.lock").open("a") as lock:
            flock(lock, LOCK_EX)
            apply_bank_update(root, update, locked=True)
        return

    table = DeltaTable(str(root / "bank_accounts"))
    ensure_balance_column(table)
    record_id = update["record_id"]
    if "iban" in update and any(
        row["record_id"] != record_id for row in
        table.to_pyarrow_table(columns=["record_id"], filters=[("iban", "=", update["iban"])]).to_pylist()
    ):
        raise ValueError("Ja hi ha un altre compte bancari amb aquest IBAN.")
    fields = [key for key in update if key != "record_id"]
    schema = pa.schema([ACCOUNT_SCHEMA.field(key) for key in update])
    source = pa.Table.from_pylist([update], schema=schema)
    assignments = {key: f"source.{key}" for key in fields}
    if "iban" in update:
        assignments["last_journal_entry_balance"] = (
            "CASE WHEN account.iban IS DISTINCT FROM source.iban THEN NULL ELSE account.last_journal_entry_balance END"
        )
    merger = table.merge(
        source, "account.record_id = source.record_id",
        source_alias="source", target_alias="account",
    )
    result = merger.when_matched_update(updates=assignments).execute()
    if result["num_target_rows_updated"] != 1:
        raise ValueError(f"No s'ha pogut actualitzar el compte {record_id}.")



def clean_accounts(financial_root: Path) -> int:
    if not financial_root.is_dir():
        return 0
    path = str(financial_root / "bank_accounts")
    with (financial_root / ".bank_accounts.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        if not DeltaTable.is_deltatable(path):
            return 0
        table = DeltaTable(path)
        count = table.to_pyarrow_dataset().count_rows()
        if count:
            table.delete()
        return count


def main() -> None:
    parser = argparse.ArgumentParser(description="Maintain bank accounts")
    parser.add_argument("operation", choices=("validate", "import", "clean"))
    args = parser.parse_args()
    default_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ermes"
    data_root = Path(os.environ.get("ERMES_DATA_ROOT") or default_root).expanduser()
    config_root = data_root / "config-agent/bank-accounts"
    financial_root = data_root / "financial-agent/data"

    try:
        if args.operation == "clean":
            print(f"Deleted {clean_accounts(financial_root)} accounts from bank_accounts.")
            return

        file_path = Path(os.environ.get("BANK_ACCOUNTS_FILE") or config_root / "v1.bank-accounts.json").expanduser()
        schema_path = Path(
            os.environ.get("BANK_ACCOUNTS_SCHEMA") or config_root / "bank-accounts.schema.json"
        ).expanduser()
        accounts = load_accounts(file_path, schema_path)
        if args.operation == "import":
            inserted, skipped = import_accounts(financial_root, accounts)
            print(f"Imported {inserted} accounts into bank_accounts. Skipped {skipped} existing IBANs.")
        else:
            print(f"Validated {len(accounts)} accounts.")
    except ValidationError as exc:
        parser.exit(1, f"Account validation failed at {exc.json_path} ({exc.validator}).\n")
    except (OSError, ValueError, SchemaError, DeltaError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

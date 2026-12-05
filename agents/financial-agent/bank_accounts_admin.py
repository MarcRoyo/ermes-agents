import argparse
import json
import os
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError


ACCOUNT_SCHEMA = pa.schema([
    pa.field("record_id", pa.string(), nullable=False),
    pa.field("iban", pa.string(), nullable=False),
    pa.field("account_holder", pa.string(), nullable=False),
    ("bank_name", pa.string()),
    ("bic", pa.string()),
    ("currency", pa.string()),
    ("account_type", pa.string()),
    ("alias", pa.string()),
    pa.field("is_active", pa.bool_(), nullable=False),
])


def load_accounts(file_path: Path, schema_path: Path) -> list[dict]:
    document = json.loads(file_path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(document)

    accounts = []
    ibans = set()
    for index, account in enumerate(document["accounts"]):
        row = {key: value.strip() if isinstance(value, str) else value for key, value in account.items()}
        iban = "".join(row["iban"].split()).upper()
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
        existing_ibans = (
            set(DeltaTable(path).to_pyarrow_table(columns=["iban"])["iban"].to_pylist())
            if exists else set()
        )
        new_rows = [
            {**account, "record_id": str(uuid4())}
            for account in accounts
            if account["iban"] not in existing_ibans
        ]
        if new_rows or not exists:
            write_deltalake(path, pa.Table.from_pylist(new_rows, schema=ACCOUNT_SCHEMA), mode="append")
    return len(new_rows), len(accounts) - len(new_rows)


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

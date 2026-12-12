import argparse
import json
import os
import re
from datetime import datetime, timezone
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import UUID, uuid4

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError


from bank_accounts import ACCOUNT_SCHEMA, ensure_account_columns, normalize_iban


from financial_ids import asset_alias, uuid7
from patrimony_admin import finish_operation, open_table, plan_import, sync_institution, read_rows, write_operation


BANK_ASSET_FIELDS = ("institution_id", "asset_alias", "description", "status", "external_code")


def bank_asset(bank: dict, fields: dict, asset_id: str) -> dict:
    label = bank.get("alias") or bank["account_holder"]
    description = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ0-9 ]", " ", label).strip()[:150].rstrip()
    description = fields.get("description") or description or "Compte bancari"
    asset = {
        "asset_id": asset_id,
        "alias": fields.get("asset_alias") or asset_alias(description),
        "description": description,
        "asset_type": "bank_account",
        "status": fields.get("status", "active" if bank["is_active"] else "inactive"),
        "external_code": fields.get("external_code", bank["iban"]),
    }
    if bank.get("currency") is not None:
        asset["currency"] = bank["currency"]
    if fields.get("institution_id") is not None:
        asset["institution_id"] = fields["institution_id"]
    return asset


def registered_institutions(root: Path) -> dict:
    table = open_table(root, "intitutions")
    return {row["intitution_id"]: row for row in table.to_pyarrow_table().to_pylist()} if table is not None else {}


def link_bank_assets(root: Path, config: Path) -> tuple[int, int]:
    pending = root / ".patrimony-pending.json"
    with (root / ".patrimony.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        if pending.exists():
            finish_operation(root, pending)
        with (root / ".bank_accounts.lock").open("a") as bank_lock:
            flock(bank_lock, LOCK_EX)
            table = open_table(root, "bank_accounts")
            if table is None:
                return 0, 0
            ensure_account_columns(table)
            existing = read_rows(root)
            new_assets, bank_updates = [], []
            accounts = table.to_pyarrow_table().to_pylist()
            linked = {row["asset_id"] for row in accounts if row["asset_id"]}
            if len(linked) != sum(bool(row["asset_id"]) for row in accounts):
                raise ValueError("Més d’un compte bancari comparteix un actiu.")
            for bank in accounts:
                if bank["asset_id"]:
                    asset = existing["assets"].get(bank["asset_id"])
                    if asset is None or asset["asset_type"] != "bank_account":
                        raise ValueError("El compte bancari té un actiu vinculat incorrecte.")
                    continue
                matches = [
                    asset for asset in existing["assets"].values()
                    if asset["asset_type"] == "bank_account"
                    and normalize_iban(asset["external_code"] or "") == normalize_iban(bank["iban"])
                ]
                if len(matches) > 1 or (matches and matches[0]["asset_id"] in linked):
                    raise ValueError("Hi ha un vincle ambigu entre un compte bancari i els seus actius.")
                asset = matches[0] if matches else None
                asset_id = asset["asset_id"] if asset else uuid7(datetime.now(timezone.utc))
                if asset is None:
                    new_assets.append(bank_asset(bank, {}, asset_id))
                linked.add(asset_id)
                bank_updates.append({"record_id": bank["record_id"], "asset_id": asset_id})
            if bank_updates:
                schema = json.loads((config / "assets/assets.schema.json").read_text(encoding="utf-8"))
                document = {"schema_version": 1, "assets": new_assets}
                Draft202012Validator(schema, format_checker=FormatChecker()).validate(document)
                rows = plan_import(document, existing)
                write_operation(root, pending, {
                    "action": "import", "rows": rows, "bank_updates": bank_updates,
                }, bank_locked=True)
    return len(bank_updates), len(new_assets)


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
            ensure_account_columns(table)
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
    ensure_account_columns(table)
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


def migrate_institutions(root: Path) -> None:
    with (root / ".patrimony.lock").open("a") as lock, (root / ".bank_accounts.lock").open("a") as bank_lock:
        flock(lock, LOCK_EX)
        flock(bank_lock, LOCK_EX)
        if (root / ".patrimony-pending.json").exists():
            raise ValueError("Finish the pending patrimony operation first.")
        assets = DeltaTable(str(root / "assets"))
        banks = DeltaTable(str(root / "bank_accounts"))
        source = assets.to_pyarrow_table()
        accounts = banks.to_pyarrow_table()
        rows = source.to_pylist()
        by_id = {row["asset_id"]: row for row in rows}
        institutions = registered_institutions(root)
        for bank in accounts.to_pylist():
            asset = by_id.get(bank.get("asset_id"))
            if not asset or asset["asset_type"] != "bank_account":
                raise ValueError("Run link-assets before migrating institutions.")
            identifier = asset.get("institution_id") or bank.get("institution_id")
            if bank.get("institution_id") and bank["institution_id"] != identifier:
                raise ValueError("Conflicting institution IDs.")
            if name := bank.get("bank_name"):
                matches = [key for key, row in institutions.items()
                           if name.strip().casefold() in {row[k].strip().casefold() for k in ("short_name", "official_name")}]
                if identifier is None and len(matches) == 1:
                    identifier = matches[0]
                if identifier not in matches:
                    raise ValueError("Resolve the bank name before removing it.")
            asset["institution_id"] = identifier
        for row in rows:
            sync_institution(row, institutions)
        schema = source.schema
        if "institution_short_name" not in schema.names:
            schema = schema.append(pa.field("institution_short_name", pa.string()))
        migrated = pa.Table.from_pylist(rows, schema=schema)
        if not migrated.equals(source):
            write_deltalake(assets, migrated, mode="overwrite", schema_mode="overwrite")
        obsolete = [name for name in ("bank_name", "institution_id") if name in accounts.column_names]
        if obsolete:
            write_deltalake(banks, accounts.drop(obsolete), mode="overwrite", schema_mode="overwrite")


def main() -> None:
    parser = argparse.ArgumentParser(description="Maintain bank accounts")
    parser.add_argument("operation", choices=("validate", "import", "clean", "link-assets", "migrate-institutions"))
    args = parser.parse_args()
    default_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ermes"
    data_root = Path(os.environ.get("ERMES_DATA_ROOT") or default_root).expanduser()
    config_root = data_root / "config-agent/bank-accounts"
    financial_root = data_root / "financial-agent/data"

    try:
        if args.operation == "migrate-institutions":
            migrate_institutions(financial_root)
            return
        if args.operation == "link-assets":
            linked, created = link_bank_assets(financial_root, config_root.parent)
            print(f"Linked {linked} bank accounts. Created {created} assets.")
            return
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
            link_bank_assets(financial_root, config_root.parent)
            print(f"Imported {inserted} accounts into bank_accounts. Skipped {skipped} existing IBANs.")
        else:
            print(f"Validated {len(accounts)} accounts.")
    except ValidationError as exc:
        parser.exit(1, f"Account validation failed at {exc.json_path} ({exc.validator}).\n")
    except (OSError, ValueError, SchemaError, DeltaError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

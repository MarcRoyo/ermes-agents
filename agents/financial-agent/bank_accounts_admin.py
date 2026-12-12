import argparse
import json
import os
import re
from datetime import datetime, timezone
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import UUID

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError


from bank_accounts import ACCOUNT_SCHEMA, ensure_account_columns, normalize_iban


from financial_ids import asset_alias, uuid7
from patrimony_admin import (
    finish_operation, open_table, plan_import, read_rows, replace_table_schema, sync_institution, write_operation,
)


BANK_ASSET_FIELDS = ("institution_id", "alias", "description", "status", "external_code")


def bank_asset(bank: dict, fields: dict, asset_id: str) -> dict:
    label = bank["account_holder"]
    description = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ0-9 ]", " ", label).strip()[:150].rstrip()
    description = fields.get("description") or description or "Compte bancari"
    asset = {
        "asset_id": asset_id,
        "alias": fields.get("alias") or asset_alias(description),
        "description": description,
        "asset_type": "bank_account",
        "status": fields.get("status", "active"),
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
            new_assets = []
            linked_count = 0
            source = table.to_pyarrow_table()
            accounts = source.to_pylist()
            legacy = "record_id" in source.column_names
            unexpected = set(source.column_names) - set(ACCOUNT_SCHEMA.names) - {"record_id", "alias", "is_active"}
            if unexpected or legacy == ("bank_account_id" in source.column_names):
                raise ValueError("Check the bank account schema before migrating.")
            if legacy:
                for bank in accounts:
                    bank["bank_account_id"] = bank.pop("record_id")
            if len({bank["bank_account_id"] for bank in accounts}) != len(accounts):
                raise ValueError("Duplicate bank_account_id.")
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
                    status = "active" if bank.get("is_active", True) else "inactive"
                    new_assets.append(bank_asset(bank, {"status": status}, asset_id))
                linked.add(asset_id)
                bank["asset_id"] = asset_id
                linked_count += 1
            migrated = pa.Table.from_pylist(accounts, schema=ACCOUNT_SCHEMA)
            if new_assets:
                schema = json.loads((config / "assets/assets.schema.json").read_text(encoding="utf-8"))
                document = {"schema_version": 1, "assets": new_assets}
                Draft202012Validator(schema, format_checker=FormatChecker()).validate(document)
                rows = plan_import(document, existing)
                write_operation(root, pending, {
                    "action": "import", "rows": rows,
                }, bank_locked=True)
            if not migrated.equals(source):
                replace_table_schema(root / "bank_accounts", table, migrated)
    return linked_count, len(new_assets)


def load_accounts(file_path: Path, schema_path: Path) -> list[dict]:
    document = json.loads(file_path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(document)

    accounts = []
    ibans = set()
    identifiers = {"bank_account_id": set(), "asset_id": set()}
    for index, account in enumerate(document["accounts"]):
        row = {key: value.strip() if isinstance(value, str) else value for key, value in account.items()}
        for key, seen in identifiers.items():
            row[key] = str(UUID(row[key]))
            if row[key] in seen:
                raise ValueError(f"Duplicate {key} at accounts[{index}].{key}.")
            seen.add(row[key])
        iban = normalize_iban(row["iban"])
        if iban in ibans:
            raise ValueError(f"Duplicate IBAN at accounts[{index}].iban.")
        ibans.add(iban)
        row["iban"] = iban
        for key in ("bic", "currency"):
            if key in row:
                row[key] = row[key].upper()
        accounts.append(row)
    return accounts


def import_accounts(financial_root: Path, accounts: list[dict]) -> tuple[int, int]:
    financial_root.mkdir(parents=True, exist_ok=True)
    path = str(financial_root / "bank_accounts")
    with (financial_root / ".bank_accounts.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        exists = DeltaTable.is_deltatable(path)
        assets = open_table(financial_root, "assets")
        valid_assets = set() if assets is None else set(assets.to_pyarrow_table(
            columns=["asset_id"], filters=[("asset_type", "=", "bank_account")]
        )["asset_id"].to_pylist())
        by_iban = {}
        if exists:
            table = DeltaTable(path)
            if "bank_account_id" not in table.schema().to_arrow().names:
                raise ValueError("Run bank-accounts:link-assets before importing.")
            existing = table.to_pyarrow_table(columns=["iban", "bank_account_id", "asset_id"])
            by_iban = {row["iban"]: (row["bank_account_id"], row["asset_id"]) for row in existing.to_pylist()}
        ids = {key for key, _ in by_iban.values()}
        linked = {asset for _, asset in by_iban.values()}
        new_rows = []
        for account in accounts:
            key, asset = account["bank_account_id"], account["asset_id"]
            if asset not in valid_assets:
                raise ValueError("A bank account requires an asset with asset_type='bank_account'.")
            if account["iban"] in by_iban:
                if by_iban[account["iban"]] != (key, asset):
                    raise ValueError("Conflicting identifiers for an existing IBAN.")
                continue
            if key in ids or asset in linked:
                raise ValueError("Duplicate bank_account_id or asset_id.")
            ids.add(key)
            linked.add(asset)
            by_iban[account["iban"]] = (key, asset)
            new_rows.append(account)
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
    bank_account_id = update["bank_account_id"]
    if "iban" in update and any(
        row["bank_account_id"] != bank_account_id for row in
        table.to_pyarrow_table(columns=["bank_account_id"], filters=[("iban", "=", update["iban"])]).to_pylist()
    ):
        raise ValueError("Ja hi ha un altre compte bancari amb aquest IBAN.")
    fields = [key for key in update if key != "bank_account_id"]
    schema = pa.schema([ACCOUNT_SCHEMA.field(key) for key in update])
    source = pa.Table.from_pylist([update], schema=schema)
    assignments = {key: f"source.{key}" for key in fields}
    if "iban" in update:
        assignments["last_journal_entry_balance"] = (
            "CASE WHEN account.iban IS DISTINCT FROM source.iban THEN NULL ELSE account.last_journal_entry_balance END"
        )
    merger = table.merge(
        source, "account.bank_account_id = source.bank_account_id",
        source_alias="source", target_alias="account",
    )
    result = merger.when_matched_update(updates=assignments).execute()
    if result["num_target_rows_updated"] != 1:
        raise ValueError(f"No s'ha pogut actualitzar el compte {bank_account_id}.")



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
            print(f"Imported {inserted} accounts into bank_accounts. Skipped {skipped} existing IBANs.")
        else:
            print(f"Validated {len(accounts)} accounts.")
    except ValidationError as exc:
        parser.exit(1, f"Account validation failed at {exc.json_path} ({exc.validator}).\n")
    except (OSError, ValueError, SchemaError, DeltaError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

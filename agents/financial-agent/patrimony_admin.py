import argparse
import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError
from deltalake.transaction import AddAction
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError

from financial_ids import asset_alias, uuid7


MONEY = pa.decimal128(20, 2)
RETURN = pa.decimal128(20, 8)
TIMESTAMP = pa.timestamp("us", tz="UTC")
TEXT = pa.string()
TABLE_FIELDS = {
    "assets": ("asset_id", [
        ("alias", TEXT), ("description", TEXT), ("asset_type", TEXT), ("institution_short_name", TEXT), ("institution_id", TEXT),
        ("currency", TEXT), ("external_code", TEXT), ("status", TEXT),
    ]),
    "liabilities": ("liability_id", [
        ("name", TEXT), ("liability_type", TEXT), ("institution_id", TEXT),
        ("currency", TEXT), ("external_code", TEXT), ("related_asset_id", TEXT), ("status", TEXT),
    ]),
    "investment_accounts": ("investment_account_id", [
        ("asset_id", TEXT), ("investment_account_type", TEXT), ("account_code", TEXT),
        ("cash_account_asset_id", TEXT),
    ]),
    "managed_investment_accounts": ("managed_investment_account_id", [
        ("investment_account_id", TEXT), ("risk_profile", TEXT), ("management_model", TEXT),
        ("benchmark", TEXT), ("current_value", MONEY), ("total_contributions", MONEY),
        ("total_withdrawals", MONEY), ("total_withholdings", MONEY), ("time_weighted_return", RETURN),
        ("money_weighted_return", RETURN), ("annualized_volatility", RETURN), ("valuation_at", TIMESTAMP),
    ]),
    "brokerage_investment_accounts": ("brokerage_investment_account_id", [
        ("investment_account_id", TEXT), ("brokerage_account_code", TEXT),
        ("settlement_account_asset_id", TEXT), ("current_market_value", MONEY), ("cash_balance", MONEY),
        ("unrealized_gain_loss", MONEY), ("realized_gain_loss", MONEY), ("valuation_at", TIMESTAMP),
    ]),
}
REQUIRED = {
    "assets": {"alias", "description", "asset_type", "status"},
    "liabilities": {"name", "liability_type", "status"},
    "investment_accounts": {"asset_id", "investment_account_type"},
    "managed_investment_accounts": {"investment_account_id"},
    "brokerage_investment_accounts": {"investment_account_id"},
}
FOREIGN_KEYS = {
    "related_asset_id": "assets",
    "asset_id": "assets",
    "cash_account_asset_id": "assets",
    "settlement_account_asset_id": "assets",
    "investment_account_id": "investment_accounts",
}
UNIQUE = {
    "investment_accounts": "asset_id",
    "managed_investment_accounts": "investment_account_id",
    "brokerage_investment_accounts": "investment_account_id",
}
SCHEMAS = {
    name: pa.schema([
        pa.field(key, TEXT, nullable=False),
        *(pa.field(field, kind, nullable=field not in REQUIRED[name]) for field, kind in fields),
        pa.field("created_at", TIMESTAMP, nullable=False),
        pa.field("updated_at", TIMESTAMP, nullable=False),
    ])
    for name, (key, fields) in TABLE_FIELDS.items()
}


FORMAT_CHECKER = FormatChecker()


@FORMAT_CHECKER.checks("date-time", raises=ValueError)
def is_date_time(value) -> bool:
    if not isinstance(value, str):
        return True
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        return False
    return datetime.fromisoformat(value.upper()).tzinfo is not None


def load_document(path: Path, schema_path: Path) -> dict:
    document = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema, format_checker=FORMAT_CHECKER).validate(document)
    return document


def load_documents(config: Path) -> dict:
    document = {}
    for name in TABLE_FIELDS:
        slug = name.replace("_", "-")
        directory = config / slug
        path = directory / f"v1.{slug}.json"
        try:
            document[name] = load_document(path, directory / f"{slug}.schema.json")[name]
        except ValidationError as exc:
            raise ValueError(f"{path}: validation failed at {exc.json_path} ({exc.validator}).") from exc
    return document


def convert(value, kind):
    if value is None:
        return None
    if pa.types.is_decimal(kind):
        return Decimal(value)
    if pa.types.is_timestamp(kind):
        return datetime.fromisoformat(value.upper()).astimezone(timezone.utc)
    return str(value).strip()


def sync_institution(asset: dict, institutions: dict) -> None:
    identifier = asset.get("institution_id")
    if identifier is None:
        asset["institution_short_name"] = None
        return
    identifier = str(UUID(identifier))
    if identifier not in institutions:
        raise ValueError("La institució no existeix. Busca una institució registrada o crea’n una de nova.")
    asset.update(institution_id=identifier, institution_short_name=institutions[identifier]["short_name"])


def plan_import(document: dict, existing: dict) -> dict:
    created_at = datetime.now(timezone.utc)
    refs = {name: {} for name in TABLE_FIELDS}
    planned = {}
    for name, (key, fields) in TABLE_FIELDS.items():
        rows = existing[name]
        if name == "assets":
            identities = [key]
        else:
            identities = [UNIQUE[name]] if name in UNIQUE else [field for field, _ in fields]
        index = {tuple(row[field] for field in identities): row for row in rows.values()}
        new_rows = []
        for item in document.get(name, []):
            row = {field: convert(item.get(field), kind) for field, kind in fields}
            for field, target in FOREIGN_KEYS.items():
                if field == key or not (value := row.get(field)):
                    continue
                if value.startswith("@"):
                    resolved = refs[target].get(value[1:])
                    if resolved is None:
                        raise ValueError(f"{name}.{field}: unknown {target} reference {value}.")
                else:
                    resolved = str(UUID(value))
                if resolved not in existing[target]:
                    raise ValueError(f"{name}.{field}: {value} does not identify a row in {target}.")
                row[field] = resolved

            if row.get("currency"):
                row["currency"] = row["currency"].upper()
            if row.get("institution_id"):
                row["institution_id"] = str(UUID(row["institution_id"]))
            if name == "assets":
                sync_institution(row, existing["intitutions"])
                asset_id = UUID(item[key])
                if asset_id.version != 7:
                    raise ValueError("assets.asset_id must be a UUIDv7.")
                row[key] = str(asset_id)
            identity = tuple(row[field] for field in identities)
            previous = index.get(identity)
            if previous is None:
                row.update({key: row.get(key) or uuid7(created_at), "created_at": created_at, "updated_at": created_at})
                rows[row[key]] = row
                index[identity] = row
                new_rows.append(row)
            else:
                if any(previous[field] != row[field] for field, _ in fields):
                    raise ValueError(f"{name}: conflicting data for {identities[0]} {identity[0]}.")
                row = previous
            if ref := item.get("ref"):
                if ref in refs[name]:
                    raise ValueError(f"{name}: duplicate reference @{ref}.")
                refs[name][ref] = row[key]
        # Check precision and Arrow compatibility before any Delta writes.
        pa.Table.from_pylist(new_rows, schema=SCHEMAS[name])
        planned[name] = new_rows

    validate_investment_accounts(existing)
    return planned


def validate_investment_accounts(tables: dict) -> None:
    for name, field in UNIQUE.items():
        keys = [row[field] for row in tables[name].values()]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{name}.{field} must be unique.")
    subtypes = {
        kind: {row["investment_account_id"] for row in tables[f"{kind}_investment_accounts"].values()}
        for kind in ("managed", "brokerage")
    }
    for key, row in tables["investment_accounts"].items():
        asset = tables["assets"].get(row["asset_id"])
        if asset is None or asset["asset_type"] != "investment_account":
            raise ValueError("An investment account requires an asset with asset_type='investment_account'.")
        kind = row["investment_account_type"]
        if kind not in subtypes or key not in subtypes[kind]:
            raise ValueError(f"Investment account {key} requires one {kind} subtype row.")
    for kind, account_ids in subtypes.items():
        if any(tables["investment_accounts"].get(key, {}).get("investment_account_type") != kind
               for key in account_ids):
            raise ValueError(f"Every {kind} subtype must reference a {kind} investment account.")


def open_table(root: Path, name: str) -> DeltaTable | None:
    path = root / name
    return DeltaTable(str(path)) if path.is_dir() and DeltaTable.is_deltatable(str(path)) else None


def read_rows(root: Path) -> dict:
    rows = {}
    for name, (key, _) in TABLE_FIELDS.items():
        table = open_table(root, name)
        rows[name] = {row[key]: row for row in table.to_pyarrow_table().to_pylist()} if table else {}
    table = open_table(root, "intitutions")
    rows["intitutions"] = {r["intitution_id"]: r for r in table.to_pyarrow_table().to_pylist()} if table else {}
    return rows


def update_rows(root: Path, rows: dict) -> None:
    for name, changes in rows.items():
        key, _ = TABLE_FIELDS[name]
        schema = SCHEMAS[name]
        source = pa.Table.from_pylist([
            {field.name: convert(row[field.name], field.type) for field in schema}
            for row in changes
        ], schema=schema)
        table = DeltaTable(str(root / name))
        (table.merge(source, f"target.{key} = source.{key}", source_alias="source", target_alias="target")
         .when_matched_update_all(predicate="target.updated_at <> source.updated_at")
         .execute())


def finish_operation(root: Path, pending: Path, *, bank_locked: bool = False) -> None:
    operation = json.loads(pending.read_text(encoding="utf-8"))
    if operation["action"] == "clean":
        for name in reversed(TABLE_FIELDS):
            table = open_table(root, name)
            if table is not None and table.to_pyarrow_dataset().count_rows():
                table.delete()
    elif operation["action"] == "update":
        if bank_update := operation.get("bank_update"):
            from bank_accounts_admin import apply_bank_update

            apply_bank_update(root, bank_update, locked=bank_locked)
        update_rows(root, operation["rows"])
    else:
        for name, (key, _) in TABLE_FIELDS.items():
            schema = SCHEMAS[name]
            table = open_table(root, name)
            saved = set(table.to_pyarrow_table(columns=[key])[key].to_pylist()) if table else set()
            rows = [
                {field.name: convert(row[field.name], field.type) for field in schema}
                for row in operation["rows"][name]
                if row[key] not in saved
            ]
            if rows or table is None:
                write_deltalake(str(root / name), pa.Table.from_pylist(rows, schema=schema), mode="append")
        if bank_account := operation.get("bank_account"):
            from bank_accounts_admin import import_accounts

            import_accounts(root, [bank_account])
        if asset_updates := operation.get("asset_updates"):
            update_rows(root, {"assets": asset_updates})
        if bank_updates := operation.get("bank_updates"):
            from bank_accounts_admin import apply_bank_update

            for update in bank_updates:
                apply_bank_update(root, update, locked=bank_locked)
    pending.unlink()


def write_operation(root: Path, pending: Path, operation: dict, *, bank_locked: bool = False) -> None:
    temporary = pending.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(operation, file, default=str)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(pending)
    finish_operation(root, pending, bank_locked=bank_locked)


def migrate_assets(root: Path, config: Path) -> int:
    table = open_table(root, "assets")
    if table is None:
        return 0
    source = table.to_pyarrow_table()
    if "name" not in source.column_names:
        return 0
    schema = json.loads((config / "assets/assets.schema.json").read_text(encoding="utf-8"))
    rows = source.to_pylist()
    for row in rows:
        name = row.pop("name")
        description = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ0-9 ]", " ", name).strip()[:150].rstrip()
        row["description"] = description or "Actiu"
        row["alias"] = asset_alias(name)
    properties = TABLE_FIELDS["assets"][1]
    document = {"schema_version": 1, "assets": [
        {key: value for key, value in row.items()
         if value is not None and (key == "asset_id" or key in dict(properties))}
        for row in rows
    ]}
    Draft202012Validator(schema, format_checker=FORMAT_CHECKER).validate(document)
    migrated = pa.Table.from_pylist(rows, schema=SCHEMAS["assets"])
    replace_table_schema(root / "assets", table, migrated)
    return len(rows)


def replace_table_schema(directory: Path, table: DeltaTable, migrated: pa.Table) -> None:
    # The standard writer checks old non-nullable columns even on schema overwrite.
    if table.metadata().partition_columns:
        raise ValueError("Schema migration requires an unpartitioned Delta table.")
    for field in migrated.schema:
        if not field.nullable and migrated[field.name].null_count:
            raise ValueError(f"Missing values for {field.name}.")
    path = directory / f"part-{uuid7(datetime.now(timezone.utc))}.snappy.parquet"
    pq.write_table(migrated, path)
    stat = path.stat()
    action = AddAction(path.name, stat.st_size, {}, stat.st_mtime_ns // 1_000_000,
                       True, json.dumps({"numRecords": migrated.num_rows}))
    table.create_write_transaction([action], mode="overwrite", schema=migrated.schema)


def main() -> None:
    parser = argparse.ArgumentParser(description="Maintain patrimony Delta tables")
    parser.add_argument("operation", choices=("validate", "import", "clean", "migrate-assets"))
    args = parser.parse_args()
    default_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ermes"
    data_root = Path(os.environ.get("ERMES_DATA_ROOT") or default_root).expanduser()
    root = data_root / "financial-agent/data"
    config = Path(os.environ.get("PATRIMONY_CONFIG_DIR") or data_root / "config-agent").expanduser()
    pending = root / ".patrimony-pending.json"
    try:
        document = load_documents(config) if args.operation in {"validate", "import"} else None
        root.mkdir(parents=True, exist_ok=True)
        with (root / ".patrimony.lock").open("a") as lock:
            flock(lock, LOCK_EX)
            if args.operation == "validate":
                if pending.exists():
                    raise ValueError("A patrimony operation is pending. Run an import to finish it.")
                plan_import(document, read_rows(root))
                print("Validated patrimony JSON and its relations.")
                return
            if args.operation == "migrate-assets":
                if pending.exists():
                    raise ValueError("Finish the pending patrimony operation before migrating assets.")
                print(f"Migrated {migrate_assets(root, config)} assets.")
                return
            if pending.exists():
                finish_operation(root, pending)
            if args.operation == "clean":
                write_operation(root, pending, {"action": "clean"})
                print("Deleted all rows from the five patrimony tables.")
            else:
                rows = plan_import(document, read_rows(root))
                write_operation(root, pending, {"action": "import", "rows": rows})
                for name, inserted in rows.items():
                    print(f"{name}: imported {len(inserted)} new rows.")
    except (OSError, ValueError, ArithmeticError, SchemaError, ValidationError, DeltaError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

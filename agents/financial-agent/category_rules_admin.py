import argparse
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import UUID

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError


RULE_SET_SCHEMA = pa.schema([
    ("revision", pa.int64()),
    ("schema_version", pa.int32()),
    ("rules_json", pa.string()),
    ("created_at", pa.timestamp("us", tz="UTC")),
])


def validate_expression(expression: dict) -> None:
    for group in ("all", "any"):
        if group in expression:
            for child in expression[group]:
                validate_expression(child)
            return
    if "not" in expression:
        validate_expression(expression["not"])
    elif expression["op"] == "regex":
        re.compile(expression["value"], 0 if expression.get("case_sensitive", True) else re.IGNORECASE)


def load_rules(file_path: Path, schema_path: Path) -> dict:
    document = json.loads(file_path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    validator.validate(document)

    counts = Counter(rule["id"] for rule in document["rules"])
    duplicates = sorted(rule_id for rule_id, count in counts.items() if count > 1)
    if duplicates:
        raise ValueError(f"Duplicate rule IDs: {', '.join(duplicates)}")
    for rule in document["rules"]:
        try:
            validate_expression(rule["when"])
        except re.error as exc:
            raise ValueError(f"Rule {rule['id']!r} has an invalid regex: {exc}") from exc
    return document


def validate_categories(financial_root: Path, document: dict) -> None:
    requested = {UUID(rule["then"]["category_id"]) for rule in document["rules"]}
    if not requested:
        return
    path = str(financial_root / "categories")
    if not DeltaTable.is_deltatable(path):
        raise ValueError(f"Category catalog was not found at {path}")
    rows = DeltaTable(path).to_pyarrow_table(columns=["id", "is_active"]).to_pylist()
    active = {UUID(row["id"]) for row in rows if row["is_active"]}
    missing = requested - active
    if missing:
        raise ValueError(f"Unknown or inactive category IDs: {', '.join(map(str, sorted(missing)))}")


def publish_rules(financial_root: Path, document: dict) -> int:
    financial_root.mkdir(parents=True, exist_ok=True)
    path = str(financial_root / "category_rules")
    with (financial_root / ".category_rules.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        validate_categories(financial_root, document)
        # Revisions follow Delta commit versions, including commits that clear the table.
        revision = DeltaTable(path).version() + 1 if DeltaTable.is_deltatable(path) else 0
        row = {
            "revision": revision,
            "schema_version": document["schema_version"],
            "rules_json": json.dumps(document, ensure_ascii=False),
            "created_at": datetime.now(timezone.utc),
        }
        write_deltalake(path, pa.Table.from_pylist([row], schema=RULE_SET_SCHEMA), mode="append")
    return revision


def clean_rules(financial_root: Path) -> int:
    if not financial_root.is_dir():
        return 0
    path = str(financial_root / "category_rules")
    with (financial_root / ".category_rules.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        if not DeltaTable.is_deltatable(path):
            return 0
        table = DeltaTable(path)
        count = table.to_pyarrow_dataset().count_rows()
        if count:
            table.delete()
        return count


def main() -> None:
    parser = argparse.ArgumentParser(description="Maintain journal category rules")
    parser.add_argument("operation", choices=("validate", "import", "clean"))
    args = parser.parse_args()
    default_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ermes"
    data_root = Path(os.environ.get("ERMES_DATA_ROOT") or default_root).expanduser()
    financial_root = data_root / "financial-agent/data"

    try:
        if args.operation == "clean":
            print(f"Deleted {clean_rules(financial_root)} rule-set revisions from {financial_root / 'category_rules'}")
            return

        file_name = os.environ.get("CATEGORY_RULES_FILE")
        if not file_name:
            raise ValueError("A rules file is required. Set FILE=path when invoking Task.")
        default_schema = data_root / "config-agent/category-rules/category-rules.schema.json"
        schema_path = Path(os.environ.get("CATEGORY_RULES_SCHEMA") or default_schema).expanduser()
        document = load_rules(Path(file_name).expanduser(), schema_path)
        count = len(document["rules"])

        if args.operation == "import":
            revision = publish_rules(financial_root, document)
            print(f"Published {count} rules as revision {revision} in {financial_root / 'category_rules'}")
        else:
            print(f"Validated {count} rules in {file_name}")
    except ValidationError as exc:
        parser.exit(1, f"Rule validation failed at {exc.json_path}: {exc.message}\n")
    except (OSError, ValueError, SchemaError, DeltaError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

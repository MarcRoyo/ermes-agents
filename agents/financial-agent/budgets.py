"""Period budgets in the local financial Delta store."""
from datetime import date, datetime, timezone
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import UUID

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

from financial_goals import MONEY, TIMESTAMP, amount, rows


STATUSES = ("draft", "approved", "closed", "cancelled")
BUDGET_SCHEMA = pa.schema([
    pa.field("budget_id", pa.string(), nullable=False),
    pa.field("name", pa.string(), nullable=False),
    pa.field("period_start", pa.date32(), nullable=False),
    pa.field("period_end", pa.date32(), nullable=False),
    ("currency", pa.string()),
    ("expected_income", MONEY),
    ("planned_savings", MONEY),
    pa.field("status", pa.string(), nullable=False),
    ("approved_at", TIMESTAMP),
    pa.field("created_at", TIMESTAMP, nullable=False),
    pa.field("updated_at", TIMESTAMP, nullable=False),
])


# Nested lines and header share the same Delta commit. Older rows have null extensions.
MONTHLY_SCHEMA = pa.schema([*BUDGET_SCHEMA, ("scope", pa.string()), ("source", pa.string()),
    ("lines", pa.list_(pa.struct([("category_id", pa.string()), ("planned", MONEY)])))])


def overlaps(record, start, end, currency):
    return (record["status"] in ("draft", "approved") and record["period_start"] <= end
            and record["period_end"] >= start and (record.get("scope") or "global") == "global"
            and (not record["currency"] or not currency or record["currency"] == currency))


def missing_budget_fields(fields: dict) -> list[str]:
    return [key for key in ("name", "period_start", "period_end")
            if not isinstance(fields.get(key), str) or not fields[key].strip()]


def prepare_budget(fields: dict) -> dict:
    name = fields.get("name")
    if "name" in missing_budget_fields(fields):
        raise ValueError("Quin nom vols donar al pressupost?")
    try:
        start = date.fromisoformat(fields.get("period_start"))
        end = date.fromisoformat(fields.get("period_end"))
    except (TypeError, ValueError):
        raise ValueError("Indica les dates d’inici i fi en format AAAA-MM-DD.") from None
    if end < start:
        raise ValueError("La data final ha de ser igual o posterior a la inicial.")
    status = fields.get("status", "draft")
    if status not in STATUSES:
        raise ValueError("Estat vàlid: " + ", ".join(STATUSES))
    currency = fields.get("currency")
    if currency is not None:
        if not isinstance(currency, str) or not currency.strip():
            raise ValueError("Indica una divisa vàlida.")
        currency = currency.strip().upper()
    result = dict(name=name.strip(), period_start=start, period_end=end, status=status, currency=currency)
    for key in ("expected_income", "planned_savings"):
        result[key] = amount(fields[key]) if fields.get(key) is not None else None
    return result


def find_budget(root: Path, reference: str) -> dict:
    budgets = rows(root, "budgets")
    matches = [b for b in budgets if b["budget_id"] == reference.lower()]
    if not matches:
        matches = [b for b in budgets if b["name"].casefold() == reference.casefold()]
    if len(matches) != 1:
        raise ValueError("Indica el nom exacte d’un únic pressupost o el seu ID.")
    return matches[0]


def save_budget(root: Path, fields: dict, identifier: str, original_version: str | None = None,
                *, lines=None, source=None):
    uid = UUID(identifier)
    if uid.version != 7:
        raise ValueError("Cal un UUIDv7.")
    budget = prepare_budget(fields)
    root.mkdir(parents=True, exist_ok=True)
    path = str(root / "budgets")
    with (root / ".budgets.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        records = rows(root, "budgets")
        previous = next((b for b in records if b["budget_id"] == str(uid)), None)
        if lines is not None:
            active = {r["id"] for r in rows(root, "categories") if r["is_active"]}
            if any(line["category_id"] not in active for line in lines):
                raise ValueError("Categoria inexistent o arxivada.")
            if budget["status"] != "draft" or (previous and previous["status"] != "draft"):
                raise ValueError("Només es poden modificar esborranys.")
            if previous and original_version != previous["updated_at"].isoformat():
                raise ValueError("Revisió caducada. Torna a obrir el pressupost.")
            budget.update(lines=lines, scope="global", source=source)
        elif previous and previous.get("lines") is not None:
            if any(previous[k] != budget[k] for k in (
                "period_start", "period_end", "currency", "expected_income", "planned_savings"
            )):
                raise ValueError("Edita els imports al planificador mensual.")
            budget.update(lines=previous["lines"], scope=previous["scope"], source=previous["source"])
        if budget["status"] in ("draft", "approved") and any(
            b["budget_id"] != str(uid) and (b.get("lines") is not None or lines is not None)
            # Editing an existing plan can coexist with unallocated draft headers.
            and not (previous and budget.get("lines") is not None and b["status"] == "draft"
                     and b.get("lines") is None)
            and overlaps(b, budget["period_start"], budget["period_end"], budget["currency"]) for b in records
        ):
            raise ValueError("Ja hi ha un pressupost per a aquest període. Torna a obrir el planificador.")
        if previous and all(previous.get(k) == v for k, v in budget.items()):
            return
        if original_version is None:
            if previous:
                raise ValueError("Aquest identificador ja existeix.")
        elif not previous or previous["updated_at"].isoformat() != original_version:
            raise ValueError("El pressupost ha canviat. Torna a iniciar l’edició.")
        now = datetime.now(timezone.utc)
        approved = previous["approved_at"] if previous else None
        if budget["status"] == "approved" and (not previous or previous["status"] != "approved"):
            approved = now
        elif budget["status"] == "draft":
            approved = None
        budget.update(budget_id=str(uid), approved_at=approved, updated_at=now,
                      created_at=previous["created_at"] if previous else now)
        source = pa.Table.from_pylist([budget], schema=MONTHLY_SCHEMA)
        if previous:
            DeltaTable(path).merge(source, "t.budget_id = s.budget_id", source_alias="s",
                                   target_alias="t", merge_schema=True).when_matched_update_all().execute()
        else:
            write_deltalake(path, source, mode="append", schema_mode="merge")


def list_budgets(root: Path):
    budgets = sorted(rows(root, "budgets"), key=lambda b: b["period_start"], reverse=True)
    if not budgets:
        return "Encara no tens pressupostos.", None
    return "Pressupostos", {
        "format": "table", "title": "Pressupostos",
        "columns": ["ID", "Nom", "Inici", "Fi", "Divisa", "Ingressos previstos", "Estalvi previst",
                    "Estat", "Aprovat", "Creat", "Actualitzat"],
        "rows": [[str(b[k]) if b[k] is not None else "—" for k in BUDGET_SCHEMA.names] for b in budgets],
    }

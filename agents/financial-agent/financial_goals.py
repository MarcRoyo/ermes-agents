"""Financial goals and their current valuation from the local Delta tables."""
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, flock
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake


GOAL_TYPES = {
    "project": "Projecte",
    "net_worth": "Patrimoni net", "asset_value": "Valor dels actius",
    "investment_value": "Inversions", "cash_value": "Efectiu", "liability_value": "Passius",
}
SCOPES = ("global", "asset", "asset_type")
OPERATORS = {"gte": "≥", "lte": "≤", "eq": "="}
STATUSES = ("active", "completed", "cancelled")
MONEY = pa.decimal128(20, 2)
TIMESTAMP = pa.timestamp("us", tz="UTC")
GOAL_SCHEMA = pa.schema([
    pa.field("financial_goal_id", pa.string(), nullable=False),
    pa.field("name", pa.string(), nullable=False),
    ("description", pa.string()),
    ("plan", pa.string()),
    pa.field("goal_type", pa.string(), nullable=False),
    pa.field("scope_type", pa.string(), nullable=False),
    ("scope_id", pa.string()),
    pa.field("target_value", MONEY, nullable=False),
    ("target_currency", pa.string()),
    ("target_date", pa.date32()),
    pa.field("comparison_operator", pa.string(), nullable=False),
    ("warning_tolerance", MONEY),
    pa.field("status", pa.string(), nullable=False),
    pa.field("created_at", TIMESTAMP, nullable=False),
    pa.field("updated_at", TIMESTAMP, nullable=False),
])


def rows(root: Path, name: str) -> list[dict]:
    path = str(root / name)
    if not DeltaTable.is_deltatable(path):
        return []
    return DeltaTable(path).to_pyarrow_table().to_pylist()


def amount(value) -> Decimal:
    try:
        number = Decimal(str(value))
        if number.is_finite() and abs(number) < 10**18 and number == number.quantize(Decimal("0.01")):
            return number
    except InvalidOperation:
        pass
    raise ValueError("Indica un import vàlid amb fins a dos decimals.")


def asset_type_id(kind: str) -> str:
    return str(uuid5(NAMESPACE_URL, "urn:ermes:asset-type:" + kind))


def resolve_scope(assets: list[dict], scope: str, reference: str | None) -> str | None:
    if scope == "global":
        if reference:
            raise ValueError("L’àmbit global no admet cap identificador.")
        return None
    if not reference:
        raise ValueError("Indica l’àlies o l’ID de l’actiu, o el tipus d’actiu.")
    matches = set()
    for asset in assets:
        if scope == "asset":
            key, label = asset["asset_id"], asset["alias"]
        else:
            label = asset["asset_type"]
            key = asset_type_id(label)
        if reference.casefold() in (key.casefold(), label.casefold()):
            matches.add(key)
    if len(matches) != 1:
        raise ValueError("No he trobat un únic actiu o tipus per a aquest àmbit.")
    return matches.pop()


def scope_label(goal: dict, assets: list[dict]) -> str:
    if goal["scope_type"] == "global":
        return "Global"
    for asset in assets:
        if goal["scope_type"] == "asset" and asset["asset_id"] == goal["scope_id"]:
            return asset["alias"]
        if goal["scope_type"] == "asset_type" and asset_type_id(asset["asset_type"]) == goal["scope_id"]:
            return asset["asset_type"]
    return goal["scope_id"]


def prepare_goal(root: Path, fields: dict) -> dict:
    name = fields.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Quin nom vols donar a l’objectiu?")
    for key in ("description", "plan"):
        if fields.get(key) is not None and (not isinstance(fields[key], str) or not fields[key].strip()):
            raise ValueError("La descripció i el pla han de ser textos amb contingut.")
    kind = fields.get("goal_type", "project")
    scope = fields.get("scope_type", "global")
    operator = fields.get("comparison_operator", "gte")
    status = fields.get("status", "active")
    if kind not in GOAL_TYPES or scope not in SCOPES or operator not in OPERATORS or status not in STATUSES:
        raise ValueError("Revisa el tipus d’objectiu, l’àmbit, la comparació i l’estat.")
    currency = fields.get("target_currency")
    if currency is not None and not re.fullmatch("[a-zA-Z]{3}", currency):
        raise ValueError("Indica una divisa de tres lletres, com EUR.")
    tolerance = fields.get("warning_tolerance")
    if tolerance is not None and amount(tolerance) < 0:
        raise ValueError("El marge d’avís no pot ser negatiu.")
    deadline = fields.get("target_date")
    try:
        deadline = date.fromisoformat(deadline) if deadline is not None else None
    except ValueError:
        raise ValueError("Indica la data en format AAAA-MM-DD.") from None
    return {
        "description": (fields.get("description") or "").strip() or None,
        "plan": (fields.get("plan") or "").strip() or None,
        "name": name.strip(), "goal_type": kind, "scope_type": scope,
        "scope_id": resolve_scope(rows(root, "assets"), scope, fields.get("scope_id")),
        "target_value": amount(fields.get("target_value")),
        "target_currency": currency.upper() if currency else None, "target_date": deadline,
        "comparison_operator": operator, "warning_tolerance": amount(tolerance) if tolerance is not None else None,
        "status": status,
    }


def init_goals(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    table = DeltaTable.create(str(root / "financial_goals"), schema=GOAL_SCHEMA, mode="ignore")
    missing = [key for key in ("description", "plan") if key not in table.schema().to_arrow().names]
    if missing:
        from deltalake.schema import Field, PrimitiveType

        table.alter.add_columns([Field(key, PrimitiveType("string"), nullable=True) for key in missing])


def save_goal(root: Path, fields: dict, identifier: str) -> None:
    if UUID(identifier).version != 7:
        raise ValueError("L’identificador de l’objectiu ha de ser UUIDv7.")
    identifier = str(UUID(identifier))
    goal = prepare_goal(root, fields)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".financial_goals.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        init_goals(root)
        for previous in rows(root, "financial_goals"):
            if previous["financial_goal_id"] == identifier:
                if all(previous[k] == v for k, v in goal.items()):
                    return
                raise ValueError("Aquest identificador ja existeix.")
        now = datetime.now(timezone.utc)
        goal.update(financial_goal_id=identifier, created_at=now, updated_at=now)
        write_deltalake(str(root / "financial_goals"), pa.Table.from_pylist([goal], schema=GOAL_SCHEMA), mode="append")


def portfolio(root: Path) -> tuple[list[dict], list[dict]]:
    assets = rows(root, "assets")
    balances = {r["asset_id"]: r["last_journal_entry_balance"] for r in rows(root, "bank_accounts")}
    investments = {r["investment_account_id"]: r["asset_id"] for r in rows(root, "investment_accounts")}
    for table, field in (("managed_investment_accounts", "current_value"),
                         ("brokerage_investment_accounts", "current_market_value")):
        for record in rows(root, table):
            key = investments.get(record["investment_account_id"])
            if key:
                balances[key] = record[field]
    for asset in assets:
        asset["value"] = balances.get(asset["asset_id"])
    return assets, rows(root, "liabilities")


def valuation(goal: dict, assets: list[dict], liabilities: list[dict]) -> tuple[Decimal | None, str]:
    scope, ref = goal["scope_type"], goal["scope_id"]
    kind = goal["goal_type"]
    if kind == "project":
        return None, "Sense seguiment automàtic"
    selected = [a for a in assets if scope == "global"
                or (scope == "asset" and a["asset_id"] == ref)
                or (scope == "asset_type" and asset_type_id(a["asset_type"]) == ref)]
    ids = {a["asset_id"] for a in selected}
    if kind in ("net_worth", "liability_value"):
        # The liability catalog currently has no outstanding principal column.
        if any(r["status"] == "active" and (scope == "global" or r["related_asset_id"] in ids)
               for r in liabilities):
            return None, "Falta el saldo dels passius"
        if kind == "liability_value":
            return None, "Sense saldo de passius"
    types = {"cash_value": {"bank_account", "cash_account"}, "investment_value": {"investment_account"}}
    active = [a for a in selected if a["status"] == "active"
              and (kind not in types or a["asset_type"] in types[kind])]
    if not active or any(a["value"] is None for a in active):
        return None, "Falten valoracions"
    currencies = {a["currency"] for a in active}
    if None in currencies or len(currencies) != 1 or (goal["target_currency"] and goal["target_currency"] not in currencies):
        return None, "Revisa les divises"
    return sum(a["value"] for a in active), currencies.pop()


def progress(goal: dict, value: Decimal, today: date) -> str:
    diff = value - goal["target_value"]
    if {"gte": diff >= 0, "lte": diff <= 0, "eq": diff == 0}[goal["comparison_operator"]]:
        return "Assolit"
    if goal["target_date"] and goal["target_date"] < today:
        return "Termini vençut"
    if goal["warning_tolerance"] is not None and abs(diff) <= goal["warning_tolerance"]:
        return "Dins del marge"
    return "Pendent"


def list_goals(root: Path, today: date, *, interactive=False) -> tuple[str, dict | None]:
    goals = rows(root, "financial_goals")
    if not goals:
        return "Encara no tens objectius financers.", None
    assets, liabilities = portfolio(root)
    result = []
    goals.sort(key=lambda g: g["created_at"])
    for goal in goals:
        value, unit = valuation(goal, assets, liabilities)
        target = f"{OPERATORS[goal['comparison_operator']]} {goal['target_value']} {goal['target_currency'] or ''}".strip()
        state = {"active": "Actiu", "completed": "Completat", "cancelled": "Cancel·lat"}[goal["status"]]
        detail = unit if value is None else progress(goal, value, today)
        result.append([goal["name"], goal.get("description") or "—", goal.get("plan") or "—",
                       GOAL_TYPES[goal["goal_type"]], scope_label(goal, assets), target, str(goal["target_date"] or "—"),
                       state, f"{value} {unit}" if value is not None else "—",
                       detail if goal["status"] == "active" else "—"])
    table = {
        "format": "table", "title": "Objectius financers",
        "columns": ["Nom", "Descripció", "Pla", "Tipus", "Àmbit", "Fita", "Termini", "Estat", "Valor actual", "Seguiment"], "rows": result,
    }
    if interactive:
        from goal_projection import choices
        choices(table, goals)
    return "Objectius financers", table

"""Financial goal adapter for server-bound read-only worksheets."""
import hmac
import json
import os
import re
import time
from datetime import date
from decimal import Decimal as D, localcontext
from pathlib import Path
from uuid import UUID, uuid4

from data_selection_client import select_data
from projection_engine import CONTEXT, CURRENCIES, project
from simulation_contract import Inputs

SKILL = "project_financial_goal"
ACTIVITY = "financial.long_term_planning"
SHEET = "urn:ermes:worksheet:v1"
PANEL = "urn:ermes:workspace:v1"
COLUMNS = ("financial_goal_id", "name", "goal_type", "target_value", "target_currency",
           "target_date", "comparison_operator", "status", "updated_at", "scope_type", "scope_id")
LIMITS = ("Simulació exploratòria individual. No acredita disponibilitat, assequibilitat ni exclusivitat "
          "del capital o les aportacions, ni viabilitat conjunta. Sense impostos, comissions, imprevistos "
          "ni volatilitat. No és una garantia, probabilitat ni recomanació.")
CHOICE = "Tria un únic objectiu. Les projeccions individuals no estableixen la viabilitat conjunta."


def authorized(envelope, skill=SKILL):
    raw = envelope["body"]
    key = Path(os.environ["ERMES_FORM_TOKEN_FILE"]).read_bytes()
    if len(key) < 32 or not hmac.compare_digest(hmac.digest(key, raw.encode(), "sha256").hex(), envelope["signature"]):
        raise ValueError("Acció no autoritzada.")
    body = json.loads(raw)
    if (body["skill"] != skill or not 0 <= time.time() - body["issued"] <= 90 or not body["session"]
            or body["owner"] != "authenticated:" + os.getenv("ERMES_LOGIN_USER", "ermes")
            or body["period"] not in ("start", "select", "calculate", "action")):
        raise ValueError("Acció caducada o no autoritzada.")
    return body


def lookup(identifier=None):
    query = "SELECT " + ", ".join(COLUMNS) + " FROM financial_goals"
    if identifier:
        query += f" WHERE financial_goal_id = '{UUID(identifier)}'"
    result = select_data(query + " ORDER BY created_at, financial_goal_id")
    if result.truncated or result.source_truncated:
        raise ValueError("Llista incompleta. Obre l’objectiu amb el seu identificador.")
    return [dict(zip(result.columns, row, strict=True)) for row in result.rows]


def eligible(g):
    return g["goal_type"] in ("project", "cash_value", "investment_value") and g["comparison_operator"] == "gte"


def attach(table, sheet, kind, scope, description, metrics=()):
    handle = str(uuid4())
    # End only the owning skill's pending chat draft when handing off.
    table.update(selection_id=handle, result_kind="report", draft=None)
    table[SHEET] = sheet
    table[PANEL] = dict(version=1, activity=ACTIVITY, type=kind, scope=scope, title=table["title"],
                        description=description, result_ref=handle, ttl_s=120,
                        components=[*[dict(type="metric", label=k, value=v) for k, v in metrics],
                                    {"type": "table"}, {"type": "actions"}])
    return table


def choices(table, goals):
    if len(goals) > 500:
        return table
    sheet = dict(mode="open", period="select", currency="—", scope="catalog", skill=SKILL,
                 keys=[g["financial_goal_id"] for g in goals], label="Projecta l’objectiu",
                 disabled_rows=[i for i, g in enumerate(goals) if not eligible(g)])
    table["summary"] = table["title"] + ". " + CHOICE
    return attach(table, sheet, "financial.goal_list", "catalog",
                  CHOICE + " Només projectes, efectiu o inversions amb fita ≥.")


def fields(g, today):
    def item(key, label, kind="number", value="", options=None):
        return dict(key=key, label=label, kind=kind, optional=key in ("inflation", "reference"), value=str(value or ""), options=options or {})
    return [
        item("target", "Fita simulada", value=g["target_value"]),
        item("deadline", "Termini simulat", "date", g["target_date"]),
        item("currency", "Divisa", "select", g["target_currency"],
             {code: code for code in ([g["target_currency"]] if g["target_currency"] else CURRENCIES)}),
        item("opening", "Capital inicial"),
        item("monthly", "Aportació a final de mes"),
        item("rate", "Rendibilitat anual efectiva (%)", "percent"),
        item("basis", "Base de la fita", "select", options={"fixed_nominal": "Nominal fixa",
             "current_purchasing_power": "Poder adquisitiu a la data de càlcul"}),
        item("inflation", "Inflació anual (%) · només poder adquisitiu", "percent"),
        item("start", "Data de càlcul", "date", today.isoformat()),
        item("reference", "Referència anterior de preus (opcional)", "date"),
        item("months", "Horitzó en mesos (1–600)", "integer"),
        item("confirmed", "Confirmo el capital inicial i una fita d’acumulació puntual", "confirm"),
    ]


def normalize(g, values, controls):
    with localcontext(CONTEXT):
        return _normalize(g, values, controls)


def _normalize(g, values, controls):
    values = {"reference": "", **values}
    if set(values) != {f["key"] for f in controls} or values["confirmed"] != "yes":
        raise ValueError("Completa les dades i confirma el capital.")
    for f in controls:
        v = values[f["key"]]
        if f["options"] and v not in f["options"]:
            raise ValueError("Revisa " + f["label"])
    def number(key):
        raw = values[key]
        if not re.fullmatch(r"-?\d{1,18}(?:\.\d{1,6})?", raw):
            raise ValueError("Revisa l’import o percentatge de " + key)
        return D(raw)
    if not re.fullmatch(r"[1-9]\d{0,2}", values["months"]):
        raise ValueError("Horitzó no vàlid.")
    for key in ("target", "opening", "monthly", "rate", "inflation"):
        if key != "inflation" or values[key]:
            number(key)
    try:
        return Inputs.model_validate(values).projection(g["financial_goal_id"])
    except ValueError:
        raise ValueError("Revisa les dates i els camps de la simulació.") from None


def present(g, controls, result=None):
    with localcontext(CONTEXT):
        return _present(g, controls, result)


def _present(g, controls, result):
    def money(value):
        return format(value, ".2f")
    uid = g["financial_goal_id"]
    description = (f'{g["name"][:120]} · {g["goal_type"]} · {g["status"]} · Fita original ≥ {g["target_value"]} '
                   f'{g["target_currency"] or "—"} · {g["target_date"] or "Sense termini"}. '
                   "Només acumulació puntual, "
                   "sense retirada posterior ni reserva contínua. " + LIMITS)
    sheet = dict(mode="calculate", period="calculate", scope="simulation", currency="—", skill=SKILL,
                 keys=[uid], revision=str(g["updated_at"]), label="Recalcula", fields=controls)
    metrics, rows = [], []
    summary = "Introdueix les hipòtesis i confirma el capital inicial."
    if result:
        r = result
        first = {"already": "Inicial", "before": "Abans", "at": "Al termini", "after": "Després",
                 "outside_horizon": "No assolida dins l’horitzó"}[r.achievement]
        metrics = [
            ("Divisa", r.inputs.currency), ("Capital al termini", money(r.deadline.capital)),
            ("Fita ajustada", money(r.deadline.target)), ("Dèficit", money(r.shortfall)),
            ("Excedent", money(r.surplus)), ("Cobertura", f"{r.coverage:.2%}"),
            ("Primer assoliment", f"{first} · {r.first or '—'}"), ("Cobert al termini", "Sí" if r.covered else "No"),
            ("Aportació mensual necessària", money(r.required) if r.required is not None else "Sense aportacions possibles"),
            ("Aportacions al termini", money(r.contributions)), ("Rendiment al termini", money(r.growth))]
        rows = [[str(p.day), *map(money, (p.opening, p.contribution, p.growth, p.capital, p.target))] for p in r.points]
        sheet["chart"] = dict(labels=[row[0] for row in rows], series=[
            dict(label=label, values=[row[i] for row in rows]) for i, label in [(4,"Capital"), (5,"Fita")]],
            markers=[str(d) for d in (r.deadline.day, r.first) if d])
        description += f" {r.engine} · {r.inputs.policy} · {r.fingerprint}"
        summary = " · ".join(f"{k}: {v}" for k, v in metrics) + ". " + LIMITS
    table = dict(title="Projecció · " + g["name"][:120], format="table", summary=summary, rows=rows,
                 columns=["Data", "Inicial", "Aportació", "Rendiment", "Capital", "Fita"])
    return summary, attach(table, sheet, "financial.goal_projection", uid, description, metrics)


def run(text, envelope, today, skill=SKILL):
    import simulations as sim
    body = authorized(envelope, skill)
    if skill != SKILL or body["period"] == "action":
        return sim.dispatch(text, body, today)
    context = json.loads(body.get("binding") or "{}")
    key = body.get("key")
    plural = re.search(r"\b(objectius|objetivos|metas|goals)\b", text, re.I)
    if body["period"] == "start":
        ids = re.findall(r"\b[\da-fA-F]{8}-(?:[\da-fA-F]{4}-){3}[\da-fA-F]{12}\b", text)
        key = ids[0] if len(ids) == 1 and not plural else None
    elif not key:
        raise ValueError("Falta la referència.")
    goals = lookup(key)
    if not goals:
        return "No s’ha trobat cap objectiu.", None
    if not key:
        quoted = re.findall(r"""(?<!\w)["«“'](.+?)["»”'](?!\w)""", text)
        matches = [g for g in goals if g["name"].casefold() in [s.casefold() for s in quoted]
                   or (not quoted and re.search(r"(?<!\w)" + re.escape(g["name"]) + r"(?!\w)", text, re.I))]
        if (len(matches) != 1 or len(quoted) > 1 or len(ids) > 1
                or plural):
            return CHOICE, choices(dict(title="Objectius", format="table", columns=["Nom","Tipus","Fita","Termini"],
                rows=[[g["name"], g["goal_type"], f'{g["target_value"]} {g["target_currency"] or "—"}',
                       g["target_date"] or "—"] for g in goals]), goals)
        goals = matches
    if len(goals) != 1:
        raise ValueError("Referència ambigua.")
    g, = goals
    if key and str(UUID(key)) != g["financial_goal_id"]:
        raise ValueError("Referència no vàlida.")
    if not eligible(g):
        return "Només s’admet acumulació puntual ≥ per a projectes, efectiu o inversions.", None
    if g["target_currency"] and g["target_currency"] not in CURRENCIES:
        return "Divisa no admesa. No es fan conversions.", None
    controls = fields(g, today)
    if body["period"] != "calculate":
        return sim.workspace(g, controls, {})
    if str(g["updated_at"]) != body["revision"]:
        raise ValueError("L’objectiu ha canviat. Torna a obrir la projecció.")
    values = body["values"]
    previous = context.get("values", {})
    if (previous.get("inflation") and values.get("inflation") and not values.get("reference")
            and previous["start"] != values.get("start")):
        values = dict(values, reference=previous.get("reference") or previous["start"])
    result = project(normalize(g, values, controls))
    return sim.workspace(g, [dict(f, value=values.get(f["key"], "")) for f in controls], context, result)

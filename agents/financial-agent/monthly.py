"""Global single-currency, operation-date monthly reports and draft planning."""
import calendar
import os
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from fcntl import LOCK_EX, flock
from uuid import UUID

from deltalake import DeltaTable

from categories import resolve
from budgets import overlaps, save_budget
from financial_goals import amount, rows
from financial_ids import uuid7


ZERO = Decimal("0.00")
PERIOD = re.compile(r"[1-9][0-9]{3}-(?:0[1-9]|1[0-2])")
ROLES = {
    "transfer": {"transferència interna", "transferencia interna", "internal transfer", "traspàs intern"},
    "settlement": {"liquidació de targeta", "liquidación de tarjeta", "credit card settlement"},
    "asset": {"compra d’actius", "compra de activos", "asset purchase"},
    "investment": {"inversions", "inversiones", "investment contribution"},
    "refund": {"devolució", "devolución", "refund"},
}


def currency():
    code = os.getenv("ERMES_REPORT_CURRENCY", "EUR")
    if not re.fullmatch("[A-Z]{3}", code):
        raise ValueError("Divisa de planificació no vàlida.")
    return code


def bounds(period):
    if not PERIOD.fullmatch(period):
        raise ValueError("Mes no vàlid.")
    start = date.fromisoformat(period + "-01")
    return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])


def resolve_period(message, today):
    from journal_query import CATALAN_MONTHS
    explicit = re.search(r"\b\d{4}-\d{2}\b", message)
    if explicit:
        bounds(explicit[0])
        return explicit[0]
    year = re.search(r"\b[1-9]\d{3}\b", message)
    for names in (CATALAN_MONTHS, calendar.month_name[1:],
                  "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()):
        for i, name in enumerate(names, 1):
            if re.search(rf"\b{name.casefold()}\b", message.casefold()):
                return f"{year[0] if year else today.year}-{i:02d}"
    return today.isoformat()[:7]


def prior(period, count):
    start, _ = bounds(period)
    y, m = divmod(start.year * 12 + start.month - 1 - count, 12)
    return f"{y:04d}-{m + 1:02d}"


def role(category, categories):
    if category and any(c.get("category_type") for c in categories.values()):
        return resolve(categories, category["id"])["classification"] or "unresolved"
    seen = set()
    while category and category["id"] not in seen:
        seen.add(category["id"])
        kind = direct_role(category)
        if kind:
            return kind
        category = categories.get(category.get("parent_id"))


def direct_role(category):
    if not category:
        return None
    description = (category.get("description") or "").strip().casefold()
    for kind, names in ROLES.items():
        if description == "ermes:" + kind or category["name"].strip().casefold() in names:
            return kind
    return None


def money(value):
    return "—" if value is None else f"{value:.2f}"


def reporting_policy(categories):
    """Resolve each branch once per report, retaining legacy behavior before migration."""
    policies = {}
    migrated = any(c.get("category_type") for c in categories.values())
    for key, category in categories.items():
        if migrated:
            info = resolve(categories, key)
            kind = info["classification"] or "unresolved"
            inverted = info["invert_sign"]
        else:
            kind = role(category, categories)
            if kind is None:
                kind = "income" if category["type"] == "INCOME" else "expense"
            if kind == "refund":
                kind = "expense"
            inverted = kind == "expense"
        policies[key] = (kind, inverted)
    return policies


def ledger(root, period, categories, today):
    start, end = bounds(period)
    path = str(root / "journal_entries")
    actual = defaultdict(lambda: ZERO)
    history = {}
    excluded = defaultdict(lambda: ZERO)
    imports = {r["import_id"] for r in rows(root, "data_imports") if r["status"] == "completed"
               and not r.get("rejected_records") and not r.get("conflicting_records")}
    issues = defaultdict(set)
    seen, fingerprints, incomplete = set(), set(), set()
    accounts = defaultdict(set)
    policies = reporting_policy(categories)
    latest = None
    skipped = duplicates = unclassified = missing = 0
    code = currency()
    version = None
    if DeltaTable.is_deltatable(path):
        delta = DeltaTable(path)
        version = delta.version()
        dataset = delta.to_pyarrow_dataset()
        fields = {"record_id", "record_fingerprint", "operation_date", "category_id", "account_number",
                  "amount", "currency", "imported_at", "import_id"}
        import pyarrow.dataset as ds
        day = ds.field("operation_date")
        scanner = dataset.scanner(columns=sorted(fields.intersection(dataset.schema.names)),
            filter=(day >= bounds(prior(period, 12))[0]) & (day <= min(end, today)), batch_size=4096)
        for batch in scanner.to_batches():
            for r in batch.to_pylist():
                op = r["operation_date"]
                month = op.isoformat()[:7]
                value = r.get("amount")
                if r.get("currency") != code or value is None:
                    issues[month].add("divisa o import")
                    skipped += month == period
                    incomplete.add(month)
                    continue
                rid, fp = r.get("record_id"), r.get("record_fingerprint")
                if (rid and rid in seen) or (fp and fp in fingerprints):
                    duplicates += month == period
                    continue
                if rid:
                    seen.add(rid)
                if fp:
                    fingerprints.add(fp)
                if not rid and not fp:
                    unclassified += month == period
                    incomplete.add(month)
                if r.get("import_id") not in imports or not r.get("account_number"):
                    incomplete.add(month)
                    issues[month].add("importació o compte")
                    missing += month == period
                accounts[r.get("account_number")].add(op)
                history.setdefault(month, defaultdict(lambda: ZERO))
                if month == period and r.get("imported_at"):
                    latest = max(latest, r["imported_at"]) if latest else r["imported_at"]
                key = r.get("category_id")
                kind, inverted = policies.get(key, ("uncategorized", None))
                if kind in ("uncategorized", "unresolved"):
                    issues[month].add("classificació")
                if kind not in ("income", "expense"):
                    if month == period:
                        excluded[kind] -= value
                    continue
                reported = -value if inverted else value
                history[month][key] += reported
                if month == period:
                    actual[key] += reported
    complete = []
    for i in range(1, 13):
        month = prior(period, i)
        first, last = bounds(month)
        if (last < today and month not in incomplete and accounts and
                all(first in days and last in days for days in accounts.values())):
            complete.append(month)
    warnings = [
        f"Delta v{version}" if version is not None else "Sense diari",
        f"Última importació del mes: {latest.isoformat() if latest else 'sense dades'}",
        "Mes obert o futur" if end >= today else "Mes tancat al calendari",
        "Cobertura no garantida",
        f"Sense importació verificada: {missing} · Altres divises o imports absents: {skipped}",
        f"Duplicats omesos: {duplicates} · Sense identificador: {unclassified}",
        "Transferències i liquidacions sense classificar poden distorsionar els totals.",
    ]
    if latest and (min(end, today) - latest.date()).days > 7:
        warnings.append("Dades possiblement desactualitzades")
    income = sum((v for k, v in actual.items() if policies[k][0] == "income"), ZERO)
    return dict(issues=issues, income=income, policies=policies, actual=actual, history=history, complete=complete, excluded=dict(excluded),
                coverage=" · ".join(warnings), version=version, latest=latest)


def applicable(categories):
    return [c for c in categories.values() if c["type"] == "EXPENSE" and c["is_active"]
            and role(c, categories) in (None, "expense", "refund") and not c.get("category_type")]


def existing(records, period):
    start, end = bounds(period)
    matching = [b for b in records if overlaps(b, start, end, currency())]
    # A category plan takes precedence over unallocated draft headers.
    if any(b.get("lines") is not None for b in matching):
        matching = [b for b in matching if b.get("lines") is not None or b["status"] != "draft"]
    if not matching:
        matching = [b for b in records if b["status"] == "closed" and b["period_start"] == start
                    and b["period_end"] == end and b["currency"] == currency()
                    and (b.get("scope") or "global") == "global"]
    if not matching:
        return None, None
    if (len(matching) != 1 or matching[0]["period_start"] != start or matching[0]["period_end"] != end
            or matching[0]["currency"] != currency()):
        return None, "Conflicte de període o divisa. Revisa els pressupostos existents."
    return matching[0], None


def lines_of(record):
    return {line["category_id"]: line["planned"] for line in (record or {}).get("lines") or []}


def selected_month(records, period, identifier):
    if not identifier:
        return existing(records, period)
    start, end = bounds(period)
    record = next((b for b in records if b["budget_id"] == identifier), None)
    if (not record or (record["period_start"], record["period_end"]) != (start, end)
            or record["currency"] not in (None, currency()) or (record.get("scope") or "global") != "global"):
        raise ValueError("El pressupost no correspon al mes o a la divisa del planificador.")
    return record, None


def saved_categories(record, categories):
    return {key for key in lines_of(record) if categories.get(key, {}).get("is_active")}


def save_month(root, form):
    period = form["period"]
    start, end = bounds(period)
    if form["currency"] != currency() or form["scope"] != "global":
        raise ValueError("Divisa o àmbit incompatible.")
    def parse(value):
        if not isinstance(value, str) or not re.fullmatch(r"\d{1,18}(?:\.\d{1,2})?", value):
            raise ValueError("Revisa els imports. Màxim dos decimals.")
        return amount(value)
    income = parse(form["input"])
    with (root / ".categories.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        categories = {c["id"]: c for c in rows(root, "categories")}
        expense_keys = {c["id"] for c in applicable(categories)}
        # Named workspaces bind the ID and version together in the signed preset.
        identifier, _, version = form["revision"].rpartition("|")
        record, conflict = selected_month(rows(root, "budgets"), period, identifier)
        allowed = expense_keys | saved_categories(record, categories)
        if conflict or (record and record["status"] != "draft"):
            raise ValueError(conflict or "El pressupost aprovat és de només lectura.")
        if (record["updated_at"].isoformat() if record else "") != version:
            raise ValueError("Revisió caducada. Torna a obrir el planificador.")
        values = form["values"]
        if not values.keys() <= allowed or not lines_of(record).keys() <= allowed:
            raise ValueError("Categories inactives o desconegudes. Revisa el pressupost.")
        lines = [dict(category_id=str(UUID(key)), planned=parse(value)) for key, value in values.items()]
        expenses = sum((item["planned"] for item in lines if item["category_id"] in expense_keys), ZERO)
        uid = record["budget_id"] if record else uuid7(datetime.now(timezone.utc))
        fields = dict(name=record["name"] if record else f"Pressupost {period}",
                      currency=currency(), period_start=start.isoformat(), period_end=end.isoformat(),
                      expected_income=income, planned_savings=amount(income - expenses), status="draft")
        save_budget(root, fields, uid, version or None, lines=lines, source="monthly_planner.v1")
    return uid, income, expenses


def category_sql(period, key):
    start, end = bounds(period)
    where = f"category_id = '{UUID(key)}'" if key else "category_id IS NULL"
    return (f"SELECT * FROM journal_entries WHERE operation_date >= DATE '{start}' "
            f"AND operation_date <= DATE '{end}' AND currency = '{currency()}' AND {where}")


def planned_totals(record, lines, classification):
    planned_income = record and record["expected_income"]
    savings = record and record["planned_savings"]
    if record and record.get("lines") is not None:
        planned = sum((v for k, v in lines.items() if classification(k) == "expense"), ZERO)
        # Older drafts may include income and transfer lines in their saved expense sum.
        if planned_income is not None and any(classification(k) != "expense" for k in lines):
            savings = planned_income - planned
    else:
        planned = planned_income - savings if planned_income is not None and savings is not None else None
    return planned_income, planned, savings


def report(root, message, planning=False, today=None, saved=None, budget_id=None):
    from journal_query import local_date
    today = today or local_date()
    period = resolve_period(message, today)
    categories = {c["id"]: c for c in sorted(rows(root, "categories"), key=lambda c: (c["sort_order"], c["name"]))}
    records = rows(root, "budgets")
    if saved:
        budget_id = saved[0]
    record, conflict = selected_month(records, period, budget_id)
    data = ledger(root, period, categories, today)
    lines = lines_of(record)
    code = currency()
    def classification(key):
        return data["policies"].get(key, ("unresolved", None))[0]

    expenses = sum((v for k, v in data["actual"].items() if classification(k) == "expense"), ZERO)
    observed = period in data["history"]
    income = data["income"] if observed else None
    if not observed:
        expenses = None
    balance = income - expenses if observed else None
    planned_income, planned, savings = planned_totals(record, lines, classification)
    status = conflict or (f'{record["status"]} · {record["budget_id"]}' if record else "Sense pressupost")
    if record and record.get("lines") is None:
        status += " · Sense detall per categoria"
    metrics = {
        "Ingressos previstos": planned_income, "Ingressos registrats": income,
        "Despeses previstes": planned, "Despeses registrades": expenses,
        "Estalvi previst": savings, "Saldo registrat": balance,
        "Sense categoria": data["excluded"].get("uncategorized", ZERO) if observed else None,
        "Desviació d’estalvi": balance - savings if observed and savings is not None else None,
        **{f"Exclòs · {k}": v for k, v in data["excluded"].items() if k != "uncategorized"},
    }
    keys = list(dict.fromkeys([c["id"] for c in applicable(categories)] + list(lines) + list(data["actual"])))
    labels = [" / ".join(c["name"] for c in resolve(categories,k)["path"])
              if k in categories and categories[k].get("parent_id") and role(categories[k], categories) in ("expense", "income")
              else categories[k]["name"] if k in categories else k or "Sense categoria" for k in keys]
    table_rows = []
    for key, label in zip(keys, labels):
        actual = data["actual"].get(key, ZERO) if observed else None
        limit = lines.get(key)
        kind = classification(key)
        if kind == "income":
            # Income is a target, not a spending limit.
            variance = actual - limit if observed and limit is not None else None
            state = "Ingressos" if variance is None else f"Ingressos · {variance:+.2f} respecte del previst"
            table_rows.append([label, money(limit), money(actual), "—", "—", state])
            continue
        if kind != "expense":
            table_rows.append([label, money(limit), "—", "—", "—", "Exclòs"])
            continue
        remaining = limit - actual if observed and limit is not None else None
        utilization = f"{actual * 100 / limit:.1f}%" if observed and limit else "—"
        state = ("Excedit" if remaining is not None and remaining < 0 else
                 "Sense línia" if observed and actual > 0 and limit is None else "")
        table_rows.append([label, money(limit), money(actual), money(remaining), utilization, state])
    handle = uuid7(datetime.now(timezone.utc))
    title = ("Planificador" if planning else "Finances") + f" · {period} · {code}"
    summary = (f"{title} · {status}. Ingressos {money(income)}, despeses {money(expenses)}, "
               f"saldo {money(balance)}. Previst en despeses: {money(planned)}. Cobertura no garantida.")
    components = [{"type": "metric", "label": k, "value": money(v)} for k, v in metrics.items()]
    action = dict(period=period, currency=code, scope="global", keys=keys, label="Veure moviments",
                  skill="query_journal_entries", mode="open", progress_column=4)
    if planning:
        entries = applicable(categories)
        periods = [prior(period, i) for i in range(1, 13)]
        presets = {}
        editable = {c["id"] for c in entries}
        expense_keys = editable.copy()
        extras = saved_categories(record, categories) - editable
        entries.extend(c for c in categories.values() if c["id"] in extras)
        editable.update(extras)
        for b in records:
            month = b["period_start"].isoformat()[:7]
            target = budget_id if month == period else None
            current, problem = selected_month(records, month, target)
            if not current and not problem:
                continue
            presets[month] = dict(
                revision=(f"{target}|" if target else "") + current["updated_at"].isoformat() if current else "",
                status=problem or f'{current["status"]} · {current["name"]}',
                locked=bool(problem or current["status"] != "draft" or lines_of(current).keys() - editable),
                input=money(current["expected_income"]) if current and current["expected_income"] is not None else "",
                values={k: money(v) for k, v in lines_of(current).items()})
        def historical(k, month):
            if month not in data["history"] and month not in data["complete"]:
                return None
            return money(data["history"][month].get(k, ZERO))
        def average(k):
            complete = data["complete"]
            if len(complete) < 3:
                return None
            return money(sum((data["history"][m].get(k, ZERO) for m in complete), ZERO) / len(complete))
        action = dict(period=period, currency=code, scope="global", keys=[c["id"] for c in entries],
            label="Desar esborrany", skill="edit_budget", mode="save", presets=presets,
            periods=periods, complete=data["complete"], input_label="Ingressos previstos",
            total_label="Despeses previstes", difference_label="Estalvi previst",
            entries=[dict(key=c["id"], label=c["name"], counts_as_expense=c["id"] in expense_keys, average=average(c["id"]),
                          history={m: historical(c["id"], m) for m in periods}) for c in entries])
        summary = (f"{title} · {status}. {len(entries)} categories. "
                   "Revisa els imports abans de desar l’esborrany.")
    if saved:
        uid, entered, total = saved
        summary = (f"Esborrany desat · {period} · {uid}. Ingressos {money(entered)}, "
                   f"despeses {money(total)}, estalvi {money(entered - total)} {code}.")
    workspace = dict(version=1, activity="financial.budget_planning" if planning else "financial.budget_monitoring",
        type="monthly_plan" if planning else "monthly_overview", scope=f"global-{code}",
        title=title, short_title="Pla" if planning else "Finances", result_ref=handle,
        description=f"{status} · {data['coverage']}", ttl_s=120,
        components=[*components, {"type": "table"}, {"type": "actions"}])
    return summary, {"format": "table", "title": title, "selection_id": handle, "result_kind": "report",
        "summary": summary, "columns": ["Categoria", "Previst", "Real", "Disponible", "Consum", "Estat"],
        "rows": table_rows, "urn:ermes:workspace:v1": workspace, "urn:ermes:worksheet:v1": action}


def verify(envelope, skill):
    import hmac
    import json
    import time
    from pathlib import Path
    raw = envelope["body"]
    secret = Path(os.environ["ERMES_FORM_TOKEN_FILE"]).read_bytes()
    if len(secret) < 32 or not hmac.compare_digest(
        hmac.digest(secret, raw.encode(), "sha256").hex(), envelope["signature"]
    ):
        raise ValueError
    body = json.loads(raw)
    if (body["skill"] != skill or not 0 <= time.time() - body["issued"] <= 90
            or not body["owner"].startswith("authenticated:") or not body["session"]
            or body["currency"] != currency() or body["scope"] != "global"):
        raise ValueError
    return body

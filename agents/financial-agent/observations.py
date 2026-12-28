"""Pure completed-close observations. No storage or clock access."""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal as D, ROUND_DOWN
from zoneinfo import ZoneInfo
from approval import digest
from coordinated import require, end_of_month, CENT, ZERO

POLICY = "observations/1"


def close(raw, today):
    d = date.fromisoformat(raw)
    require(str(d) == raw and d == end_of_month(d) and d < today, "Tria un final de mes complet.")
    return d


def effective(meta, day, zone):
    from datetime import datetime

    until = meta.get("until")
    return meta["effective"] <= day and (
        not until or day < datetime.fromisoformat(until).astimezone(ZoneInfo(zone)).date().isoformat()
    )


def measurements(plan, day, tables, journal, versions, roles):
    """Rows already filtered to approved accounts and requested horizon."""
    code = plan["context"]["currency"]
    assets = tables["assets"]
    banks = tables["bank_accounts"]
    investments = tables["investment_accounts"]
    brokers = tables["brokerage_investment_accounts"]
    linked = {i.get("cash_account_asset_id") for i in investments} | {
        i.get("settlement_account_asset_id") for i in brokers
    }
    imports = {
        i["import_id"]
        for i in tables["data_imports"]
        if i["status"] == "completed" and not i.get("rejected_records") and not i.get("conflicting_records")
    }
    by_account = defaultdict(list)
    identities = Counter()
    fingerprints = Counter()
    for j in journal:
        by_account[j["account_number"]].append(j)
        identities[j["record_id"]] += 1
        fingerprints[j["record_fingerprint"]] += 1
    result = {}
    flows = {}
    for l in plan["context"]["limits"]:
        r = l["resource"]
        k = r["key"]
        pools = [p for p in plan["pools"] if p["resource"] == k]
        if not pools:
            continue
        obs = dict(
            resource=k,
            name=r["name"],
            account=r["account"],
            currency=code,
            ownership=l["ownership"],
            protected=l["protected"],
            limit=l["amount"],
            date=None,
            value=None,
            available=None,
            status="unsupported",
            source=r["kind"],
            reference=None,
            quality="unavailable",
            issues=[],
            composition=r["kind"],
        )
        result[k] = obs
        if r["kind"] == "manual":
            obs["status"] = "missing"
            continue
        a = [x for x in assets if x["asset_id"] == k]
        matches = [x for x in banks + investments if x["asset_id"] == k]
        if (
            len(a) != 1
            or a[0]["status"] != "active"
            or a[0]["currency"] != code
            or a[0]["asset_type"] != r["kind"]
            or k in linked
            or len(matches) != 1
        ):
            continue
        account = matches[0]
        if account in banks:
            iban = account["iban"]
            if (
                not iban
                or sum(b["bank_account_id"]==r["account"] for b in banks)!=1
                or account["bank_account_id"] != r["account"]
                or account["currency"] != code
                or sum("".join((b["iban"] or "").split()).upper() == "".join(iban.split()).upper() for b in banks)
                != 1
            ):
                continue
            obs.update(source="journal_entries", status="missing")
            entries = by_account[iban]
            last = max((str(j["operation_date"]) for j in entries), default=None)
            candidates = []
            marks=defaultdict(list)
            days=Counter(str(j["operation_date"]) for j in entries)
            obs["import_cutoff"]=max((str(j["imported_at"]) for j in entries if j.get("imported_at")),default=None)
            for j in entries:
                rid = j["record_id"]
                fp = j["record_fingerprint"]
                when = str(j["operation_date"])
                if (
                    not rid
                    or not fp
                    or identities[rid] != 1
                    or fingerprints[fp] != 1
                    or j["currency"] != code
                    or j["import_id"] not in imports
                    or not j["imported_at"]
                    or j["amount"] is None
                ):
                    obs["issues"].append("invalid_or_duplicate")
                    if when == last:
                        candidates.append(None)
                    continue
                evidence = dict(
                    id=str(rid),
                    resource=k,
                    day=when,
                    value_date=str(j.get("value_date") or ""),
                    amount=str(j["amount"]),
                    currency=code,
                    imported=str(j["imported_at"]),
                    batch=str(j["import_id"]),
                    fingerprint=str(fp),
                    category=roles.get(j.get("category_id"), ("unclassified",))[0],
                    balance=None if j["balance"] is None else str(j["balance"]),
                )
                if days[when]==1 and evidence["balance"] is not None and (when==plan["start"] or str(end_of_month(date.fromisoformat(when)))==when):
                    marks[when]=evidence
                if when == last:
                    candidates.append(evidence)
                if when > plan["start"] and D(evidence["amount"]):
                    flows[str(rid)] = evidence
            obs["marks"]=dict(marks)
            if len(candidates) != 1 or not candidates[0]:
                if candidates:
                    obs["status"] = "ambiguous"
                continue
            e = candidates[0]
            obs.update(date=last, value=e["balance"], reference=e)
        elif (
            account.get("investment_account_type") == "managed"
            and sum(a["investment_account_id"]==r["account"] for a in investments)==1
            and account["investment_account_id"] == r["account"]
            and not account.get("cash_account_asset_id")
            and not any(b["investment_account_id"] == r["account"] for b in brokers)
        ):
            obs.update(source="managed_investment_accounts", status="missing")
            marks = [m for m in tables[obs["source"]] if m["investment_account_id"] == r["account"]]
            if len(marks) != 1 or not marks[0]["valuation_at"] or marks[0]["current_value"] is None:
                continue
            mark = marks[0]
            stamp = mark["valuation_at"]
            if str(stamp.date()) > day:
                continue
            obs.update(date=str(stamp.date()), value=str(mark["current_value"]), reference=str(stamp))
        else:
            continue
        obs.update(revision=versions.get(obs["source"]), quality="source")
        if obs["value"] is None:
            continue
        obs["status"] = "exact" if obs["date"] == day else "stale"
    return dict(policy=POLICY, day=day, observations=result, flows=flows, versions=versions)


def comparable(plan, obs, day, manual=None, portion=None):
    item = obs.copy()
    key = item["resource"]
    limit = next(l for l in plan["context"]["limits"] if l["resource"]["key"] == key)
    require(
        item["currency"] == plan["context"]["currency"] and item["account"] == limit["resource"]["account"],
        "Àmbit incompatible.",
    )
    if manual is not None:
        require(item["status"] in ("missing", "stale"), "Font no substituïble.")
        item.update(
            value=manual,
            status="exact",
            quality="manual_unverified",
            date=day,
            source="manual",
            reference=digest(obs),
        )
    if item["status"] != "exact" or item["date"] != day:
        return item
    net = (D(item["value"]) * D(limit["ownership"]) / 100).quantize(CENT, rounding=ROUND_DOWN) - D(
        limit["protected"]
    )
    if net < 0:
        item.update(status="below_protection")
        return item
    opening = sum(D(p["opening"]) for p in plan["pools"] if p["resource"] == key)
    original = (D(limit["resource"]["value"]) * D(limit["ownership"]) / 100).quantize(
        CENT, rounding=ROUND_DOWN
    ) - D(limit["protected"])
    item["net"] = net
    if opening == original and opening == D(limit["amount"]) and original > 0:
        require(portion is None,"Tot el capital net ja és comparable.")
        item["available"] = net
    elif portion is not None:
        require(0 <= D(portion) <= net, "Capital comparable excessiu.")
        item.update(available=D(portion), scope="confirmed")
    else:
        item.update(status="portion_required")
    return item


def candidates(flows):
    index = defaultdict(list)
    for k, f in flows.items():
        index[f["day"], D(f["amount"]), f["currency"]].append(k)
    return {
        k: [
            i
            for i in index[f["day"], -D(f["amount"]), f["currency"]]
            if flows[i]["resource"] != f["resource"]
        ][:32]
        for k, f in flows.items()
    }


def rules():
    return dict(manual={}, portion={}, pools={}, assign={}, pairs={}, complete=False)


def amount(raw):
    import re

    require(isinstance(raw, str) and re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,2})?", raw), "Import no vàlid.")
    return D(raw)


KINDS = ("payment", "addition", "withdrawal", "expense", "fee", "tax", "refund", "trade", "reversal")


def reconcile(plan, evidence, choices):
    day = evidence["day"]
    resources = {}
    pools = {}
    partitions = {p["key"]: p for p in plan["pools"]}
    for k, obs in evidence["observations"].items():
        item = comparable(plan, obs, day, choices["manual"].get(k), choices["portion"].get(k))
        resources[k] = item
        keys = [key for key, p in partitions.items() if p["resource"] == k]
        allocated = {key: amount(choices["pools"][key]) for key in keys if key in choices["pools"]}
        available = item["available"]
        require(
            not allocated or available is not None and sum(allocated.values()) <= available,
            "Assignació superior al capital comparable.",
        )
        item["unassigned"] = None if available is None else available - sum(allocated.values())
        pools.update(allocated)
    require(choices["pools"].keys() <= partitions.keys(), "Fons desconegut.")
    flows = evidence["flows"]
    matches = candidates(flows)
    paired = {}
    for a, b in choices["pairs"].items():
        require(b in matches[a] and a not in paired and b not in paired, "Transferència ambigua o repetida.")
        paired[a] = b
        paired[b] = a
    normalized = {}
    events = {f["key"]: f for f in plan["flows"]}
    for k, f in flows.items():
        value = D(f["amount"])
        parts = choices["assign"].get(k, [])
        require(not parts or k not in paired, "Import ja transferit.")
        left = abs(value)
        for part in parts:
            kind = part["kind"]
            v = amount(part["amount"])
            require(
                kind in KINDS
                and 0 < v <= left
                and (
                    kind in ("trade", "reversal")
                    or (value > 0) == (kind in ("payment", "addition", "refund"))
                ),
                "Import o signe incompatible.",
            )
            if part["event"]:
                require(part["event"] in events,"Esdeveniment desconegut.")
                event = events[part["event"]]
                side = "destination" if value > 0 else "source"
                require(
                    event["kind"] == ("withdrawal" if kind == "expense" else kind)
                    and partitions[event[side]]["resource"] == f["resource"],
                    "Moviment incompatible.",
                )
            left -= v
        normalized[k] = dict(
            **f,
            parts=parts,
            remaining=ZERO if k in paired else left,
            pair=paired.get(k),
            candidates=matches[k],
            status="internal"
            if k in paired
            else "classified"
            if not left
            else "candidate"
            if matches[k]
            else "unclassified",
        )
    require(choices["assign"].keys() <= flows.keys(), "Evidència absent.")
    complete = choices["complete"]
    if complete:
        require(
            all(not f["remaining"] for f in normalized.values())
            and all(
                o["source"] == "journal_entries"
                and not o["issues"]
                and o["available"] is not None
                and not o.get("scope")
                and D(o["ownership"]) == 100
                for o in resources.values()
            ),
            "Cobertura incompleta.",
        )
    internal=sum((D(flows[k]["amount"]) for k in paired),ZERO)
    require(internal==0,"Traspàs desquadrat.")
    return dict(
        internal=internal,
        day=day,
        resources=resources,
        pools=pools,
        flows=normalized,
        complete=complete,
        fingerprint=digest([evidence, choices]),
    )

"""Financial approval policy and immutable expectation format, independent of storage."""

from decimal import Decimal as D, localcontext
import hashlib
import json
from coordinated import Plan, project, require, CONTEXT, ENGINE, POLICY

VERSION = "approval/1"
MAX_BYTES = 16 * 1024 * 1024
CONSENT = "He revisat les hipòtesis, assignacions, aportacions, despeses, avisos i dèficits. Accepto aquesta base de planificació sense executar transaccions."


def encode(value):
    return json.dumps(
        value, default=str, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def transition(operation, active, expected, confirmed):
    require(confirmed is True and active == expected, "Revisió caducada o no confirmada.")
    require(operation in (("replace", "terminate") if active else ("approve",)), "Transició no vàlida.")


def consent(content, offer):
    require(
        not content["blocks"]
        and offer["content"] == digest(content)
        and offer["warnings"] == sorted(content["warnings"])
        and offer["consent"] == VERSION,
        "Revisa els avisos i torna a confirmar.",
    )


def eligible(plan, result, today):
    blocks = []
    warnings = {"monthly": "Els moviments es processen a final de mes. La capacitat futura és una hipòtesi."}
    if plan.start != today.isoformat():
        blocks.append("L’inici ha de ser avui. No s’admet activació retroactiva ni futura.")
    if not result["summary"]["dimensions"]["allocation"]:
        blocks.append("Capacitat desconeguda o insuficient.")
    for p in plan.pools:
        if D(p.rate) < 0:
            warnings["negative:" + p.key] = p.key + " · Rendiment negatiu " + p.rate + "%"
    for issue in result["issues"]:
        kind = issue["type"]
        label = issue["explanation"] + " " + issue["date"]
        if kind in (
            "stale",
            "future_observation",
            "unmapped",
            "missing_capacity",
            "deficit",
            "capacity",
            "transfer",
        ):
            if kind not in {k.split(" · ")[0] for k in blocks}:
                blocks.append(kind + " · " + label)
        else:
            warnings.setdefault(kind, label)
    return blocks, warnings


def enrich(plan, result):
    """Expand the existing ledger, reconciling per-pool growth to the engine total."""
    flows = {f.key: f for f in plan.flows}
    events = {}
    for e in result["events"]:
        f = flows[e["key"]]
        e.update(source=f.source, destination=f.destination)
        events.setdefault(e["day"], []).append(e)
    previous = result["trajectory"][0]["pools"]
    for i, r in enumerate(result["trajectory"]):
        day = r["day"]
        details = {
            k: dict(
                opening=v,
                contributions=D(0),
                additions=D(0),
                transfers=D(0),
                withdrawals=D(0),
                requested=D(0),
                closing=r["pools"][k],
            )
            for k, v in previous.items()
        }
        if i:
            for f in plan.flows:
                if f.kind == "payment" and f.day <= day and (not f.end or f.end >= day):
                    details[f.destination]["contributions"] += D(f.amount)
        for e in events.get(day, []):
            amount = e["executed"]
            if e["kind"] == "transfer":
                details[e["source"]]["transfers"] -= amount
                details[e["destination"]]["transfers"] += amount
            elif e["kind"] == "addition":
                details[e["destination"]]["additions"] += amount
            else:
                details[e["source"]]["withdrawals"] += amount
                details[e["source"]]["requested"] += e["requested"]
        for p in details.values():
            p["growth"] = (
                p["closing"]
                - p["opening"]
                - p["contributions"]
                - p["additions"]
                - p["transfers"]
                + p["withdrawals"]
            )
        require(sum(p["growth"] for p in details.values()) == r["growth"], "Desquadre de fons.")
        r["details"] = details
        net = r["capacity"] - r["contributions"] if r["capacity"] is not None else None
        r.update(
            unallocated=max(0, net) if net is not None else None,
            deficit=max(0, -net) if net is not None else None,
        )
        previous = r["pools"]


def freeze(item, today):
    plan = Plan.model_validate(item["plan"])
    result = project(plan, item["id"], item["revision"])
    require(json.loads(encode(result["summary"])) == item["summary"], "Versió o càlcul incompatible.")
    blocks, warnings = eligible(plan, result, today)
    with localcontext(CONTEXT):
        enrich(plan, result)
    data = dict(
        version=VERSION,
        plan=plan.model_dump(),
        name=item["name"],
        description=item["description"],
        calculated=item["calculated_at"],
        effective=str(today),
        cutoff=str(today),
        result=result,
        output=digest(result),
        blocks=blocks,
        warnings=warnings,
        statement=CONSENT,
    )
    require(len(encode(data).encode()) <= MAX_BYTES, "Base massa gran.")
    return json.loads(encode(data))


def integrity(content, expected):
    require(
        digest(content) == expected and digest(content["result"]) == content["output"],
        "Integritat de la base no vàlida.",
    )


def compatible(content):
    summary = content["result"]["summary"]
    return summary["engine"] == ENGINE and summary["policy"] == POLICY and content["version"] == VERSION

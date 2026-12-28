"""Pure plan projection. No transport or storage dependencies."""

from collections import defaultdict
from datetime import date
from decimal import Decimal as D, localcontext
import hashlib
import json
from typing import Literal

from pydantic import Field

from projection_engine import CENT, CONTEXT, end_of_month, growth_factor, price_months
from planning import Context, Money, Name
from simulation_contract import Snapshot, Strict

POLICY = "coordinated-eom/1"
ENGINE = "partitions/1"
ZERO = D("0.00")


class Target(Strict):
    goal: Snapshot
    behavior: Literal["accumulate", "reserve", "spend"]
    amount: Money
    deadline: str
    since: str = ""
    inflation: str = ""
    reference: str = ""
    template: str = ""


class Partition(Strict):
    key: Name
    resource: str
    goal: str = ""
    opening: Money
    rate: str


class Flow(Strict):
    key: Name
    kind: Literal["payment", "capacity", "addition", "transfer", "withdrawal"]
    day: str
    end: str = ""
    amount: Money
    source: str = ""
    destination: str = ""
    inflation: str = ""
    reference: str = ""
    provenance: Name = "manual"


class Plan(Strict):
    version: Literal[1] = 1
    context_id: str
    revision: int = Field(ge=1)
    context: Context
    start: str
    months: int = Field(ge=1, le=600)
    targets: list[Target] = Field(min_length=1, max_length=5)
    pools: list[Partition] = Field(min_length=1, max_length=12)
    flows: list[Flow] = Field(default_factory=list, max_length=32)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def day(raw):
    d = date.fromisoformat(raw)
    require(str(d) == raw, "Data no vàlida.")
    return d


def rate(raw):
    import re

    require(re.fullmatch(r"-?\d{1,3}(?:\.\d{1,6})?", raw) and -50 <= D(raw) <= 100, "Taxa entre −50% i 100%.")
    return D(raw) / 100


def fingerprint(plan):
    data = plan.model_dump()
    for group in ("targets", "pools", "flows"):
        data[group].sort(key=lambda x: x["key"] if "key" in x else x["goal"]["financial_goal_id"])
        for item in data[group]:
            for key in ("amount", "opening", "rate", "inflation"):
                if item.get(key):
                    item[key] = format(D(item[key]).normalize(), "f")
    raw = json.dumps([ENGINE, POLICY, data], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def total(values):
    return sum(values, ZERO)


def normalize(plan):
    start = day(plan.start)
    require(start.year <= 9948, "Data inicial fora de rang.")
    stop = end_of_month(start, plan.months)
    targets = {t.goal.financial_goal_id: t for t in plan.targets}
    pools = {p.key: p for p in plan.pools}
    require(len(targets) == len(plan.targets) and len(pools) == len(plan.pools), "Objectiu o fons duplicat.")
    require(len({e.key for e in plan.flows}) == len(plan.flows), "Moviment duplicat.")
    limits = {l.resource.key: l for l in plan.context.limits}
    accounts = [l.resource.account for l in limits.values() if l.resource.account]
    require(
        len(set(accounts)) == len(accounts)
        and all(not set(l.resource.related) & limits.keys() for l in limits.values()),
        "Solapament de recursos.",
    )
    for p in pools.values():
        require(
            p.resource in limits and (not p.goal or p.goal in targets),
            "Revisa el recurs i l’objectiu del fons.",
        )
        rate(p.rate)
    for t in targets.values():
        g = t.goal
        require(
            g.status == "active"
            and g.goal_type in ("project", "investment_value", "cash_value")
            and g.comparison_operator == "gte"
            and g.target_currency in (None, plan.context.currency),
            "Objectiu incompatible.",
        )
        require(D(t.amount) > 0 and start <= day(t.deadline) <= stop, "Fita o termini fora del pla.")
        require(
            not t.since or t.behavior == "reserve" and start <= day(t.since) <= day(t.deadline),
            "Període de reserva no vàlid.",
        )
    for x in [*targets.values(), *plan.flows]:
        require(bool(x.inflation) == bool(x.reference), "Indica inflació i data de referència juntes.")
        if x.inflation:
            rate(x.inflation)
            require(
                day(x.reference) <= start and price_months(day(x.reference), start) <= 600,
                "Data de preus no vàlida.",
            )
    events = defaultdict(list)
    schedules = []
    overrides = []
    external = set(limits) | set(accounts) | set(pools)
    recurring = set()
    for f in sorted(plan.flows, key=lambda e: e.key):
        if f.kind == "addition":
            origin = f.key if f.provenance == "manual" else f.provenance
            require(origin not in external, "Capital extern repetit.")
            external.add(origin)
        when = day(f.day)
        require(
            start <= when <= stop and (when > start or f.kind in ("payment", "capacity")),
            "Moviment fora del pla.",
        )
        require(not f.inflation or f.kind == "withdrawal", "Només es pot indexar una despesa.")
        require(
            (f.source in pools if f.kind in ("withdrawal", "transfer") else not f.source)
            and (
                f.destination in pools if f.kind in ("addition", "transfer", "payment") else not f.destination
            ),
            "Origen o destí no vàlid.",
        )
        if f.source:
            require(f.source != f.destination, "Transferència al mateix fons.")
            owner = pools[f.source].goal
            require(
                not owner or targets[owner].behavior != "reserve",
                "La reserva no es pot retirar ni transferir.",
            )
        if f.kind in ("payment", "capacity"):
            last = day(f.end) if f.end else stop
            first = end_of_month(when, int(when == start == end_of_month(start)))
            require(first <= last <= stop, "El període no inclou cap final de mes vàlid.")
            if f.kind == "capacity":
                require(
                    not any(first <= b and a <= last for a, b, _ in overrides), "Capacitats superposades."
                )
                overrides.append((first, last, D(f.amount)))
            else:
                signature = (first, last, f.destination, D(f.amount), f.provenance)
                require(signature not in recurring, "Aportació repetida.")
                recurring.add(signature)
                schedules.append((first, last, f))
        else:
            require(not f.end and D(f.amount) > 0, "Moviment puntual no vàlid.")
            events[end_of_month(when)].append(f)
    return start, stop, targets, pools, limits, events, schedules, overrides


def project(plan, identity=None, revision=None, *, continuation=None):
    with localcontext(CONTEXT) as ctx:
        start, stop, targets, pools, limits, events, schedules, overrides = normalize(plan)
        factors = {}

        def factor(r, m):
            if (r, m) not in factors:
                factors[r, m] = growth_factor(ctx, r, m)
            return factors[r, m]

        def adjusted(x, d):
            value = D(x.amount)
            if x.inflation:
                value *= factor(rate(x.inflation), price_months(day(x.reference), d))
            return value.quantize(CENT)

        issues = []

        def issue(kind, d, key, message, amount=None, dimension="outcomes"):
            issues.append(
                dict(
                    type=kind,
                    date=str(d),
                    key=key,
                    amount=amount,
                    dimension=dimension,
                    severity="warning" if dimension == "quality" else "error",
                    explanation=message,
                )
            )

        free = {}
        for k, l in limits.items():
            require(
                l.liquidity in ("cash", "liquid") and l.maximum() is not None and D(l.amount) <= l.maximum(),
                "Límit no disponible.",
            )
            problem = l.issue(plan.context.currency, start)
            require(problem in (None, "manual_unverified", "stale"), "Recurs no elegible.")
            if problem:
                issue(problem, start, k, "Observació antiga o manual.", dimension="quality")
            if l.resource.effective and day(l.resource.effective) > start:
                issue("future_observation", start, k, "Valoració posterior a l’inici.", dimension="quality")
            free[k] = D(l.amount) - total(D(p.opening) for p in pools.values() if p.resource == k)
            require(free[k] >= 0, "El capital inicial supera el límit del recurs " + l.resource.name)
        balances = {k: D(p.opening) for k, p in pools.items()}
        if continuation is not None:
            cutoff, actual = continuation
            require(start <= cutoff < stop and cutoff == end_of_month(cutoff), "Tall no vàlid.")
            require(actual.keys() == pools.keys() and all(v >= 0 and v == v.quantize(CENT) for v in actual.values()), "Saldos incomplets.")
            start = cutoff
            balances = actual.copy()
            free = {}
        rates = {k: rate(p.rate) for k, p in pools.items()}
        cap = plan.context.capacity
        net, available = cap.totals() if cap else (None, None)
        if cap and cap.reference and cap.reference.warnings:
            issue("reference", start, "capacity", cap.reference.warnings, dimension="quality")
        outcomes = {
            k: dict(
                name=t.goal.name,
                behavior=t.behavior,
                target=t.amount,
                deadline=t.deadline,
                first=None,
                lowest=None,
                breaches=0,
                first_breach=None,
                scheduled=ZERO,
                executed=ZERO,
                unfunded=ZERO,
                first_shortfall=None,
                shortfall=ZERO,
            )
            for k, t in targets.items()
        }
        members = {k: [i for i, p in pools.items() if p.goal == k] for k in targets}

        def capital(k):
            return total(balances[i] for i in members[k])

        for k, keys in members.items():
            if not keys:
                issue("unmapped", start, k, "Objectiu sense fons.", dimension="quality")

        def evaluate(d, before):
            for k, t in targets.items():
                deadline = start if day(t.deadline) == start else end_of_month(day(t.deadline))
                if d > deadline:
                    continue
                out = outcomes[k]
                value = before[k] if t.behavior == "spend" else capital(k)
                need = adjusted(t, d)
                if value >= need and not out["first"]:
                    out["first"] = str(d)
                if t.behavior == "reserve" and d >= day(t.since or plan.start):
                    out["lowest"] = min(value, out["lowest"]) if out["lowest"] is not None else value
                    if value < need:
                        out["first_breach"] = out["first_breach"] or str(d)
                        out["breaches"] += 1
                        out["shortfall"] = max(out["shortfall"], need - value)
                        issue("breach", d, k, "Reserva insuficient.", need - value)
                if d == deadline:
                    out.update(
                        adjusted=need,
                        capital=value,
                        remaining=capital(k),
                        surplus=max(ZERO, value - need),
                        coverage=value / need if need else None,
                        at_deadline=value >= need,
                    )
                    if t.behavior == "accumulate":
                        out["shortfall"] = max(ZERO, need - value)
                        if value < need:
                            issue("target", d, k, "Fita no coberta.", need - value)

        evaluate(start, {k: capital(k) for k in targets})
        opening = total(balances.values())
        trajectory = [
            dict(
                day=str(start),
                opening=opening,
                closing=opening,
                pools=balances.copy(),
                growth=ZERO,
                contributions=ZERO,
                capacity=None,
                requested=ZERO,
                withdrawals=ZERO,
                additions=ZERO,
                transfers=ZERO,
            )
        ]
        ledger = []
        cursor = start
        while cursor < stop:
            d = end_of_month(cursor, int(cursor == end_of_month(cursor)))
            elapsed = D((d - cursor).days) / d.day
            initial = total(balances.values())
            for k in balances:
                balances[k] = (balances[k] * factor(rates[k], elapsed)).quantize(CENT)
            growth = total(balances.values()) - initial
            capacity = (
                available if cap and cap.start <= str(d) and (not cap.end or str(d) <= cap.end) else None
            )
            override = next((v for a, b, v in overrides if a <= d <= b), None)
            if override is not None:
                capacity = override
            elif capacity is not None and net < 0:
                issue("deficit", d, "capacity", "Dèficit de base.", -net, "allocation")
            paid = ZERO
            for a, b, f in schedules:
                if a <= d <= b:
                    balances[f.destination] += D(f.amount)
                    paid += D(f.amount)
            if capacity is None:
                issue("missing_capacity", d, "capacity", "Capacitat desconeguda.", dimension="quality")
            elif paid > capacity:
                issue(
                    "capacity",
                    d,
                    "capacity",
                    "Aportacions superiors a la capacitat.",
                    paid - capacity,
                    "allocation",
                )
            additions = transfers = requested = withdrawals = ZERO
            for kind in ("addition", "transfer", "withdrawal"):
                if kind == "withdrawal":
                    before = {k: capital(k) for k in targets}
                for f in events.get(d, ()):
                    if f.kind != kind:
                        continue
                    want = adjusted(f, d)
                    executed = min(balances[f.source], want) if f.source else want
                    gap = want - executed
                    if f.source:
                        balances[f.source] -= executed
                    if f.destination:
                        balances[f.destination] += executed
                    if gap:
                        issue(kind, d, f.key, "Saldo insuficient.", gap)
                    if kind == "addition":
                        additions += executed
                    elif kind == "transfer":
                        transfers += executed
                    else:
                        requested += want
                        withdrawals += executed
                        g = pools[f.source].goal
                        if g and targets[g].behavior == "spend":
                            require(f.day <= targets[g].deadline, "Despesa posterior al termini.")
                            out = outcomes[g]
                            out["scheduled"] += want
                            out["executed"] += executed
                            out["unfunded"] += gap
                            if gap:
                                out["first_shortfall"] = out["first_shortfall"] or str(d)
                    ledger.append(
                        dict(
                            key=f.key,
                            kind=kind,
                            original=f.day,
                            day=str(d),
                            requested=want,
                            executed=executed,
                            unfunded=gap,
                            remaining=balances.get(f.source),
                        )
                    )
            closing = total(balances.values())
            if min(balances.values()) < 0 or initial + growth + paid + additions - withdrawals != closing:
                raise ArithmeticError("Conservation failure")
            evaluate(d, before)
            trajectory.append(
                dict(
                    day=str(d),
                    opening=initial,
                    closing=closing,
                    growth=growth,
                    contributions=paid,
                    capacity=capacity,
                    requested=requested,
                    withdrawals=withdrawals,
                    additions=additions,
                    transfers=transfers,
                    pools=balances.copy(),
                )
            )
            cursor = d
        for k, t in targets.items():
            out = outcomes[k]
            if continuation is not None and (day(t.deadline) <= start or (t.behavior == "spend" and not out["scheduled"])):
                del outcomes[k]
                continue
            if t.behavior == "spend":
                require(out["scheduled"] > 0, "Afegeix la despesa prevista per a " + t.goal.name)
                out["shortfall"] = out["unfunded"]
                out["funding"] = "full" if not out["unfunded"] else "partial" if out["executed"] else "none"
            out["funded"] = not out["shortfall"] and bool(members[k])
        dimensions = {
            x: not any(i["dimension"] == x for i in issues) for x in ("allocation", "outcomes", "quality")
        }
        dimensions["allocation"] &= not any(i["type"] == "missing_capacity" for i in issues)
        dimensions["outcomes"] &= all(o["funded"] for o in outcomes.values())
        summary = dict(
            engine=ENGINE,
            policy=POLICY,
            fingerprint=fingerprint(plan),
            start=str(start),
            end=str(stop),
            opening=opening,
            closing=trajectory[-1]["closing"],
            capacity=trajectory[1]["capacity"],
            requested=total(r["requested"] for r in trajectory),
            withdrawals=total(r["withdrawals"] for r in trajectory),
            goals=outcomes,
            dimensions=dimensions,
            free=free,
            issue_count=len(issues),
        )
        if continuation is not None:
            summary["policy"] = "continuation-eom/1"
            raw = json.dumps([summary["policy"], fingerprint(plan), str(start), actual], sort_keys=True, default=str)
            summary["fingerprint"] = hashlib.sha256(raw.encode()).hexdigest()
        return dict(
            id=identity,
            revision=revision,
            summary=summary,
            trajectory=trajectory,
            events=ledger,
            issues=issues,
        )

"""Planning assumptions only. All calculations are pure over dated observations."""

from collections import Counter
from datetime import date
from decimal import Decimal as D, ROUND_DOWN
from typing import Annotated, Literal

from pydantic import Field, model_validator

from simulation_contract import Strict

Money = Annotated[str, Field(pattern=r"^[0-9]{1,18}(\.[0-9]{1,2})?$")]
Code = Literal["EUR", "USD", "GBP", "CHF"]
Name = Annotated[str, Field(min_length=1, max_length=64)]
ZERO = D(0)


class Resource(Strict):
    key: str
    name: str
    account: str | None = None
    kind: str
    currency: str | None
    value: Money | None = None
    effective: str | None = None
    provenance: str
    quality: str
    related: list[str] = Field(default_factory=list, max_length=32)

    def issue(self, currency, today):
        if self.currency != currency:
            return "currency"
        if self.quality != "observed":
            return self.quality
        if self.value is None or not self.effective:
            return "missing"
        if not 0 <= (today - date.fromisoformat(self.effective)).days <= 7:
            return "stale"
        return None


def resolve(tables, observe):
    """Use asset identity and retain both directions of every cash link."""
    assets = tables["assets"]
    banks = tables["bank_accounts"]
    investments = tables["investment_accounts"]
    links = {}
    accounts = banks + investments
    ids = Counter(r["asset_id"] for r in accounts)
    bank_ids = Counter(r["bank_account_id"] for r in banks)
    ibans = Counter("".join(r["iban"].split()).upper() for r in banks)
    inv_ids = Counter(r["investment_account_id"] for r in investments)
    for inv in investments:
        cash = [inv.get("cash_account_asset_id")]
        cash.extend(
            r.get("settlement_account_asset_id")
            for r in tables["brokerage_investment_accounts"]
            if r["investment_account_id"] == inv["investment_account_id"]
        )
        for other in filter(None, cash):
            here = inv["asset_id"]
            links.setdefault(here, set()).add(other)
            links.setdefault(other, set()).add(here)
    if len(assets) > 32 or len({a["asset_id"] for a in assets}) != len(assets):
        raise ValueError("Catàleg massa gran o identificadors duplicats.")
    result = []
    for a in assets:
        key = a["asset_id"]
        kind = a["asset_type"]
        account = next((x for x in accounts if x["asset_id"] == key), {})
        bank = account.get("bank_account_id")
        inv = account.get("investment_account_id")
        quality = "unsupported"
        detail = dict(provenance="assets")
        if (
            key in links
            or ids[key] > 1
            or (bank and (bank_ids[bank] > 1 or ibans["".join(account["iban"].split()).upper()] > 1))
            or (inv and inv_ids[inv] > 1)
        ):
            quality = "ambiguous_resource_overlap"
        elif a["status"] != "active" or not a.get("currency"):
            quality = "inactive_or_missing_currency"
        elif inv and account.get("investment_account_type") != "managed":
            quality = "composition_unknown"
        elif (bank and kind in ("bank_account", "cash_account")) or (inv and kind == "investment_account"):
            data = observe(key, a["currency"])
            evidence = data["evidence"]
            if evidence and evidence["identifier"] == (bank or inv):
                quality = "observed"
                detail = dict(
                    value=evidence["original"],
                    effective=evidence["effective"],
                    provenance=evidence["method"] + "@" + evidence["revision"],
                )
            else:
                quality = "missing_or_incompatible"
                detail = dict(provenance=data["notes"][0])
        result.append(
            Resource(
                key=key,
                name=a.get("alias") or kind,
                account=bank or inv,
                kind=kind,
                currency=a.get("currency"),
                quality=quality,
                related=sorted(links.get(key, ())),
                **detail,
            )
        )
    return result


class Limit(Strict):
    resource: Resource
    ownership: Money | None
    liquidity: Literal["cash", "liquid", "restricted", "illiquid", "unknown"]
    protected: Money
    amount: Money
    confirmed: str

    @model_validator(mode="after")
    def check(self):
        if self.ownership is not None and D(self.ownership) > 100:
            raise ValueError("Participació fora de 0–100%.")
        if not self.confirmed:
            raise ValueError("Falta confirmació.")
        return self

    def maximum(self):
        if self.ownership is None or self.resource.value is None:
            return None
        attributable = (D(self.resource.value) * D(self.ownership) / 100).quantize(
            D(".01"), rounding=ROUND_DOWN
        )
        return max(ZERO, attributable - D(self.protected))

    def issue(self, currency, today):
        problem = self.resource.issue(currency, today)
        if problem and problem != "manual_unverified":
            return problem
        if self.ownership is None:
            return "unknown_ownership"
        if self.liquidity not in ("cash", "liquid"):
            return "restricted_or_unknown"
        if self.maximum() is None or D(self.amount) > self.maximum():
            return "above_limit"
        return problem


def manual(name, amount, currency, today):
    if not name.strip():
        raise ValueError("Falta el nom.")
    return Resource(
        key="manual/" + name.strip().casefold(),
        name=name,
        kind="manual",
        value=amount,
        currency=currency,
        effective=str(today),
        provenance="manual",
        quality="manual_unverified",
    )


def period(start, end):
    first = date.fromisoformat(start)
    if first.isoformat() != start or (
        end and (date.fromisoformat(end) < first or date.fromisoformat(end).isoformat() != end)
    ):
        raise ValueError("Període no vàlid.")


class Commitment(Strict):
    name: Name
    amount: Money
    inclusion: Literal["included", "additional", "unknown"]


class Reference(Strict):
    source: Literal["budget_reference", "historical_surplus_reference"]
    period: str
    original: str = Field(pattern=r"^-?[0-9]{1,18}(\.[0-9]{1,2})?$")
    revision: str
    identifier: str
    currency: Code
    method: str
    warnings: str
    retrieved: str
    effective: str | None = None


class Capacity(Strict):
    start: str
    end: str = ""
    timing: Literal["month_end"] = "month_end"
    surplus: str = Field(pattern=r"^-?[0-9]{1,18}(\.[0-9]{1,2})?$")
    margin: Money
    commitments: list[Commitment] = Field(default_factory=list, max_length=8)
    reference: Reference | None = None
    confirmed: Name

    @model_validator(mode="after")
    def check(self):
        period(self.start, self.end)
        names = {c.name.strip().casefold() for c in self.commitments}
        if "" in names or len(names) != len(self.commitments):
            raise ValueError("Compromís buit o duplicat.")
        return self

    def totals(self):
        if any(c.inclusion == "unknown" for c in self.commitments):
            return None, None
        net = (
            D(self.surplus)
            - D(self.margin)
            - sum(D(c.amount) for c in self.commitments if c.inclusion == "additional")
        )
        return net, max(ZERO, net)


class Context(Strict):
    version: Literal[1] = 1
    currency: Code
    limits: list[Limit] = Field(default_factory=list, max_length=12)
    capacity: Capacity | None = None

    @model_validator(mode="after")
    def check(self):
        if len({r.resource.key for r in self.limits}) != len(self.limits):
            raise ValueError("Recurs repetit.")
        if self.capacity and self.capacity.reference and self.capacity.reference.currency != self.currency:
            raise ValueError("Divises incompatibles.")
        return self


class Proposal(Strict):
    simulation: str
    goal: str
    name: str
    currency: Code
    opening: Money
    mapping: dict[str, Money] = Field(default_factory=dict, max_length=12)
    monthly: Money
    start: str
    end: str

    @model_validator(mode="after")
    def check(self):
        period(self.start, self.end)
        if not self.end or sum(map(D, self.mapping.values())) > D(self.opening):
            raise ValueError("Revisa el termini i el capital assignat.")
        return self


def validate(context, proposals, today):
    """Inclusive dates. Capital is consumed once and never recycled between goals."""
    from projection_engine import end_of_month

    if not 1 <= len(proposals) <= 5 or len({p.goal for p in proposals}) != len(proposals):
        raise ValueError("Tria d’una a cinc simulacions, només una alternativa per objectiu.")
    limits = {l.resource.key: l for l in context.limits}
    issues = {}
    for k, l in limits.items():
        issue = l.issue(context.currency, today)
        if set(l.resource.related) & limits.keys():
            issue = "ambiguous_resource_overlap"
        if issue:
            issues[k] = issue
    accounts = [l.resource.account for l in limits.values() if l.resource.account]
    if len(set(accounts)) != len(accounts):
        issues["accounts"] = "ambiguous_resource_overlap"
    resources = {}
    missing = {}
    proposed = sum((D(p.opening) for p in proposals), ZERO)
    for p in proposals:
        if p.currency != context.currency or p.mapping.keys() - limits.keys():
            issues[p.goal] = "incompatible"
        gap = D(p.opening) - sum(map(D, p.mapping.values()))
        if gap:
            missing[p.goal] = gap
    for k, l in limits.items():
        used = sum((D(p.mapping.get(k, "0")) for p in proposals), ZERO)
        left = D(l.amount) - used
        resources[k] = dict(used=used, remaining=left, excess=max(ZERO, -left))
    excess = sum((r["excess"] for r in resources.values()), ZERO)
    capital = (
        None
        if any(k in issues for k in [*limits, "accounts"])
        else sum((D(l.amount) for l in limits.values()), ZERO)
    )
    cap = context.capacity
    net, available = cap.totals() if cap else (None, None)
    if available is None:
        issues["capacity"] = "unknown" if cap else "missing_capacity"
    events = {}

    def interval(start, end, value):
        first = end_of_month(date.fromisoformat(start))
        last = date.fromisoformat(end) if end else date.max
        if first > last:
            if value:
                issues["period"] = "no_month_end"
            return
        events[first] = events.get(first, ZERO) + value
        if last < date.max:
            after = end_of_month(last, int(end_of_month(last) == last))
            events[after] = events.get(after, ZERO) - value

    for p in proposals:
        interval(p.start, p.end, D(p.monthly))
    if cap:
        interval(cap.start, cap.end, ZERO)
    periods = []
    used = ZERO
    for day, delta in sorted(events.items()):
        used += delta
        covered = cap and cap.start <= str(day) and (not cap.end or str(day) <= cap.end)
        if used and not covered:
            issues["period"] = "capacity_outside_period"
        left = available - used if covered and available is not None else None
        periods.append(
            dict(
                month=str(day),
                proposed=used,
                remaining=left,
                deficit=max(ZERO, -left) if left is not None else None,
            )
        )
    deficit = max((x["deficit"] for x in periods if x["deficit"] is not None), default=None)
    status = "within_confirmed_limits"
    if net is not None and net < 0:
        issues["net"] = "underlying_deficit"
    if missing or issues:
        status = "incomplete_information"
    if excess or deficit:
        status = "overallocated"
    if "ambiguous_resource_overlap" in issues.values():
        status = "ambiguous_resource_overlap"
    if {"incompatible", "currency", "unsupported", "composition_unknown"} & set(issues.values()):
        resources = {}
        status = "unsupported_configuration"
        capital = proposed = excess = None
        periods = []
        deficit = None
    return dict(
        status=status,
        issues=issues,
        resources=resources,
        capital=capital,
        proposed=proposed,
        remaining=capital - proposed if capital is not None else None,
        excess=excess,
        unmapped=missing,
        net=net,
        capacity=available,
        periods=periods,
        deficit=deficit,
    )

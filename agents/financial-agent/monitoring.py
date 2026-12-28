"""Pure unchanged-strategy continuation over verified frozen expectations."""

from collections import defaultdict
from datetime import date
from decimal import Decimal as D, localcontext
from approval import digest, compatible
from coordinated import Plan, project, ZERO, CONTEXT, require
from observations import reconcile


def forecast(c, state):
    p = c["plan"]
    cutoff = state["day"]
    done = defaultdict(lambda: ZERO)
    for f in state["flows"].values():
        for part in f["parts"]:
            if part["event"]:
                done[part["event"]] += D(part["amount"])
    events = []
    warnings = []
    blocked = False
    for event in c["result"]["events"]:
        key = event["key"]
        paid = done[key]
        due = D(event["requested"])
        future = event["day"] > cutoff
        status = "completed" if paid >= due else "partial" if paid else "future" if future else "unknown"
        if future and paid:
            blocked = True
            warnings.append(key + " · execució anticipada")
        if not future and status != "completed":
            warnings.append(key + " · " + status + " · no es repeteix")
        events.append(
            dict(
                key=key,
                date=event["day"],
                kind=event["kind"],
                planned=due,
                confirmed=paid or None,
                status=status,
            )
        )
    if not compatible(c) or cutoff >= c["result"]["summary"]["end"]:
        warnings.append("Motor incompatible o horitzó exhaurit.")
        blocked = True
    if len(state["pools"]) != len(p["pools"]) or any(
        o["unassigned"] != 0 for o in state["resources"].values()
    ):
        blocked = True
        warnings.append("Cal atribuir explícitament tot el capital comparable.")
    result = dict(events=events, warnings=warnings, projection=None)
    if not blocked:
        projection = project(
            Plan.model_validate(p), continuation=(date.fromisoformat(cutoff), state["pools"])
        )
        result.update(
            projection=projection,
            input=digest([state["fingerprint"], projection["summary"]["fingerprint"]]),
            output=digest(projection),
        )
    return result


def delta(actual, expected):
    return None if actual is None else actual - expected


def capital(resources):
    comparable = [o for o in resources.values() if o["available"] is not None]
    expected = sum((o["expected"] for o in comparable), ZERO)
    actual = sum((o["available"] for o in comparable), ZERO) if comparable else None
    diff = delta(actual, expected)
    return dict(
        count=len(comparable),
        total=len(resources),
        subset_expected=expected if comparable else None,
        subset_actual=actual,
        difference=diff,
        percent=(100 * diff / expected).quantize(D(".01")) if expected and diff is not None else None,
        actual=actual if len(comparable) == len(resources) else None,
    )


def attribute(diff, components):
    return {**components, "residual": diff - sum(components.values(), ZERO)}


def analyze(c, evidence, choices):
    with localcontext(CONTEXT):
        state = reconcile(c["plan"], evidence, choices)
        future = forecast(c, state)
        return deviations(c, state, future)


def deviations(c, state, future):
    p = c["plan"]
    cutoff = state["day"]
    trajectory = c["result"]["trajectory"]
    closes = [r for r in trajectory if r["day"] <= cutoff]
    require(closes[-1]["day"] == cutoff, "Data no comparable.")
    current = closes[-1]
    expected = current["pools"]
    for k, item in state["resources"].items():
        item["expected"] = sum(D(expected[x["key"]]) for x in p["pools"] if x["resource"] == k)
        item["difference"] = delta(item["available"], item["expected"])
    overview = capital(state["resources"])
    overview["expected"] = D(current["closing"])
    poolmap = {x["key"]: x for x in p["pools"]}
    spend = {t["goal"]["financial_goal_id"] for t in p["targets"] if t["behavior"] == "spend"}
    spending = {
        x["key"] for x in p["flows"] if x["kind"] == "withdrawal" and poolmap[x["source"]]["goal"] in spend
    }
    monthly = defaultdict(lambda: defaultdict(lambda: ZERO))
    for f in state["flows"].values():
        for part in f["parts"]:
            monthly[f["day"][:7]][part["kind"]] += D(part["amount"])
    planned = defaultdict(lambda: defaultdict(lambda: ZERO))
    executed = defaultdict(lambda: ZERO)
    for r in closes[1:]:
        bucket = planned[r["day"][:7]]
        bucket["payment"] += D(r["contributions"])
        bucket["addition"] += D(r["additions"])
    for event in c["result"]["events"]:
        if event["day"] <= cutoff and event["kind"] == "withdrawal":
            kind = "expense" if event["key"] in spending else "withdrawal"
            planned[event["day"][:7]][kind] += D(event["requested"])
            executed[kind] += D(event["executed"])
    complete = state["complete"]

    def totals(start, kind):
        baseline = sum((x[kind] for month, x in planned.items() if month >= start), ZERO)
        confirmed = sum((x[kind] for month, x in monthly.items() if month >= start), ZERO)
        actual = confirmed if confirmed or complete else None
        return dict(
            planned=baseline, confirmed=actual, difference=delta(actual, baseline) if complete else None
        )

    flows = {
        span: {
            kind: totals(start, kind)
            for kind in ("payment", "addition", "expense", "withdrawal", "fee", "tax", "refund")
        }
        for span, start in [("month", cutoff[:7]), ("year", cutoff[:4]), ("all", "")]
    }
    # Report only exact observations. A point cannot fill an adjacent month.
    history=[]
    running=ZERO
    for row in closes:
        when=row["day"]
        m=when[:7]
        observed={}
        for k,r in state["resources"].items():
            mark=r.get("marks",{}).get(when)
            if mark and not r.get("scope") and r["status"]!="portion_required":
                from observations import comparable
                measured=comparable(p,dict(r,status="exact",date=when,value=mark["balance"],available=None),when)
                if measured["available"] is not None:observed[k]=measured["available"]
        all_observed=sum(observed.values(),ZERO) if len(observed)==len(state["resources"]) else None
        if when==cutoff:all_observed=overview["actual"]
        planned_amount=D(row["contributions"])
        paid=monthly[m]["payment"] if when!=p["start"] else ZERO
        running+=paid-planned_amount
        history.append(dict(day=when,expected=row["closing"],actual=all_observed,planned=planned_amount,
            confirmed=paid if paid or complete else None,cumulative=running if complete else None))
    impacts = {}
    if overview["actual"] is not None:
        if complete:
            for kind, v in flows["all"].items():
                impacts[kind] = (
                    executed[kind] - v["confirmed"]
                    if kind in ("expense", "withdrawal")
                    else -v["difference"]
                    if kind in ("fee", "tax")
                    else v["difference"]
                )
        impacts = attribute(overview["difference"], impacts)
    movement_residual=None
    if complete and history[0]["actual"] is not None and overview["actual"] is not None:
        movement_residual=unexplained(history[0]["actual"],overview["actual"],{k:v["confirmed"] for k,v in flows["all"].items()})
    projection = future["projection"]
    goals = []
    for t in p["targets"]:
        uid = t["goal"]["financial_goal_id"]
        keys = [k for k, x in poolmap.items() if x["goal"] == uid]
        observed = (
            sum(state["pools"][k] for k in keys) if keys and all(k in state["pools"] for k in keys) else None
        )
        base = sum(D(expected[k]) for k in keys)
        goal = projection["summary"]["goals"].get(uid, {}) if projection else {}
        breach = None
        if (
            observed is not None
            and t["behavior"] == "reserve"
            and (t["since"] or p["start"]) <= cutoff <= t["deadline"]
        ):
            from coordinated import growth_factor, price_months, day, rate, CENT

            threshold = D(t["amount"])
            if t["inflation"]:
                with localcontext(CONTEXT) as ctx:
                    threshold *= growth_factor(
                        ctx, rate(t["inflation"]), price_months(day(t["reference"]), day(cutoff))
                    )
            breach = observed < threshold.quantize(CENT)
        goals.append(
            dict(
                name=t["goal"]["name"],
                behavior=t["behavior"],
                target=t["amount"],
                deadline=t["deadline"],
                expected=base,
                actual=observed,
                difference=delta(observed, base),
                breach=breach,
                forecast=goal.get("capital"),
                shortfall=goal.get("shortfall"),
                first=goal.get("first"),
                breaches=goal.get("breaches"),
            )
        )
    series = []
    if projection:
        baseline = {r["day"]: D(r["closing"]) for r in trajectory}
        for r in projection["trajectory"]:
            value = baseline[r["day"]]
            series.append(
                dict(day=r["day"], baseline=value, forecast=r["closing"], difference=r["closing"] - value)
            )
        future["projection"] = projection["summary"]
    return dict(
        policy="deviations/1",
        currency=p["context"]["currency"],
        history=history,movement_residual=movement_residual,
        overview=overview,
        flows=flows,
        impacts=impacts,
        goals=goals,
        state=state,
        future=future,
        series=series,
    )


def unexplained(opening,closing,flows):
    net=sum(v if k in ("payment","addition","refund") else -v for k,v in flows.items())
    return closing-opening-net

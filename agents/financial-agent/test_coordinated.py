import json
import unittest
from coordinated import Plan, Partition, Target, Flow, project
from planning import Context, Capacity
from test_planning import limit
from simulation_contract import Snapshot


def target(key="goal", behavior="accumulate", amount="25000", deadline="2032-12-31", **extra):
    g = Snapshot(
        financial_goal_id=key,
        name=key,
        goal_type="project",
        target_value=amount,
        target_currency="EUR",
        target_date=deadline,
        comparison_operator="gte",
        status="active",
        updated_at="v1",
    )
    return Target(goal=g, behavior=behavior, amount=amount, deadline=deadline, **extra)


def pool(key, value, goal="goal", rate="0"):
    return Partition(key=key, opening=value, rate=rate, resource="a", goal=goal)


def flow(key, amount, source="", destination="", kind="withdrawal", day="2030-12-31", **extra):
    return Flow(key=key, kind=kind, day=day, source=source, destination=destination, amount=amount, **extra)


def plan(pools, flows=(), targets=None):
    return Plan(
        context_id="demo",
        revision=1,
        start="2029-12-31",
        months=36,
        context=Context(
            currency="EUR",
            limits=[limit(amount="100000")],
            capacity=Capacity(start="2030-01-01", surplus="1200", margin="0", confirmed="yes"),
        ),
        targets=targets or [target()],
        pools=pools,
        flows=list(flows),
    )


class Cases(unittest.TestCase):
    def test_consumption(self):
        for value, left, gap in [("100000", 75000, 0), ("20000", 0, 5000), ("25000", 0, 0)]:
            p = plan(
                [pool("A", value)],
                [flow("buy", "25000", "A")],
                [target(behavior="spend", deadline="2030-12-31")],
            )
            r = project(p)
            self.assertEqual(r["summary"]["closing"], left)
            self.assertEqual(r["events"][0]["unfunded"], gap)
            self.assertEqual(r["summary"]["goals"]["goal"]["funded"], not gap)

    def test_transfer(self):
        p = plan([pool("A", "60000"), pool("B", "40000", "")], [flow("move", "15000", "A", "B", "transfer")])
        r = project(p)["trajectory"][-1]
        self.assertEqual(r["pools"], dict(A=45000, B=55000))
        self.assertEqual(r["closing"], 100000)
        p.pools[1].opening = "40001"
        with self.assertRaises(ValueError):
            project(p)

    def test_capacity(self):
        p = plan(
            [pool("A", "0"), pool("B", "0", "")],
            [
                flow("car", "250", "", "A", "payment", "2030-01-01", end="2030-12-31"),
                flow("pension", "250", "", "B", "payment", "2031-01-01"),
            ],
        )
        r = project(p)
        self.assertEqual(r["trajectory"][-1]["pools"], dict(A=3000, B=6000))
        self.assertTrue(all(x["contributions"] == 250 for x in r["trajectory"][1:]))
        p.flows = [
            flow("payment", "1000", "", "B", "payment", "2030-01-01"),
            flow("reduce", "800", kind="capacity", day="2032-01-01"),
        ]
        issues = [x for x in project(p)["issues"] if x["type"] == "capacity"]
        self.assertEqual((len(issues), issues[0]["date"], issues[0]["amount"]), (12, "2032-01-31", 200))
        p.flows.append(flow("bad", "700", kind="capacity", day="2032-04-01"))
        with self.assertRaises(ValueError):
            project(p)

    def test_reserve(self):
        p = plan(
            [pool("A", "10000"), pool("B", "20000", "reserve")],
            [flow("car", "15000", "A")],
            [target(behavior="spend"), target("reserve", "reserve", "20000")],
        )
        r = project(p)
        self.assertEqual(r["events"][0]["unfunded"], 5000)
        self.assertEqual(r["summary"]["closing"], 20000)
        p.pools[1].rate = "-10"
        self.assertEqual(project(p)["summary"]["goals"]["reserve"]["breaches"], 36)
        p.flows.append(flow("bad", "1", "B"))
        with self.assertRaises(ValueError):
            project(p)

    def test_order_and_prices(self):
        p = plan(
            [pool("A", "0", rate="5"), pool("B", "0", "")],
            [
                flow("w", "100", "B", inflation="10", reference="2029-12-31"),
                flow("x", "110", "A", "B", "transfer"),
                flow("z", "110", "", "A", "addition"),
            ],
        )
        r = project(p)
        self.assertEqual(r["summary"]["closing"], 0)
        self.assertEqual(r["events"][-1]["executed"], 110)
        p.flows.reverse()
        self.assertEqual(r, project(p))
        p.flows = []
        p.pools[0].opening = "10000"
        p.targets[0].inflation = "5"
        p.targets[0].reference = "2029-12-31"
        r = project(p)
        self.assertAlmostEqual(float(r["trajectory"][12]["closing"]), 10500, delta=0.05)
        self.assertEqual(float(r["summary"]["goals"]["goal"]["adjusted"]), 28940.62)

    def test_quality_and_duplicates(self):
        p = plan([pool("A", "100")])
        p.context.capacity = None
        dims = project(p)["summary"]["dimensions"]
        self.assertFalse(dims["quality"] or dims["allocation"])
        for kind in ("payment", "addition"):
            p.flows = [
                flow(k, "100", destination="A", kind=kind, provenance="source") for k in ("first", "second")
            ]
            with self.assertRaises(ValueError):
                project(p)
        p.flows = []
        p.context.limits[0].ownership = None
        with self.assertRaises(ValueError):
            project(p)

    def test_multi_period_and_partial(self):
        p = plan(
            [pool("A", "15000")],
            [flow("first", "10000", "A"), flow("second", "12000", "A", day="2031-09-10")],
            [target(behavior="spend")],
        )
        r = project(p)
        out = r["summary"]["goals"]["goal"]
        self.assertEqual(
            (out["executed"], out["unfunded"], out["first_shortfall"]), (15000, 7000, "2031-09-30")
        )
        self.assertEqual(r["events"][1]["remaining"], 0)
        self.assertEqual(r["events"][1]["original"], "2031-09-10")
        self.assertEqual(r["summary"]["closing"], 0)

    def test_calendar_and_multiple_sources(self):
        p = plan([pool("A", "100"), pool("B", "100")])
        p.start = "2029-12-15"
        p.pools[0].rate = "10"
        p.pools[1].resource = "b"
        p.context.limits.append(limit(key="b", amount="100"))
        p.flows = [flow("extra", "10", destination="A", kind="payment", day=p.start, end="2029-12-31")]
        result = project(p)
        self.assertEqual(str(result["trajectory"][1]["closing"]), "210.41")
        self.assertEqual(result["summary"]["goals"]["goal"]["capital"], result["summary"]["closing"])
        self.assertEqual(result["summary"]["free"]["b"], 0)
        p.context.limits[1].resource.account = "banka"
        with self.assertRaises(ValueError):
            project(p)


class PlanWorkspace(unittest.TestCase):
    def test_refresh_and_history(self):
        import plan_workspace as ui
        from unittest.mock import patch

        p = plan([pool("A", "100")])
        d = p.model_dump()
        s = dict(plan=d, currency="EUR", name="Demo", revision=1)
        new = p.context.model_dump()
        new["capacity"]["surplus"] = "100"
        goal = p.targets[0].goal.model_dump()
        goal["target_value"] = "200"
        head = dict(items=[dict(id="demo", name="Context", revision=2, status="active")])
        with (
            patch.object(ui.pw, "request", side_effect=[head, dict(context=new)] * 2),
            patch.object(ui.gp, "lookup", return_value=[goal]),
        ):
            ui.sources({}, s)
            self.assertTrue(s["stale"])
            self.assertEqual(d, p.model_dump())
            ui.sources({}, s, True)
            self.assertEqual(d["revision"], 2)
            self.assertEqual(d["targets"][0]["amount"], "200")
            self.assertFalse(s["stale"])
        for view in ("goals", "coverage", "trajectory", "issues", "events", "capacity", "0"):
            ui.report(s, view)
        s["historical"] = True
        with self.assertRaises(ValueError):
            ui.dispatch(
                dict(
                    binding=json.dumps(s), period="action", confirmed=True, operation="plan_update", values={}
                ),
                None,
                ui.WRITE,
            )

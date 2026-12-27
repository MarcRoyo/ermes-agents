import json
import unittest
from datetime import date
from test_coordinated import plan, pool, flow
import approval as a


def fixture():
    p = plan([pool("A", "5000")])
    p.context.limits[0].resource.effective = p.start
    return p


def item(p):
    return dict(
        id="fixture",
        revision=7,
        name="Demo",
        description="",
        calculated_at=p.start,
        plan=p.model_dump(),
        summary=json.loads(a.encode(a.project(p)["summary"])),
    )


class Approval(unittest.TestCase):
    def test_shortfall(self):
        p = fixture()
        c = a.freeze(item(p), date.fromisoformat(p.start))
        self.assertFalse(c["blocks"])
        self.assertEqual(c["result"]["summary"]["goals"]["goal"]["shortfall"], "20000.00")
        offer = dict(content=a.digest(c), warnings=sorted(c["warnings"]), consent=a.VERSION)
        a.consent(c, offer)
        with self.assertRaises(ValueError):
            a.consent(c, dict(offer, warnings=[]))
        for key in ["plan", "result"]:
            changed = dict(c, **{key: {}})
            with self.assertRaises(ValueError):
                a.integrity(changed, offer["content"])

    def test_block(self):
        p = fixture()
        p.context.limits[0].amount = "25000"
        p.pools[0].opening = "30000"
        with self.assertRaises(ValueError):
            item(p)
        p.pools[0].opening = "10000"
        for year in (2028, 2030):
            self.assertTrue(a.freeze(item(p), date(year, 12, 31))["blocks"])
        p.context.limits[0].resource.effective = "2020-01-01"
        self.assertTrue(a.freeze(item(p), date.fromisoformat(p.start))["blocks"])
        p.flows = [flow("extra", "1500", destination="A", kind="payment")]
        self.assertFalse(a.project(p)["summary"]["dimensions"]["allocation"])

    def test_frozen(self):
        p = fixture()
        p.pools.append(pool("B", "0", ""))
        p.flows = [
            flow("move", "200", "A", "B", "transfer"),
            flow("cost", "120", "B"),
            flow("pay", "10", destination="B", kind="payment"),
        ]
        c = a.freeze(item(p), date.fromisoformat(p.start))
        b = c["result"]["trajectory"][12]["details"]["B"]
        self.assertEqual((b["transfers"], b["withdrawals"], b["contributions"]), ("200.00", "120.00", "10"))
        self.assertTrue(a.compatible(c))
        c["result"]["summary"]["engine"] = "retired"
        self.assertFalse(a.compatible(c))

    def test_lifecycle(self):
        a.transition("approve", None, None, True)
        a.transition("replace", "A", "A", True)
        a.transition("terminate", "A", "A", True)
        for args in [
            ("approve", "A", "A", True),
            ("replace", "B", "A", True),
            ("terminate", None, None, True),
            ("approve", None, None, False),
        ]:
            with self.assertRaises(ValueError):
                a.transition(*args)

    def test_edit_is_not_supersession(self):
        import plan_workspace as plans

        p = fixture()
        p.flows = [flow("monthly", "10", destination="A", kind="payment")]
        state = dict(group="flows", index=0, plan=p.model_dump(), name="Draft", currency="EUR")
        b = dict(
            period="action",
            operation="replace",
            confirmed=False,
            binding=json.dumps(state),
            values=dict(key="monthly", day=p.start, end="", amount="20", destination="A"),
        )
        _, table = plans.dispatch(b, None, plans.READ)
        self.assertIn("20", table["rows"][-1])
        with self.assertRaises(ValueError):
            plans.dispatch(dict(b, binding=json.dumps(dict(state, baseline=True))), None, plans.READ)

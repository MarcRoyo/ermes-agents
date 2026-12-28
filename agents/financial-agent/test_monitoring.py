import unittest
from datetime import date, datetime, timezone
from decimal import Decimal as D
from test_coordinated import plan, pool, flow
import observations as obs


def fixture():
    p = plan([pool("A", "100000")]).model_dump()
    t = dict(
        assets=[dict(asset_id="a", currency="EUR", asset_type="bank_account", status="active")],
        bank_accounts=[dict(asset_id="a", iban="X", bank_account_id="banka", currency="EUR")],
        investment_accounts=[],
        managed_investment_accounts=[],
        brokerage_investment_accounts=[],
        data_imports=[dict(import_id="i", status="completed")],
    )
    j = dict(
        operation_date=date(2030, 1, 31),
        record_id="j",
        record_fingerprint="fp",
        account_number="X",
        amount="1000",
        balance="94000",
        currency="EUR",
        import_id="i",
        imported_at="2030-02-01",
    )
    return p, t, j


class Measurements(unittest.TestCase):
    def test_exact(self):
        p, t, j = fixture()

        def measure(entries, day="2030-01-31"):
            o = obs.measurements(p, day, t, entries, {}, {})["observations"]["a"]
            return obs.comparable(p, o, day)

        self.assertEqual(measure([j])["available"], 94000)
        self.assertEqual(measure([dict(j, balance="0")])["available"], 0)
        self.assertIsNone(measure([])["available"])
        self.assertEqual(measure([j, j])["status"], "ambiguous")
        self.assertEqual(measure([j], "2030-03-31")["status"], "stale")
        t["investment_accounts"].append(dict(asset_id="other", cash_account_asset_id="a"))
        self.assertEqual(measure([j])["status"], "unsupported")

    def test_date(self):
        with self.assertRaises(ValueError):
            obs.close("2030-01-15", date(2030, 2, 1))
        m = dict(effective="2030-01-01", until="2030-02-05T00:00:00+00:00")
        self.assertTrue(obs.effective(m, "2030-01-31", "UTC"))
        self.assertFalse(obs.effective(m, "2030-02-28", "UTC"))


class Reconciliation(unittest.TestCase):
    def test_virtual(self):
        p, t, j = fixture()
        p["pools"] = [
            dict(p["pools"][0], key=k, opening=v) for k, v in zip("ABC", ["50000", "30000", "20000"])
        ]
        e = obs.measurements(p, "2030-01-31", t, [dict(j, balance="110000")], {}, {})
        c = obs.rules()
        self.assertFalse(obs.reconcile(p, e, c)["pools"])
        c["pools"] = dict(A="55000", B="30000", C="20000")
        self.assertEqual(obs.reconcile(p, e, c)["resources"]["a"]["unassigned"], 5000)
        c["pools"]["C"] = "30000"
        with self.assertRaises(ValueError):
            obs.reconcile(p, e, c)

    def test_transfers(self):
        p, t, j = fixture()
        e = obs.measurements(p, "2030-01-31", t, [j], {}, {})
        e["flows"]["b"] = dict(e["flows"]["j"], resource="b", amount="-1000")
        c = obs.rules()
        self.assertEqual(obs.reconcile(p, e, c)["flows"]["j"]["status"], "candidate")
        c["pairs"]["j"] = "b"
        r = obs.reconcile(p, e, c)
        self.assertEqual(sum(D(f["amount"]) for f in r["flows"].values() if f["pair"]), 0)
        c["assign"]["j"] = [dict(kind="payment", event="", amount="1000")]
        with self.assertRaises(ValueError):
            obs.reconcile(p, e, c)
        c["pairs"].clear()
        self.assertEqual(obs.reconcile(p, e, c)["flows"]["j"]["remaining"], 0)

    def test_manual(self):
        p, t, j = fixture()
        e = obs.measurements(p, "2030-01-31", t, [], {}, {})
        c = obs.rules()
        c["manual"]["a"] = "94000"
        self.assertEqual(obs.reconcile(p, e, c)["resources"]["a"]["quality"], "manual_unverified")
        self.assertIsNone(e["observations"]["a"]["value"])


class Forecast(unittest.TestCase):
    def test_continuation(self):
        import approval, monitoring
        from test_approval import fixture as draft, item

        p = draft()
        p.flows = [flow("monthly", "500", destination="A", kind="payment"), flow("buy", "25000", "A")]
        c = approval.freeze(item(p), date.fromisoformat(p.start))
        before = approval.digest(c)
        state = dict(
            day="2031-12-31",
            pools=dict(A=D(89000)),
            resources={"a": dict(unassigned=0)},
            flows={},
            fingerprint="v",
        )
        r = monitoring.forecast(c, state)
        self.assertEqual(r["events"][0]["status"], "unknown")
        self.assertEqual(r["projection"]["summary"]["closing"], 95000)
        state["flows"]["j"] = dict(parts=[dict(event="buy", amount="25000")])
        r = monitoring.forecast(c, state)
        self.assertEqual(r["events"][0]["status"], "completed")
        self.assertEqual(r["projection"]["summary"]["withdrawals"], 0)
        self.assertEqual(before, approval.digest(c))
        state["pools"].clear()
        self.assertIsNone(monitoring.forecast(c, state)["projection"])


class Deviations(unittest.TestCase):
    def test_subset(self):
        from monitoring import capital, attribute

        r = capital({"a": dict(available=D(94000), expected=D(100000))})
        self.assertEqual((r["difference"], r["percent"]), (-6000, -6))
        self.assertEqual(
            attribute(D(-6000), dict(payment=-3500, expense=-1500, addition=1000))["residual"], -2000
        )
        r = capital(
            {"a": dict(available=D(57000), expected=D(60000)), "b": dict(available=None, expected=D(40000))}
        )
        self.assertIsNone(r["actual"])
        self.assertEqual(r["difference"], -3000)

    def test_flows(self):
        import approval, monitoring
        from test_approval import item

        p, t, j = fixture()
        p = plan(
            [pool("A", "100000")], [flow("m", "1200", kind="payment", destination="A", day="2030-01-01")]
        )
        p.context.limits[0].resource.effective = p.start
        c = approval.freeze(item(p), date.fromisoformat(p.start))
        e = obs.measurements(c["plan"], "2030-01-31", t, [dict(j, amount="950")], {}, {})
        choices = obs.rules()
        self.assertIsNone(monitoring.analyze(c, e, choices)["flows"]["month"]["payment"]["difference"])
        choices.update(complete=True, assign=dict(j=[dict(event="m", kind="payment", amount="950")]))
        r = monitoring.analyze(c, e, choices)
        self.assertEqual(r["flows"]["year"]["payment"]["difference"], -250)
        self.assertEqual(sum(r["impacts"].values()), r["overview"]["difference"])
        self.assertIsNone(r["goals"][0]["actual"])

    def test_residual(self):
        from monitoring import unexplained
        self.assertEqual(unexplained(50000,55000,dict(payment=4000)),1000)

    def test_expense_and_forecast_difference(self):
        import approval, monitoring
        from test_approval import item
        from test_coordinated import target

        _, tables, entry = fixture()
        draft = plan(
            [pool("A", "100000")],
            [flow("buy", "25000", "A", day="2030-01-15")],
            [target(behavior="spend", deadline="2030-01-31")],
        )
        draft.context.limits[0].resource.effective = draft.start
        c = approval.freeze(item(draft), date.fromisoformat(draft.start))
        self.assertFalse(c["blocks"])
        actual = dict(entry, amount="-26500", balance="73500")
        evidence = obs.measurements(c["plan"], "2030-01-31", tables, [actual], {}, {})
        choices = obs.rules()
        choices.update(complete=True, pools={"A": "73500"},
                       assign={"j": [dict(event="buy", kind="expense", amount="26500")]})
        report = monitoring.analyze(c, evidence, choices)
        self.assertEqual(report["flows"]["month"]["expense"]["difference"], 1500)
        self.assertEqual(report["impacts"]["expense"], -1500)
        self.assertEqual(report["impacts"]["residual"], 0)
        self.assertEqual(report["series"][-1]["difference"], -1500)

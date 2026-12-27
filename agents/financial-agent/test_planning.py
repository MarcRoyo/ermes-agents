import unittest
from datetime import date
from planning import (
    Capacity,
    Commitment,
    Context,
    Limit,
    Proposal,
    Reference,
    Resource,
    manual,
    resolve,
    validate,
)

today = date(2026, 12, 31)


def limit(key="a", amount="25000", **changes):
    r = Resource(
        key=key,
        name=key,
        kind="bank_account",
        currency="EUR",
        account="bank" + key,
        value="100000",
        effective=str(today),
        quality="observed",
        provenance="balance",
    )
    return Limit(
        **{
            **dict(
                resource=r,
                amount=amount,
                ownership="100",
                protected="0",
                liquidity="cash",
                confirmed=str(today),
            ),
            **changes,
        }
    )


class Resources(unittest.TestCase):
    def test_identity(self):
        t = dict(
            assets=[
                dict(asset_id=k, asset_type=kind, status="active", currency="EUR")
                for k, kind in zip(
                    "abcd", ["bank_account", "investment_account", "investment_account", "property"]
                )
            ],
            bank_accounts=[dict(asset_id="a", bank_account_id="A", iban="synthetic")],
            investment_accounts=[
                dict(asset_id=k, investment_account_id=k.upper(), investment_account_type=kind)
                for k, kind in zip("bc", ["managed", "brokerage"])
            ],
            brokerage_investment_accounts=[],
        )

        def observe(k, c):
            return dict(
                evidence=dict(
                    identifier=k.upper(), original="100", effective=str(today), method="test", revision="1"
                )
            )

        first = resolve(t, observe)
        self.assertEqual(first, resolve(t, observe))
        self.assertEqual(
            [x.quality for x in first], ["observed", "observed", "composition_unknown", "unsupported"]
        )
        t["investment_accounts"][0]["cash_account_asset_id"] = "a"
        linked = resolve(t, observe)
        self.assertEqual(linked[0].related, ["b"])
        self.assertTrue(all(x.quality == "ambiguous_resource_overlap" for x in linked[:2]))

    def test_limits(self):
        self.assertEqual(limit(ownership="50", protected="10000").maximum(), 40000)
        for kwargs in [
            dict(ownership=None),
            dict(ownership="0"),
            dict(liquidity="unknown"),
            dict(liquidity="restricted"),
            dict(protected="80000"),
            dict(resource=manual("Other", "50000", "EUR", today)),
        ]:
            self.assertTrue(limit(**kwargs).issue("EUR", today))
        self.assertEqual(manual("Other", "1", "EUR", today).key, manual("OTHER", "2", "EUR", today).key)
        self.assertIsNone(limit().issue("EUR", today))
        self.assertEqual(limit().issue("EUR", date(2027, 1, 9)), "stale")
        self.assertEqual(
            limit(resource=limit().resource.model_copy(update={"value": None})).issue("EUR", today), "missing"
        )
        for value in ("101", "-1", "NaN"):
            with self.assertRaises(ValueError):
                limit(ownership=value)


def capacity(**changes):
    return Capacity(
        **{
            **dict(
                start="2026-01-01",
                surplus="1200",
                margin="200",
                confirmed=str(today),
                commitments=[
                    Commitment(name="A", amount="150", inclusion="additional"),
                    Commitment(name="B", amount="500", inclusion="included"),
                ],
            ),
            **changes,
        }
    )


class CapacityTests(unittest.TestCase):
    def test_signed(self):
        self.assertEqual(capacity().totals(), (850, 850))
        self.assertEqual(capacity(surplus="350").totals(), (0, 0))
        self.assertEqual(capacity(surplus="-50").totals(), (-400, 0))
        self.assertEqual(
            capacity(commitments=[Commitment(name="C", amount="10", inclusion="unknown")]).totals(),
            (None, None),
        )
        for changes in (
            dict(end="2025-01-01"),
            dict(margin="-2"),
            dict(surplus=""),
            dict(commitments=capacity().commitments * 2),
        ):
            with self.assertRaises(ValueError):
                capacity(**changes)

    def test_context(self):
        ref = Reference(
            source="historical_surplus_reference",
            period="6",
            original="340",
            revision="1",
            identifier="journal_entries",
            currency="EUR",
            method="mean",
            warnings="partial",
            retrieved=str(today),
        )
        ctx = Context(currency="EUR", capacity=capacity(reference=ref))
        self.assertEqual(Context.model_validate_json(ctx.model_dump_json()), ctx)
        self.assertEqual(ctx.capacity.totals()[0], 850)
        with self.assertRaises(ValueError):
            Context(currency="USD", capacity=ctx.capacity)
        with self.assertRaises(ValueError):
            Context(currency="EUR", limits=[limit(), limit()])


def proposal(i, amount="0", pay="0", **changes):
    return Proposal(
        **{
            **dict(
                simulation=i,
                goal=i,
                name=i,
                currency="EUR",
                opening=amount,
                mapping={"a": amount},
                monthly=pay,
                start="2026-01-01",
                end="2026-12-31",
            ),
            **changes,
        }
    )


class Validation(unittest.TestCase):
    def setUp(self):
        self.ctx = Context(currency="EUR", limits=[limit(), limit("b", "75000")], capacity=capacity())

    def run_case(self, *items):
        return validate(self.ctx, items, today)

    def test_conflicts(self):
        result = self.run_case(proposal("1", "15000"), proposal("2", "15000"))
        self.assertEqual(result["excess"], 5000)
        result = self.run_case(proposal("1", "20000"), proposal("2", "15000"))
        self.assertEqual(
            (result["status"], result["capital"], result["proposed"], result["excess"]),
            ("overallocated", 100000, 35000, 10000),
        )
        self.assertEqual(result["resources"]["a"]["excess"], 10000)
        with self.assertRaises(ValueError):
            self.run_case(proposal("1"), proposal("2", goal="1"))
        self.assertEqual(self.run_case(proposal("1", "100", mapping={"b": "30"}))["unmapped"], {"1": 70})
        self.assertEqual(self.run_case(proposal("1", currency="USD"))["status"], "unsupported_configuration")

    def test_timing(self):
        ps = [proposal(str(i), pay=p) for i, p in enumerate(["350", "250", "300"])]
        result = self.run_case(*ps)
        self.assertEqual(result["deficit"], 50)
        self.assertEqual(result, self.run_case(*ps))
        first = proposal("1", pay="700", end="2026-06-30")
        for start, expected in [("2026-07-01", "within_confirmed_limits"), ("2026-06-30", "overallocated")]:
            self.assertEqual(self.run_case(first, proposal("2", pay="600", start=start))["status"], expected)
        self.ctx.capacity = capacity(end="2026-05-10")
        self.assertEqual(self.run_case(first)["status"], "incomplete_information")

    def test_ambiguity(self):
        for quality in ["missing", "manual_unverified", "ambiguous_resource_overlap"]:
            self.ctx.limits[0].resource.quality = quality
            result = self.run_case(proposal("1"))
            self.assertIsNone(result["capital"])
            self.assertNotEqual(result["status"], "within_confirmed_limits")

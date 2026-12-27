import unittest
from dataclasses import replace
from datetime import date as day
from decimal import Decimal as D, localcontext
from projection_engine import Allocation, Goal, Pool, Projection, project


def sample(start=day(2024, 12, 31), end=day(2026, 12, 31), target="25000", opening="10000",
           payment="500", rate="0", inflation=None, months=60):
    return Projection(start, "EUR", months, (Goal("g", D(target), end,
        "fixed_nominal" if inflation is None else "current_purchasing_power"),),
        (Pool(D(opening), True),), (Allocation("g", D(payment)),), D(rate),
        None if inflation is None else D(inflation))


class ProjectionTests(unittest.TestCase):
    def test_reference(self):
        r = project(sample())
        self.assertEqual((r.deadline.capital, r.shortfall, r.coverage, r.required),
                         (22000, 3000, D(".88"), 625))
        self.assertEqual(r.contributions, 12000)
        self.assertEqual(r.achievement, "after")
        for rate, expected in [(".05", 10500), ("-.1", 9000)]:
            r = project(sample(end=day(2025, 12, 31), rate=rate, payment="0", target=str(expected)))
            self.assertEqual(round(r.deadline.capital, 2), expected)
            self.assertTrue(r.covered)
            self.assertEqual(r.required, 0)
        r = project(sample(target="20000", inflation=".02", end=day(2029, 12, 31)))
        self.assertEqual(round(r.deadline.target, 2), D("22081.62"))
        self.assertEqual(project(sample(inflation="0")).deadline.target, 25000)

    def test_calendar(self):
        r = project(sample(day(2024, 2, 15), day(2024, 3, 10), opening="100", payment="10", rate=".12"))
        self.assertEqual(r.points[1].day, day(2024, 2, 29))
        self.assertEqual(r.contributions, 10)
        expected = (100 * 1.12 ** (14/29/12) + 10) * 1.12 ** (10/31/12)
        self.assertAlmostEqual(float(r.deadline.capital), expected, places=10)
        self.assertEqual(r.points[3].contribution, 10)
        for date in (day(2024, 12, 31), day(2025, 1, 15)):
            self.assertIsNone(project(sample(end=date)).required)
            self.assertEqual(project(sample(end=date, target="1")).required, 0)

    def test_minimum(self):
        for rate in ("0", ".05", "-.12"):
            args = dict(opening="0", target="100", rate=rate, end=day(2025, 4, 12))
            required = project(sample(**args)).required
            if rate == "0":
                self.assertEqual(required, D("33.34"))
            self.assertTrue(project(sample(**args, payment=str(required))).covered)
            self.assertFalse(project(sample(**args, payment=str(required - D(".01")))).covered)

    def test_first_and_deadline(self):
        self.assertEqual(project(sample(target="10500")).achievement, "before")
        self.assertEqual(project(sample(target="22000")).achievement, "at")
        r = project(sample(target="10000", rate="-.2", payment="0"))
        self.assertEqual(r.achievement, "already")
        self.assertFalse(r.covered)
        self.assertEqual(project(sample(opening="0", payment="0")).achievement, "outside_horizon")

    def test_invalid(self):
        for kwargs in (dict(end=day(2020,1,1)), dict(months=0), dict(months=601), dict(months=1),
                       dict(rate="NaN"), dict(rate="-1"), dict(rate="2"), dict(opening="Infinity"),
                       dict(target="0"), dict(payment="-.01"), dict(inflation="NaN"), dict(payment="1.001")):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                project(sample(**kwargs))
        for p in (replace(sample(), goals=()), replace(sample(), currency="XYZ"),
                  replace(sample(), pools=(Pool(D(0), False),)), replace(sample(), inflation=D(0))):
            with self.assertRaises(ValueError):
                project(p)

    def test_repeat(self):
        r = project(sample(rate=".05"))
        with localcontext() as ctx:
            ctx.prec = 10
            self.assertEqual(r, project(sample(rate=".0500")))
        self.assertNotEqual(r.fingerprint, project(sample()).fingerprint)

    def test_separate_price_date(self):
        p = sample(target="100", inflation=".02", end=day(2025,12,31))
        self.assertNotIn("inflation_reference", p.normalized())
        r = project(replace(p, policy="calendar-eom/2", inflation_reference=day(2023,12,31)))
        self.assertEqual(round(r.deadline.target,2), D("104.04"))
        self.assertEqual(round(r.points[0].target,2), D("102"))
        with self.assertRaises(ValueError):
            project(replace(p, inflation_reference=day(2023,12,31)))

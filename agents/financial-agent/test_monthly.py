import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

from budgets import BUDGET_SCHEMA, MONTHLY_SCHEMA, find_budget, save_budget
from categories import CATEGORY_SCHEMA
from financial_goals import rows
from financial_ids import uuid7
from journal_entries import JOURNAL_SCHEMA
from monthly import report, save_month, resolve_period


class MonthlyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, ERMES_REPORT_CURRENCY="EUR")
        env.start()
        self.addCleanup(env.stop)
        names = ["Food", "Market", "Travel", "Transfer", "Card", "Investment", "Asset", "Salary"]
        self.ids = {name: str(uuid4()) for name in names}
        roles = {"Transfer": "transfer", "Card": "settlement", "Investment": "investment", "Asset": "asset"}
        cats = [dict(id=key, parent_id=self.ids["Food"] if name == "Market" else None, name=name,
                     type="INCOME" if name == "Salary" else "EXPENSE", is_active=True,
                     description="ermes:" + roles.get(name, ""), sort_order=i)
                for i, (name, key) in enumerate(self.ids.items())]
        write_deltalake(str(self.root / "categories"), pa.Table.from_pylist(cats, schema=CATEGORY_SCHEMA))
        self.today = date(2031, 12, 12)
        self.form = dict(period="2031-11", scope="global", currency="EUR", revision="", input="1000.00",
                         values={self.ids["Market"]: "40.00"})
        self.entries = []

    def add(self, name, amount, day="2031-11-02", code="EUR"):
        self.entries.append(dict(category_id=self.ids.get(name), operation_date=date.fromisoformat(day),
            account_number="a", import_id="i", currency=code, amount=Decimal(amount), record_id=str(uuid4()),
            imported_at=datetime(2031, 12, 1, tzinfo=timezone.utc)))

    def write(self):
        write_deltalake(str(self.root / "journal_entries"), pa.Table.from_pylist(self.entries, schema=JOURNAL_SCHEMA))

    def test_named_workspace_updates_only_selected_draft(self):
        from financial_entry_budgets import budget_turn

        for name in ("Other", "Target"):
            uid = uuid7(datetime.now(timezone.utc))
            save_budget(self.root, dict(name=name, period_start="2031-11-01", period_end="2031-11-30"), uid)
        other = find_budget(self.root, "Other")
        def open_target():
            _, table = budget_turn(self.root, "Modifica el pressupost 'Target'", None, True)
            sheet = table["urn:ermes:worksheet:v1"]
            self.assertIn(self.ids["Travel"], sheet["keys"])
            return sheet["presets"]["2031-11"]
        preset = open_target()
        self.assertFalse(preset["locked"])
        form = dict(self.form, revision=preset["revision"])
        self.assertEqual(save_month(self.root, form)[0], uid)
        preset = open_target()
        self.assertEqual(preset["values"], self.form["values"])
        self.assertEqual(preset["input"], "1000.00")
        save_month(self.root, dict(form, revision=preset["revision"], values={self.ids["Market"]: "70"}))
        self.assertEqual(open_target()["values"][self.ids["Market"]], "70.00")
        self.assertEqual(find_budget(self.root, "Other"), other)
        with self.assertRaises(ValueError):
            save_month(self.root, form)

    def test_compare(self):
        save_month(self.root, self.form)
        for key, value in [("Market", "-55"), ("Market", "5"), ("Salary", "500"),
                           ("Travel", "-10"), (None, "-3"), ("Transfer", "-90"), ("Transfer", "90"),
                           ("Investment", "-25"), ("Card", "-55"), ("Asset", "-200")]:
            self.add(key, value)
        self.entries.append(self.entries[0])
        self.add("Market", "-1", "2031-12-01")
        self.add("Market", "-7", code="USD")
        self.write()
        summary, table = report(self.root, "Vull veure les finances del mes de novembre.", today=self.today)
        self.assertIn("saldo 440.00", summary)
        by_name = {r[0]: r[1:] for r in table["rows"]}
        self.assertEqual(by_name["Market"], ["40.00", "50.00", "-10.00", "125.0%", "Excedit"])
        self.assertEqual(by_name["Food"][1], "0.00")
        self.assertEqual(by_name["Travel"][-1], "Sense línia")
        self.assertNotIn("Sense categoria", by_name)
        metrics = table["urn:ermes:workspace:v1"]["components"]
        self.assertIn({"type":"metric", "label":"Sense categoria", "value":"3.00"}, metrics)
        self.assertIn("Duplicats omesos: 1", table["urn:ermes:workspace:v1"]["description"])

    def test_missing_and_history(self):
        for m, last in [(8, 31), (9, 30), (10, 31)]:
            self.add("Travel", "-10", f"2031-{m:02d}-01")
            self.add("Travel", "-2", f"2031-{m:02d}-{last}")
        self.write()
        write_deltalake(str(self.root / "data_imports"), pa.table({"import_id": ["i"], "status": ["completed"]}))
        summary, table = report(self.root, "novembre", True, self.today)
        self.assertIn("Sense pressupost", summary)
        self.assertEqual(table["rows"][0][1:5], ["—"] * 4)
        sheet = table["urn:ermes:worksheet:v1"]
        self.assertEqual(sheet["entries"][2]["average"], "12.00")
        self.assertIsNone(sheet["entries"][2]["history"]["2031-07"])
        self.assertEqual(resolve_period("aquest mes", self.today), "2031-12")

    def test_revision_and_approval(self):
        uid, _, _ = save_month(self.root, self.form)
        current = find_budget(self.root, uid)
        self.assertEqual(current["status"], "draft")
        self.assertEqual(current["planned_savings"], Decimal("960.00"))
        with self.assertRaises(ValueError):
            save_month(self.root, self.form)
        update = dict(self.form, revision=current["updated_at"].isoformat(), input="1200")
        save_month(self.root, update)
        with self.assertRaises(ValueError):
            save_month(self.root, update)
        latest = find_budget(self.root, uid)
        fields = {k: str(latest[k]) for k in ("name", "currency", "period_start", "period_end",
                                              "expected_income", "planned_savings")}
        save_budget(self.root, dict(fields, status="approved"), uid, latest["updated_at"].isoformat())
        approved = find_budget(self.root, uid)
        self.assertEqual(len(approved["lines"]), 1)
        with self.assertRaises(ValueError):
            save_month(self.root, dict(update, revision=approved["updated_at"].isoformat()))
        self.assertEqual(len(rows(self.root, "budgets")), 1)

    def test_closed_month_has_no_fabricated_actuals(self):
        uid, _, _ = save_month(self.root, self.form)
        current = find_budget(self.root, uid)
        fields = {k: str(current[k]) for k in ("name", "currency", "period_start", "period_end",
                                              "expected_income", "planned_savings")}
        save_budget(self.root, dict(fields, status="closed"), uid, current["updated_at"].isoformat())
        summary, table = report(self.root, "novembre", True, self.today)
        self.assertIn("closed", summary)
        self.assertTrue(table["urn:ermes:worksheet:v1"]["presets"]["2031-11"]["locked"])
        self.assertEqual(table["rows"][1][1:5], ["40.00", "—", "—", "—"])

    def test_legacy_and_invalid(self):
        for changes in (dict(currency="USD"), dict(input="1.001"), dict(input="-1"),
                        dict(scope="private"), dict(values={self.ids["Salary"]: "2"})):
            with self.assertRaises(ValueError):
                save_month(self.root, dict(self.form, **changes))
        now = datetime.now(timezone.utc)
        record = dict(budget_id=uuid7(now), period_start=date(2031, 11, 1), period_end=date(2031, 11, 30),
                      currency="EUR", name="Old", status="draft", created_at=now, updated_at=now)
        write_deltalake(str(self.root / "budgets"), pa.Table.from_pylist([record], schema=BUDGET_SCHEMA))
        save_month(self.root, dict(self.form, revision=now.isoformat()))
        self.assertEqual(DeltaTable(str(self.root / "budgets")).version(), 1)
        self.assertEqual(find_budget(self.root, "Old")["lines"][0]["planned"], Decimal("40.00"))

    def test_explicit_roots_override_legacy_hints_and_signs(self):
        from categories import migrate
        migrate(self.root, {self.ids["Food"]: "expense", self.ids["Salary"]: "transfer",
                            self.ids["Transfer"]: "income"}, 0)
        for name, value in [("Market", "-10"), ("Salary", "200"), ("Transfer", "30"),
                            ("Travel", "-8"), (None, "500")]:
            self.add(name, value)
        self.write()
        summary, table = report(self.root, "novembre", today=self.today)
        self.assertIn("saldo 20.00", summary)
        self.assertIn("Despeses / Food / Market", [r[0] for r in table["rows"]])
        self.assertNotIn("Travel", [r[0] for r in table["rows"]])

    def test_income_line_and_expense_budget_are_separate(self):
        from categories import migrate
        migrate(self.root, {self.ids["Salary"]: "income", self.ids["Food"]: "expense",
                            self.ids["Transfer"]: "transfer"}, 0)
        now = datetime.now(timezone.utc)
        record = dict(budget_id=uuid7(now), period_start=date(2031, 12, 1), period_end=date(2031, 12, 31),
                      currency="EUR", name="December", status="draft", created_at=now, updated_at=now,
                      expected_income=Decimal("6000"), planned_savings=Decimal("-7955"),
                      lines=[dict(category_id=self.ids[k], planned=Decimal(v))
                             for k, v in [("Salary", "6000"), ("Market", "7955"), ("Transfer", "0")]])
        write_deltalake(str(self.root / "budgets"), pa.Table.from_pylist([record], schema=MONTHLY_SCHEMA))
        for name, value in [("Salary", "6105.58"), ("Salary", "-1"), ("Market", "-8950"),
                            ("Market", "10"), ("Transfer", "750")]:
            self.add(name, value, "2031-12-01")
        self.write()
        _, table = report(self.root, "desembre", today=self.today)
        metrics = {m["label"]: m["value"] for m in table["urn:ermes:workspace:v1"]["components"]
                   if m["type"] == "metric"}
        self.assertEqual(metrics["Ingressos registrats"], "6104.58")
        self.assertEqual(metrics["Despeses registrades"], "8940.00")
        self.assertEqual(metrics["Saldo registrat"], "-2835.42")
        self.assertEqual(metrics["Despeses previstes"], "7955.00")
        self.assertEqual(metrics["Estalvi previst"], "-1955.00")
        by_name = {r[0]: r[1:] for r in table["rows"]}
        self.assertEqual(by_name["Ingressos / Salary"][:4], ["6000.00", "6104.58", "—", "—"])
        self.assertIn("+104.58", by_name["Ingressos / Salary"][-1])
        _, plan = report(self.root, "2031-12", True, self.today, budget_id=record["budget_id"])
        sheet = plan["urn:ermes:worksheet:v1"]
        preset = sheet["presets"]["2031-12"]
        self.assertFalse(preset["locked"])
        self.assertEqual(len(preset["values"]), 3)
        self.assertEqual({e["key"] for e in sheet["entries"] if not e["counts_as_expense"]},
                         {self.ids["Salary"], self.ids["Transfer"]})
        preset["values"][self.ids["Market"]] = "5000"
        _, _, expenses = save_month(self.root, dict(self.form, period="2031-12", input=preset["input"],
                                                   revision=preset["revision"], values=preset["values"]))
        self.assertEqual(expenses, Decimal("5000"))
        self.assertEqual(len(find_budget(self.root, "December")["lines"]), 3)

    def test_inherited_sign_applies_once_to_roots_children_and_history(self):
        from categories import hierarchy, migrate, mutate
        migrate(self.root, {self.ids["Salary"]: "income", self.ids["Food"]: "expense"}, 0)
        roots = {n["classification"]: n["key"] for n in hierarchy(self.root)["items"]
                 if not n["parent"] and n["classification"]}
        self.ids.update(roots)
        for key, value in [("income", "10"), ("Salary", "100"), ("expense", "-5"), ("Market", "-20")]:
            self.add(key, value)
        self.write()
        summary, table = report(self.root, "novembre", today=self.today)
        self.assertIn("Ingressos 110.00, despeses 25.00", summary)
        self.assertEqual({r[0]:r[2] for r in table["rows"]}["Ingressos"], "10.00")
        for kind in ("expense", "income"):
            mutate(self.root, hierarchy(self.root)["revision"], "toggle", roots[kind], {})
        summary, table = report(self.root, "novembre", today=self.today)
        self.assertIn("Ingressos -110.00, despeses -25.00", summary)
        _, plan = report(self.root, "desembre", True, self.today)
        entries = plan["urn:ermes:worksheet:v1"]["entries"]
        market = next(e for e in entries if e["key"] == self.ids["Market"])
        self.assertEqual(market["history"]["2031-11"], "-20.00")
        self.assertEqual(DeltaTable(str(self.root / "journal_entries")).version(), 0)


class ReferenceTests(unittest.TestCase):
    setUp = MonthlyTests.setUp
    add = MonthlyTests.add
    write = MonthlyTests.write

    def test_budget_reference(self):
        from projection_references import budget
        categories = {c["id"]: c for c in rows(self.root, "categories")}
        self.assertIsNone(budget(self.root,"2031-11",categories)["evidence"])
        save_month(self.root,self.form)
        e = budget(self.root,"2031-11",categories)["evidence"]
        self.assertEqual(e["original"],"960.00")
        self.assertIn("draft",e["warnings"])
        self.assertIsNone(budget(self.root,"2031-10",categories)["evidence"])

    def test_history_reference(self):
        from projection_references import history
        categories = {c["id"]: c for c in rows(self.root, "categories")}
        self.assertIsNone(history(self.root,"3",categories,self.today)["evidence"])
        write_deltalake(str(self.root/"data_imports"),pa.Table.from_pylist([dict(import_id="i",status="completed")]))
        self.add("Salary","100","2031-11-01")
        self.add("Market","-35","2031-11-30")
        self.add("Transfer","-100")
        self.add("Salary","500","2031-12-01")
        self.add(None,"10","2031-10-01")
        self.write()
        for count in ("3","6","12"):
            e = history(self.root,count,categories,self.today)["evidence"]
            self.assertEqual(e["original"],"65.00")
            self.assertIn("1/"+count,e["warnings"])
            self.assertIn("classificació",e["warnings"])

    def test_budget_limits(self):
        from projection_references import budget
        categories = {c["id"]: c for c in rows(self.root, "categories")}
        save_month(self.root,self.form)
        record, = rows(self.root,"budgets")
        record.update(status="approved",expected_income=Decimal("40.00"))
        record["lines"].append(dict(category_id=self.ids["Transfer"],planned=Decimal("100")))
        records = [record]
        with patch("projection_references.rows",return_value=records):
            def observe():
                return budget(self.root,"2031-11",categories)["evidence"]
            self.assertEqual(observe()["original"],"0.00")
            for changes in (dict(expected_income=None),dict(expected_income=Decimal("1")),
                            dict(period_end=date(2031,12,31)),dict(lines=None)):
                with patch.dict(record,changes):
                    self.assertIsNone(observe())
            records.append(dict(record,budget_id="conflict"))
            self.assertIsNone(observe())

    def test_zero_and_incomplete(self):
        from projection_references import history
        categories = {c["id"]: c for c in rows(self.root, "categories")}
        write_deltalake(str(self.root/"data_imports"),pa.Table.from_pylist([dict(import_id="i",status="completed")]))
        self.add("Market","-35","2031-11-01")
        self.add("Market","35","2031-11-30")
        self.add("Salary","100","2031-10-01")
        self.entries[-1]["import_id"]="missing"
        self.add("Salary","100","2031-10-31")
        self.write()
        e = history(self.root,"3",categories,self.today)["evidence"]
        self.assertEqual(e["original"],"0.00")
        self.assertIn("importació",e["warnings"])

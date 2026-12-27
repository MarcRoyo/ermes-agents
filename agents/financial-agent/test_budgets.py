import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from deltalake import DeltaTable

from budgets import find_budget, list_budgets, prepare_budget, save_budget
from financial_ids import uuid7


class BudgetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.fields = dict(name="Gener", period_start="2027-01-01", period_end="2027-01-31")
        self.key = uuid7(datetime.now(timezone.utc))

    def test_schema_and_retries(self):
        self.assertIsNone(list_budgets(self.root)[1])
        for _ in range(2):
            save_budget(self.root, self.fields, self.key)
        schema = DeltaTable(str(self.root / "budgets")).schema().fields
        self.assertEqual({f.name for f in schema if not f.nullable},
                         {"budget_id", "name", "period_start", "period_end", "status", "created_at", "updated_at"})
        self.assertEqual(len(list_budgets(self.root)[1]["rows"]), 1)
        self.assertEqual(find_budget(self.root, self.key)["status"], "draft")

    def test_invalid_values(self):
        for change in (dict(name=" "), dict(status="open"), dict(period_start="2027-02-01"),
                       dict(period_end=None), dict(planned_savings="1.001")):
            with self.assertRaises(ValueError):
                prepare_budget({**self.fields, **change})

    @patch("financial_entry_budgets.extract_budget")
    def test_conversation(self, extract):
        from financial_entry_budgets import budget_turn

        extract.return_value = dict(self.fields, expected_income="123.45")
        _, update = budget_turn(self.root, "crea", None, False)
        self.assertIsNone(list_budgets(self.root)[1])
        budget_turn(self.root, "confirma", update["draft"], False)
        original = find_budget(self.root, "Gener")
        extract.return_value = dict(reference="Gener", status="approved", planned_savings="0")
        _, update = budget_turn(self.root, "edita", None, True)
        budget_turn(self.root, "confirma", update["draft"], True)
        saved = find_budget(self.root, original["budget_id"])
        self.assertEqual(saved["created_at"], original["created_at"])
        self.assertEqual(saved["expected_income"], Decimal("123.45"))
        self.assertEqual(saved["planned_savings"], 0)
        self.assertIsNotNone(saved["approved_at"])
        with self.assertRaises(ValueError):
            save_budget(self.root, self.fields, saved["budget_id"], original["updated_at"].isoformat())

    @patch("financial_entry_budgets.complete_question", side_effect=AssertionError("Unexpected LLM"))
    def test_create_and_rename_before_confirmation(self, model):
        from financial_entry_budgets import budget_turn

        message, update = budget_turn(self.root, "vull crear un nou pressupost", None, False)
        self.assertIn("Quin nom", message)
        self.assertEqual(update["draft"], {"fields": {}})
        rename = """el nou pressupost s'ha de dir "extraescolars gener" """
        message, update = budget_turn(self.root, rename, update["draft"], False)
        self.assertIn("dates", message)
        self.assertEqual(update["draft"]["fields"], {"name": "extraescolars gener"})
        message, update = budget_turn(self.root, "del 2027-01-01 al 2027-01-31", update["draft"], False)
        self.assertTrue(update["draft"]["ready"])
        message, update = budget_turn(self.root, 'el nom ha de ser "activitats"', update["draft"], False)
        self.assertIn("«activitats» · 2027-01-01 – 2027-01-31", message)
        self.assertIsNone(list_budgets(self.root)[1])
        budget_turn(self.root, "confirma", update["draft"], False)
        self.assertEqual(find_budget(self.root, "activitats")["name"], "activitats")

    @patch("financial_entry_budgets.complete_question", side_effect=AssertionError("Unexpected LLM"))
    def test_review_named_budget(self, model):
        from financial_entry_budgets import budget_turn

        save_budget(self.root, dict(self.fields, name="gener 2027"), self.key)
        for quoted in ("'gener 2027'", '"gener 2027"'):
            text = f"Revisa i modifica el pressupost existent que es diu {quoted}"
            pending = {"fields": {}, "budget_id": "previous", "version": "old"}
            reply, update = budget_turn(self.root, text, pending, True)
            self.assertIsNone(update["draft"])
            sheet = update["urn:ermes:worksheet:v1"]
            self.assertEqual(sheet["period"], "2027-01")
            self.assertTrue(sheet["presets"]["2027-01"]["revision"].startswith(self.key + "|"))

    @patch("financial_entry_budgets.complete_question", side_effect=AssertionError("Unexpected LLM"))
    def test_rename_existing_budget(self, model):
        from financial_entry_budgets import budget_turn

        old = "extraescolars-gener-2027"
        save_budget(self.root, dict(self.fields, name=old, currency="EUR"), self.key)
        original = find_budget(self.root, old)
        for text in (
            "vull modificar el pressupost 'extraescolars-gener-2027' perque es digui 'gener-2027'",
            'vull modificar el pressupost "extraescolars-gener-2027" perquè es digui "gener-2027"',
        ):
            preview, update = budget_turn(self.root, text, None, True)
            self.assertIn("«gener-2027»", preview)
            self.assertEqual(find_budget(self.root, old), original)
        budget_turn(self.root, "confirma", update["draft"], True)
        renamed = find_budget(self.root, "gener-2027")
        for field in ("budget_id", "period_start", "period_end", "currency"):
            self.assertEqual(renamed[field], original[field])

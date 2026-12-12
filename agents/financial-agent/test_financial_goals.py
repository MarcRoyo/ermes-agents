import tempfile
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from financial_goals import (
    asset_type_id, init_goals, list_goals, prepare_goal, progress, resolve_scope, rows, save_goal, valuation,
)
from financial_ids import uuid7


class GoalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.fields = dict(name="Estalvi", goal_type="cash_value", target_value="500.50")
        self.key = uuid7(datetime.now(timezone.utc))
        self.asset = dict(asset_id=self.key, asset_type="bank_account", alias="estalvis",
                          currency="EUR", value=Decimal("480"), status="active")

    def test_create_once(self):
        init_goals(self.root)
        init_goals(self.root)
        self.assertIsNone(list_goals(self.root, date.today())[1])
        for _ in range(2):
            save_goal(self.root, self.fields, self.key)
        goals = rows(self.root, "financial_goals")
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0]["target_value"], Decimal("500.50"))
        self.assertEqual(goals[0]["created_at"], goals[0]["updated_at"])
        with self.assertRaises(ValueError):
            save_goal(self.root, dict(self.fields, name="Nou"), self.key)

    def test_invalid_inputs(self):
        for changes in (dict(goal_type="other"), dict(target_value="NaN"), dict(target_date="2027-02-29"),
                        dict(target_value="0.001"), dict(status="unknown"), dict(warning_tolerance="-1"),
                        dict(scope_type="asset"), dict(scope_id=self.key), dict(comparison_operator="gt")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                prepare_goal(self.root, self.fields | changes)

    def test_scopes_and_currency(self):
        assets = [self.asset]
        self.assertEqual(resolve_scope(assets, "asset", "estalvis"), self.key)
        group = resolve_scope(assets, "asset_type", "bank_account")
        self.assertEqual(group, asset_type_id("bank_account"))
        goal = prepare_goal(self.root, self.fields)
        self.assertEqual(valuation(goal, assets, []), (Decimal("480"), "EUR"))
        assets.append(dict(self.asset, asset_id="other", currency="USD"))
        self.assertIsNone(valuation(goal, assets, [])[0])
        self.assertEqual(valuation(dict(goal, scope_type="asset", scope_id=self.key), assets, [])[0], 480)
        self.assertIsNone(valuation(dict(goal, goal_type="net_worth"), assets, [{"status": "active"}])[0])

    def test_progress(self):
        today = date(2026, 12, 12)
        goal = prepare_goal(self.root, dict(self.fields, warning_tolerance="25"))
        self.assertEqual(progress(goal, Decimal(480), today), "Dins del marge")
        self.assertEqual(progress(dict(goal, comparison_operator="lte"), Decimal(480), today), "Assolit")
        self.assertEqual(progress(dict(goal, comparison_operator="eq"), Decimal("500.50"), today), "Assolit")
        self.assertEqual(progress(dict(goal, target_date=date(2026, 1, 1)), Decimal(480), today), "Termini vençut")

    def test_chat_confirmation(self):
        from financial_entry_goals import goal_turn
        with patch("financial_entry_goals.extract_goal", return_value=self.fields):
            _, update = goal_turn(self.root, "Crea un objectiu financer", None)
        self.assertFalse(rows(self.root, "financial_goals"))
        self.assertIsNone(goal_turn(self.root, "cancel·la", update["draft"])[1]["draft"])
        self.assertFalse(rows(self.root, "financial_goals"))
        goal_turn(self.root, "confirma", update["draft"])
        self.assertEqual(len(list_goals(self.root, date.today())[1]["rows"]), 1)

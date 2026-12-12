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

    def test_project_with_plan(self):
        from financial_entry_goals import goal_turn
        text = "Crea un nou objectiu financer comprar una nau industrial de 450000 euros d'aquí a tres anys"
        extracted = dict(description="Comprar una nau industrial", target_value="450000",
                         target_currency="EUR", target_date="2029-12-12",
                         scope_type="global", scope_id="nau industrial")
        with patch("financial_entry_goals.extract_goal", return_value=extracted):
            _, update = goal_turn(self.root, text, None)
        draft = update["draft"]
        self.assertTrue(draft["ready"])
        self.assertNotIn("scope_id", draft)
        plan = "Combinar fons indexats i estalvis bancaris."
        preview, update = goal_turn(self.root, "Pla: " + plan, draft)
        self.assertIn(plan, preview)
        self.assertFalse(rows(self.root, "financial_goals"))
        goal_turn(self.root, "confirma", update["draft"])
        goal, = rows(self.root, "financial_goals")
        self.assertEqual(goal["goal_type"], "project")
        self.assertIsNone(goal["scope_id"])
        self.assertEqual(goal["target_date"], date(2029, 12, 12))
        _, table = list_goals(self.root, date.today())
        item = dict(zip(table["columns"], table["rows"][0], strict=True))
        self.assertEqual(item["Pla"], plan)
        self.assertEqual(item["Descripció"], extracted["description"])
        self.assertEqual(item["Valor actual"], "—")

    def test_upgrade_preserves_existing_goals(self):
        from deltalake import DeltaTable, write_deltalake
        import pyarrow as pa
        from financial_goals import GOAL_SCHEMA
        schema = pa.schema([f for f in GOAL_SCHEMA if f.name not in {"description", "plan"}])
        old = prepare_goal(self.root, self.fields)
        now = datetime.now(timezone.utc)
        old.update(financial_goal_id=self.key, created_at=now, updated_at=now)
        path = str(self.root / "financial_goals")
        write_deltalake(path, pa.Table.from_pylist([old], schema=schema))
        init_goals(self.root)
        version = DeltaTable(path).version()
        save_goal(self.root, self.fields, self.key)
        self.assertEqual(DeltaTable(path).version(), version)
        self.assertEqual(rows(self.root, "financial_goals"), [old])
        save_goal(self.root, dict(self.fields, plan="Estalviar"), uuid7(now))
        self.assertEqual(len(rows(self.root, "financial_goals")), 2)

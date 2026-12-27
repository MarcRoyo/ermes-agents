from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pyarrow as pa
from deltalake import write_deltalake

import projection_references as refs
import simulations


class Valuations(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.today = date(2030, 1, 1)
        self.asset = dict(
            asset_id="a", alias="A", asset_type="investment_account", status="active", currency="EUR"
        )
        self.goal = dict(scope_type="asset", scope_id="a", goal_type="investment_value")
        self.account = dict(investment_account_id="i", asset_id="a", investment_account_type="managed")
        self.record = dict(
            investment_account_id="i",
            current_value=Decimal("50"),
            valuation_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        )
        self.tables = dict(
            assets=[self.asset], investment_accounts=[self.account], managed_investment_accounts=[self.record]
        )
        mock = patch.object(refs, "rows", side_effect=lambda root, name: self.tables.get(name, []))
        mock.start()
        self.addCleanup(mock.stop)

    def observation(self):
        return refs.valuation(self.root, self.goal, "EUR", self.today)["evidence"]

    def test_investment(self):
        self.assertEqual(self.observation()["identifier"], "i")
        for record, key, value in [
            (self.record, "valuation_at", None),
            (self.record, "valuation_at", datetime(2029, 12, 1, tzinfo=timezone.utc)),
            (self.record, "current_value", None),
            (self.account, "cash_account_asset_id", "b"),
            (self.asset, "currency", "USD"),
            (self.goal, "scope_id", "other"),
            (self.account, "investment_account_type", "brokerage"),
        ]:
            with patch.dict(record, {key: value}):
                self.assertIsNone(self.observation())

    def test_bank(self):
        self.tables.pop("investment_accounts")
        self.asset.update(asset_type="bank_account")
        self.goal.update(goal_type="cash_value")
        bank = dict(
            asset_id="a", bank_account_id="b", currency="EUR", iban="SYNTH", last_journal_entry_balance=42
        )
        self.tables.update(bank_accounts=[bank], data_imports=[dict(import_id="x", status="completed")])
        self.assertIsNone(self.observation())
        row = dict(
            operation_date=self.today,
            value_date=self.today,
            record_id="record",
            account_number="SYNTH",
            imported_at=self.record["valuation_at"],
            import_id="x",
            currency="EUR",
            balance=42,
        )
        write_deltalake(str(self.root / "journal_entries"), pa.Table.from_pylist([row]))
        self.assertEqual(self.observation()["original"], "42")
        bank.update(last_journal_entry_balance=0)
        self.assertIsNone(self.observation())

    def test_override(self):
        source = dict(self.observation(), retrieved="now", currency="EUR")
        self.assertNotIn("amount", source)
        g = dict(financial_goal_id="g", updated_at="v", target_value="100")
        e = simulations.provenance(
            g, dict(opening="10", monthly="0", target="100", currency="EUR"), {"opening": source}
        )["opening"]
        self.assertEqual((e["original"], e["amount"], e["overridden"]), ("50", "10", True))
        self.assertTrue(e["confirmed_at"])

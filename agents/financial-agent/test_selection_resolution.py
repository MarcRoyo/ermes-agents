import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from FinancialAgent import DataPart, FinancialAgent, FinancialAgentExecutor, Part
from data_selection_client import DataSelection, DataSelectionError


def reference(skill="query_journal_entries", kind="journal_rows", truncated=False):
    return dict(handle=str(uuid4()), skill=skill, result_kind=kind, truncated=truncated)


class SelectionTests(unittest.IsolatedAsyncioTestCase):
    async def dispatch(self, message, refs, skill="journal_category_distribution", **args):
        agent = FinancialAgent()
        executor = FinancialAgentExecutor(agent, Mock())
        executor.enqueue_result = AsyncMock()
        part = Part(root=DataPart(data=dict(skill=skill, recent_results=refs, **args)))
        context = SimpleNamespace(current_task=None, message=SimpleNamespace(parts=[part]),
                                  get_user_input=lambda: message)
        with patch("FinancialAgent.asyncio.to_thread", side_effect=lambda fn, *a, **kw: fn(*a, **kw)):
            await executor.execute(context, Mock())
        return executor.enqueue_result.await_args.args[1:]

    async def test_offer_is_standalone_read(self):
        for rows in ([], [["entry"]]):
            result = {"selection_id": str(uuid4()), "rows": rows}
            with patch.object(FinancialAgent, "query_journal_entries", return_value=("ok", result)):
                _, table = await self.dispatch("Llista els assentaments", [], "query_journal_entries")
            offers = table.get("urn:ermes:offers:v1", [])
            self.assertEqual(len(offers), len(rows))
            if offers:
                workspace = table["urn:ermes:workspace:v1"]
                self.assertEqual(workspace["result_ref"], table["selection_id"])
                self.assertEqual(workspace["components"][0]["value"], "1")
                self.assertNotIn("rows", workspace)
                offer, = offers
                self.assertEqual(offer["result_ref"], result["selection_id"])
                self.assertEqual(offer["policy"], "read")
                self.assertEqual(offer["skill"], "list_categories")
                with patch.object(FinancialAgent, "list_categories", return_value=("ok", None)) as read:
                    await self.dispatch(offer["label"], [], offer["skill"])
                    read.assert_called_once_with()

    async def test_report_and_redirect_use_matching_snapshot(self):
        journal = reference()
        bank = reference("query_bank_accounts", "table")
        for text, refs, skill in [
            ("Agrupa l'última selecció per categoria.", [journal], "journal_category_distribution"),
            ("Agrupa els assentaments anteriors per categoria.", [bank, journal], "query_journal_entries"),
            ("Agrupa'ls per categoria", [journal], "auto_categorize_journal_entries"),
            ("Agrupa els assentaments anteriors per categoria", [reference(kind="table"), journal],
             "journal_category_distribution"),
        ]:
            with self.subTest(text=text), patch.object(FinancialAgent, "journal_category_distribution",
                                                       return_value=("report", None)) as report:
                await self.dispatch(text, refs, skill)
                report.assert_called_once_with(text, selection_id=journal["handle"])

    async def test_incompatible_missing_and_ambiguous_never_broaden(self):
        journal = reference()
        with patch.object(FinancialAgent, "journal_category_distribution") as report:
            for text, refs in [
                ("Agrupa aquesta última selecció per categoria comptable", [reference("query_bank_accounts", "table"), journal]),
                ("Agrupa la selecció per categoria", [reference(kind="table"), journal]),
                ("Agrupa la primera selecció per categoria", [journal]),
                ("Agrupa la selecció de gener per categoria", [journal]),
                ("Agrupa'ls per categoria", []),
            ]:
                response, = await self.dispatch(text, refs)
                self.assertIn("selecci", response.lower())
            report.assert_not_called()

    async def test_new_month_has_no_parent(self):
        for period in ("de gener", "del mes anterior", "del 2027-01-01 al 2027-01-31"):
            question = f"Agrupa els assentaments {period} per categoria."
            with patch.object(FinancialAgent, "journal_category_distribution", return_value=("report", None)) as report:
                await self.dispatch(question, [reference()], "list_accounting_entries")
                report.assert_called_once_with(question, selection_id=None)

    async def test_expired_is_not_recreated(self):
        journal = reference()
        with patch("FinancialAgent.select_data", side_effect=DataSelectionError) as select:
            response, table = await self.dispatch("Agrupa'ls per categoria", [journal, reference()])
            self.assertIsNone(table)
            self.assertIn("seleccionar", response)
            select.assert_called_once()
            self.assertEqual(select.call_args.kwargs, {"selection_id": journal["handle"]})

    async def test_truncation_and_missing_block_both_bulk_writes(self):
        journal = reference(truncated=True)
        for refs in ([], [journal, reference()]):
            for skill, args in [("assign_journal_category_by_selection", {"category": "Demo"}),
                                ("auto_categorize_journal_entries", {})]:
                with patch("FinancialAgent." + skill) as write:
                    response, = await self.dispatch("Categoritza la selecció", refs, skill, **args)
                    self.assertIn("selecci", response.lower())
                    write.assert_not_called()
        result = DataSelection(id=str(uuid4()), columns=["count"], rows=[["200"]], truncated=False)
        with patch("FinancialAgent.select_data", return_value=result):
            text, table = await self.dispatch("Agrupa'ls per categoria", [journal])
            self.assertIn("reting", text)
            self.assertIn("reting", table["title"])

    async def test_filter_binds_input_but_does_not_retry_a_derived_table(self):
        journal = reference()
        with patch.object(FinancialAgent, "query_journal_entries", return_value=("filtered", None)) as query:
            question = "Mostra'm només els superiors a 100 euros."
            await self.dispatch(question, [journal], "query_journal_entries")
            query.assert_called_once_with(question, record_id=None, selection_id=journal["handle"])
            await self.dispatch(question, [reference(kind="table"), journal], "query_journal_entries")
            query.assert_called_once()

    async def test_bulk_write_uses_only_latest_complete_journal(self):
        journal = reference()
        skill = "assign_journal_category_by_selection"
        with patch("FinancialAgent." + skill) as write:
            await self.dispatch("Assigna Demo a la selecció", [reference("query_bank_accounts", "table"), journal],
                                skill, category="Demo")
            write.assert_not_called()
            await self.dispatch("Assigna Demo a la selecció", [journal], skill, category="Demo")
            write.assert_called_once_with(journal["handle"], "Demo")

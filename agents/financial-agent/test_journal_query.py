import unittest
from unittest.mock import patch
from uuid import uuid4

from FinancialAgent import FinancialAgent


@patch("FinancialAgent.generate_sql", side_effect=AssertionError("Unexpected LLM call"))
@patch("FinancialAgent.render_table", return_value=("entries", {"rows": []}))
@patch("FinancialAgent.select_data")
class JournalTests(unittest.TestCase):
    def test_list(self, select, render, generate):
        for value in (None, "", "null", "record_id"):
            result = FinancialAgent().query_journal_entries(
                "em podries dir els meus assentaments contables?", record_id=value
            )
            select.assert_called_with("SELECT * FROM journal_entries")
            self.assertEqual(result, render.return_value)

    def test_december(self, select, render, generate):
        FinancialAgent().query_journal_entries(
            "digues els meus assentaments contables de desembre de 2026", record_id=""
        )
        select.assert_called_once_with(
            "SELECT * FROM journal_entries WHERE operation_date >= DATE '2026-12-01' "
            "AND operation_date < DATE '2027-01-01'"
        )

    def test_invalid_id_never_broadens_filtered_request(self, select, render, generate):
        for question in ("Mostra el registre xyz", "Llista els assentaments comptables de 50 euros"):
            response = FinancialAgent().query_journal_entries(question, record_id="xyz")
            self.assertEqual(response, ("Supply a valid journal entry record ID.", None))
        select.assert_not_called()

    def test_valid_id(self, select, render, generate):
        identifier = str(uuid4())
        FinancialAgent().query_journal_entries("Mostra el registre", record_id=identifier)
        select.assert_called_once_with(f"SELECT * FROM journal_entries WHERE record_id = '{identifier}'")

    @patch("journal_query.local_date")
    def test_equivalent_december_requests(self, today, select, render, generate):
        today.return_value.year = 2026
        for question in (
            "em podries llistar els meus assentaments de desembre?",
            "em podries dir els meus assentaments contables de desembre?",
            "digues els assentaments contables de desembre",
        ):
            select.reset_mock()
            FinancialAgent().query_journal_entries(question, record_id=str(uuid4()))
            select.assert_called_once_with(
                "SELECT * FROM journal_entries WHERE operation_date >= DATE '2026-12-01' "
                "AND operation_date < DATE '2027-01-01'"
            )


class CategoryRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_selection_plan_respects_explicit_target(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock
        from FinancialAgent import DataPart, FinancialAgentExecutor, Part

        identifier = "01a28cc3-f0c4-7106-84a9-b77a23c5869d"
        question = f"canvia l'assentament {identifier} a la categoria Extraescolars"
        selection = str(uuid4())
        for message, target in [
            (question, "record"),
            ("Assigna Extraescolars a la selecció anterior", "selection"),
            (question + f" i també {uuid4()}", None),
        ]:
            with self.subTest(message=message):
                agent = Mock(spec=FinancialAgent)
                executor = FinancialAgentExecutor(agent, Mock())
                executor.enqueue_result = AsyncMock()
                part = Part(root=DataPart(data={
                    "skill": "assign_journal_category_by_selection",
                    "selection_id": selection, "category": "Extraescolars",
                }))
                context = SimpleNamespace(current_task=None, message=SimpleNamespace(parts=[part]),
                                          get_user_input=lambda: message)
                with patch("FinancialAgent.asyncio.to_thread", side_effect=lambda fn, req: fn(req)):
                    await executor.execute(context, Mock())
                record = agent.assign_journal_category_by_record_id
                bulk = agent.assign_journal_category_by_selection
                if target == "record":
                    record.assert_called_once()
                    self.assertEqual(str(record.call_args.args[0].record_id), identifier)
                    self.assertEqual(record.call_args.args[0].category, "Extraescolars")
                else:
                    record.assert_not_called()
                if target == "selection":
                    bulk.assert_called_once()
                    self.assertEqual(str(bulk.call_args.args[0].selection_id), selection)
                else:
                    bulk.assert_not_called()

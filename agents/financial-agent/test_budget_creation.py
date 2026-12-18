import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from a2a.types import TaskState
from a2a.utils.errors import ServerError

from budget_tasks import BudgetTasks
from budgets import rows


def meta(task):
    return task.status.message.metadata["ermes.interaction"]


def text(task):
    return task.status.message.parts[0].root.text


class CreationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = BudgetTasks(self.root)

    def send(self, message, value, token=None, **options):
        return self.store.turn("task", "session", message, value, token, **options)

    def test_collection_validation_and_repeated_changes(self):
        task = self.send("1", "Vull crear un nou pressupost.", initial=True)
        self.assertEqual(meta(task)["kind"], "text")
        task = self.send("2", "Extraescolars gener")
        self.assertEqual(meta(task)["kind"], "date")
        for i, invalid in enumerate(("2027-02-29 2027-03-01", "2027-02-28 2027-02-01")):
            task = self.send(f"bad{i}", invalid)
            self.assertEqual(meta(task)["kind"], "date")
            self.assertIsNone(meta(task)["confirmation_id"])
        task = self.send("3", "Del 2027-01-01 al 2027-01-31.")
        old = meta(task)["id"]
        for revision, update in enumerate((
            "Canvia el nom a activitats gener.",
            "Millor que sigui del 2027-02-01 al 2027-02-28.",
            "Posa la divisa en euros.",
        ), 3):
            task = self.send(str(revision + 1), update)
            self.assertEqual(meta(task)["revision"], revision)
            self.assertEqual(task.status.state, TaskState.input_required)
        current = meta(task)["id"]
        self.assertNotEqual(old, current)
        self.assertIn("activitats gener", text(task))
        self.assertIn("2027-02-28", text(task))
        self.assertIn("EUR", text(task))
        self.assertEqual(meta(self.send("7", "Confirma", old))["id"], current)
        self.assertEqual(meta(self.send("8", "Confirma"))["id"], current)
        self.assertFalse(rows(self.root, "budgets"))
        saved = self.send("9", "Confirma", current)
        self.assertEqual(saved.status.state, TaskState.completed)
        self.assertEqual(self.send("9", "Confirma", current), saved)
        self.assertEqual(self.send("10", "Confirma", current), saved)
        self.assertEqual(len(rows(self.root, "budgets")), 1)

    def test_single_turn_and_recovery(self):
        task = self.send("1", 'Create a budget named "Summer" from 2027-06-01 to 2027-06-30, '
                         'currency USD, expected income 1000, planned savings 250', initial=True)
        self.assertIn("Summer", text(task))
        self.assertIn("USD", text(task))
        self.assertIn("250", text(task))
        token = meta(task)["confirmation_id"]
        self.assertTrue(token)
        self.store = BudgetTasks(self.root)
        self.assertEqual(task, self.store.lookup("task"))
        invalid = self.send("2", "Set planned savings to 123.456")
        self.assertIn("Check", text(invalid))
        self.assertEqual(meta(invalid)["id"], token)
        with patch("budget_creation.save_budget", side_effect=OSError("disk")):
            failed = self.send("3", "Confirm", token)
        self.assertEqual(failed.status.state, TaskState.input_required)
        self.assertFalse(rows(self.root, "budgets"))
        self.store = BudgetTasks(self.root)
        self.assertEqual(self.send("4", "Confirm", token).status.state, TaskState.completed)
        self.assertEqual(len(rows(self.root, "budgets")), 1)

    def test_spanish_and_cancel(self):
        task = self.send("1", "Quiero crear un presupuesto llamado Viajes del 2027-02-01 al 2027-02-28",
                         initial=True)
        self.assertIn("Viajes", text(task))
        self.assertEqual(meta(task)["kind"], "confirmation")
        task = self.send("2", "Cambia el nombre a Vacaciones")
        self.assertIn("Vacaciones", text(task))
        self.assertEqual(self.send("3", "Cancela").status.state, TaskState.canceled)
        self.assertFalse(rows(self.root, "budgets"))

    def test_unrelated_and_isolation(self):
        task = self.send("1", "Create a budget", initial=True)
        self.assertIn("/new", text(self.send("2", "Play music")))
        self.assertEqual(meta(self.send("3", "Maybe")), meta(task))
        with self.assertRaises(ServerError):
            self.store.turn("task", "other", "1", "Blue", None)
        with self.assertRaises(ServerError):
            self.store.turn("other", "session", "4", "Create a budget", None, initial=True)
        second = self.store.turn("other", "other", "1", "Create a budget", None, initial=True)
        self.assertNotEqual(meta(task)["id"], meta(second)["id"])
        self.assertEqual(self.send("4", "", cancel=True).status.state, TaskState.canceled)
        self.assertEqual(self.store.lookup("other").status.state, TaskState.input_required)
        self.assertFalse(rows(self.root, "budgets"))

    def test_trace_fields_are_not_exported(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        with patch("budget_creation.tracer", return_value=provider.get_tracer("test")):
            task = self.send("1", 'Create budget "Private" from 2027-01-01 to 2027-01-31', initial=True)
            self.send("2", "Confirm", meta(task)["id"])
        spans = exporter.get_finished_spans()
        self.assertEqual({s.name for s in spans}, {"workflow." + name for name in (
            "state.load", "extract_fields", "validate", "transition", "state.persist", "confirm", "commit"
        )})
        for item in spans:
            self.assertNotIn("Private", str(item.attributes))
            self.assertNotIn("2027", str(item.attributes))
        provider.shutdown()

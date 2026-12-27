import hmac
import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from data_selection_client import DataSelection
from financial_goals import list_goals, rows, save_goal
from financial_ids import uuid7
import goal_projection as gp


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        path = self.root / "key"
        self.secret = b"fixture" * 6
        path.write_bytes(self.secret)
        env = patch.dict(os.environ, ERMES_FORM_TOKEN_FILE=str(path), ERMES_LOGIN_USER="test")
        env.start()
        self.addCleanup(env.stop)
        self.today = date(2026,1,31)
        self.uid = uuid7(datetime.now(timezone.utc))
        save_goal(self.root, dict(name="Example", target_value="500", plan="narrative"), self.uid)
        self.goal, = rows(self.root, "financial_goals")
        self.before = dict(self.goal)
        def select(query):
            self.assertTrue(query.startswith("SELECT "))
            self.assertNotIn("plan", query)
            data = [str(self.goal[k]) if self.goal[k] is not None else None for k in gp.COLUMNS]
            return DataSelection(id="test", columns=gp.COLUMNS, rows=[data], truncated=False)
        mock = patch.object(gp, "select_data", side_effect=select)
        self.select = mock.start()
        self.addCleanup(mock.stop)

    def form(self, **args):
        body = dict(owner="authenticated:test", session="s", skill=gp.SKILL, period="select",
                    issued=int(time.time()), key=self.uid)
        raw = json.dumps({**body, **args})
        return dict(body=raw, signature=hmac.digest(self.secret, raw.encode(), "sha256").hex())

    def test_select_and_override(self):
        _, table = list_goals(self.root, self.today, interactive=True)
        self.assertEqual(table[gp.SHEET]["keys"], [self.uid])
        _, opened = gp.run("", self.form(), self.today)
        sheet = opened[gp.SHEET]
        values = {f["key"]:f["value"] for f in sheet["fields"]}
        for k in ("deadline", "currency", "monthly", "rate", "confirmed", "opening", "basis"):
            self.assertEqual(values[k], "")
        values.update(deadline="2027-01-31", currency="EUR", monthly="50", rate="0", confirmed="yes",
                      opening="0", basis="fixed_nominal", months="12", target="600")
        def submit(revision):
            return gp.run("", self.form(period="calculate", revision=revision, values=values), self.today)
        with self.assertRaises(ValueError):
            submit("stale")
        _, output = submit(sheet["revision"])
        self.assertEqual(output["rows"][-1][4:], ["600.00","600.00"])
        self.assertEqual(rows(self.root, "financial_goals"), [self.before])
        for key in ("confirmed", "deadline", "currency", "opening", "monthly", "rate", "basis"):
            with self.subTest(key=key), patch.dict(values, {key:""}), self.assertRaises(ValueError):
                submit(sheet["revision"])

    def test_access(self):
        for form in (self.form(owner="authenticated:other"), self.form(issued=0),
                     self.form(session=""), dict(self.form(), signature="bad")):
            with self.assertRaises(ValueError):
                gp.run("", form, self.today)
        self.select.assert_not_called()

    def test_types(self):
        for kind in ("cash_value","investment_value","project","liability_value","net_worth","retirement"):
            self.goal["goal_type"] = kind
            _, table = gp.run("", self.form(), self.today)
            self.assertEqual(bool(table), kind in ("project","cash_value","investment_value"))
        self.goal.update(goal_type="project", comparison_operator="lte")
        self.assertIsNone(gp.run("", self.form(), self.today)[1])

    def test_prompt(self):
        for text, mode in [("Projecta l’objectiu 'Example'", "calculate"),
                           ("Project my goals", "open"), ("Proyecta el objetivo", "open")]:
            _, table = gp.run(text, self.form(period="start"), self.today)
            self.assertEqual(table[gp.SHEET]["mode"], mode)

    def test_agent_dispatch(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from a2a.types import DataPart, Part
        from a2a.utils import new_agent_text_message
        from FinancialAgent import FinancialAgent, FinancialAgentExecutor
        queue = AsyncMock()
        message = new_agent_text_message("Projecta l’objectiu 'Example'")
        message.parts.append(Part(root=DataPart(data=dict(skill=gp.SKILL, workspace_form=self.form(period="start")))))
        context = SimpleNamespace(current_task=None, message=message, get_user_input=lambda: message.parts[0].root.text)
        asyncio.run(FinancialAgentExecutor(FinancialAgent(), None).execute(context, queue))
        payload = queue.enqueue_event.await_args.args[0].parts[1].root.data
        self.assertEqual(payload[gp.SHEET]["mode"], "calculate")
        self.assertEqual(payload[gp.SHEET]["keys"], [self.uid])
        self.assertEqual(rows(self.root, "financial_goals"), [self.before])

    def test_saved_snapshot_refresh_and_unsupported_policy(self):
        import simulations as sim
        g = gp.lookup(self.uid)[0]
        fields = gp.fields(g,self.today)
        values = {f["key"]:f["value"] for f in fields}
        values.update(opening="10",monthly="15",deadline="2027-01-31",rate="3",
                      basis="current_purchasing_power",inflation="2",months="24",confirmed="yes",currency="EUR")
        r = gp.project(gp.normalize(g,values,fields))
        _,table = sim.workspace(g,[dict(f,value=values[f["key"]]) for f in fields],{},r)
        config = json.loads(table[gp.SHEET]["binding"])["config"]
        item = dict(config=config,id=self.uid,revision=1,name="Example",status="active")
        self.goal.update(target_value="650", target_date="2027-02-28")
        _,old = sim.reopen(item)
        self.assertEqual(old["rows"],table["rows"])
        self.assertIn("500",str(old[gp.SHEET]["notes"]))
        self.assertFalse(any(c["mode"]=="save" for c in old[gp.SHEET]["commands"]))
        _,new = sim.reopen(item,"2026-03-31")
        draft = {f["key"]:f["value"] for f in new[gp.SHEET]["fields"]}
        self.assertEqual((draft["target"],draft["reference"],draft["confirmed"]),("650","2026-01-31",""))
        self.assertEqual(config["inputs"]["start"],"2026-01-31")
        config.update(policy="unavailable")
        _,old = sim.reopen(item)
        self.assertFalse(old["rows"])
        self.assertIn("resum històric",str(old[gp.SHEET]["notes"]))
        self.goal.update(target_currency="USD")
        with self.assertRaises(ValueError):
            sim.reopen(item,"2026-03-31")

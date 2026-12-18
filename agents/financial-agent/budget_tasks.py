"""One private draft and one public A2A snapshot per task, committed together."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import TaskStore
from a2a.types import InvalidParamsError, Task, TaskState, TaskStatus
from a2a.utils import new_agent_text_message
from a2a.utils.errors import ServerError

from budget_creation import Draft, advance, language, now, span


class BudgetTasks(TaskStore):
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / ".budget-tasks.sqlite3"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workflows (
                    task TEXT PRIMARY KEY, context TEXT NOT NULL, active INTEGER NOT NULL,
                    draft TEXT NOT NULL, snapshot TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_budget ON workflows(context) WHERE active=1;
                CREATE TABLE IF NOT EXISTS turns (
                    context TEXT, message TEXT, task TEXT, PRIMARY KEY(context, message)
                );
            """)

    def lookup(self, task_id):
        with span("state.load"), closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT snapshot FROM workflows WHERE task=?", (task_id,)).fetchone()
            return Task.model_validate_json(row[0]) if row else None

    async def get(self, task_id, context=None):
        return await asyncio.to_thread(self.lookup, task_id)

    async def save(self, task, context=None):
        # The executor writes both snapshots before enqueueing the final Task.
        # Do not let a delayed SDK callback overwrite a newer revision.
        if not await self.get(task.id):
            raise ValueError("Unbound task")

    async def delete(self, task_id, context=None):
        raise NotImplementedError("Use tasks/cancel to close an active budget")

    def turn(self, task_id, context_id, message_id, text, interaction_id, *, initial=False, cancel=False):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            with span("state.load"):
                row = db.execute("SELECT draft,snapshot,active FROM workflows WHERE task=? AND context=?",
                                 (task_id, context_id)).fetchone()
                seen = db.execute("SELECT task FROM turns WHERE context=? AND message=?",
                                  (context_id, message_id)).fetchone()
                if row and (seen or not row[2]):
                    return Task.model_validate_json(row[1])
                if row:
                    draft = Draft.model_validate_json(row[0])
                elif initial and not seen and not db.execute(
                    "SELECT 1 FROM workflows WHERE context=? AND active=1", (context_id,)
                ).fetchone():
                    draft = Draft(task_id=task_id, context_id=context_id, language=language(text))
                else:
                    raise ServerError(error=InvalidParamsError(message="Unknown or conflicting workflow"))

            with span("transition") as event:
                event.set_attribute("previous", draft.status)
                answer = advance(self.root, draft, text, interaction_id, initial, cancel)
                draft.updated_at = now()
                event.set_attribute("current", draft.status)
                status = {"completed": TaskState.completed, "cancelled": TaskState.canceled}.get(
                    draft.status, TaskState.input_required
                )
                active = status == TaskState.input_required
                message = new_agent_text_message(answer, context_id=context_id, task_id=task_id)
                if active:
                    message.metadata = {"ermes.interaction": draft.interaction()}
                task = Task(id=task_id, context_id=context_id, status=TaskStatus(state=status, message=message))

            with span("state.persist"):
                db.execute("""INSERT INTO workflows VALUES (?,?,?,?,?)
                            ON CONFLICT(task) DO UPDATE SET active=excluded.active,
                            draft=excluded.draft, snapshot=excluded.snapshot""",
                           (task_id, context_id, active, draft.model_dump_json(), task.model_dump_json()))
                db.execute("INSERT INTO turns VALUES (?,?,?)", (context_id, message_id, task_id))
                db.commit()
            return task


class FinancialHandler(DefaultRequestHandler):
    """Check the same opaque conversation binding for reads and cancellation."""

    async def check_context(self, params):
        task = await self.task_store.get(params.id)
        if task and (params.metadata or {}).get("ermes.context") != task.context_id:
            raise ServerError(error=InvalidParamsError(message="Context mismatch"))

    async def on_get_task(self, params, context=None):
        await self.check_context(params)
        return await super().on_get_task(params, context)

    async def on_cancel_task(self, params, context=None):
        await self.check_context(params)
        return await super().on_cancel_task(params, context)

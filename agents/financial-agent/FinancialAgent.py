import os

import uvicorn
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill, DataPart, Part
from a2a.utils import new_agent_text_message

PORT = 9997
LIST_ACCOUNTING_ENTRIES = "list_accounting_entries"
ACCOUNTING_COMMANDS = {LIST_ACCOUNTING_ENTRIES, "list accounting entries"}
ACCOUNTING_TITLE = "Sample accounting entries (EUR)"
ACCOUNTING_COLUMNS = ("ID", "Date", "Description", "Debit account", "Credit account", "Amount")

# Amounts are in EUR. Each sample entry shows both sides of the posting.
ACCOUNTING_ENTRIES = (
    ("JE-001", "2026-11-02", "Office supplies", "Office supplies expense", "Bank", "42.50"),
    ("JE-002", "2026-11-05", "Customer invoice", "Accounts receivable", "Sales revenue", "850.00"),
    ("JE-003", "2026-11-12", "Customer payment", "Bank", "Accounts receivable", "850.00"),
)


class FinancialAgent:
    def invoke(self, message: str) -> str:
        if message.strip().casefold() not in ACCOUNTING_COMMANDS:
            return f"Supported command: {LIST_ACCOUNTING_ENTRIES}"

        rows = [
            ACCOUNTING_TITLE,
            "",
            "| " + " | ".join(ACCOUNTING_COLUMNS) + " |",
            "| --- | --- | --- | --- | --- | ---: |",
        ]
        rows.extend("| " + " | ".join(entry) + " |" for entry in ACCOUNTING_ENTRIES)
        return "\n".join(rows)

    def build_a2a_server(self) -> A2AStarletteApplication:
        skill = AgentSkill(
            id=LIST_ACCOUNTING_ENTRIES,
            name="List accounting entries",
            description="Lists sample journal entries with their debit and credit accounts.",
            tags=["accounting", "finance"],
            examples=[LIST_ACCOUNTING_ENTRIES, "list accounting entries"],
        )
        card = AgentCard(
            name="Financial Agent",
            description="Read-only access to sample accounting entries.",
            url=os.getenv("FINANCIAL_AGENT_URL", f"http://localhost:{PORT}/"),
            version="1.0.0",
            default_input_modes=["text"],
            default_output_modes=["text"],
            capabilities=AgentCapabilities(streaming=False),
            skills=[skill],
        )
        return A2AStarletteApplication(
            agent_card=card,
            http_handler=DefaultRequestHandler(
                agent_executor=FinancialAgentExecutor(self),
                task_store=InMemoryTaskStore(),
            ),
        )


class FinancialAgentExecutor(AgentExecutor):
    def __init__(self, agent: FinancialAgent):
        self.agent = agent

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        command = context.get_user_input()
        result = self.agent.invoke(command)
        message = new_agent_text_message(result)
        if command.strip().casefold() in ACCOUNTING_COMMANDS:
            message.parts.append(Part(root=DataPart(data={
                "format": "table",
                "title": ACCOUNTING_TITLE,
                "columns": list(ACCOUNTING_COLUMNS),
                "rows": [list(entry) for entry in ACCOUNTING_ENTRIES],
            })))
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("The accounting entries listing completes immediately.")


if __name__ == "__main__":
    uvicorn.run(FinancialAgent().build_a2a_server().build(), host="0.0.0.0", port=PORT)

import unittest
from unittest.mock import AsyncMock, patch

from ConfigAgent import ConfigAgent


class SemanticJobTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_never_queues_and_clock_stays_local(self):
        agent = ConfigAgent.__new__(ConfigAgent)
        agent.start_new_training = AsyncMock()
        agent.start_new_indexing = AsyncMock()
        with patch("ConfigAgent.urlopen", side_effect=OSError) as health:
            for job in ("indexa", "train"):
                self.assertIn("task semantic:up", await agent.invoke(job))
            self.assertIn("Ara són", await agent.invoke("get_time"))
            self.assertEqual(health.call_count, 2)
        agent.start_new_training.assert_not_awaited()
        agent.start_new_indexing.assert_not_awaited()

    async def test_available_queues_normally(self):
        agent = ConfigAgent.__new__(ConfigAgent)
        agent.start_new_training = AsyncMock()
        agent.start_new_indexing = AsyncMock()
        with patch("ConfigAgent.urlopen") as health:
            health.return_value.__enter__.return_value.status = 200
            await agent.invoke("indexa")
            await agent.invoke("train")
        agent.start_new_training.assert_awaited_once()
        agent.start_new_indexing.assert_awaited_once()

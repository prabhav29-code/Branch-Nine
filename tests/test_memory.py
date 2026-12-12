"""Offline tests for workflow memory, filtering, and bounded contexts."""

import unittest
from uuid import uuid4

from agency.contracts import AgentName, MemoryType, Task, TaskStatus
from agency.memory import ContextBuilder, InMemoryMemoryRepository, WorkflowMemory


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.repo = InMemoryMemoryRepository()
        self.memory = WorkflowMemory(self.repo)
        self.workflow_id = uuid4()

    async def test_add_retrieve_filter_and_secret_sanitization(self) -> None:
        task_id = uuid4()
        entry = await self.memory.add(
            workflow_id=self.workflow_id,
            task_id=task_id,
            source_agent=AgentName.RESEARCH,
            memory_type=MemoryType.SPECIALIST_OUTPUT,
            content={"finding": "A useful fact", "api_key": "must not persist",
                     "text": "Authorization: Bearer abc.def"},
            relevant_agents=[AgentName.BUILDER],
        )
        self.assertNotIn("api_key", entry.content)
        self.assertEqual(entry.content["text"], "Authorization: [REDACTED]")
        self.assertEqual(len(await self.memory.workflow_memory(self.workflow_id)), 1)
        self.assertEqual(len(await self.memory.task_memory(task_id)), 1)
        self.assertEqual(len(await self.memory.agent_memory(self.workflow_id, AgentName.BUILDER)), 1)
        self.assertEqual(len(await self.memory.search(source_agent=AgentName.RESEARCH)), 1)
        self.assertEqual(len(await self.memory.search(memory_type=MemoryType.QA_FINDING)), 0)

    async def test_workflow_and_task_queries_are_isolated(self) -> None:
        task_a, task_b = uuid4(), uuid4()
        workflow_b = uuid4()
        await self.memory.add(workflow_id=self.workflow_id, task_id=task_a,
                              memory_type=MemoryType.NOTE, content={"v": "A"})
        await self.memory.add(workflow_id=workflow_b, task_id=task_b,
                              memory_type=MemoryType.NOTE, content={"v": "B"})
        self.assertEqual([e.content["v"] for e in await self.memory.workflow_memory(self.workflow_id)], ["A"])
        self.assertEqual([e.content["v"] for e in await self.memory.task_memory(task_b)], ["B"])

    async def test_context_includes_only_relevant_and_dependency_memory(self) -> None:
        dependency_id = uuid4()
        await self.memory.add(
            workflow_id=self.workflow_id, task_id=dependency_id,
            source_agent=AgentName.RESEARCH, memory_type=MemoryType.SPECIALIST_OUTPUT,
            content={"step_id": "research", "finding": "Use this result"},
        )
        await self.memory.add(
            workflow_id=self.workflow_id, source_agent=AgentName.CONTENT,
            memory_type=MemoryType.NOTE, content={"note": "not relevant to builder"},
            relevant_agents=[AgentName.CONTENT],
        )
        task = Task(description="Implement based on findings", depends_on=[dependency_id],
                    status=TaskStatus.PENDING)
        package = await ContextBuilder(self.memory).build(task, AgentName.BUILDER, self.workflow_id)
        self.assertEqual(len(package.entries), 1)
        self.assertEqual(list(package.dependency_results.values())[0]["step_id"], "research")

    async def test_context_enforces_entry_and_approximate_size_limits(self) -> None:
        for index in range(6):
            await self.memory.add(
                workflow_id=self.workflow_id, memory_type=MemoryType.NOTE,
                content={"text": f"item-{index}-" + "x" * 800},
                relevant_agents=[AgentName.CEO], importance=max(1, 5 - index),
            )
        package = await ContextBuilder(
            self.memory, max_entries=2, max_approx_chars=1000
        ).build(
            Task(description="Coordinate", task_id=self.workflow_id),
            AgentName.CEO, self.workflow_id,
            task_context={"phase": "final", "extra": "y" * 200},
        )
        self.assertLessEqual(len(package.entries), 2)
        self.assertGreaterEqual(len(package.entries), 1)
        self.assertLessEqual(package.approximate_chars, 1000)
        self.assertEqual(package.as_context()["phase"], "final")
        self.assertLessEqual(len(package.task_context.get("extra", "")), 200)


if __name__ == "__main__":
    unittest.main()

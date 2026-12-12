"""Lightweight lifecycle validation for the in-memory state manager."""

import unittest

from agency.contracts import AgentName, AgentResult, AgentStatus, TaskRequest, TaskStatus
from agency.persistence import InMemoryAgencyRepository
from agency.state import AgencyState


class AgencyStateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.state = AgencyState(InMemoryAgencyRepository())
        self.task = await self.state.create_task(
            TaskRequest(message="Prepare a project brief", task_type="planning", priority=2)
        )

    async def test_task_lifecycle_tracks_agent_progress_and_result(self) -> None:
        assigned = await self.state.assign_task(self.task.task_id, AgentName.PLANNER)
        self.assertEqual(assigned.status, TaskStatus.ASSIGNED)
        self.assertEqual(assigned.assigned_agent, AgentName.PLANNER)
        queued = await self.state.get_agent_state(AgentName.PLANNER)
        self.assertEqual(queued.status, AgentStatus.QUEUED)
        self.assertEqual(queued.location, "queue")

        started = await self.state.start_task(self.task.task_id)
        self.assertEqual(started.status, TaskStatus.RUNNING)
        self.assertIsNotNone(started.started_at)
        working = await self.state.get_agent_state(AgentName.PLANNER)
        self.assertEqual(working.status, AgentStatus.WORKING)
        self.assertEqual(working.location, "workstation")

        await self.state.start_agent_work(
            self.task.task_id, AgentName.PLANNER, "Breaking work into milestones"
        )
        progressed = await self.state.update_progress(
            self.task.task_id, 65, "Milestones drafted"
        )
        self.assertEqual(progressed.progress, 65)

        result = AgentResult(agent=AgentName.PLANNER, summary="Three milestones")
        completed = await self.state.complete_task(self.task.task_id, result)
        self.assertEqual(completed.status, TaskStatus.COMPLETED)
        self.assertEqual(completed.result, result)
        self.assertEqual(completed.agent_results, [result])
        self.assertIsNotNone(completed.completed_at)

        agent_state = await self.state.get_agent_state(AgentName.PLANNER)
        self.assertEqual(agent_state.status, AgentStatus.COMPLETED)
        self.assertEqual(agent_state.location, "results_area")
        self.assertEqual(agent_state.progress, 100)
        self.assertEqual(agent_state.latest_result, result)
        self.assertIsNone(agent_state.current_task_id)

    async def test_fail_and_cancel_are_terminal(self) -> None:
        await self.state.assign_task(self.task.task_id, AgentName.QA)
        failed = await self.state.fail_task(self.task.task_id, "Review unavailable")
        self.assertEqual(failed.status, TaskStatus.FAILED)
        self.assertEqual(failed.error, "Review unavailable")
        with self.assertRaises(ValueError):
            await self.state.cancel_task(self.task.task_id)

        other = await self.state.create_task(TaskRequest(message="Another task"))
        await self.state.assign_task(other.task_id, AgentName.RESEARCH)
        cancelled = await self.state.cancel_task(other.task_id)
        self.assertEqual(cancelled.status, TaskStatus.CANCELLED)
        self.assertIsNotNone(cancelled.completed_at)

    async def test_snapshots_and_lists_are_shared_and_isolated(self) -> None:
        snapshot = await self.state.get_task(self.task.task_id)
        snapshot.description = "changed outside manager"
        stored = await self.state.get_task(self.task.task_id)
        self.assertEqual(stored.description, "Prepare a project brief")
        self.assertEqual(len(await self.state.list_tasks()), 1)
        self.assertEqual(len(await self.state.list_agent_states()), len(AgentName))

    async def test_progress_validation(self) -> None:
        await self.state.assign_task(self.task.task_id, AgentName.DATA)
        await self.state.start_task(self.task.task_id)
        with self.assertRaises(ValueError):
            await self.state.update_progress(self.task.task_id, 101)


if __name__ == "__main__":
    unittest.main()

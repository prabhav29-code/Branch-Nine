"""Offline QA/retry/failure workflow tests."""

import unittest

from agency.config import RetryPolicy
from agency.contracts import (
    AgentName,
    AgentResult,
    AgentTask,
    ExecutionMetadata,
    MemoryType,
    TaskRequest,
    TaskStatus,
)
from agency.memory import WorkflowMemory
from agency.orchestration import OrchestrationError, OrchestrationService
from agency.providers import OpenRouterExecutionError
from agency.persistence import InMemoryAgencyRepository
from agency.state import AgencyState


def provider_failure(agent: AgentName, task: AgentTask, *, retryable: bool, message: str):
    return OpenRouterExecutionError(ExecutionMetadata(
        model=f"mock/{agent.value}", success=False, duration_ms=2,
        agent=agent, task_id=task.task_id, workflow_id=task.workflow_id,
        provider_status_code=429 if retryable else None, attempt=task.attempt,
        retryable=retryable, error_type="TimeoutError" if retryable else "BadRequestError",
        error=message,
    ))


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def _make_root(self, state: AgencyState, description: str = "Do the requested work"):
        return await state.create_task(TaskRequest(message=description))

    async def test_qa_rejection_retries_specialist_with_scoped_feedback(self) -> None:
        state, memory = AgencyState(InMemoryAgencyRepository()), WorkflowMemory()
        root = await self._make_root(state)
        specialist_attempts: list[AgentTask] = []
        qa_attempts = 0

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            nonlocal qa_attempts
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Find facts",
                     "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.CEO and phase == "qa_decision":
                return AgentResult(agent=agent, summary="Retry research",
                                   output={"retry_step_ids": ["research"]})
            if agent == AgentName.RESEARCH:
                specialist_attempts.append(task)
                return AgentResult(agent=agent,
                                   summary=f"Research attempt {task.attempt}",
                                   output={"attempt": task.attempt})
            if agent == AgentName.QA:
                qa_attempts += 1
                if qa_attempts == 1:
                    return AgentResult(agent=agent, summary="Needs a missing citation", output={
                        "review": {"passed": False, "score": 0.4,
                                   "issues": ["Add a supporting citation"],
                                   "missing_requirements": ["citation"],
                                   "recommended_action": "retry",
                                   "feedback_for_retry": "Cite the primary source",
                                   "retry_step_ids": ["research"]}
                    })
                return AgentResult(agent=agent, summary="Pass", output={
                    "review": {"passed": True, "score": 0.95, "issues": [],
                               "recommended_action": "accept", "retry_step_ids": []}
                })
            return AgentResult(agent=agent, summary="Final result")

        result = await OrchestrationService(state, executor, memory).run(root.task_id)
        self.assertTrue(result.qa_review.passed)
        self.assertEqual([t.attempt for t in specialist_attempts], [1, 2])
        retry_context = specialist_attempts[1].context
        qa_memory = [e for e in retry_context["memories"] if e["memory_type"] == "qa_finding"]
        self.assertEqual(qa_memory[0]["content"]["review"]["feedback_for_retry"],
                         "Cite the primary source")
        records = [t for t in await state.list_tasks() if t.task_type == "research"]
        self.assertEqual(records[0].qa_status, "rejected")
        self.assertEqual(records[1].qa_status, "passed")
        self.assertEqual(qa_attempts, 2)

    async def test_qa_rejection_at_attempt_limit_fails_root_and_keeps_feedback(self) -> None:
        state, memory = AgencyState(InMemoryAgencyRepository()), WorkflowMemory()
        root = await self._make_root(state)
        specialist_calls = 0

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            nonlocal specialist_calls
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research",
                     "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.CEO and phase == "qa_decision":
                return AgentResult(agent=agent, summary="Retry", output={"retry_step_ids": ["research"]})
            if agent == AgentName.RESEARCH:
                specialist_calls += 1
                return AgentResult(agent=agent, summary="Unacceptable result")
            if agent == AgentName.QA:
                return AgentResult(agent=agent, summary="Reject", output={"review": {
                    "passed": False, "issues": ["Required analysis missing"],
                    "recommended_action": "retry", "feedback_for_retry": "Add analysis",
                    "retry_step_ids": ["research"]
                }})
            return AgentResult(agent=agent, summary="Should not finalize")

        with self.assertRaises(OrchestrationError):
            await OrchestrationService(
                state, executor, memory, RetryPolicy(max_attempts_per_task=1)
            ).run(root.task_id)
        self.assertEqual(specialist_calls, 1)
        self.assertEqual((await state.get_task(root.task_id)).status, TaskStatus.FAILED)
        research = next(t for t in await state.list_tasks() if t.task_type == "research")
        self.assertEqual(research.qa_status, "rejected")
        qa_memories = await memory.search(workflow_id=root.task_id, memory_type=MemoryType.QA_FINDING)
        self.assertTrue(qa_memories)

    async def test_failed_prerequisite_blocks_dependents(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await self._make_root(state)
        coding_calls = 0

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            nonlocal coding_calls
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research", "agent": "research", "depends_on": []},
                    {"step_id": "content", "description": "Write brief", "agent": "content", "depends_on": []},
                    {"step_id": "build", "description": "Build", "agent": "builder", "depends_on": ["research"]},
                ]}})
            if agent == AgentName.RESEARCH:
                raise provider_failure(agent, task, retryable=False, message="invalid model request")
            if agent == AgentName.CONTENT:
                return AgentResult(agent=agent, summary="Independent brief completed")
            if agent == AgentName.BUILDER:
                coding_calls += 1
                return AgentResult(agent=agent, summary="Should not run")
            return AgentResult(agent=agent, summary="Unexpected call")

        with self.assertRaises(OrchestrationError):
            await OrchestrationService(state, executor, WorkflowMemory()).run(root.task_id)
        tasks = await state.list_tasks()
        builder = next(t for t in tasks if t.task_type == "builder")
        research = next(t for t in tasks if t.task_type == "research")
        self.assertEqual(research.status, TaskStatus.FAILED)
        self.assertEqual(builder.status, TaskStatus.BLOCKED)
        self.assertIn("research", builder.error)
        content = next(t for t in tasks if t.task_type == "content")
        self.assertEqual(content.status, TaskStatus.COMPLETED)
        self.assertEqual((await state.get_agent_state(AgentName.CONTENT)).status.value, "completed")
        self.assertEqual((await state.get_agent_state(AgentName.RESEARCH)).status.value, "failed")
        self.assertEqual((await state.get_agent_state(AgentName.BUILDER)).status.value, "idle")
        self.assertEqual((await state.get_agent_state(AgentName.CEO)).status.value, "idle")
        self.assertFalse(any(
            agent.status.value == "failed"
            for agent in await state.list_agent_states()
            if agent.agent not in {AgentName.RESEARCH}
        ))
        events = await state.list_events(limit=100, workflow_id=root.task_id)
        blocked_event = next(event for event in events if event.event_type.value == "task_blocked")
        self.assertEqual(blocked_event.task_id, builder.task_id)
        self.assertEqual(blocked_event.agent_id, AgentName.BUILDER)
        self.assertEqual(coding_calls, 0)

    async def test_nonretryable_provider_failure_is_not_retried(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await self._make_root(state)
        attempts = 0

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            nonlocal attempts
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research", "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.RESEARCH:
                attempts += 1
                raise provider_failure(agent, task, retryable=False, message="unsupported model")
            return AgentResult(agent=agent, summary="Unexpected call")

        with self.assertRaises(OrchestrationError):
            await OrchestrationService(state, executor, WorkflowMemory()).run(root.task_id)
        self.assertEqual(attempts, 1)
        self.assertEqual((await state.get_agent_state(AgentName.RESEARCH)).status.value, "failed")
        self.assertEqual((await state.get_agent_state(AgentName.CEO)).status.value, "idle")
        events = await state.list_events(limit=100, workflow_id=root.task_id)
        self.assertTrue(any(event.event_type.value == "agent_idle"
                            and event.agent_id == AgentName.CEO for event in events))

    async def test_retryable_provider_failure_recovers_without_failing_agent(self) -> None:
        state, memory = AgencyState(InMemoryAgencyRepository()), WorkflowMemory()
        root = await self._make_root(state)
        research_attempts: list[AgentTask] = []

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research",
                     "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.RESEARCH:
                research_attempts.append(task)
                if task.attempt == 1:
                    raise provider_failure(agent, task, retryable=True, message="429 rate limited")
                return AgentResult(agent=agent, summary="Recovered")
            if agent == AgentName.QA:
                return AgentResult(agent=agent, summary="Pass", output={"review": {
                    "passed": True, "score": 1, "issues": [],
                    "recommended_action": "accept", "retry_step_ids": []
                }})
            if agent == AgentName.CEO:
                return AgentResult(agent=agent, summary="Final")
            return AgentResult(agent=agent, summary="Unexpected call")

        result = await OrchestrationService(
            state, executor, memory, RetryPolicy(max_attempts_per_task=2)
        ).run(root.task_id)
        self.assertEqual(result.summary, "Final")
        self.assertEqual([item.attempt for item in research_attempts], [1, 2])
        self.assertEqual(research_attempts[0].task_id, research_attempts[1].task_id)
        self.assertEqual(research_attempts[0].workflow_id, root.task_id)
        research = next(task for task in await state.list_tasks() if task.task_type == "research")
        self.assertEqual(research.status, TaskStatus.COMPLETED)
        self.assertEqual(research.retry_count, 1)
        self.assertEqual(research.execution_records[0].provider_status_code, 429)
        self.assertTrue(research.execution_records[0].retryable)
        events = await state.list_events(limit=100, workflow_id=root.task_id)
        research_events = [event.event_type.value for event in events if event.task_id == research.task_id]
        retry_index = research_events.index("agent_retrying")
        self.assertIn("agent_started", research_events[retry_index + 1:])

    async def test_retryable_provider_failure_fails_only_after_retry_limit(self) -> None:
        state, memory = AgencyState(InMemoryAgencyRepository()), WorkflowMemory()
        root = await self._make_root(state)
        attempts: list[AgentTask] = []

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research",
                     "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.RESEARCH:
                attempts.append(task)
                raise provider_failure(agent, task, retryable=True, message="429 rate limited")
            return AgentResult(agent=agent, summary="Unexpected call")

        with self.assertRaises(OrchestrationError):
            await OrchestrationService(
                state, executor, memory, RetryPolicy(max_attempts_per_task=2)
            ).run(root.task_id)
        self.assertEqual([item.attempt for item in attempts], [1, 2])
        research = next(task for task in await state.list_tasks() if task.task_type == "research")
        self.assertEqual(research.status, TaskStatus.FAILED)
        self.assertEqual(research.retry_count, 1)
        self.assertEqual(len(research.execution_records), 2)
        self.assertTrue(all(item.provider_status_code == 429 for item in research.execution_records))
        events = await state.list_events(limit=100, workflow_id=root.task_id)
        research_events = [event.event_type.value for event in events if event.task_id == research.task_id]
        self.assertEqual(research_events.count("agent_retrying"), 1)
        self.assertGreater(research_events.index("agent_failed"), research_events.index("agent_retrying"))

    async def test_ceo_provider_failure_exhaustion_marks_ceo_failed(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await self._make_root(state)
        calls: list[int] = []

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            if agent == AgentName.CEO:
                calls.append(task.attempt)
                raise provider_failure(agent, task, retryable=True, message="429 rate limited")
            return AgentResult(agent=agent, summary="Unexpected call")

        with self.assertRaises(OrchestrationError):
            await OrchestrationService(
                state, executor, WorkflowMemory(), RetryPolicy(max_attempts_per_task=2)
            ).run(root.task_id)
        self.assertEqual(calls, [1, 2])
        self.assertEqual((await state.get_agent_state(AgentName.CEO)).status.value, "failed")
        events = await state.list_events(limit=100, workflow_id=root.task_id)
        ceo_events = [event.event_type.value for event in events if event.agent_id == AgentName.CEO]
        self.assertIn("agent_retrying", ceo_events)
        self.assertIn("agent_failed", ceo_events)


if __name__ == "__main__":
    unittest.main()

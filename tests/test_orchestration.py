"""Deterministic orchestration validation without OpenRouter credentials."""

import asyncio
import unittest

from agency.contracts import (
    AgentName,
    ExecutionMetadata,
    AgentResult,
    AgentTask,
    ExecutionPlan,
    PlanStep,
    TaskRequest,
    TaskStatus,
)
from agency.orchestration import (
    OrchestrationError, OrchestrationService, _enforce_specialist_routes,
)
from agency.memory import WorkflowMemory
from agency.providers import OpenRouterExecutionError
from agency.config import RetryPolicy
from agency.persistence import InMemoryAgencyRepository
from agency.state import AgencyState


class OrchestrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_obvious_planner_role_mismatches_are_corrected_and_recorded(self) -> None:
        plan = ExecutionPlan(steps=[
            PlanStep(step_id="research", description="Research firms with verified URLs",
                     agent=AgentName.RESEARCH),
            PlanStep(step_id="analysis", description="Rank firms with a rubric",
                     agent=AgentName.BUILDER, depends_on=["research"]),
            PlanStep(step_id="drafts", description="Write personalized outreach emails",
                     agent=AgentName.BUILDER, depends_on=["analysis"]),
        ])
        corrected, changes = _enforce_specialist_routes(plan)
        self.assertEqual(
            [step.agent for step in corrected.steps],
            [AgentName.RESEARCH, AgentName.DATA, AgentName.CONTENT],
        )
        self.assertEqual(
            [(change["step_id"], change["from_agent"], change["to_agent"])
             for change in changes],
            [("analysis", "builder", "data"), ("drafts", "builder", "content")],
        )

    async def test_objective_with_missing_ceo_route_falls_back_to_planner(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(
            message="Find 10 potential customers", source="office"
        ))
        calls: list[tuple[AgentName, AgentTask]] = []

        async def mock_executor(agent: AgentName, task: AgentTask) -> AgentResult:
            calls.append((agent, task))
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Objective needs execution", output={
                    "requires_planning": False, "direct_agent": "Name",
                })
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Customer research plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Find potential customers",
                     "agent": "research", "depends_on": []},
                ]}})
            if agent == AgentName.CEO and phase == "route_review":
                return AgentResult(agent=agent, summary="Plan approved")
            if agent == AgentName.RESEARCH:
                return AgentResult(agent=agent, summary="Research report", output={
                    "sources": [{"url": "https://example.org", "title": "Evidence"}]
                })
            if agent == AgentName.QA:
                return AgentResult(agent=agent, summary="Research reviewed", output={
                    "review": {"passed": True, "issues": [], "retry_step_ids": []},
                })
            if agent == AgentName.CEO:
                return AgentResult(agent=agent, summary="Customer research report.")
            raise AssertionError(f"Unexpected agent: {agent}")

        result = await OrchestrationService(state, mock_executor).run(root.task_id)
        self.assertEqual(result.summary, "Customer research report.")
        self.assertEqual(calls[0][0], AgentName.CEO)
        self.assertEqual(calls[0][1].task_id, root.task_id)
        self.assertEqual(calls[0][1].context["phase"], "intake")
        self.assertEqual([agent for agent, _ in calls], [
            AgentName.CEO, AgentName.PLANNER, AgentName.CEO,
            AgentName.RESEARCH, AgentName.QA, AgentName.CEO,
        ])
        completed_root = await state.get_task(root.task_id)
        self.assertEqual(completed_root.assigned_agent, AgentName.CEO)
        self.assertEqual(completed_root.status, TaskStatus.COMPLETED)

    async def test_greeting_is_answered_by_ceo_without_planner_or_qa(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Hi Michael", source="office"))
        calls: list[AgentName] = []

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            calls.append(agent)
            self.assertEqual(task.context["phase"], "intake")
            return AgentResult(agent=agent, summary="Hi! What can I help you with?", output={
                "requires_planning": False, "direct_agent": None,
            })

        result = await OrchestrationService(state, executor).run(root.task_id)
        self.assertEqual(calls, [AgentName.CEO])
        self.assertEqual(result.summary, "Hi! What can I help you with?")
        self.assertIsNone(result.qa_review)
        self.assertEqual((await state.get_task(root.task_id)).status, TaskStatus.COMPLETED)

    async def test_greeting_meta_classification_is_replaced_with_natural_reply(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Hi Michael", source="office"))

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            return AgentResult(agent=agent,
                summary="This is a simple greeting. No planning or workflow is needed.",
                output={"requires_planning": False, "direct_agent": None})

        result = await OrchestrationService(state, executor).run(root.task_id)
        self.assertEqual(result.summary, "Hi! I'm Michael. What would you like us to work on?")
        self.assertEqual(
            result.final_result.output["conversation_response_source"],
            "deterministic_safety_fallback",
        )
        self.assertEqual((await state.get_task(root.task_id)).status, TaskStatus.COMPLETED)

    async def test_cancelled_provider_workflow_records_terminal_state_and_releases_agent(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="A request that will be cancelled"))
        started = asyncio.Event()

        async def blocked_executor(agent: AgentName, task: AgentTask) -> AgentResult:
            started.set()
            await asyncio.Event().wait()

        run = asyncio.create_task(OrchestrationService(state, blocked_executor).run(root.task_id))
        await asyncio.wait_for(started.wait(), timeout=1)
        run.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run
        cancelled = await state.get_task(root.task_id)
        workflow = await state.get_workflow(root.task_id)
        ceo = await state.get_agent_state(AgentName.CEO)
        self.assertEqual(cancelled.status, TaskStatus.CANCELLED)
        self.assertEqual(workflow.status.value, "cancelled")
        self.assertEqual(ceo.status.value, "idle")
        self.assertTrue(any(event.event_type.value == "workflow_cancelled"
                            for event in await state.recent_events(workflow_id=root.task_id)))

    async def test_planner_invalid_role_gets_one_bounded_correction(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Find business prospects"))
        planner_attempts: list[AgentTask] = []
        calls: list[AgentName] = []

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            calls.append(agent)
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Needs a plan", output={
                    "requires_planning": True,
                })
            if agent == AgentName.PLANNER:
                planner_attempts.append(task)
                role = "planner" if task.attempt == 1 else "research"
                return AgentResult(agent=agent, summary="Plan generated", output={
                    "plan": {"steps": [{
                        "step_id": "prospects", "description": "Find business prospects",
                        "agent": role, "depends_on": [],
                    }]},
                })
            if agent == AgentName.CEO and phase == "route_review":
                return AgentResult(agent=agent, summary="Approved")
            if agent == AgentName.RESEARCH:
                return AgentResult(agent=agent, summary="Found sourced prospects", output={
                    "sources": [{"url": "https://example.org", "title": "Evidence"}],
                })
            if agent == AgentName.QA:
                return AgentResult(agent=agent, summary="Review passed", output={
                    "review": {"passed": True, "issues": [], "retry_step_ids": []},
                })
            if agent == AgentName.CEO:
                return AgentResult(agent=agent, summary="Verified final report")
            raise AssertionError(f"Unexpected agent: {agent}")

        result = await OrchestrationService(
            state, executor, retry_policy=RetryPolicy(max_attempts_per_task=2)
        ).run(root.task_id)
        self.assertEqual([task.attempt for task in planner_attempts], [1, 2])
        self.assertIn("exact IDs", planner_attempts[1].context["validation_feedback"])
        self.assertEqual(calls, [
            AgentName.CEO, AgentName.PLANNER, AgentName.PLANNER, AgentName.CEO,
            AgentName.RESEARCH, AgentName.QA, AgentName.CEO,
        ])
        planner_task = next(task for task in await state.list_tasks()
                            if task.task_type == "planning")
        self.assertEqual(planner_task.status, TaskStatus.COMPLETED)
        self.assertEqual(planner_task.retry_count, 1)
        planner_events = [event for event in await state.recent_events(workflow_id=root.task_id)
                          if event.task_id == planner_task.task_id]
        self.assertEqual(sum(event.event_type.value == "agent_retrying"
                             for event in planner_events), 1)
        self.assertTrue(result.qa_review.passed)

    async def test_ceo_planner_specialists_qa_and_final_synthesis(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        memory = WorkflowMemory()
        root = await state.create_task(TaskRequest(message="Research then implement"))
        calls: list[tuple[AgentName, AgentTask]] = []

        async def mock_executor(agent: AgentName, task: AgentTask) -> AgentResult:
            calls.append((agent, task))
            if agent == AgentName.CEO and task.context.get("phase") == "intake":
                output = {"requires_planning": True}
                summary = "Plan this request"
            elif agent == AgentName.PLANNER:
                # Deliberately list the dependent coding step first; the workflow
                # must honor dependencies instead of plan-list order.
                output = {"plan": {"steps": [
                    {"step_id": "build", "description": "Implement findings",
                     "agent": "builder", "depends_on": ["research"]},
                    {"step_id": "research", "description": "Find relevant facts",
                     "agent": "research", "depends_on": []},
                ]}}
                summary = "Two-step plan"
            elif agent == AgentName.QA:
                output = {"review": {"passed": True, "issues": [], "retry_step_ids": []}}
                summary = "Requirements satisfied"
            elif agent == AgentName.CEO and task.context.get("phase") == "route_review":
                output = {"approved": True}
                summary = "Plan approved"
            elif agent == AgentName.CEO:
                output = {}
                summary = "Final coordinated answer"
            else:
                output = {"received_dependencies": list(task.context.get("dependency_results", {}))}
                summary = f"Completed {agent.value} work"
            return AgentResult(agent=agent, summary=summary, output=output)

        result = await OrchestrationService(state, mock_executor, memory).run(root.task_id)

        names = [agent for agent, _ in calls]
        self.assertEqual(
            names,
            [AgentName.CEO, AgentName.PLANNER, AgentName.CEO, AgentName.RESEARCH,
             AgentName.BUILDER, AgentName.QA, AgentName.CEO],
        )
        builder_call = next(task for agent, task in calls if agent == AgentName.BUILDER)
        dependency_values = list(builder_call.context["dependency_results"].values())
        self.assertEqual(dependency_values[0]["step_id"], "research")
        self.assertTrue(result.qa_review.passed)
        self.assertEqual(result.summary, "Final coordinated answer")

        tasks = await state.list_tasks()
        subtasks = [task for task in tasks if task.parent_task_id == root.task_id]
        self.assertEqual(len(subtasks), 5)  # planner, two specialists, QA, monitor
        research = next(task for task in subtasks if task.task_type == "research")
        builder = next(task for task in subtasks if task.task_type == "builder")
        monitor = next(task for task in subtasks if task.task_type == "monitor")
        self.assertEqual(builder.depends_on, [research.task_id])
        self.assertEqual(builder.status, TaskStatus.COMPLETED)
        self.assertEqual(monitor.status, TaskStatus.COMPLETED)
        self.assertTrue(any(result.agent == AgentName.MONITOR
                            for result in (await state.get_task(root.task_id)).agent_results))
        self.assertEqual((await state.get_task(root.task_id)).status, TaskStatus.COMPLETED)
        memories = await memory.workflow_memory(root.task_id)
        memory_types = {entry.memory_type.value for entry in memories}
        self.assertTrue({"user_request", "plan", "specialist_output", "qa_finding", "final_result"}
                        <= memory_types)
        qa_call = next(task for agent, task in calls if agent == AgentName.QA)
        qa_memory_types = {entry["memory_type"] for entry in qa_call.context["memories"]}
        self.assertIn("user_request", qa_memory_types)
        self.assertIn("specialist_output", qa_memory_types)

    async def test_retryable_failure_is_recorded_and_retried_once_in_place(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Perform a research task"))
        research_attempts: list[AgentTask] = []

        async def mock_executor(agent: AgentName, task: AgentTask) -> AgentResult:
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research topic",
                     "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.RESEARCH:
                research_attempts.append(task)
                if task.attempt == 1:
                    raise OpenRouterExecutionError(ExecutionMetadata(
                        model="mock/research", success=False, duration_ms=1,
                        agent=agent, task_id=task.task_id,
                        workflow_id=task.workflow_id, attempt=task.attempt,
                        provider_status_code=429,
                        retryable=True, error_type="TimeoutError",
                        error="temporary research failure",
                    ))
                return AgentResult(agent=agent, summary="Research complete")
            if agent == AgentName.QA:
                return AgentResult(agent=agent, summary="Pass", output={
                    "review": {"passed": True, "issues": [], "retry_step_ids": []}
                })
            return AgentResult(agent=agent, summary="Final answer")

        result = await OrchestrationService(state, mock_executor).run(root.task_id)
        self.assertEqual([task.attempt for task in research_attempts], [1, 2])
        self.assertEqual(research_attempts[0].task_id, research_attempts[1].task_id)
        self.assertEqual(result.summary, "Final answer")
        research_tasks = [task for task in await state.list_tasks()
                          if task.task_type == "research"]
        self.assertEqual(len(research_tasks), 1)
        self.assertEqual(research_tasks[0].status, TaskStatus.COMPLETED)
        self.assertEqual(research_tasks[0].retry_count, 1)
        self.assertEqual(len(research_tasks[0].execution_records), 1)
        self.assertEqual(research_tasks[0].execution_records[0].provider_status_code, 429)
        events = await state.recent_events(workflow_id=root.task_id)
        self.assertIn("agent_retrying", [event.event_type.value for event in events])

    async def test_failure_propagates_when_ceo_declines_retry(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Research topic"))

        async def mock_executor(agent: AgentName, task: AgentTask) -> AgentResult:
            if agent == AgentName.CEO and task.context.get("phase") == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research topic",
                     "agent": "research", "depends_on": []}
                ]}})
            if agent == AgentName.RESEARCH:
                raise OpenRouterExecutionError(ExecutionMetadata(
                    model="mock/research", success=False, duration_ms=1,
                    agent=agent, task_id=task.task_id, attempt=task.attempt,
                    retryable=False, error_type="BadRequestError",
                    error="provider unavailable",
                ))
            return AgentResult(agent=agent, summary="Unexpected call")

        with self.assertRaises(OrchestrationError):
            await OrchestrationService(state, mock_executor).run(root.task_id)
        records = await state.list_tasks()
        failed = [task for task in records if task.task_type == "research"]
        self.assertEqual(failed[0].status, TaskStatus.FAILED)
        self.assertIn("provider unavailable", failed[0].error)
        self.assertEqual((await state.get_task(root.task_id)).status, TaskStatus.FAILED)


if __name__ == "__main__":
    unittest.main()

"""End-to-end offline proof of CEO -> planner -> specialist -> QA -> repair -> final."""

import unittest

from agency.contracts import (
    AgentName,
    AgentResult,
    AgentTask,
    TaskRequest,
    TaskStatus,
)
from agency.memory import WorkflowMemory
from agency.orchestration import OrchestrationService
from agency.persistence import InMemoryAgencyRepository
from agency.state import AgencyState


class FullWorkflowRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_workflow_repairs_rejected_specialist_and_returns_final(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        memory = WorkflowMemory()
        root = await state.create_task(TaskRequest(
            message="Find three potential customers and prepare a short outreach brief",
            source="office",
        ))
        calls: list[tuple[AgentName, str, int]] = []
        qa_attempts = 0

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            nonlocal qa_attempts
            phase = str(task.context.get("phase"))
            calls.append((agent, phase, task.attempt))
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Needs a plan", output={
                    "requires_planning": True,
                })
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Discovery plan", output={"plan": {
                    "steps": [{
                        "step_id": "discovery",
                        "description": "Find potential customers with sources",
                        "agent": "research",
                        "depends_on": [],
                    }]
                }})
            if agent == AgentName.CEO and phase == "route_review":
                return AgentResult(agent=agent, summary="Plan approved")
            if agent == AgentName.CEO and phase == "qa_decision":
                return AgentResult(agent=agent, summary="Repair the missing evidence", output={
                    "retry_step_ids": ["discovery"],
                })
            if agent == AgentName.RESEARCH:
                if phase == "qa_retry":
                    assert any(
                        entry.memory_type.value == "qa_finding"
                        for entry in await memory.workflow_memory(root.task_id)
                    )
                    return AgentResult(
                        agent=agent,
                        summary="Three qualified prospects with cited evidence",
                        output={
                            "prospects": ["Acme", "Globex", "Initech"],
                            "sources": [{"url": "https://example.org/acme", "title": "Acme"}],
                            "tool_execution": {"web_search_requests": 1},
                        },
                    )
                return AgentResult(
                    agent=agent,
                    summary="Preliminary list without citations",
                    output={"prospects": ["Acme"]},
                )
            if agent == AgentName.QA:
                qa_attempts += 1
                if qa_attempts == 1:
                    return AgentResult(agent=agent, summary="Missing evidence", output={
                        "review": {
                            "passed": False,
                            "score": 0.4,
                            "issues": ["Missing source URLs"],
                            "recommended_action": "retry",
                            "feedback_for_retry": "Cite each prospect source",
                            "retry_step_ids": ["discovery"],
                        }
                    })
                return AgentResult(agent=agent, summary="Repaired work passes", output={
                    "review": {
                        "passed": True,
                        "score": 0.95,
                        "issues": [],
                        "recommended_action": "accept",
                        "retry_step_ids": [],
                    }
                })
            if agent == AgentName.CEO and phase == "final":
                return AgentResult(
                    agent=agent,
                    summary="Final outreach brief with three verified prospects.",
                )
            raise AssertionError(f"Unexpected call: {agent} {phase}")

        result = await OrchestrationService(state, executor, memory).run(root.task_id)

        self.assertEqual(result.summary, "Final outreach brief with three verified prospects.")
        self.assertTrue(result.qa_review.passed)
        self.assertEqual(qa_attempts, 2)
        self.assertIn((AgentName.RESEARCH, "specialist", 1), calls)
        self.assertIn((AgentName.RESEARCH, "qa_retry", 2), calls)
        self.assertIn((AgentName.CEO, "qa_decision", 1), calls)
        self.assertEqual(calls[-1], (AgentName.CEO, "final", 1))
        completed_root = await state.get_task(root.task_id)
        self.assertEqual(completed_root.status, TaskStatus.COMPLETED)
        permanent = next(
            task for task in await state.list_tasks()
            if task.workflow_position == "discovery"
        )
        self.assertEqual(permanent.qa_status, "rejected")
        self.assertEqual(permanent.status, TaskStatus.COMPLETED)
        repairs = [
            task for task in await state.list_tasks()
            if task.description.startswith("QA retry:")
        ]
        self.assertEqual(len(repairs), 1)
        self.assertEqual(repairs[0].status, TaskStatus.COMPLETED)
        self.assertEqual(repairs[0].qa_status, "passed")
        monitor_task = next(
            task for task in await state.list_tasks()
            if task.task_type == "monitor"
        )
        self.assertEqual(monitor_task.status, TaskStatus.COMPLETED)


if __name__ == "__main__":
    unittest.main()

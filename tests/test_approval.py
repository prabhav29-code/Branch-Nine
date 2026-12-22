"""Human approval gate before any workflow deliverable can be released."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from agency import api
from agency.contracts import (
    AgentName,
    AgentResult,
    AgentTask,
    ApprovalDecisionRequest,
    ApprovalStatus,
    DeliveryRequest,
    TaskRequest,
    WorkflowStatus,
)
from agency.orchestration import OrchestrationService
from agency.persistence import InMemoryAgencyRepository, SQLiteAgencyRepository
from agency.state import AgencyState


async def _complete_workflow(state: AgencyState) -> tuple[object, object]:
    root = await state.create_task(TaskRequest(message="Write a launch brief", source="office"))

    async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
        phase = task.context.get("phase")
        if agent == AgentName.CEO and phase == "intake":
            return AgentResult(agent=agent, summary="Plan it", output={"requires_planning": True})
        if agent == AgentName.PLANNER:
            return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [{
                "step_id": "draft", "description": "Draft the brief",
                "agent": "content", "depends_on": [],
            }]}})
        if agent == AgentName.CEO and phase == "route_review":
            return AgentResult(agent=agent, summary="Approved")
        if agent == AgentName.CONTENT:
            return AgentResult(agent=agent, summary="Draft copy")
        if agent == AgentName.QA:
            return AgentResult(agent=agent, summary="Pass", output={"review": {
                "passed": True, "issues": [], "retry_step_ids": [],
            }})
        return AgentResult(agent=agent, summary="Final customer-ready brief")

    result = await OrchestrationService(state, executor).run(root.task_id)
    workflow = await state.get_workflow(root.task_id)
    return result, workflow


class ApprovalGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_workflow_waits_for_approval_and_blocks_delivery(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        result, workflow = await _complete_workflow(state)
        self.assertEqual(result.summary, "Final customer-ready brief")
        self.assertEqual(workflow.status, WorkflowStatus.COMPLETED)
        self.assertEqual(workflow.approval_status, ApprovalStatus.PENDING)
        self.assertIsNone(workflow.delivered_at)
        pending = await state.list_pending_approvals()
        self.assertEqual([item.workflow_id for item in pending], [workflow.workflow_id])

        with self.assertRaises(PermissionError):
            await state.deliver_workflow(workflow.workflow_id, customer="Acme")

        approved = await state.approve_workflow(
            workflow.workflow_id, reviewer="Alex", note="Looks good"
        )
        self.assertEqual(approved.approval_status, ApprovalStatus.APPROVED)
        self.assertEqual(approved.approved_by, "Alex")
        self.assertIsNone(approved.delivered_at)
        self.assertEqual(await state.list_pending_approvals(), [])

        delivered = await state.deliver_workflow(
            workflow.workflow_id, customer="Acme", note="Sent via portal"
        )
        self.assertIsNotNone(delivered.delivered_at)
        self.assertEqual(delivered.delivered_to, "Acme")
        self.assertEqual(delivered.delivered_by, "Alex")
        with self.assertRaises(ValueError):
            await state.deliver_workflow(workflow.workflow_id, customer="Acme")

        events = await state.recent_events(workflow_id=workflow.workflow_id, limit=200)
        types = [event.event_type.value for event in events]
        self.assertIn("approval_requested", types)
        self.assertIn("approval_approved", types)
        self.assertIn("deliverable_delivered", types)

    async def test_rejected_workflow_cannot_be_delivered_and_approval_persists(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "agency.sqlite3"
            state = AgencyState(SQLiteAgencyRepository(db_path))
            _result, workflow = await _complete_workflow(state)
            rejected = await state.reject_workflow(
                workflow.workflow_id, reviewer="Alex", note="Needs a rewrite"
            )
            self.assertEqual(rejected.approval_status, ApprovalStatus.REJECTED)
            with self.assertRaises(PermissionError):
                await state.deliver_workflow(workflow.workflow_id)
            with self.assertRaises(ValueError):
                await state.approve_workflow(workflow.workflow_id)

            restarted = AgencyState(SQLiteAgencyRepository(db_path))
            recovered = await restarted.get_workflow(workflow.workflow_id)
            self.assertEqual(recovered.approval_status, ApprovalStatus.REJECTED)
            self.assertEqual(recovered.approval_note, "Needs a rewrite")

    async def test_greeting_is_not_queued_for_customer_delivery_approval(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Hi Michael", source="office"))

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            return AgentResult(agent=agent, summary="Hi!", output={
                "requires_planning": False, "direct_agent": None,
            })

        await OrchestrationService(state, executor).run(root.task_id)
        workflow = await state.get_workflow(root.task_id)
        self.assertEqual(workflow.approval_status, ApprovalStatus.NOT_REQUIRED)

    async def test_api_enforces_approval_before_delivery(self) -> None:
        test_state = AgencyState(InMemoryAgencyRepository())
        _result, workflow = await _complete_workflow(test_state)
        with patch.object(api, "state", test_state):
            pending = await api.get_pending_approvals()
            self.assertEqual(len(pending), 1)
            with self.assertRaises(api.HTTPException) as blocked:
                await api.deliver_workflow(
                    workflow.workflow_id, DeliveryRequest(customer="Acme")
                )
            self.assertEqual(blocked.exception.status_code, 409)
            self.assertIn("approval", blocked.exception.detail.lower())

            approved = await api.approve_workflow(
                workflow.workflow_id,
                ApprovalDecisionRequest(reviewer="Alex", note="Approved"),
            )
            self.assertEqual(approved.approval_status, ApprovalStatus.APPROVED)
            delivered = await api.deliver_workflow(
                workflow.workflow_id, DeliveryRequest(customer="Acme")
            )
            self.assertIsNotNone(delivered.delivered_at)

            with self.assertRaises(api.HTTPException) as missing:
                await api.approve_workflow(
                    uuid4(), ApprovalDecisionRequest(reviewer="Alex")
                )
            self.assertEqual(missing.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()

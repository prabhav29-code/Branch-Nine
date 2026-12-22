"""Creed answers operational questions only from real persisted records."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agency import api
from agency.contracts import (
    AgentName,
    AgentResult,
    AgentTask,
    CreedQuestionRequest,
    GmailReply,
    TaskRequest,
)
from agency.monitoring import answer_creed_question
from agency.orchestration import OrchestrationService
from agency.persistence import InMemoryAgencyRepository, SQLiteAgencyRepository
from agency.state import AgencyState


async def _seed_records(state: AgencyState) -> None:
    root = await state.create_task(TaskRequest(
        message="Prepare the launch brief for the Acme renewal", source="office"
    ))

    async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
        phase = task.context.get("phase")
        if agent == AgentName.CEO and phase == "intake":
            return AgentResult(agent=agent, summary="Plan it", output={"requires_planning": True})
        if agent == AgentName.PLANNER:
            return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [{
                "step_id": "draft", "description": "Draft the launch brief",
                "agent": "content", "depends_on": [],
            }]}})
        if agent == AgentName.CEO and phase == "route_review":
            return AgentResult(agent=agent, summary="Approved")
        if agent == AgentName.CONTENT:
            return AgentResult(agent=agent, summary="Draft ready")
        if agent == AgentName.QA:
            return AgentResult(agent=agent, summary="Pass", output={"review": {
                "passed": True, "issues": [], "retry_step_ids": [],
            }})
        return AgentResult(agent=agent, summary="Final launch brief")

    await OrchestrationService(state, executor).run(root.task_id)

    failed = await state.create_task(TaskRequest(
        message="Sync vendor invoices overnight", source="office"
    ))
    await state.assign_task(failed.task_id, AgentName.DATA)
    await state.start_task(failed.task_id, AgentName.DATA)
    await state.fail_task(failed.task_id, "Vendor API returned HTTP 503 after 3 retries")

    await state.record_gmail_reply(GmailReply(
        message_id="gmail-message-1",
        thread_id="thread-1",
        sender="Dana Buyer <dana@acme.example>",
        recipients="pam@agency.example",
        subject="Re: Launch brief feedback",
        snippet="Looks good, please send the final version.",
    ))


class CreedQuestionTests(unittest.IsolatedAsyncioTestCase):
    async def test_answers_are_derived_from_tasks_workflows_approvals_and_gmail(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        await _seed_records(state)

        failed = await answer_creed_question(state, "What failed?")
        self.assertEqual(failed.answered_from, "persisted_records")
        self.assertIn("Sync vendor invoices overnight", failed.answer)
        self.assertIn("Vendor API returned HTTP 503", failed.answer)
        self.assertIn("Failed/blocked/cancelled tasks", failed.answer)
        self.assertGreaterEqual(failed.record_counts["tasks"], 2)
        self.assertTrue(any(item.kind == "task" and item.status == "failed"
                            for item in failed.evidence))

        approval = await answer_creed_question(state, "What is waiting for approval?")
        self.assertIn("Prepare the launch brief for the Acme renewal", approval.answer)
        self.assertIn("1 pending approval", approval.answer)
        self.assertTrue(any(item.kind == "workflow" and item.workflow_id is not None
                            for item in approval.evidence))
        self.assertGreaterEqual(approval.record_counts["notifications"], 1)

        gmail = await answer_creed_question(state, "Any Gmail replies?")
        self.assertIn("Dana Buyer", gmail.answer)
        self.assertIn("Re: Launch brief feedback", gmail.answer)
        self.assertTrue(any(item.kind == "gmail_reply" for item in gmail.evidence))

        specific = await answer_creed_question(state, "Tell me about the launch brief")
        self.assertIn("launch brief", specific.answer.lower())
        self.assertTrue(specific.evidence)

    async def test_unknown_topic_never_invents_an_answer(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        await _seed_records(state)
        answer = await answer_creed_question(state, "What happened with zzzquantum?")
        self.assertIn("I found no persisted records matching zzzquantum", answer.answer)
        self.assertIn("will not invent an answer", answer.answer)
        self.assertEqual(answer.evidence, [])

    async def test_creed_answers_survive_restart_from_sqlite_and_api_validates(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "agency.sqlite3"
            state = AgencyState(SQLiteAgencyRepository(db_path))
            await _seed_records(state)

            restarted = AgencyState(SQLiteAgencyRepository(db_path))
            await restarted.initialize()
            with patch.object(api, "state", restarted):
                answer = await api.ask_creed(CreedQuestionRequest(
                    question="What is waiting for approval?"
                ))
                self.assertIn("Prepare the launch brief for the Acme renewal", answer.answer)
                self.assertEqual(answer.record_counts["gmail_replies"], 1)
                with self.assertRaises(api.HTTPException) as blank:
                    await api.ask_creed(CreedQuestionRequest(question="   "))
                self.assertEqual(blank.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()

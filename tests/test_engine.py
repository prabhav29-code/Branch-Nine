"""Update 11 durability, event, monitoring, API, and concurrency coverage."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agency import api
from agency.contracts import (
    AgentName,
    AgentResult,
    AgentStatus,
    AgencyEventType,
    AgentTask,
    ExecutionMetadata,
    ProviderAttemptMetadata,
    TaskRequest,
    TaskStatus,
    VoiceSpeechRequest,
    VoiceTranscriptionRequest,
    WorkflowStatus,
)
from agency.monitoring import build_monitor_report
from agency.orchestration import OrchestrationService
from agency.persistence import InMemoryAgencyRepository, SQLiteAgencyRepository
from agency.state import AgencyState


class PersistentEngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tempdir.name) / "agency-test.sqlite3"

    async def asyncTearDown(self) -> None:
        self.tempdir.cleanup()

    async def test_sqlite_persists_task_agent_workflow_and_events_across_restart(self) -> None:
        state = AgencyState(SQLiteAgencyRepository(self.db_path))
        task = await state.create_task(TaskRequest(message="Persist this workflow"))
        await state.assign_task(task.task_id, AgentName.RESEARCH)
        await state.start_task(task.task_id)
        await state.update_progress(task.task_id, 40, "Collecting sources")
        result = AgentResult(agent=AgentName.RESEARCH, summary="Research complete")
        await state.complete_task(task.task_id, result)

        restarted = AgencyState(SQLiteAgencyRepository(self.db_path))
        await restarted.initialize()
        recovered = await restarted.get_task(task.task_id)
        self.assertEqual(recovered.status, TaskStatus.COMPLETED)
        self.assertEqual(recovered.source, "api")
        self.assertEqual(recovered.result.summary, "Research complete")
        self.assertEqual(recovered.progress, 100)
        agent = await restarted.get_agent_state(AgentName.RESEARCH)
        self.assertEqual(agent.status, AgentStatus.COMPLETED)
        self.assertEqual(agent.latest_result.summary, "Research complete")
        workflow = await restarted.get_workflow(task.task_id)
        self.assertEqual(workflow.status, WorkflowStatus.COMPLETED)
        events = await restarted.recent_events(workflow_id=task.task_id)
        self.assertEqual(
            [event.event_type for event in events],
            [AgencyEventType.TASK_CREATED, AgencyEventType.TASK_ASSIGNED,
             AgencyEventType.AGENT_QUEUED, AgencyEventType.AGENT_STARTED,
             AgencyEventType.TASK_PROGRESS,
             AgencyEventType.AGENT_COMPLETED, AgencyEventType.WORKFLOW_COMPLETED],
        )
        self.assertEqual(sorted(event.sequence for event in events),
                         [event.sequence for event in events])

    async def test_events_redact_secrets_and_publish_to_subscribers(self) -> None:
        state = AgencyState(SQLiteAgencyRepository(self.db_path))
        queue = await state.events.subscribe()
        task = await state.create_task(TaskRequest(
            message="OPENROUTER_API_KEY=sk-or-v1-abcdef123456"
        ))
        self.assertNotIn("sk-or-v1-abcdef123456", task.description)
        event = await queue.get()
        self.assertEqual(event.event_type, AgencyEventType.TASK_CREATED)
        await state.assign_task(task.task_id, AgentName.CEO)
        await state.start_task(task.task_id)
        await state.fail_task(task.task_id, "OPENROUTER_API_KEY=sk-or-v1-abcdef123456")
        events = await state.recent_events(workflow_id=task.task_id)
        self.assertIn(AgencyEventType.AGENT_FAILED, [event.event_type for event in events])
        self.assertIn(AgencyEventType.WORKFLOW_FAILED, [event.event_type for event in events])
        serialized = " ".join(event.model_dump_json() for event in events)
        self.assertNotIn("sk-or-v1-abcdef123456", serialized)
        self.assertIn("[REDACTED]", serialized)
        report = await build_monitor_report(state)
        self.assertEqual(len(report.failures), 1)
        await state.events.unsubscribe(queue)

    async def test_provider_execution_metadata_is_persisted_and_emitted(self) -> None:
        state = AgencyState(SQLiteAgencyRepository(self.db_path))
        task = await state.create_task(TaskRequest(message="provider event"))
        record = ExecutionMetadata(
            agent=AgentName.CONTENT, task_id=task.task_id, workflow_id=task.workflow_id,
            model="configured/content-route", provider="omniroute",
            actual_provider="connected-provider", fallback_from="openrouter",
            fallback_reason="rate_limit_429", success=True, duration_ms=123,
            provider_attempts=[
                ProviderAttemptMetadata(
                    provider="openrouter", model="primary/model", success=False,
                    duration_ms=45, provider_status_code=429, retryable=True,
                    error_type="RateLimitError", error="rate limited",
                ),
                ProviderAttemptMetadata(
                    provider="omniroute", model="configured/content-route", success=True,
                    duration_ms=78,
                ),
            ],
        )
        await state.add_execution_record(task.task_id, record)
        recovered = await state.get_task(task.task_id)
        self.assertEqual(recovered.execution_records[0].provider, "omniroute")
        self.assertEqual(
            [attempt.provider_status_code for attempt in recovered.execution_records[0].provider_attempts],
            [429, None],
        )
        events = await state.recent_events(workflow_id=task.workflow_id)
        event = next(item for item in events if item.event_type == AgencyEventType.MODEL_EXECUTION)
        self.assertEqual(event.agent_id, AgentName.CONTENT)
        self.assertEqual(event.metadata["fallback_reason"], "rate_limit_429")
        self.assertEqual(event.metadata["actual_provider"], "connected-provider")
        self.assertEqual(len(event.metadata["provider_attempts"]), 2)

    async def test_task_results_are_sanitized_before_persistence(self) -> None:
        state = AgencyState(SQLiteAgencyRepository(self.db_path))
        task = await state.create_task(TaskRequest(message="sanitize result"))
        await state.assign_task(task.task_id, AgentName.RESEARCH)
        await state.start_task(task.task_id)
        await state.complete_task(task.task_id, AgentResult(
            agent=AgentName.RESEARCH,
            summary="Token sk-or-v1-abcdef123456 must be removed",
            output={"api_key": "sk-or-v1-abcdef123456", "safe": "finding"},
        ))
        recovered = await state.get_task(task.task_id)
        payload = recovered.model_dump_json()
        self.assertNotIn("sk-or-v1-abcdef123456", payload)
        self.assertNotIn("api_key", payload)

    async def test_monitor_and_api_functions_read_structured_state(self) -> None:
        test_state = AgencyState(InMemoryAgencyRepository())
        task = await test_state.create_task(TaskRequest(message="Expose API state"))
        await test_state.assign_task(task.task_id, AgentName.RESEARCH)
        with patch.object(api, "state", test_state):
            overview = await api.get_agency_state()
            models = await api.get_agent_models()
            report = await build_monitor_report(test_state)
            detail = await api.get_workflow(task.task_id)
            recent = await api.get_recent_events(limit=100)
            activity = await api.get_agent_activity(AgentName.RESEARCH, limit=100)
            stream = await api.stream_events()
        self.assertEqual(overview.active_workflows, 1)
        self.assertEqual(models["research"]["model"], "google/gemma-4-26b-a4b-it:free")
        self.assertEqual(models["research"]["provider"], "openrouter")
        self.assertFalse(any("key" in field.lower() for field in models["research"]))
        self.assertEqual(report.status, "active")
        self.assertEqual(len(report.waiting_tasks), 1)
        self.assertEqual(detail.workflow.workflow_id, task.task_id)
        self.assertIn("/tasks/{task_id}/result", {route.path for route in api.app.routes})
        self.assertTrue(recent)
        self.assertTrue(activity)
        self.assertEqual(stream.media_type, "text/event-stream")
        self.assertEqual(stream.headers["cache-control"], "no-cache")
        self.assertEqual(len(test_state.events._subscribers), 1)
        self.assertTrue((await anext(stream.body_iterator)).startswith(":"))
        await stream.body_iterator.aclose()
        self.assertEqual(len(test_state.events._subscribers), 0)

    async def test_voice_api_routes_use_provider_and_return_safe_results(self) -> None:
        with patch.object(api, "transcribe_voice_audio", return_value="A short request") as transcribe:
            response = await api.transcribe_voice(VoiceTranscriptionRequest(
                audio_base64="YQ==", audio_format="webm"
            ))
        self.assertEqual(response, {"text": "A short request"})
        transcribe.assert_awaited_once_with("YQ==", "webm")

        with patch.object(api, "synthesize_voice_audio", return_value=(b"audio", "audio/mpeg")) as speech:
            response = await api.synthesize_voice(VoiceSpeechRequest(text="Speak this"))
        self.assertEqual(response.body, b"audio")
        self.assertEqual(response.media_type, "audio/mpeg")
        self.assertEqual(response.headers["cache-control"], "no-store")
        speech.assert_awaited_once_with("Speak this")

    async def test_voice_api_returns_safe_provider_failure(self) -> None:
        from agency.providers import OpenRouterAudioError
        with patch.object(api, "transcribe_voice_audio", side_effect=OpenRouterAudioError(
            "transcription", "fish-audio/transcribe-2-pro:free", "rate limited", 429,
            retryable=True,
        )):
            with self.assertRaises(api.HTTPException) as caught:
                await api.transcribe_voice(VoiceTranscriptionRequest(
                    audio_base64="YQ==", audio_format="wav"
                ))
        self.assertEqual(caught.exception.status_code, 503)
        self.assertNotIn("Bearer", caught.exception.detail)

    async def test_independent_specialists_overlap_and_qa_waits_until_complete(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await state.create_task(TaskRequest(message="Do two independent simple tasks"))
        active = 0
        maximum_active = 0
        specialist_finished: set[AgentName] = set()

        async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
            nonlocal active, maximum_active
            phase = task.context.get("phase")
            if agent == AgentName.CEO and phase == "intake":
                return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
            if agent == AgentName.PLANNER:
                return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [
                    {"step_id": "research", "description": "Research task",
                     "agent": "research", "depends_on": []},
                    {"step_id": "content", "description": "Content task",
                     "agent": "content", "depends_on": []},
                ]}})
            if agent == AgentName.CEO and phase == "route_review":
                return AgentResult(agent=agent, summary="Plan approved")
            if agent in {AgentName.RESEARCH, AgentName.CONTENT}:
                active += 1
                maximum_active = max(maximum_active, active)
                await asyncio.sleep(0.03)
                active -= 1
                specialist_finished.add(agent)
                return AgentResult(agent=agent, summary=f"{agent.value} complete")
            if agent == AgentName.QA:
                self.assertEqual(specialist_finished, {AgentName.RESEARCH, AgentName.CONTENT})
                return AgentResult(agent=agent, summary="QA passed", output={
                    "review": {"passed": True, "issues": [], "retry_step_ids": []}
                })
            return AgentResult(agent=agent, summary="Final answer")

        result = await OrchestrationService(state, executor).run(root.task_id)
        self.assertEqual(maximum_active, 2)
        self.assertTrue(result.qa_review.passed)
        self.assertEqual((await state.get_workflow(root.task_id)).status,
                         WorkflowStatus.COMPLETED)
        types = [e.event_type for e in await state.recent_events(workflow_id=root.task_id)]
        self.assertIn(AgencyEventType.QA_STARTED, types)
        self.assertIn(AgencyEventType.QA_PASSED, types)
        self.assertIn(AgencyEventType.WORKFLOW_COMPLETED, types)
        self.assertIn(AgentStatus.COMPLETED, [a.status for a in await state.list_agent_states()])
        tasks = await state.list_tasks()
        steps = [task for task in tasks if task.workflow_step_index is not None]
        self.assertEqual({task.workflow_step_count for task in steps}, {2})
        self.assertEqual({task.workflow_position for task in steps}, {"research", "content"})


if __name__ == "__main__":
    unittest.main()

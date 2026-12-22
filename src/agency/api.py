"""Backend API shared by future laptop and phone clients."""

import asyncio
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from agency.config import ConfigurationError, load_settings
from agency.contracts import (
    AgentName, AgentResult, AgentState, AgencyEvent, AgencyOverview,
    ApprovalDecisionRequest, CreedAnswer, CreedQuestionRequest, DeliveryRequest,
    GmailPollResult, GmailReply, GmailStatus, MonitorReport, Notification,
    TaskRecord, TaskRequest, VoiceSpeechRequest, VoiceTranscriptionRequest,
    WorkflowDetail, WorkflowState,
)
from agency.gmail_monitor import gmail_monitor
from agency.logging_config import configure_logging
from agency.monitoring import answer_creed_question, build_monitor_report
from agency.state import state
from agency.providers import (
    OpenRouterAudioError, synthesize_voice_audio, transcribe_voice_audio,
)
from agency.workflows.ceo import handle_user_message


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = load_settings(require_api_key=False)
    configure_logging(settings.log_level)
    await state.initialize()
    await gmail_monitor.start(state, settings)
    try:
        yield
    finally:
        await gmail_monitor.stop()


app = FastAPI(title="Multi-Agent Agency API", version="0.1.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
async def home() -> RedirectResponse:
    return RedirectResponse(url="/office/", status_code=307)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/agents", response_model=list[AgentState])
async def get_agents() -> list[AgentState]:
    return await state.list_agent_states()


@app.get("/agent-models")
async def get_agent_models() -> dict[str, dict[str, str]]:
    """Expose the active non-secret model routing map to the shared office UI."""
    settings = load_settings(require_api_key=False)
    roles = (
        AgentName.CEO, AgentName.PLANNER, AgentName.RESEARCH, AgentName.BUILDER,
        AgentName.DATA, AgentName.CONTENT, AgentName.QA, AgentName.MONITOR,
    )
    return {
        agent.value: {"provider": "openrouter", "model": settings.models[agent]}
        for agent in roles
    }


@app.get("/agency", response_model=AgencyOverview)
async def get_agency_state() -> AgencyOverview:
    return await state.overview()


@app.get("/monitor", response_model=MonitorReport)
async def get_monitor_report() -> MonitorReport:
    return await build_monitor_report(state)


@app.post("/creed/ask", response_model=CreedAnswer)
async def ask_creed(request: CreedQuestionRequest) -> CreedAnswer:
    """Creed answers operational questions from real persisted records only."""
    try:
        return await answer_creed_question(state, request.question)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/gmail/status", response_model=GmailStatus)
async def get_gmail_status() -> GmailStatus:
    """Read-only Gmail monitoring status; disabled until credentials exist."""
    return await gmail_monitor.status()


@app.get("/gmail/replies", response_model=list[GmailReply])
async def get_gmail_replies(
    limit: int = Query(default=25, ge=1, le=200),
) -> list[GmailReply]:
    return await state.list_gmail_replies(limit=limit)


@app.post("/gmail/poll", response_model=GmailPollResult)
async def poll_gmail() -> GmailPollResult:
    """Trigger one read-only Gmail check. Does nothing unless enabled + configured."""
    return await gmail_monitor.poll_once()


@app.get("/agents/{agent_name}", response_model=AgentState)
async def get_agent_state(agent_name: AgentName) -> AgentState:
    return await state.get_agent_state(agent_name)


@app.get("/tasks", response_model=list[TaskRecord])
async def get_tasks() -> list[TaskRecord]:
    return await state.list_tasks()


@app.get("/tasks/active", response_model=list[TaskRecord])
async def get_active_tasks() -> list[TaskRecord]:
    return await state.list_active_tasks()


@app.post("/tasks", response_model=TaskRecord, status_code=202)
async def create_task(request: TaskRequest) -> TaskRecord:
    task = await state.create_task(request)
    asyncio.create_task(handle_user_message(state, task.task_id))
    return task


@app.get("/tasks/{task_id}", response_model=TaskRecord)
async def get_task(task_id: UUID) -> TaskRecord:
    task = await state.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.get("/tasks/{task_id}/result", response_model=AgentResult)
async def get_task_result(task_id: UUID) -> AgentResult:
    task = await state.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.result is None:
        raise HTTPException(status_code=409, detail="Task has no final result yet")
    return task.result


@app.post("/voice/transcriptions")
async def transcribe_voice(request: VoiceTranscriptionRequest) -> dict[str, str]:
    try:
        text = await transcribe_voice_audio(request.audio_base64, request.audio_format)
    except ConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OpenRouterAudioError as exc:
        status = 503 if exc.retryable else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"text": text}


@app.post("/voice/speech")
async def synthesize_voice(request: VoiceSpeechRequest) -> Response:
    try:
        audio, content_type = await synthesize_voice_audio(request.text)
    except ConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OpenRouterAudioError as exc:
        status = 503 if exc.retryable else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return Response(content=audio, media_type=content_type,
                    headers={"Cache-Control": "no-store"})


@app.get("/workflows", response_model=list[WorkflowState])
async def get_workflows() -> list[WorkflowState]:
    return await state.list_workflows()


@app.get("/workflows/{workflow_id}", response_model=WorkflowDetail)
async def get_workflow(workflow_id: UUID) -> WorkflowDetail:
    detail = await state.workflow_detail(workflow_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return detail


@app.get("/approvals", response_model=list[WorkflowState])
async def get_pending_approvals() -> list[WorkflowState]:
    """Completed workflows waiting for a human before customer delivery."""
    return await state.list_pending_approvals()


@app.post("/workflows/{workflow_id}/approve", response_model=WorkflowState)
async def approve_workflow(
    workflow_id: UUID, decision: ApprovalDecisionRequest,
) -> WorkflowState:
    try:
        return await state.approve_workflow(
            workflow_id, reviewer=decision.reviewer, note=decision.note
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Workflow not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/workflows/{workflow_id}/reject", response_model=WorkflowState)
async def reject_workflow(
    workflow_id: UUID, decision: ApprovalDecisionRequest,
) -> WorkflowState:
    try:
        return await state.reject_workflow(
            workflow_id, reviewer=decision.reviewer, note=decision.note
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Workflow not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/workflows/{workflow_id}/deliver", response_model=WorkflowState)
async def deliver_workflow(
    workflow_id: UUID, delivery: DeliveryRequest,
) -> WorkflowState:
    try:
        return await state.deliver_workflow(
            workflow_id, customer=delivery.customer, note=delivery.note
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Workflow not found") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/notifications", response_model=list[Notification])
async def get_notifications(
    limit: int = Query(default=50, ge=1, le=500),
    unread_only: bool = False,
) -> list[Notification]:
    """In-app operational notifications (never sent by email)."""
    return await state.list_notifications(limit=limit, unread_only=unread_only)


@app.post("/notifications/read-all")
async def read_all_notifications() -> dict[str, int]:
    return {"updated": await state.mark_all_notifications_read()}


@app.post("/notifications/{notification_id}/read", response_model=Notification)
async def read_notification(notification_id: UUID) -> Notification:
    try:
        return await state.mark_notification_read(notification_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Notification not found") from exc


@app.get("/events", response_model=list[AgencyEvent])
async def get_recent_events(
    limit: int = Query(default=100, ge=1, le=500),
    workflow_id: UUID | None = None,
    agent_id: AgentName | None = None,
) -> list[AgencyEvent]:
    return await state.recent_events(limit=limit, workflow_id=workflow_id, agent_id=agent_id)


@app.get("/agents/{agent_name}/activity", response_model=list[AgencyEvent])
async def get_agent_activity(
    agent_name: AgentName, limit: int = Query(default=100, ge=1, le=500)
) -> list[AgencyEvent]:
    return await state.agent_activity(agent_name, limit=limit)


@app.get("/events/stream")
async def stream_events() -> StreamingResponse:
    event_hub = state.events
    queue = await event_hub.subscribe()

    async def generate() -> AsyncIterator[str]:
        try:
            yield ": agency event stream connected\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield (
                    f"id: {event.sequence}\n"
                    f"event: {event.event_type.value}\n"
                    f"data: {event.model_dump_json()}\n\n"
                )
        finally:
            await event_hub.unsubscribe(queue)

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/tasks/{task_id}/cancel", response_model=TaskRecord)
async def cancel_task(task_id: UUID) -> TaskRecord:
    try:
        return await state.cancel_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


_frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
app.mount("/office", StaticFiles(directory=_frontend_dir, html=True), name="office")

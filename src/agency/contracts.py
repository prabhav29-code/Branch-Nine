"""Typed contracts shared by agents and backend clients."""

from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator


class AgentName(StrEnum):
    CEO = "ceo"
    PLANNER = "planner"
    RESEARCH = "research"
    BUILDER = "builder"
    DATA = "data"
    CONTENT = "content"
    QA = "qa"
    MONITOR = "monitor"
    VOICE = "voice"


class AgentStatus(StrEnum):
    IDLE = "idle"
    QUEUED = "queued"
    WORKING = "working"
    WAITING = "waiting"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRYING = "retrying"
    # Legacy values remain parseable for persisted snapshots and API clients.
    RUNNING = "running"
    SUCCEEDED = "succeeded"


class TaskStatus(StrEnum):
    PENDING = "pending"
    ASSIGNED = "assigned"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


class WorkflowStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ApprovalStatus(StrEnum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class AgencyEventType(StrEnum):
    TASK_CREATED = "task_created"
    TASK_ASSIGNED = "task_assigned"
    TASK_PROGRESS = "task_progress"
    TASK_BLOCKED = "task_blocked"
    TASK_CANCELLED = "task_cancelled"
    AGENT_QUEUED = "agent_queued"
    AGENT_STARTED = "agent_started"
    AGENT_WAITING = "agent_waiting"
    AGENT_COMPLETED = "agent_completed"
    AGENT_FAILED = "agent_failed"
    AGENT_IDLE = "agent_idle"
    AGENT_RETRYING = "agent_retrying"
    MODEL_EXECUTION = "model_execution"
    QA_STARTED = "qa_started"
    QA_PASSED = "qa_passed"
    QA_REJECTED = "qa_rejected"
    WORKFLOW_COMPLETED = "workflow_completed"
    WORKFLOW_FAILED = "workflow_failed"
    WORKFLOW_CANCELLED = "workflow_cancelled"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_APPROVED = "approval_approved"
    APPROVAL_REJECTED = "approval_rejected"
    DELIVERABLE_DELIVERED = "deliverable_delivered"
    NOTIFICATION_CREATED = "notification_created"
    GMAIL_REPLY_RECEIVED = "gmail_reply_received"


class TaskRequest(BaseModel):
    message: str = Field(min_length=1)
    source: str = "api"
    task_type: str = "general"
    priority: int = Field(default=3, ge=1, le=5)


class VoiceTranscriptionRequest(BaseModel):
    audio_base64: str = Field(min_length=1, max_length=20_971_520)
    audio_format: Literal["wav", "mp3", "flac", "m4a", "mp4", "webm", "ogg"]


class VoiceSpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ApprovalDecisionRequest(BaseModel):
    reviewer: str = Field(default="operator", min_length=1, max_length=120)
    note: str = Field(default="", max_length=2000)


class DeliveryRequest(BaseModel):
    customer: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=2000)


class AgentTask(BaseModel):
    task_id: UUID
    workflow_id: UUID | None = None
    agent: AgentName
    objective: str
    context: dict[str, object] = Field(default_factory=dict)
    attempt: int = Field(default=1, ge=1)


class ProviderAttemptMetadata(BaseModel):
    """Safe record of one provider leg within a single agent request."""

    provider: str
    model: str
    success: bool
    duration_ms: int = Field(ge=0)
    provider_status_code: int | None = None
    retryable: bool = False
    error_type: str | None = None
    error: str | None = None


class ExecutionMetadata(BaseModel):
    model: str
    success: bool
    duration_ms: int
    agent: AgentName | None = None
    task_id: UUID | None = None
    workflow_id: UUID | None = None
    provider_status_code: int | None = None
    provider: str = "openrouter"
    actual_provider: str | None = None
    fallback_from: str | None = None
    fallback_reason: str | None = None
    attempt: int = Field(default=1, ge=1)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    retryable: bool = False
    error_type: str | None = None
    error: str | None = None
    provider_attempts: list[ProviderAttemptMetadata] = Field(default_factory=list)


class AgentResult(BaseModel):
    agent: AgentName
    summary: str
    output: dict[str, object] = Field(default_factory=dict)
    handoff_to: AgentName | None = None
    execution: ExecutionMetadata | None = None


class AgentState(BaseModel):
    agent: AgentName
    status: AgentStatus = AgentStatus.IDLE
    location: str = "lobby"
    current_task_id: UUID | None = None
    current_work: str | None = None
    last_activity: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    progress: int = Field(default=0, ge=0, le=100)
    latest_result: AgentResult | None = None
    latest_error: str | None = None
    workflow_id: UUID | None = None
    retry_count: int = 0
    latest_event_id: UUID | None = None
    latest_event_type: AgencyEventType | None = None


class Task(BaseModel):
    task_id: UUID = Field(default_factory=uuid4)
    task_type: str = "general"
    description: str
    source: str = "api"
    workflow_id: UUID | None = None
    workflow_position: str | None = None
    workflow_step_index: int | None = None
    workflow_step_count: int | None = None
    status: TaskStatus = TaskStatus.PENDING
    assigned_agent: AgentName | None = None
    parent_task_id: UUID | None = None
    depends_on: list[UUID] = Field(default_factory=list)
    priority: int = Field(default=3, ge=1, le=5)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: datetime | None = None
    completed_at: datetime | None = None
    progress: int = Field(default=0, ge=0, le=100)
    result: AgentResult | None = None
    agent_results: list[AgentResult] = Field(default_factory=list)
    execution_records: list[ExecutionMetadata] = Field(default_factory=list)
    qa_status: str | None = None
    qa_feedback: list[str] = Field(default_factory=list)
    error: str | None = None
    retry_count: int = 0
    max_attempts: int = 1


# Kept as an import-compatible name for existing backend clients.
TaskRecord = Task
AgentStatusView = AgentState


class WorkflowState(BaseModel):
    workflow_id: UUID
    root_task_id: UUID
    description: str
    status: WorkflowStatus = WorkflowStatus.ACTIVE
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime | None = None
    progress: int = Field(default=0, ge=0, le=100)
    error: str | None = None
    # Human approval gates customer delivery. Defaults keep legacy persisted
    # workflows loadable without a schema rewrite.
    approval_status: ApprovalStatus = ApprovalStatus.NOT_REQUIRED
    approval_requested_at: datetime | None = None
    approved_at: datetime | None = None
    approved_by: str | None = None
    approval_note: str | None = None
    delivered_at: datetime | None = None
    delivered_to: str | None = None
    delivered_by: str | None = None
    delivery_note: str | None = None


class AgencyEvent(BaseModel):
    event_id: UUID = Field(default_factory=uuid4)
    sequence: int = 0
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    workflow_id: UUID | None = None
    task_id: UUID | None = None
    agent_id: AgentName | None = None
    event_type: AgencyEventType
    status: str
    message: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


class Notification(BaseModel):
    """In-app operational notification. No email transport is triggered."""

    notification_id: UUID = Field(default_factory=uuid4)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    severity: Literal["info", "warning", "error"] = "info"
    category: str = "operations"
    title: str
    message: str
    workflow_id: UUID | None = None
    task_id: UUID | None = None
    agent_id: AgentName | None = None
    read: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)


class AgencyOverview(BaseModel):
    status: str
    active_workflows: int
    active_tasks: int
    waiting_tasks: int
    completed_tasks: int
    failed_tasks: int
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    agents: list[AgentState] = Field(default_factory=list)


class MonitorReport(BaseModel):
    status: str
    active_agents: list[AgentState] = Field(default_factory=list)
    waiting_tasks: list[Task] = Field(default_factory=list)
    completed_tasks: list[Task] = Field(default_factory=list)
    failures: list[Task] = Field(default_factory=list)
    retrying_agents: list[AgentState] = Field(default_factory=list)
    workflow_progress: dict[str, int] = Field(default_factory=dict)
    current_workflows: list[WorkflowState] = Field(default_factory=list)
    latest_events: list[AgencyEvent] = Field(default_factory=list)


class WorkflowDetail(BaseModel):
    workflow: WorkflowState
    tasks: list[Task] = Field(default_factory=list)
    recent_events: list[AgencyEvent] = Field(default_factory=list)


class CreedQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class CreedEvidence(BaseModel):
    kind: Literal["task", "workflow", "agent", "event", "notification", "gmail_reply"]
    record_id: str
    label: str
    status: str | None = None
    summary: str | None = None
    occurred_at: datetime | None = None
    workflow_id: UUID | None = None


class CreedAnswer(BaseModel):
    question: str
    answer: str
    evidence: list[CreedEvidence] = Field(default_factory=list)
    record_counts: dict[str, int] = Field(default_factory=dict)
    answered_from: Literal["persisted_records"] = "persisted_records"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class GmailReply(BaseModel):
    """Read-only snapshot of one Gmail message; no send/draft operations exist."""

    message_id: str
    thread_id: str | None = None
    sender: str = ""
    recipients: str = ""
    subject: str = ""
    snippet: str = ""
    received_at: datetime | None = None
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class GmailStatus(BaseModel):
    enabled: bool = False
    configured: bool = False
    running: bool = False
    read_only: bool = True
    user_email: str | None = None
    poll_seconds: int = 60
    lookback_days: int = 3
    last_check_at: datetime | None = None
    last_error: str | None = None
    new_messages_last_poll: int = 0
    stored_messages: int = 0
    note: str = "Read-only Gmail monitoring. No emails are sent or modified."


class GmailPollResult(BaseModel):
    polled: bool
    new_messages: int = 0
    reason: str | None = None
    status: GmailStatus


SPECIALIST_AGENTS = {
    AgentName.RESEARCH,
    AgentName.BUILDER,
    AgentName.DATA,
    AgentName.CONTENT,
}


class PlanStep(BaseModel):
    step_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    agent: AgentName
    depends_on: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def specialist_only(self) -> "PlanStep":
        if self.agent not in SPECIALIST_AGENTS:
            raise ValueError("Plan steps must route to a specialist agent")
        if self.step_id in self.depends_on:
            raise ValueError("A plan step cannot depend on itself")
        return self


class ExecutionPlan(BaseModel):
    steps: list[PlanStep] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_step_ids(self) -> "ExecutionPlan":
        ids = [step.step_id for step in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Plan step IDs must be unique")
        return self


class QAReview(BaseModel):
    passed: bool
    score: float | None = Field(default=None, ge=0, le=1)
    confidence: float | None = Field(default=None, ge=0, le=1)
    issues: list[str] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)
    recommended_action: str = "accept"
    feedback_for_retry: str | None = None
    retry_step_ids: list[str] = Field(default_factory=list)


class OrchestrationResult(BaseModel):
    task_id: UUID
    summary: str
    specialist_results: list[AgentResult]
    qa_review: QAReview | None
    final_result: AgentResult


class MemoryType(StrEnum):
    USER_REQUEST = "user_request"
    CEO_DECISION = "ceo_decision"
    PLAN = "plan"
    TASK_RESULT = "task_result"
    SPECIALIST_OUTPUT = "specialist_output"
    QA_FINDING = "qa_finding"
    FINAL_RESULT = "final_result"
    NOTE = "note"


class MemoryEntry(BaseModel):
    memory_id: UUID = Field(default_factory=uuid4)
    workflow_id: UUID
    task_id: UUID | None = None
    source_agent: AgentName | None = None
    memory_type: MemoryType
    content: dict[str, object]
    importance: int = Field(default=3, ge=1, le=5)
    relevant_agents: list[AgentName] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AgentContextPackage(BaseModel):
    workflow_id: UUID
    task_id: UUID
    agent: AgentName
    entries: list[MemoryEntry] = Field(default_factory=list)
    dependency_results: dict[str, dict[str, object]] = Field(default_factory=dict)
    task_context: dict[str, object] = Field(default_factory=dict)
    approximate_chars: int = Field(default=0, ge=0)

    def as_context(self) -> dict[str, object]:
        dependency_task_ids = set(self.dependency_results)
        memory_entries = [
            entry for entry in self.entries
            if not (str(entry.task_id) in dependency_task_ids
                    and entry.memory_type in {MemoryType.TASK_RESULT, MemoryType.SPECIALIST_OUTPUT})
        ]
        return {
            "workflow_id": str(self.workflow_id),
            "task_id": str(self.task_id),
            "agent": self.agent.value,
            "memories": [entry.model_dump(mode="json") for entry in memory_entries],
            "dependency_results": self.dependency_results,
            "approximate_chars": self.approximate_chars,
            **self.task_context,
        }

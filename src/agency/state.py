"""Persistent central task, workflow, agent, and event state."""

import asyncio
from datetime import datetime, timezone
from uuid import UUID

from agency.contracts import (
    AgentName,
    AgentResult,
    AgentState,
    AgentStatus,
    AgencyEvent,
    AgencyEventType,
    AgencyOverview,
    ApprovalStatus,
    ExecutionMetadata,
    GmailReply,
    Notification,
    Task,
    TaskRequest,
    TaskStatus,
    WorkflowDetail,
    WorkflowState,
    WorkflowStatus,
)
from agency.events import EventHub, safe_event_value
from agency.persistence import AgencyRepository, SQLiteAgencyRepository


_TERMINAL_TASKS = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.BLOCKED}
_ACTIVE_TASKS = {TaskStatus.PENDING, TaskStatus.ASSIGNED, TaskStatus.RUNNING}


class AgencyState:
    """State facade; callers depend on domain operations, not a storage engine."""

    def __init__(self, repository: AgencyRepository | None = None) -> None:
        self.repository = repository or SQLiteAgencyRepository()
        self.events = EventHub()
        self._lock = asyncio.Lock()
        self._initialized = False
        self._tasks: dict[UUID, Task] = {}
        self._agents = {name: AgentState(agent=name) for name in AgentName}
        self._workflows: dict[UUID, WorkflowState] = {}
        self._notifications: dict[UUID, Notification] = {}
        self._gmail_replies: dict[str, GmailReply] = {}

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self._lock:
            if self._initialized:
                return
            await self.repository.initialize()
            tasks, agents, workflows = await self.repository.load_snapshot()
            self._tasks = {task.task_id: task for task in tasks}
            self._agents = {agent.agent: agent for agent in agents}
            self._workflows = {workflow.workflow_id: workflow for workflow in workflows}
            stored_notifications = await self.repository.list_notifications(limit=1000)
            # Keep oldest -> newest so bounded pruning drops the oldest item.
            self._notifications = {
                item.notification_id: item for item in reversed(stored_notifications)
            }
            stored_replies = await self.repository.list_gmail_replies(limit=1000)
            self._gmail_replies = {item.message_id: item for item in reversed(stored_replies)}
            for name in AgentName:
                if name not in self._agents:
                    self._agents[name] = AgentState(agent=name)
                    await self.repository.save_agent(self._agents[name])
            self._initialized = True

    async def _ready(self) -> None:
        if not self._initialized:
            await self.initialize()

    async def create_task(self, request: TaskRequest) -> Task:
        await self._ready()
        async with self._lock:
            safe_description = str(safe_event_value(request.message))
            task = Task(description=safe_description, source=request.source, task_type=request.task_type,
                        priority=request.priority)
            task.workflow_id = task.task_id
            now = datetime.now(timezone.utc)
            workflow = WorkflowState(
                workflow_id=task.task_id, root_task_id=task.task_id,
                description=safe_description, created_at=now, updated_at=now,
            )
            self._tasks[task.task_id] = task
            self._workflows[workflow.workflow_id] = workflow
            await self.repository.save_task(task)
            await self.repository.save_workflow(workflow)
            await self._emit(
                AgencyEventType.TASK_CREATED, task, status=task.status.value,
                message="Workflow task created", metadata={"task_type": task.task_type},
            )
            return task.model_copy(deep=True)

    async def create_child_task(
        self, parent_task_id: UUID, description: str, task_type: str,
        priority: int, depends_on: list[UUID], max_attempts: int = 1,
        workflow_position: str | None = None, workflow_step_index: int | None = None,
        workflow_step_count: int | None = None,
    ) -> Task:
        await self._ready()
        async with self._lock:
            parent = self._get_task(parent_task_id)
            task = Task(
                description=str(safe_event_value(description)), task_type=task_type, priority=priority,
                parent_task_id=parent_task_id, workflow_id=parent.workflow_id or parent.task_id,
                depends_on=list(depends_on), max_attempts=max_attempts,
                workflow_position=workflow_position, workflow_step_index=workflow_step_index,
                workflow_step_count=workflow_step_count,
            )
            self._tasks[task.task_id] = task
            await self.repository.save_task(task)
            await self._emit(
                AgencyEventType.TASK_CREATED, task, status=task.status.value,
                message="Workflow child task created", metadata={"task_type": task.task_type},
            )
            return task.model_copy(deep=True)

    async def assign_task(self, task_id: UUID, agent: AgentName) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            self._require_nonterminal(task)
            if task.status not in (TaskStatus.PENDING, TaskStatus.ASSIGNED):
                raise ValueError("Only pending tasks can be assigned")
            previous = task.assigned_agent
            if previous is not None and previous != agent:
                view = self._agents[previous]
                if view.current_task_id == task_id:
                    await self._set_agent(previous, AgentStatus.IDLE, task, None)
            task.assigned_agent = agent
            task.status = TaskStatus.ASSIGNED
            task.error = None
            self._touch(task)
            await self.repository.save_task(task)
            await self._emit(AgencyEventType.TASK_ASSIGNED, task, agent_id=agent,
                             status=task.status.value, message="Task assigned")
            await self._set_agent(agent, AgentStatus.QUEUED, task, "Queued for work")
            await self._emit(AgencyEventType.AGENT_QUEUED, task, agent_id=agent,
                             status=AgentStatus.QUEUED.value, message="Agent queued")
            return task.model_copy(deep=True)

    async def mark_waiting(self, task_id: UUID, agent: AgentName, reason: str) -> AgentState:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            if task.assigned_agent is None:
                task.assigned_agent = agent
                task.status = TaskStatus.ASSIGNED
                self._touch(task)
                await self.repository.save_task(task)
                await self._emit(AgencyEventType.TASK_ASSIGNED, task, agent_id=agent,
                                 status=task.status.value, message="Task assigned; waiting for dependencies")
            if self._agents[agent].status != AgentStatus.WORKING:
                await self._set_agent(agent, AgentStatus.WAITING, task, reason)
            await self._emit(AgencyEventType.AGENT_WAITING, task, agent_id=agent,
                             status=AgentStatus.WAITING.value, message=reason)
            return self._agents[agent].model_copy(deep=True)

    async def mark_retrying(self, task_id: UUID, agent: AgentName, attempt: int) -> None:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            task.retry_count = max(task.retry_count, attempt - 1)
            self._touch(task)
            await self.repository.save_task(task)
            await self._set_agent(agent, AgentStatus.RETRYING, task,
                                  f"Retry attempt {attempt}", retry_count=task.retry_count)
            await self._emit(AgencyEventType.AGENT_RETRYING, task, agent_id=agent,
                             status=AgentStatus.RETRYING.value, message="Agent retrying",
                             metadata={"attempt": attempt})

    async def start_task(self, task_id: UUID, agent: AgentName | None = None) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            self._require_nonterminal(task)
            worker = agent or task.assigned_agent
            if worker is None:
                raise ValueError("Assign a task before starting it")
            if task.assigned_agent not in (None, worker):
                raise ValueError("Task is assigned to a different agent")
            task.assigned_agent = worker
            task.status = TaskStatus.RUNNING
            task.started_at = task.started_at or datetime.now(timezone.utc)
            self._touch(task)
            await self.repository.save_task(task)
            await self._set_agent(worker, AgentStatus.WORKING, task, task.description)
            event_type = (AgencyEventType.QA_STARTED if task.task_type == "qa"
                          else AgencyEventType.AGENT_STARTED)
            await self._emit(event_type, task, agent_id=worker,
                             status=AgentStatus.WORKING.value, message="Agent started work")
            return task.model_copy(deep=True)

    async def update_progress(self, task_id: UUID, progress: int, note: str | None = None) -> Task:
        await self._ready()
        if not 0 <= progress <= 100:
            raise ValueError("Progress must be between 0 and 100")
        async with self._lock:
            task = self._get_task(task_id)
            if task.status != TaskStatus.RUNNING:
                raise ValueError("Progress can only be updated on a running task")
            task.progress = progress
            self._touch(task)
            await self.repository.save_task(task)
            if task.assigned_agent is not None:
                await self._set_agent(task.assigned_agent, AgentStatus.WORKING, task,
                                      note, progress=progress)
            await self._emit(
                AgencyEventType.TASK_PROGRESS, task, agent_id=task.assigned_agent,
                status=task.status.value, message=note or "Task progress updated",
                metadata={"progress": progress},
            )
            return task.model_copy(deep=True)

    async def complete_task(self, task_id: UUID, result: AgentResult) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            if task.status != TaskStatus.RUNNING:
                raise ValueError("Only running tasks can be completed")
            now = datetime.now(timezone.utc)
            result = _safe_result(result)
            task.result = result
            task.agent_results.append(result)
            task.status = TaskStatus.COMPLETED
            task.progress = 100
            task.completed_at = now
            task.error = None
            self._touch(task, now)
            await self.repository.save_task(task)
            if task.assigned_agent is not None:
                await self._set_agent(task.assigned_agent, AgentStatus.COMPLETED, task, None,
                                      progress=100, result=result, now=now)
                await self._emit(AgencyEventType.AGENT_COMPLETED, task,
                                 agent_id=task.assigned_agent,
                                 status=AgentStatus.COMPLETED.value,
                                 message="Agent completed task")
            if task.task_id == (task.workflow_id or task.task_id):
                await self._set_workflow_status(task, WorkflowStatus.COMPLETED, now=now)
                await self._emit(AgencyEventType.WORKFLOW_COMPLETED, task,
                                 status=WorkflowStatus.COMPLETED.value,
                                 message="Workflow completed")
            else:
                await self._refresh_workflow_progress(task.workflow_id)
            return task.model_copy(deep=True)

    async def resolve_task_retry(self, task_id: UUID, result: AgentResult) -> Task:
        """Mark the planned logical task complete after a retry child succeeds."""
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            if task.status != TaskStatus.FAILED:
                raise ValueError("Only a failed task can be resolved by a retry")
            now = datetime.now(timezone.utc)
            task.status = TaskStatus.COMPLETED
            result = _safe_result(result)
            task.result = result
            task.agent_results.append(result)
            task.error = None
            task.progress = 100
            task.retry_count = max(task.retry_count, 1)
            task.completed_at = now
            self._touch(task, now)
            await self.repository.save_task(task)
            if task.assigned_agent is not None:
                await self._emit(AgencyEventType.AGENT_COMPLETED, task,
                                 agent_id=task.assigned_agent,
                                 status=AgentStatus.COMPLETED.value,
                                 message="Task completed after retry")
            return task.model_copy(deep=True)

    async def fail_task(
        self, task_id: UUID, error: str, *, mark_agent_failed: bool = True
    ) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            self._require_nonterminal(task)
            now = datetime.now(timezone.utc)
            task.status = TaskStatus.FAILED
            task.error = str(safe_event_value(error))
            task.completed_at = now
            self._touch(task, now)
            await self.repository.save_task(task)
            if task.assigned_agent is not None and mark_agent_failed:
                await self._set_agent(task.assigned_agent, AgentStatus.FAILED, task, None,
                                      error=task.error, now=now)
                await self._emit(AgencyEventType.AGENT_FAILED, task,
                                 agent_id=task.assigned_agent,
                                 status=AgentStatus.FAILED.value, message=task.error)
            elif task.assigned_agent is not None:
                # A root workflow can fail because a child agent failed. Keep the
                # orchestrator available and represent the failure on the workflow.
                await self._set_agent(task.assigned_agent, AgentStatus.IDLE, task, None,
                                      error=None, now=now)
                await self._emit(AgencyEventType.AGENT_IDLE, task,
                                 agent_id=task.assigned_agent,
                                 status=AgentStatus.IDLE.value,
                                 message="Orchestration stopped after workflow failure")
            if task.task_id == (task.workflow_id or task.task_id):
                await self._set_workflow_status(task, WorkflowStatus.FAILED, error=task.error, now=now)
                await self._emit(AgencyEventType.WORKFLOW_FAILED, task,
                                 status=WorkflowStatus.FAILED.value, message=task.error)
            else:
                await self._refresh_workflow_progress(task.workflow_id)
            return task.model_copy(deep=True)

    async def block_task(self, task_id: UUID, reason: str) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            self._require_nonterminal(task)
            now = datetime.now(timezone.utc)
            task.status = TaskStatus.BLOCKED
            task.error = str(safe_event_value(reason))
            task.completed_at = now
            self._touch(task, now)
            await self.repository.save_task(task)
            if task.assigned_agent is not None:
                await self._set_agent(task.assigned_agent, AgentStatus.IDLE, task, None,
                                      error=task.error, now=now)
            await self._refresh_workflow_progress(task.workflow_id)
            await self._emit(AgencyEventType.TASK_BLOCKED, task,
                             agent_id=task.assigned_agent,
                             status=TaskStatus.BLOCKED.value, message=task.error)
            return task.model_copy(deep=True)

    async def cancel_task(self, task_id: UUID) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            self._require_nonterminal(task)
            now = datetime.now(timezone.utc)
            task.status = TaskStatus.CANCELLED
            task.completed_at = now
            self._touch(task, now)
            await self.repository.save_task(task)
            if task.assigned_agent:
                await self._set_agent(task.assigned_agent, AgentStatus.IDLE, task, None, now=now)
            await self._emit(AgencyEventType.TASK_CANCELLED, task,
                             status=TaskStatus.CANCELLED.value, message="Task cancelled")
            if task.task_id == (task.workflow_id or task.task_id):
                await self._set_workflow_status(task, WorkflowStatus.CANCELLED, now=now)
                await self._emit(AgencyEventType.WORKFLOW_CANCELLED, task,
                                 status=WorkflowStatus.CANCELLED.value,
                                 message="Workflow cancelled")
            return task.model_copy(deep=True)

    async def add_agent_result(self, task_id: UUID, result: AgentResult) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            if task.status != TaskStatus.RUNNING:
                raise ValueError("Results can only be added to a running task")
            result = _safe_result(result)
            task.agent_results.append(result)
            self._touch(task)
            await self.repository.save_task(task)
            current = self._agents[result.agent]
            self._agents[result.agent] = current.model_copy(update={
                "latest_result": result, "last_activity": task.updated_at,
            })
            await self.repository.save_agent(self._agents[result.agent])
            return task.model_copy(deep=True)

    async def add_execution_record(self, task_id: UUID, record: ExecutionMetadata) -> Task:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            record = _safe_execution(record)
            task.execution_records.append(record)
            self._touch(task)
            await self.repository.save_task(task)
            await self._emit(
                AgencyEventType.MODEL_EXECUTION, task,
                agent_id=record.agent, status="succeeded" if record.success else "failed",
                message="Model provider attempt recorded",
                metadata={
                    "provider": record.provider,
                    "actual_provider": record.actual_provider,
                    "model": record.model,
                    "provider_status_code": record.provider_status_code,
                    "duration_ms": record.duration_ms,
                    "attempt": record.attempt,
                    "retryable": record.retryable,
                    "fallback_from": record.fallback_from,
                    "fallback_reason": record.fallback_reason,
                    "error_type": record.error_type,
                    "provider_attempts": [
                        attempt.model_dump(mode="json")
                        for attempt in record.provider_attempts
                    ],
                },
            )
            if record.success and record.fallback_from:
                agent_label = record.agent.value if record.agent else "Agent"
                await self._create_notification_locked(
                    title="Provider fallback used",
                    message=(
                        f"{agent_label} completed on {record.provider} "
                        f"({record.model}) after {record.fallback_from} failed "
                        f"({record.fallback_reason or 'transient error'})."
                    ),
                    category="provider", severity="warning",
                    workflow_id=record.workflow_id or task.workflow_id,
                    task_id=task.task_id, agent_id=record.agent,
                    metadata={
                        "fallback_from": record.fallback_from,
                        "provider": record.provider,
                        "model": record.model,
                    },
                )
            return task.model_copy(deep=True)

    async def record_qa_outcome(
        self, task_id: UUID, *, status: str, feedback: list[str]
    ) -> Task:
        await self._ready()
        if status not in {"passed", "rejected"}:
            raise ValueError("QA status must be passed or rejected")
        async with self._lock:
            task = self._get_task(task_id)
            task.qa_status = status
            task.qa_feedback = list(safe_event_value(feedback))
            self._touch(task)
            await self.repository.save_task(task)
            await self._emit(
                AgencyEventType.QA_PASSED if status == "passed" else AgencyEventType.QA_REJECTED,
                task, agent_id=AgentName.QA, status=status,
                message="QA passed" if status == "passed" else "QA rejected work",
                metadata={"feedback_count": len(task.qa_feedback)},
            )
            return task.model_copy(deep=True)

    async def start_agent_work(
        self, task_id: UUID, agent: AgentName, current_work: str
    ) -> AgentState:
        await self._ready()
        async with self._lock:
            task = self._get_task(task_id)
            if task.status != TaskStatus.RUNNING:
                raise ValueError("Agent work requires a running task")
            await self._set_agent(agent, AgentStatus.WORKING, task, current_work, progress=0)
            return self._agents[agent].model_copy(deep=True)

    async def get_task(self, task_id: UUID) -> Task | None:
        await self._ready()
        async with self._lock:
            task = self._tasks.get(task_id)
            return task.model_copy(deep=True) if task else None

    async def list_tasks(self) -> list[Task]:
        await self._ready()
        async with self._lock:
            return [task.model_copy(deep=True) for task in self._tasks.values()]

    async def list_active_tasks(self) -> list[Task]:
        return [task for task in await self.list_tasks() if task.status in _ACTIVE_TASKS]

    async def get_agent_state(self, agent: AgentName) -> AgentState:
        await self._ready()
        async with self._lock:
            return self._agents[agent].model_copy(deep=True)

    async def list_agent_states(self) -> list[AgentState]:
        await self._ready()
        async with self._lock:
            return [view.model_copy(deep=True) for view in self._agents.values()]

    async def get_workflow(self, workflow_id: UUID) -> WorkflowState | None:
        await self._ready()
        async with self._lock:
            workflow = self._workflows.get(workflow_id)
            return workflow.model_copy(deep=True) if workflow else None

    async def list_workflows(self) -> list[WorkflowState]:
        await self._ready()
        async with self._lock:
            return [item.model_copy(deep=True) for item in self._workflows.values()]

    async def request_delivery_approval(self, workflow_id: UUID) -> WorkflowState:
        """Mark a completed workflow's final result as awaiting human approval."""
        await self._ready()
        async with self._lock:
            workflow = self._workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(f"Unknown workflow: {workflow_id}")
            if workflow.status != WorkflowStatus.COMPLETED:
                raise ValueError("Only completed workflows can request delivery approval")
            if workflow.approval_status != ApprovalStatus.NOT_REQUIRED:
                return workflow.model_copy(deep=True)
            now = datetime.now(timezone.utc)
            workflow.approval_status = ApprovalStatus.PENDING
            workflow.approval_requested_at = now
            workflow.approved_at = None
            workflow.approved_by = None
            workflow.approval_note = None
            workflow.updated_at = now
            await self.repository.save_workflow(workflow)
            await self._emit_workflow_event(
                AgencyEventType.APPROVAL_REQUESTED, workflow,
                status=ApprovalStatus.PENDING.value,
                message="Final result is ready for human approval before customer delivery",
            )
            await self._create_notification_locked(
                title="Human approval required",
                message=(
                    "A completed result is waiting for approval before customer delivery: "
                    + workflow.description
                ),
                category="approval", severity="warning",
                workflow_id=workflow.workflow_id, task_id=workflow.root_task_id,
            )
            return workflow.model_copy(deep=True)

    async def approve_workflow(
        self, workflow_id: UUID, *, reviewer: str = "operator", note: str = ""
    ) -> WorkflowState:
        """Record explicit human approval. Nothing is delivered by this call."""
        await self._ready()
        async with self._lock:
            workflow = self._workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(f"Unknown workflow: {workflow_id}")
            if workflow.delivered_at is not None:
                raise ValueError("Workflow has already been delivered")
            if workflow.status != WorkflowStatus.COMPLETED:
                raise ValueError("Only completed workflows can be approved")
            if workflow.approval_status != ApprovalStatus.PENDING:
                raise ValueError("Workflow is not awaiting approval")
            now = datetime.now(timezone.utc)
            workflow.approval_status = ApprovalStatus.APPROVED
            workflow.approved_at = now
            workflow.approved_by = str(safe_event_value(reviewer.strip() or "operator"))[:120]
            workflow.approval_note = str(safe_event_value(note.strip()))[:2000] or None
            workflow.updated_at = now
            await self.repository.save_workflow(workflow)
            await self._emit_workflow_event(
                AgencyEventType.APPROVAL_APPROVED, workflow,
                status=ApprovalStatus.APPROVED.value,
                message=f"Deliverable approved by {workflow.approved_by}",
                metadata={"reviewer": workflow.approved_by, "note": workflow.approval_note},
            )
            await self._create_notification_locked(
                title="Deliverable approved",
                message=f"{workflow.approved_by} approved '{workflow.description}' for delivery.",
                category="approval", severity="info",
                workflow_id=workflow.workflow_id, task_id=workflow.root_task_id,
                metadata={"reviewer": workflow.approved_by},
            )
            return workflow.model_copy(deep=True)

    async def reject_workflow(
        self, workflow_id: UUID, *, reviewer: str = "operator", note: str = ""
    ) -> WorkflowState:
        """Reject a pending or approved deliverable; rejected work cannot be delivered."""
        await self._ready()
        async with self._lock:
            workflow = self._workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(f"Unknown workflow: {workflow_id}")
            if workflow.delivered_at is not None:
                raise ValueError("Workflow has already been delivered")
            if workflow.approval_status not in {
                ApprovalStatus.PENDING, ApprovalStatus.APPROVED,
            }:
                raise ValueError("Workflow has no approval decision to reject")
            now = datetime.now(timezone.utc)
            reviewer_name = str(safe_event_value(reviewer.strip() or "operator"))[:120]
            workflow.approval_status = ApprovalStatus.REJECTED
            workflow.approved_at = None
            workflow.approved_by = None
            workflow.approval_note = str(safe_event_value(note.strip()))[:2000] or None
            workflow.updated_at = now
            await self.repository.save_workflow(workflow)
            await self._emit_workflow_event(
                AgencyEventType.APPROVAL_REJECTED, workflow,
                status=ApprovalStatus.REJECTED.value,
                message=f"Deliverable rejected by {reviewer_name}",
                metadata={"reviewer": reviewer_name, "note": workflow.approval_note},
            )
            await self._create_notification_locked(
                title="Deliverable rejected",
                message=(
                    f"{reviewer_name} rejected '{workflow.description}'."
                    + (f" Note: {workflow.approval_note}" if workflow.approval_note else "")
                ),
                category="approval", severity="warning",
                workflow_id=workflow.workflow_id, task_id=workflow.root_task_id,
                metadata={"reviewer": reviewer_name},
            )
            return workflow.model_copy(deep=True)

    async def deliver_workflow(
        self, workflow_id: UUID, *, customer: str = "", note: str = ""
    ) -> WorkflowState:
        """Release an approved deliverable. Human approval is enforced here."""
        await self._ready()
        async with self._lock:
            workflow = self._workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(f"Unknown workflow: {workflow_id}")
            if workflow.status != WorkflowStatus.COMPLETED:
                raise ValueError("Only completed workflows can be delivered")
            if workflow.delivered_at is not None:
                raise ValueError("Workflow has already been delivered")
            if (workflow.approval_status != ApprovalStatus.APPROVED
                    or workflow.approved_at is None):
                raise PermissionError(
                    "Human approval is required before any deliverable is released to a customer"
                )
            now = datetime.now(timezone.utc)
            workflow.delivered_at = now
            workflow.delivered_to = str(safe_event_value(customer.strip()))[:200] or None
            workflow.delivered_by = workflow.approved_by or "operator"
            workflow.delivery_note = str(safe_event_value(note.strip()))[:2000] or None
            workflow.updated_at = now
            await self.repository.save_workflow(workflow)
            await self._emit_workflow_event(
                AgencyEventType.DELIVERABLE_DELIVERED, workflow,
                status="delivered",
                message=(
                    "Deliverable released to customer"
                    + (f": {workflow.delivered_to}" if workflow.delivered_to else "")
                ),
                metadata={
                    "delivered_to": workflow.delivered_to,
                    "delivered_by": workflow.delivered_by,
                    "note": workflow.delivery_note,
                },
            )
            await self._create_notification_locked(
                title="Deliverable released to customer",
                message=(
                    f"'{workflow.description}' was released by {workflow.delivered_by}"
                    + (f" to {workflow.delivered_to}." if workflow.delivered_to else ".")
                ),
                category="delivery", severity="info",
                workflow_id=workflow.workflow_id, task_id=workflow.root_task_id,
                metadata={"delivered_to": workflow.delivered_to},
            )
            return workflow.model_copy(deep=True)

    async def list_pending_approvals(self) -> list[WorkflowState]:
        await self._ready()
        async with self._lock:
            return [
                workflow.model_copy(deep=True)
                for workflow in self._workflows.values()
                if workflow.status == WorkflowStatus.COMPLETED
                and workflow.approval_status == ApprovalStatus.PENDING
            ]

    async def workflow_detail(self, workflow_id: UUID, event_limit: int = 50) -> WorkflowDetail | None:
        workflow = await self.get_workflow(workflow_id)
        if workflow is None:
            return None
        tasks = [t for t in await self.list_tasks() if t.workflow_id == workflow_id]
        events = await self.recent_events(limit=event_limit, workflow_id=workflow_id)
        return WorkflowDetail(workflow=workflow, tasks=tasks, recent_events=events)

    async def recent_events(
        self, limit: int = 100, workflow_id: UUID | None = None,
        agent_id: AgentName | None = None,
    ) -> list[AgencyEvent]:
        await self._ready()
        return await self.repository.list_events(max(1, min(limit, 500)), workflow_id, agent_id)

    async def list_events(
        self, limit: int = 100, workflow_id: UUID | None = None,
        agent_id: AgentName | None = None,
    ) -> list[AgencyEvent]:
        """List persisted events through the state facade."""
        return await self.recent_events(
            limit=limit, workflow_id=workflow_id, agent_id=agent_id
        )

    async def agent_activity(self, agent: AgentName, limit: int = 100) -> list[AgencyEvent]:
        return await self.recent_events(limit=limit, agent_id=agent)

    async def overview(self) -> AgencyOverview:
        await self._ready()
        tasks = await self.list_tasks()
        workflows = await self.list_workflows()
        agents = await self.list_agent_states()
        active = [w for w in workflows if w.status == WorkflowStatus.ACTIVE]
        updated = max((w.updated_at for w in workflows), default=datetime.now(timezone.utc))
        return AgencyOverview(
            status="active" if active else "idle",
            active_workflows=len(active),
            active_tasks=sum(t.status in _ACTIVE_TASKS for t in tasks),
            waiting_tasks=sum(t.status in {TaskStatus.PENDING, TaskStatus.ASSIGNED} for t in tasks),
            completed_tasks=sum(t.status == TaskStatus.COMPLETED for t in tasks),
            failed_tasks=sum(t.status == TaskStatus.FAILED for t in tasks),
            updated_at=updated, agents=agents,
        )

    async def _set_agent(
        self, agent: AgentName, status: AgentStatus, task: Task,
        current_work: str | None, *, progress: int | None = None,
        result: AgentResult | None = None, error: str | None = None,
        now: datetime | None = None, retry_count: int | None = None,
    ) -> None:
        previous = self._agents[agent]
        active = status in {AgentStatus.WORKING, AgentStatus.QUEUED,
                            AgentStatus.WAITING, AgentStatus.RETRYING}
        state = AgentState(
            agent=agent, status=status,
            location=_location_for_status(status),
            current_task_id=task.task_id if active else None,
            current_work=(str(safe_event_value(current_work)) if current_work else None),
            last_activity=now or datetime.now(timezone.utc),
            progress=progress if progress is not None else previous.progress,
            latest_result=result or previous.latest_result,
            latest_error=error,
            workflow_id=task.workflow_id,
            retry_count=retry_count if retry_count is not None else previous.retry_count,
            latest_event_id=previous.latest_event_id,
        )
        self._agents[agent] = state
        await self.repository.save_agent(state)

    async def _emit(
        self, event_type: AgencyEventType, task: Task, *,
        agent_id: AgentName | None = None, status: str, message: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> AgencyEvent:
        event = AgencyEvent(
            workflow_id=task.workflow_id or task.task_id,
            task_id=task.task_id,
            agent_id=agent_id,
            event_type=event_type,
            status=status,
            message=str(safe_event_value(message)) if message else None,
            metadata=safe_event_value(metadata or {}),
        )
        stored = await self.repository.append_event(event)
        if agent_id is not None:
            current = self._agents[agent_id]
            self._agents[agent_id] = current.model_copy(update={
                "latest_event_id": stored.event_id, "latest_event_type": stored.event_type,
            })
            await self.repository.save_agent(self._agents[agent_id])
        await self.events.publish(stored)
        # In-app operational notifications are created from the durable event
        # itself. No email is sent by this path.
        if event_type == AgencyEventType.WORKFLOW_COMPLETED:
            await self._create_notification_locked(
                title="Workflow completed",
                message=message or "Workflow completed",
                category="workflow", severity="info",
                workflow_id=event.workflow_id, task_id=task.task_id, agent_id=agent_id,
            )
        elif event_type == AgencyEventType.WORKFLOW_FAILED:
            await self._create_notification_locked(
                title="Workflow failed",
                message=event.message or "Workflow failed",
                category="workflow", severity="error",
                workflow_id=event.workflow_id, task_id=task.task_id, agent_id=agent_id,
            )
        elif event_type == AgencyEventType.WORKFLOW_CANCELLED:
            await self._create_notification_locked(
                title="Workflow cancelled",
                message=event.message or "Workflow cancelled",
                category="workflow", severity="warning",
                workflow_id=event.workflow_id, task_id=task.task_id, agent_id=agent_id,
            )
        return stored

    async def _create_notification_locked(
        self, *, title: str, message: str, category: str = "operations",
        severity: str = "info", workflow_id: UUID | None = None,
        task_id: UUID | None = None, agent_id: AgentName | None = None,
        metadata: dict[str, object] | None = None,
    ) -> Notification:
        """Persist and publish an in-app notification. Caller holds `_lock`."""
        safe_severity = severity if severity in {"info", "warning", "error"} else "info"
        notification = Notification(
            severity=safe_severity,
            category=str(safe_event_value(category))[:60],
            title=str(safe_event_value(title))[:200],
            message=str(safe_event_value(message))[:2000],
            workflow_id=workflow_id, task_id=task_id, agent_id=agent_id,
            metadata=safe_event_value(metadata or {}),
        )
        self._notifications[notification.notification_id] = notification
        while len(self._notifications) > 1000:
            self._notifications.pop(next(iter(self._notifications)))
        await self.repository.save_notification(notification)
        # Keep the notification event global (no workflow_id) so existing
        # workflow-scoped event timelines and their contracts stay stable.
        stored_event = await self.repository.append_event(AgencyEvent(
            event_type=AgencyEventType.NOTIFICATION_CREATED,
            status=notification.severity,
            message=notification.title,
            metadata={"notification_id": str(notification.notification_id),
                      "category": notification.category,
                      "severity": notification.severity},
        ))
        await self.events.publish(stored_event)
        return notification.model_copy(deep=True)

    async def notify(
        self, *, title: str, message: str, category: str = "operations",
        severity: str = "info", workflow_id: UUID | None = None,
        task_id: UUID | None = None, agent_id: AgentName | None = None,
        metadata: dict[str, object] | None = None,
    ) -> Notification:
        await self._ready()
        async with self._lock:
            return await self._create_notification_locked(
                title=title, message=message, category=category, severity=severity,
                workflow_id=workflow_id, task_id=task_id, agent_id=agent_id,
                metadata=metadata,
            )

    async def list_notifications(
        self, limit: int = 100, unread_only: bool = False,
    ) -> list[Notification]:
        await self._ready()
        async with self._lock:
            items = [
                item for item in self._notifications.values()
                if not unread_only or not item.read
            ]
            items.sort(key=lambda item: item.created_at, reverse=True)
            return [item.model_copy(deep=True) for item in items[:max(1, min(limit, 500))]]

    async def mark_notification_read(self, notification_id: UUID, read: bool = True) -> Notification:
        await self._ready()
        async with self._lock:
            current = self._notifications.get(notification_id)
            if current is None:
                raise KeyError(f"Unknown notification: {notification_id}")
            updated = current.model_copy(update={"read": read})
            self._notifications[notification_id] = updated
            await self.repository.save_notification(updated)
            return updated.model_copy(deep=True)

    async def mark_all_notifications_read(self) -> int:
        await self._ready()
        async with self._lock:
            updated_count = 0
            for notification_id, current in tuple(self._notifications.items()):
                if current.read:
                    continue
                updated = current.model_copy(update={"read": True})
                self._notifications[notification_id] = updated
                await self.repository.save_notification(updated)
                updated_count += 1
            return updated_count

    async def unread_notification_count(self) -> int:
        await self._ready()
        async with self._lock:
            return sum(not item.read for item in self._notifications.values())

    async def record_gmail_reply(self, reply: GmailReply) -> tuple[GmailReply, bool]:
        """Persist a read-only Gmail reply once and notify Pam + the operator."""
        await self._ready()
        async with self._lock:
            existing = self._gmail_replies.get(reply.message_id)
            if existing is not None:
                return existing.model_copy(deep=True), False
            safe_reply = GmailReply.model_validate(safe_event_value(reply.model_dump(mode="python")))
            self._gmail_replies[safe_reply.message_id] = safe_reply
            await self.repository.save_gmail_reply(safe_reply)
            sender = safe_reply.sender or "unknown sender"
            subject = safe_reply.subject or "(no subject)"
            stored_event = await self.repository.append_event(AgencyEvent(
                event_type=AgencyEventType.GMAIL_REPLY_RECEIVED,
                agent_id=AgentName.CONTENT,
                status="received",
                message=f"Gmail reply for Pam from {sender}: {subject}",
                metadata={
                    "message_id": safe_reply.message_id,
                    "thread_id": safe_reply.thread_id,
                    "from": safe_reply.sender,
                    "subject": safe_reply.subject,
                },
            ))
            await self.events.publish(stored_event)
            await self._create_notification_locked(
                title="New Gmail reply for Pam",
                message=f"{sender}: {subject}" + (
                    f" — {safe_reply.snippet}" if safe_reply.snippet else ""
                ),
                category="gmail", severity="info", agent_id=AgentName.CONTENT,
                metadata={"message_id": safe_reply.message_id,
                          "thread_id": safe_reply.thread_id},
            )
            return safe_reply.model_copy(deep=True), True

    async def list_gmail_replies(self, limit: int = 50) -> list[GmailReply]:
        await self._ready()
        async with self._lock:
            items = sorted(
                self._gmail_replies.values(),
                key=lambda item: item.received_at or item.discovered_at,
                reverse=True,
            )
            return [item.model_copy(deep=True)
                    for item in items[:max(1, min(limit, 500))]]

    async def gmail_reply_count(self) -> int:
        await self._ready()
        async with self._lock:
            return len(self._gmail_replies)

    async def _emit_workflow_event(
        self, event_type: AgencyEventType, workflow: WorkflowState, *,
        status: str, message: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> AgencyEvent:
        event = AgencyEvent(
            workflow_id=workflow.workflow_id,
            task_id=workflow.root_task_id,
            event_type=event_type,
            status=status,
            message=str(safe_event_value(message)) if message else None,
            metadata=safe_event_value(metadata or {}),
        )
        stored = await self.repository.append_event(event)
        await self.events.publish(stored)
        return stored

    async def _set_workflow_status(
        self, task: Task, status: WorkflowStatus, *, error: str | None = None,
        now: datetime | None = None,
    ) -> None:
        workflow_id = task.workflow_id or task.task_id
        workflow = self._workflows.get(workflow_id) or WorkflowState(
            workflow_id=workflow_id, root_task_id=task.task_id, description=task.description
        )
        workflow.status = status
        workflow.error = error
        workflow.progress = 100 if status == WorkflowStatus.COMPLETED else workflow.progress
        workflow.updated_at = now or datetime.now(timezone.utc)
        workflow.completed_at = workflow.updated_at if status != WorkflowStatus.ACTIVE else None
        self._workflows[workflow_id] = workflow
        await self.repository.save_workflow(workflow)

    async def _refresh_workflow_progress(self, workflow_id: UUID | None) -> None:
        if workflow_id is None or workflow_id not in self._workflows:
            return
        workflow = self._workflows[workflow_id]
        tasks = [task for task in self._tasks.values() if task.workflow_id == workflow_id]
        completed = sum(task.status == TaskStatus.COMPLETED for task in tasks)
        workflow.progress = int(100 * completed / max(1, len(tasks)))
        workflow.updated_at = datetime.now(timezone.utc)
        await self.repository.save_workflow(workflow)

    def _get_task(self, task_id: UUID) -> Task:
        try:
            return self._tasks[task_id]
        except KeyError as exc:
            raise KeyError(f"Unknown task: {task_id}") from exc

    @staticmethod
    def _require_nonterminal(task: Task) -> None:
        if task.status in _TERMINAL_TASKS:
            raise ValueError(f"Task is already {task.status.value}")

    @staticmethod
    def _touch(task: Task, when: datetime | None = None) -> None:
        task.updated_at = when or datetime.now(timezone.utc)


def _safe_result(result: AgentResult) -> AgentResult:
    return AgentResult.model_validate(safe_event_value(result.model_dump(mode="python")))


def _safe_execution(record: ExecutionMetadata) -> ExecutionMetadata:
    return ExecutionMetadata.model_validate(safe_event_value(record.model_dump(mode="python")))


def _location_for_status(status: AgentStatus) -> str:
    return {
        AgentStatus.IDLE: "lobby",
        AgentStatus.QUEUED: "queue",
        AgentStatus.WORKING: "workstation",
        AgentStatus.WAITING: "waiting_area",
        AgentStatus.RETRYING: "workstation",
        AgentStatus.COMPLETED: "results_area",
        AgentStatus.FAILED: "support_area",
        AgentStatus.RUNNING: "workstation",
        AgentStatus.SUCCEEDED: "results_area",
    }[status]


state = AgencyState()

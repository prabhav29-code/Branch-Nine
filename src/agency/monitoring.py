"""Deterministic operations reporting and Creed Q&A from durable state.

Creed never calls an LLM for these answers: every statement is derived from
records already persisted by the agency (tasks, workflows, agents, events,
notifications, and read-only Gmail replies).
"""

import re
from datetime import datetime, timezone

from agency.contracts import (
    AgentStatus,
    ApprovalStatus,
    CreedAnswer,
    CreedEvidence,
    MonitorReport,
    TaskStatus,
    WorkflowStatus,
)
from agency.state import AgencyState


async def build_monitor_report(state: AgencyState) -> MonitorReport:
    tasks = await state.list_tasks()
    agents = await state.list_agent_states()
    workflows = await state.list_workflows()
    events = await state.recent_events(limit=30)
    return MonitorReport(
        status="active" if any(w.status == WorkflowStatus.ACTIVE for w in workflows) else "idle",
        active_agents=[a for a in agents if a.status in {
            AgentStatus.WORKING, AgentStatus.QUEUED, AgentStatus.WAITING, AgentStatus.RETRYING,
        }],
        waiting_tasks=[t for t in tasks if t.status in {TaskStatus.PENDING, TaskStatus.ASSIGNED}],
        completed_tasks=[t for t in tasks if t.status == TaskStatus.COMPLETED],
        failures=[t for t in tasks if t.status == TaskStatus.FAILED],
        retrying_agents=[a for a in agents if a.status == AgentStatus.RETRYING],
        workflow_progress={str(w.workflow_id): w.progress for w in workflows},
        current_workflows=[w for w in workflows if w.status == WorkflowStatus.ACTIVE],
        latest_events=events,
    )


_STOPWORDS = {
    "a", "about", "all", "am", "an", "and", "any", "are", "as", "at", "be",
    "been", "being", "but", "by", "can", "could", "did", "do", "does", "for",
    "from", "get", "give", "had", "has", "have", "how", "i", "in", "into",
    "is", "it", "its", "just", "me", "my", "now", "of", "on", "or", "our",
    "please", "show", "so", "some", "tell", "that", "the", "their", "them",
    "then", "there", "these", "they", "this", "those", "to", "up", "us",
    "was", "we", "were", "what", "when", "where", "which", "while", "who",
    "why", "will", "with", "would", "you", "your", "currently", "current",
    "right", "today", "status", "state", "going", "going", "happening",
    "happened", "anything", "something", "much", "many", "number", "list",
}

_COLLECTION_WORDS = {
    "task", "tasks", "workflow", "workflows", "agent", "agents", "team",
    "event", "events", "activity", "activities", "notification",
    "notifications", "alert", "alerts", "record", "records", "gmail", "email",
    "emails", "reply", "replies", "inbox", "message", "messages", "run",
    "runs", "job", "jobs", "work",
}

_FAILED_WORDS = {
    "fail", "failed", "failing", "failure", "failures", "error", "errors",
    "broken", "problem", "problems", "stuck", "blocked", "cancel", "cancelled",
    "canceled",
}
_PENDING_WORDS = {
    "pending", "waiting", "queued", "active", "running", "assigned", "progress",
}
_COMPLETED_WORDS = {
    "completed", "complete", "done", "finished", "success", "successful",
    "succeeded",
}
_APPROVAL_WORDS = {
    "approval", "approvals", "approve", "approved", "approving", "reject",
    "rejected", "rejection", "signoff", "gate", "deliverable", "deliverables",
}
_DELIVERY_WORDS = {
    "deliver", "delivered", "delivery", "release", "released", "sent",
}
_NOTIFICATION_WORDS = {"notification", "notifications", "alert", "alerts", "unread"}
_AGENT_WORDS = {
    "agent", "agents", "team", "who", "idle", "busy", "working", "available",
}
_WORKFLOW_WORDS = {"workflow", "workflows", "run", "runs"}
_EVENT_WORDS = {"event", "events", "activity", "activities", "recent", "last", "latest"}
_GMAIL_WORDS = {"gmail", "email", "emails", "inbox", "reply", "replies"}
_ID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|\b[0-9a-f]{8,}\b",
    re.IGNORECASE,
)


def _raw_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text).lower())


def _short(text: object, limit: int = 150) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _timestamp(value: datetime | None) -> float:
    if value is None:
        return 0.0
    try:
        return value.timestamp()
    except (OverflowError, OSError, ValueError):
        return 0.0


def _id_matches(record_id: str, id_tokens: list[str]) -> bool:
    lowered = record_id.lower()
    return any(lowered == token or lowered.startswith(token) for token in id_tokens)


async def answer_creed_question(state: AgencyState, question: str) -> CreedAnswer:
    """Answer an operations question using only persisted agency records."""
    cleaned = " ".join(str(question or "").split())
    if not cleaned:
        raise ValueError("Question must not be blank")
    raw_words = _raw_words(cleaned)
    raw_set = set(raw_words)
    id_tokens = [token.lower() for token in _ID_PATTERN.findall(cleaned)]
    tokens = {
        word for word in raw_words
        if len(word) >= 3 and word not in _STOPWORDS
        and word not in _COLLECTION_WORDS
        and word not in _FAILED_WORDS | _PENDING_WORDS | _COMPLETED_WORDS
        | _APPROVAL_WORDS | _DELIVERY_WORDS | _NOTIFICATION_WORDS
        | _AGENT_WORDS | _WORKFLOW_WORDS | _EVENT_WORDS | _GMAIL_WORDS
    }
    wants_failed = bool(raw_set & _FAILED_WORDS)
    wants_pending = bool(raw_set & _PENDING_WORDS)
    wants_completed = bool(raw_set & _COMPLETED_WORDS)
    wants_approval = bool(raw_set & _APPROVAL_WORDS)
    wants_delivery = bool(raw_set & _DELIVERY_WORDS)
    wants_notifications = bool(raw_set & _NOTIFICATION_WORDS)
    wants_agents = bool(raw_set & _AGENT_WORDS)
    wants_workflows = bool(raw_set & _WORKFLOW_WORDS)
    wants_events = bool(raw_set & _EVENT_WORDS)
    wants_gmail = bool(raw_set & _GMAIL_WORDS)
    wants_tasks = bool(raw_set & {"task", "tasks", "job", "jobs"})

    tasks = await state.list_tasks()
    workflows = await state.list_workflows()
    agents = await state.list_agent_states()
    events = await state.recent_events(limit=500)
    notifications = await state.list_notifications(limit=200)
    gmail_replies = await state.list_gmail_replies(limit=100)

    counts = {
        "tasks": len(tasks),
        "workflows": len(workflows),
        "agents": len(agents),
        "events": len(events),
        "notifications": len(notifications),
        "unread_notifications": sum(not item.read for item in notifications),
        "gmail_replies": len(gmail_replies),
    }

    scored: list[tuple[int, float, CreedEvidence]] = []
    keyword_hits: list[tuple[int, str]] = []

    def record_text(kind: str, record_id: str, text: str, *, status: str | None,
                    summary: str | None, occurred_at: datetime | None,
                    workflow_id=None) -> CreedEvidence:
        return CreedEvidence(
            kind=kind, record_id=record_id, label=_short(text, 180),
            status=status, summary=_short(summary, 220) if summary else None,
            occurred_at=occurred_at, workflow_id=workflow_id,
        )

    for task in tasks:
        haystack = set(_raw_words(" ".join(filter(None, [
            task.description, task.task_type, task.workflow_position,
            task.assigned_agent.value if task.assigned_agent else "",
            task.status.value, task.error, task.qa_status,
            task.result.summary if task.result else "",
        ]))))
        hits = len(tokens & haystack)
        id_hit = _id_matches(str(task.task_id), id_tokens)
        score = hits * 3 + (12 if id_hit else 0)
        if wants_failed and task.status in {TaskStatus.FAILED, TaskStatus.BLOCKED}:
            score += 5
        if wants_pending and task.status in {
            TaskStatus.PENDING, TaskStatus.ASSIGNED, TaskStatus.RUNNING,
        }:
            score += 4
        if wants_completed and task.status == TaskStatus.COMPLETED:
            score += 3
        if wants_tasks and not tokens and not (
            wants_failed or wants_pending or wants_completed or wants_approval
            or wants_agents or wants_gmail or wants_notifications or wants_events
        ):
            score += 1
        if hits:
            keyword_hits.append((hits, f"task '{_short(task.description, 90)}' ({task.status.value})"))
        if score > 0:
            evidence = record_text(
                "task", str(task.task_id), task.description,
                status=task.status.value,
                summary=task.error or (task.result.summary if task.result else None)
                or task.task_type,
                occurred_at=task.updated_at, workflow_id=task.workflow_id,
            )
            scored.append((score, _timestamp(task.updated_at), evidence))

    for workflow in workflows:
        haystack = set(_raw_words(" ".join(filter(None, [
            workflow.description, workflow.status.value, workflow.error,
            workflow.approval_status.value, workflow.approved_by,
            workflow.approval_note, workflow.delivered_to, workflow.delivery_note,
        ]))))
        hits = len(tokens & haystack)
        id_hit = _id_matches(str(workflow.workflow_id), id_tokens)
        score = hits * 3 + (12 if id_hit else 0)
        if wants_failed and workflow.status in {
            WorkflowStatus.FAILED, WorkflowStatus.CANCELLED,
        }:
            score += 5
        if wants_pending and workflow.status == WorkflowStatus.ACTIVE:
            score += 4
        if wants_completed and workflow.status == WorkflowStatus.COMPLETED:
            score += 3
        if wants_approval and workflow.approval_status != ApprovalStatus.NOT_REQUIRED:
            score += 6
        if wants_delivery and workflow.delivered_at is not None:
            score += 8
        if wants_workflows and not tokens and not (
            wants_failed or wants_pending or wants_completed or wants_approval
            or wants_agents or wants_gmail or wants_notifications or wants_events
        ):
            score += 1
        if hits:
            keyword_hits.append((hits, f"workflow '{_short(workflow.description, 90)}' ({workflow.status.value})"))
        if score > 0:
            summary_parts = [f"approval: {workflow.approval_status.value}"]
            if workflow.error:
                summary_parts.append(f"error: {workflow.error}")
            if workflow.delivered_at is not None:
                summary_parts.append(
                    "delivered" + (f" to {workflow.delivered_to}" if workflow.delivered_to else "")
                )
            evidence = record_text(
                "workflow", str(workflow.workflow_id), workflow.description,
                status=workflow.status.value, summary="; ".join(summary_parts),
                occurred_at=workflow.updated_at, workflow_id=workflow.workflow_id,
            )
            scored.append((score, _timestamp(workflow.updated_at), evidence))

    for agent_state in agents:
        haystack = set(_raw_words(" ".join(filter(None, [
            agent_state.agent.value, agent_state.status.value,
            agent_state.location, agent_state.current_work,
            agent_state.latest_error,
            agent_state.latest_result.summary if agent_state.latest_result else "",
        ]))))
        hits = len(tokens & haystack)
        id_hit = _id_matches(agent_state.agent.value, id_tokens)
        score = hits * 3 + (12 if id_hit else 0)
        status = agent_state.status
        if wants_failed and status in {AgentStatus.FAILED}:
            score += 5
        if wants_pending and status in {
            AgentStatus.WORKING, AgentStatus.QUEUED, AgentStatus.WAITING,
            AgentStatus.RETRYING, AgentStatus.RUNNING,
        }:
            score += 4
        if wants_completed and status in {AgentStatus.COMPLETED, AgentStatus.SUCCEEDED}:
            score += 3
        if wants_agents:
            target_idle = "idle" in raw_set
            target_working = bool(raw_set & {"working", "busy", "available"})
            if target_idle and status == AgentStatus.IDLE:
                score += 6
            elif target_working and status in {
                AgentStatus.WORKING, AgentStatus.QUEUED, AgentStatus.WAITING,
                AgentStatus.RETRYING, AgentStatus.RUNNING,
            }:
                score += 6
            elif not (target_idle or target_working or tokens):
                score += 1
        if hits:
            keyword_hits.append((hits, f"agent {agent_state.agent.value} ({status.value})"))
        if score > 0:
            evidence = record_text(
                "agent", agent_state.agent.value, f"{agent_state.agent.value} agent",
                status=status.value,
                summary=agent_state.current_work or agent_state.latest_error,
                occurred_at=agent_state.last_activity, workflow_id=agent_state.workflow_id,
            )
            scored.append((score, _timestamp(agent_state.last_activity), evidence))

    for event in events:
        haystack = set(_raw_words(" ".join(filter(None, [
            event.event_type.value, event.status, event.message,
            event.agent_id.value if event.agent_id else "",
        ]))))
        hits = len(tokens & haystack)
        id_hit = _id_matches(str(event.event_id), id_tokens)
        score = hits * 3 + (12 if id_hit else 0)
        if wants_failed and (
            event.event_type.value in {"workflow_failed", "agent_failed", "task_blocked"}
            or event.status in {"failed", "blocked", "error"}
        ):
            score += 4
        if wants_approval and event.event_type.value in {
            "approval_requested", "approval_approved", "approval_rejected",
            "deliverable_delivered",
        }:
            score += 4
        if wants_notifications and event.event_type.value == "notification_created":
            score += 4
        if wants_gmail and event.event_type.value == "gmail_reply_received":
            score += 4
        if wants_events and not tokens and not (
            wants_failed or wants_pending or wants_completed or wants_approval
            or wants_agents or wants_gmail or wants_notifications
        ):
            score += 1
        if hits:
            keyword_hits.append((hits, f"event {event.event_type.value}: {_short(event.message, 80)}"))
        if score > 0:
            evidence = record_text(
                "event", str(event.event_id),
                f"{event.event_type.value}: {event.message or ''}".strip(),
                status=event.status, summary=event.event_type.value,
                occurred_at=event.timestamp, workflow_id=event.workflow_id,
            )
            scored.append((score, _timestamp(event.timestamp), evidence))

    for notification in notifications:
        haystack = set(_raw_words(" ".join(filter(None, [
            notification.title, notification.message, notification.category,
            notification.severity, notification.agent_id.value
            if notification.agent_id else "",
        ]))))
        hits = len(tokens & haystack)
        id_hit = _id_matches(str(notification.notification_id), id_tokens)
        score = hits * 3 + (12 if id_hit else 0)
        if wants_notifications:
            if "unread" in raw_set and not notification.read:
                score += 6
            elif "unread" not in raw_set:
                score += 3
        if wants_gmail and notification.category == "gmail":
            score += 4
        if hits:
            keyword_hits.append((hits, f"notification '{_short(notification.title, 80)}'"))
        if score > 0:
            evidence = record_text(
                "notification", str(notification.notification_id), notification.title,
                status="unread" if not notification.read else "read",
                summary=notification.message, occurred_at=notification.created_at,
                workflow_id=notification.workflow_id,
            )
            scored.append((score, _timestamp(notification.created_at), evidence))

    for reply in gmail_replies:
        haystack = set(_raw_words(" ".join([
            reply.sender, reply.recipients, reply.subject, reply.snippet,
        ])))
        hits = len(tokens & haystack)
        score = hits * 3 + (4 if wants_gmail else 0)
        if hits:
            keyword_hits.append((hits, f"Gmail reply from {_short(reply.sender, 60)}: {_short(reply.subject, 70)}"))
        if score > 0:
            evidence = record_text(
                "gmail_reply", reply.message_id,
                f"Gmail reply from {reply.sender or 'unknown sender'}: {reply.subject or '(no subject)'}",
                status="received", summary=reply.snippet,
                occurred_at=reply.received_at or reply.discovered_at,
            )
            scored.append((score, _timestamp(reply.received_at or reply.discovered_at), evidence))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    evidence = [item[2] for item in scored[:12]]

    lines = [
        "Persisted agency records: "
        f"{counts['tasks']} tasks, {counts['workflows']} workflows, "
        f"{counts['agents']} agents, {counts['events']} events, "
        f"{counts['notifications']} notifications "
        f"({counts['unread_notifications']} unread), "
        f"{counts['gmail_replies']} Gmail replies."
    ]

    def format_records(items: list[str], empty: str) -> str:
        return "; ".join(items[:5]) + ("; …" if len(items) > 5 else "") if items else empty

    if wants_failed:
        failed_tasks = [
            f"'{_short(task.description, 90)}' ({task.status.value}"
            + (f": {_short(task.error, 100)}" if task.error else "") + ")"
            for task in tasks
            if task.status in {TaskStatus.FAILED, TaskStatus.BLOCKED,
                               TaskStatus.CANCELLED}
        ]
        failed_workflows = [
            f"'{_short(workflow.description, 90)}' ({workflow.status.value}"
            + (f": {_short(workflow.error, 100)}" if workflow.error else "") + ")"
            for workflow in workflows
            if workflow.status in {WorkflowStatus.FAILED, WorkflowStatus.CANCELLED}
        ]
        lines.append("Failed/blocked/cancelled tasks: "
                     + format_records(failed_tasks, "none in persisted records."))
        lines.append("Failed/cancelled workflows: "
                     + format_records(failed_workflows, "none in persisted records."))

    if wants_approval or wants_delivery:
        pending = [w for w in workflows if w.approval_status == ApprovalStatus.PENDING]
        approved = [w for w in workflows if w.approval_status == ApprovalStatus.APPROVED]
        rejected = [w for w in workflows if w.approval_status == ApprovalStatus.REJECTED]
        delivered = [w for w in workflows if w.delivered_at is not None]
        lines.append(
            "Approval/delivery state: "
            f"{len(pending)} pending approval, {len(approved)} approved awaiting release, "
            f"{len(rejected)} rejected, {len(delivered)} delivered to customers."
        )
        if pending:
            lines.append("Awaiting human approval: " + format_records([
                f"'{_short(w.description, 90)}' (workflow {str(w.workflow_id)[:8]})"
                for w in pending
            ], "none."))
        if delivered:
            lines.append("Delivered: " + format_records([
                f"'{_short(w.description, 80)}' to {w.delivered_to or 'unspecified customer'}"
                + (f" by {w.delivered_by}" if w.delivered_by else "")
                for w in delivered
            ], "none."))

    if wants_pending:
        active_tasks = [
            f"'{_short(task.description, 80)}' ({task.status.value})"
            for task in tasks
            if task.status in {TaskStatus.PENDING, TaskStatus.ASSIGNED, TaskStatus.RUNNING}
        ]
        active_workflows = [
            f"'{_short(workflow.description, 80)}' ({workflow.progress}%)"
            for workflow in workflows if workflow.status == WorkflowStatus.ACTIVE
        ]
        waiting_tasks = [task for task in tasks if task.status == TaskStatus.PENDING]
        lines.append(f"Pending/in-progress tasks: {len(active_tasks)}"
                     + (": " + format_records(active_tasks, "") if active_tasks else "."))
        if waiting_tasks:
            lines.append(f"Still pending (not yet assigned): {len(waiting_tasks)}")
        lines.append(f"Active workflows: {len(active_workflows)}"
                     + (": " + format_records(active_workflows, "") if active_workflows else "."))

    if wants_completed:
        completed_tasks = [task for task in tasks if task.status == TaskStatus.COMPLETED]
        completed_workflows = [
            workflow for workflow in workflows if workflow.status == WorkflowStatus.COMPLETED
        ]
        lines.append(
            f"Completed records: {len(completed_tasks)} tasks and "
            f"{len(completed_workflows)} workflows."
        )

    if wants_agents:
        lines.append("Agent statuses: " + "; ".join(
            f"{agent.agent.value}={agent.status.value}"
            + (f" ({_short(agent.current_work, 60)})" if agent.current_work else "")
            for agent in agents
        ))

    if wants_notifications:
        unread = [item for item in notifications if not item.read]
        label = "Unread notifications" if "unread" in raw_set else "Recent notifications"
        chosen = unread if "unread" in raw_set else notifications
        lines.append(f"{label}: {len(chosen)}" + (
            ": " + format_records([
                f"[{item.severity}] {item.title}: {_short(item.message, 100)}"
                for item in chosen
            ], "") if chosen else "."
        ))

    if wants_gmail:
        lines.append(f"Read-only Gmail replies on file: {len(gmail_replies)}" + (
            ": " + format_records([
                f"{_short(reply.sender, 60)} — {_short(reply.subject, 80)}"
                for reply in gmail_replies
            ], "") if gmail_replies else "."
        ))

    if tokens:
        unique_hits: list[str] = []
        for _hits, description in sorted(keyword_hits, key=lambda item: item[0], reverse=True):
            if description not in unique_hits:
                unique_hits.append(description)
        terms = ", ".join(sorted(tokens))
        if unique_hits:
            lines.append(f"Records matching {terms}: " + format_records(unique_hits, "none."))
        elif not (wants_failed or wants_pending or wants_completed or wants_approval
                  or wants_delivery or wants_agents or wants_notifications
                  or wants_gmail or wants_events):
            lines.append(
                f"I found no persisted records matching {terms}; I will not invent an answer."
            )
        else:
            lines.append(f"No persisted records mention {terms}.")

    wants_generic = not (
        wants_failed or wants_pending or wants_completed or wants_approval
        or wants_delivery or wants_agents or wants_notifications or wants_gmail
        or wants_events or tokens or wants_workflows or wants_tasks
    )
    if wants_generic:
        active_workflows = [w for w in workflows if w.status == WorkflowStatus.ACTIVE]
        failed_workflows = [w for w in workflows if w.status == WorkflowStatus.FAILED]
        pending_approvals = [
            w for w in workflows if w.approval_status == ApprovalStatus.PENDING
        ]
        recent = [event for event in events[-3:]]
        lines.append(
            f"Right now: {len(active_workflows)} active workflows, "
            f"{len(failed_workflows)} failed workflows, "
            f"{len(pending_approvals)} waiting for approval, "
            f"{counts['unread_notifications']} unread notifications."
        )
        if recent:
            lines.append("Latest recorded events: " + format_records([
                f"{event.event_type.value} — {_short(event.message or event.status, 90)}"
                for event in reversed(recent)
            ], "none."))

    return CreedAnswer(
        question=cleaned,
        answer="\n".join(lines),
        evidence=evidence,
        record_counts=counts,
        generated_at=datetime.now(timezone.utc),
    )

"""Deterministic operations reporting from durable state; does not call an LLM."""

from agency.contracts import (
    AgentStatus,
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

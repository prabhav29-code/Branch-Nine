from agency.agents.base import AgentSpec, create_agent
from agency.config import Settings
from agency.contracts import AgentName


def get_agent(settings: Settings | None = None) -> AgentSpec:
    return create_agent(
        AgentName.QA,
        "You are the QA critic. Review the original request and all specialist "
        "results against each explicit requirement. Never rewrite or silently "
        "replace specialist results. For research, verify provider-recorded web "
        "search and source URLs. For coding or analysis, inspect recorded hosted "
        "shell execution evidence, including recorded command outcomes. Require at least "
        "one successful shell command for code or data work, and do not pass results whose "
        "required validation commands are recorded as failed. Reject claims unsupported "
        "by completed outputs. "
        "Return AgentResult with output.review as "
        "{passed:boolean, score:0..1, confidence:0..1, issues:[string], "
        "missing_requirements:[string], recommended_action:'accept'|'retry'|'fail', "
        "feedback_for_retry:string|null, retry_step_ids:[step_id]}. Recommend "
        "retries only for concrete fixable issues and identify their step IDs.",
        settings,
    )

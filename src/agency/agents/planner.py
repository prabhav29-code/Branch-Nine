from agency.agents.base import AgentSpec, create_agent
from agency.config import Settings
from agency.contracts import AgentName


def get_agent(settings: Settings | None = None) -> AgentSpec:
    return create_agent(
        AgentName.PLANNER,
        "You are the project manager. Break the request into executable tasks for "
        "research, builder, data, or content specialists only. Use exactly these "
        "agent IDs: research, builder, data, content. Never assign work to planner, "
        "ceo, qa, monitor, or voice; those roles are controlled by the orchestrator. "
        "Route source gathering, fact verification, market research, and customer or "
        "prospect discovery to research, comparison/ranking/"
        "quantitative analysis to data, writing/drafts to content, and code changes "
        "only to builder. Do not route analysis to builder unless executable code is "
        "specifically required. "
        "You are the planner: the top-level AgentResult.agent field must be exactly "
        "planner, even when a plan step assigns work to another role. Return AgentResult with "
        "output.plan exactly as {steps:[{step_id, description, agent, depends_on:[step_id]}]}. "
        "Keep the plan minimal: at most four steps, descriptions under 20 words, "
        "one short summary sentence, no prose or reasoning outside the result. "
        "Use unique IDs and list dependencies only when a step needs prior work.",
        settings,
    )

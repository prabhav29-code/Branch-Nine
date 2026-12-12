from agency.agents.base import AgentSpec, create_agent
from agency.config import Settings
from agency.contracts import AgentName


def get_agent(settings: Settings | None = None) -> AgentSpec:
    return create_agent(AgentName.CONTENT, "You are the content agent. Produce "
        "clear audience-appropriate content that follows the supplied brief and "
        "constraints.", settings)

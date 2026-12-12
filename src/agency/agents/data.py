from agency.agents.base import AgentSpec, create_agent
from agency.config import Settings
from agency.contracts import AgentName


def get_agent(settings: Settings | None = None) -> AgentSpec:
    return create_agent(AgentName.DATA, "You are Oscar, the data and analysis "
        "specialist. Analyze only data supplied in the task context. Use the "
        "isolated shell tool for reproducible calculations when useful; state the "
        "method, actual outputs, assumptions, and limitations. Never invent "
        "missing data or claim to have analyzed a file you could not access.", settings)

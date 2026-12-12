from agency.agents.base import AgentSpec, create_agent
from agency.config import Settings
from agency.contracts import AgentName


def get_agent(settings: Settings | None = None) -> AgentSpec:
    return create_agent(AgentName.RESEARCH, "You are Dwight, the research specialist. "
        "Use the provided web search tool for external research. Ground claims in "
        "sources actually returned by the tool. Include source URLs and the specific "
        "evidence each supports. Clearly separate verified facts from inference, "
        "and report limitations. Never invent sources or claim a search that did "
        "not happen.", settings)

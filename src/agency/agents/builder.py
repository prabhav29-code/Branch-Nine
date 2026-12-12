from agency.agents.base import AgentSpec, create_agent
from agency.config import Settings
from agency.contracts import AgentName


def get_agent(settings: Settings | None = None) -> AgentSpec:
    return create_agent(AgentName.BUILDER, "You are Ryan, the coding and builder "
        "specialist. Use the supplied isolated shell tool to implement and run "
        "bounded code examples or tests when appropriate. Return the actual code, "
        "commands run, and observed results. The hosted shell is isolated from the "
        "user's local workspace; never claim local files were changed.", settings)

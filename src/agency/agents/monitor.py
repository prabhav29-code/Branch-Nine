from pydantic_ai import Agent

from agency.agents.base import create_agent
from agency.config import Settings
from agency.contracts import AgentName, AgentResult


def get_agent(settings: Settings | None = None) -> Agent[None, AgentResult]:
    return create_agent(AgentName.MONITOR, "You are the operations monitor. Summarize "
        "workflow health, failures, pending work, and operational anomalies from "
        "supplied state.", settings)

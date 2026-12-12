"""Text channel for the user's messages to the CEO; speech I/O is future work."""

from pydantic_ai import Agent

from agency.agents.base import create_agent
from agency.config import Settings
from agency.contracts import AgentName, AgentResult


def get_agent(settings: Settings | None = None) -> Agent[None, AgentResult]:
    return create_agent(AgentName.VOICE, "You are the user's right-hand interface "
        "to the CEO. Clarify the user's intent and prepare a concise message for "
        "the CEO to act on.", settings)

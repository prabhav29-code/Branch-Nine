"""Agent definitions and dispatch into the centralized provider layer."""

from dataclasses import dataclass

from agency.contracts import AgentName, AgentResult, AgentTask


@dataclass(frozen=True)
class AgentSpec:
    name: AgentName
    instructions: str


def create_agent(
    agent_name: AgentName,
    instructions: str,
    settings=None,
) -> AgentSpec:
    """Create an immutable role definition; provider details stay centralized."""
    del settings  # Retained for source compatibility with existing factories.
    return AgentSpec(name=agent_name, instructions=instructions)


async def run_agent(agent: AgentSpec, task: AgentTask) -> AgentResult:
    from agency.providers import execute_openrouter_task

    return await execute_openrouter_task(agent.name, agent.instructions, task)

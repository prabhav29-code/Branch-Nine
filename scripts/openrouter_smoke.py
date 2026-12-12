"""Explicit manual OpenRouter smoke call. Never invoked by normal tests."""

import asyncio
import os
from uuid import uuid4

from agency.agents.ceo import get_agent
from agency.agents.base import run_agent
from agency.contracts import AgentName, AgentTask


async def main() -> None:
    if os.environ.get("AGENCY_RUN_OPENROUTER_INTEGRATION") != "1":
        raise SystemExit("Set AGENCY_RUN_OPENROUTER_INTEGRATION=1 to run this live check")
    task = AgentTask(
        task_id=uuid4(), agent=AgentName.CEO,
        objective="Return a short greeting.", context={"check": "manual integration"},
    )
    result = await run_agent(get_agent(), task)
    print(f"model={result.execution.model} summary={result.summary}")


if __name__ == "__main__":
    asyncio.run(main())

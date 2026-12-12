"""API-compatible entry point for CEO-led orchestration."""

import logging
from uuid import UUID

from agency.orchestration import OrchestrationError, OrchestrationService
from agency.state import AgencyState

logger = logging.getLogger(__name__)


async def handle_user_message(state: AgencyState, task_id: UUID) -> None:
    """Run orchestration and leave all outcomes recorded in AgencyState."""
    try:
        await OrchestrationService(state).run(task_id)
    except OrchestrationError as exc:
        logger.error("Orchestration failed", extra={
            "task_id": str(task_id), "error_type": type(exc).__name__,
        })

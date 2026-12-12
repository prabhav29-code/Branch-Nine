"""Persistent agency event publication with bounded in-process SSE fan-out."""

import asyncio
import re

from agency.contracts import AgencyEvent

_SECRET_KEY = re.compile(
    r"(api.?key|secret|password|credential|authorization|access.?token|refresh.?token)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"(?i)(sk-or-v1-[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]{20,}|"
    r"Bearer\s+[A-Za-z0-9._~+/-]+=*|(?:api[_-]?key|secret|password|token)"
    r"\s*[:=]\s*[\"']?[^,\s\"']+)"
)


def safe_event_value(value: object) -> object:
    """Redact credential-shaped metadata before it reaches persistence or SSE."""
    if isinstance(value, dict):
        return {
            str(key): safe_event_value(item)
            for key, item in value.items()
            if not _SECRET_KEY.search(str(key))
        }
    if isinstance(value, list):
        return [safe_event_value(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub("[REDACTED]", value)
    return value


class EventHub:
    """Non-blocking fan-out; SQLite event history remains the durable source."""

    def __init__(self, queue_size: int = 256) -> None:
        self.queue_size = queue_size
        self._subscribers: set[asyncio.Queue[AgencyEvent]] = set()
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue[AgencyEvent]:
        queue: asyncio.Queue[AgencyEvent] = asyncio.Queue(maxsize=self.queue_size)
        async with self._lock:
            self._subscribers.add(queue)
        return queue

    async def unsubscribe(self, queue: asyncio.Queue[AgencyEvent]) -> None:
        async with self._lock:
            self._subscribers.discard(queue)

    async def publish(self, event: AgencyEvent) -> None:
        async with self._lock:
            for queue in tuple(self._subscribers):
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                queue.put_nowait(event)

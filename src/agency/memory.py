"""Workflow-scoped memory repository and bounded agent context construction."""

import asyncio
import json
import re
from collections.abc import Iterable
from typing import Protocol
from uuid import UUID

from agency.contracts import (
    AgentContextPackage,
    AgentName,
    MemoryEntry,
    MemoryType,
    Task,
)

_SENSITIVE_KEY = re.compile(r"(api.?key|secret|password|credential|authorization|access.?token|refresh.?token)", re.I)
_SECRET_VALUE = re.compile(
    r"(?i)(sk-or-v1-[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]{20,}|"
    r"Bearer\s+[A-Za-z0-9._~+/-]+=*|(?:api[_-]?key|secret|password|token)"
    r"\s*[:=]\s*[\"']?[^,\s\"']+)"
)


class MemoryRepository(Protocol):
    """Persistence boundary; future repositories can replace the in-memory store."""

    async def add(self, entry: MemoryEntry) -> MemoryEntry: ...

    async def query(
        self,
        *,
        workflow_id: UUID | None = None,
        task_id: UUID | None = None,
        source_agent: AgentName | None = None,
        relevant_agent: AgentName | None = None,
        memory_type: MemoryType | None = None,
    ) -> list[MemoryEntry]: ...


class InMemoryMemoryRepository:
    """Simple async repository implementation scoped to this backend process."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._entries: list[MemoryEntry] = []

    async def add(self, entry: MemoryEntry) -> MemoryEntry:
        async with self._lock:
            self._entries.append(entry.model_copy(deep=True))
            return entry.model_copy(deep=True)

    async def query(
        self,
        *,
        workflow_id: UUID | None = None,
        task_id: UUID | None = None,
        source_agent: AgentName | None = None,
        relevant_agent: AgentName | None = None,
        memory_type: MemoryType | None = None,
    ) -> list[MemoryEntry]:
        async with self._lock:
            matches = [
                entry for entry in self._entries
                if (workflow_id is None or entry.workflow_id == workflow_id)
                and (task_id is None or entry.task_id == task_id)
                and (source_agent is None or entry.source_agent == source_agent)
                and (relevant_agent is None or relevant_agent in entry.relevant_agents)
                and (memory_type is None or entry.memory_type == memory_type)
            ]
            return [entry.model_copy(deep=True) for entry in matches]


class WorkflowMemory:
    """Memory operations independent of the backing repository implementation."""

    def __init__(self, repository: MemoryRepository | None = None) -> None:
        self.repository = repository or InMemoryMemoryRepository()

    async def add(
        self,
        *,
        workflow_id: UUID,
        memory_type: MemoryType,
        content: dict[str, object],
        task_id: UUID | None = None,
        source_agent: AgentName | None = None,
        importance: int = 3,
        relevant_agents: Iterable[AgentName] = (),
    ) -> MemoryEntry:
        safe_content = _sanitize(content)
        entry = MemoryEntry(
            workflow_id=workflow_id,
            task_id=task_id,
            source_agent=source_agent,
            memory_type=memory_type,
            content=safe_content,
            importance=importance,
            relevant_agents=list(dict.fromkeys(relevant_agents)),
        )
        return await self.repository.add(entry)

    async def workflow_memory(self, workflow_id: UUID) -> list[MemoryEntry]:
        return await self.repository.query(workflow_id=workflow_id)

    async def task_memory(self, task_id: UUID) -> list[MemoryEntry]:
        return await self.repository.query(task_id=task_id)

    async def agent_memory(
        self, workflow_id: UUID, agent: AgentName
    ) -> list[MemoryEntry]:
        return await self.repository.query(workflow_id=workflow_id, relevant_agent=agent)

    async def search(
        self,
        *,
        workflow_id: UUID | None = None,
        task_id: UUID | None = None,
        source_agent: AgentName | None = None,
        relevant_agent: AgentName | None = None,
        memory_type: MemoryType | None = None,
    ) -> list[MemoryEntry]:
        return await self.repository.query(
            workflow_id=workflow_id, task_id=task_id, source_agent=source_agent,
            relevant_agent=relevant_agent, memory_type=memory_type,
        )


class ContextBuilder:
    """Selects bounded, workflow-local memory relevant to one task and agent."""

    def __init__(
        self,
        memory: WorkflowMemory,
        *,
        max_entries: int = 8,
        max_approx_chars: int = 6000,
    ) -> None:
        if max_entries < 1 or max_approx_chars < 128:
            raise ValueError("Context limits must allow at least one useful entry")
        self.memory = memory
        self.max_entries = max_entries
        self.max_approx_chars = max_approx_chars

    async def build(
        self,
        task: Task,
        agent: AgentName,
        workflow_id: UUID,
        task_context: dict[str, object] | None = None,
    ) -> AgentContextPackage:
        safe_task_context = _sanitize(task_context or {})
        extra_size = len(json.dumps(safe_task_context, ensure_ascii=False, default=str))
        if extra_size > self.max_approx_chars // 2:
            preview = json.dumps(safe_task_context, ensure_ascii=False, default=str)
            safe_task_context = {"truncated": True, "preview": preview[:self.max_approx_chars // 2]}
            extra_size = len(json.dumps(safe_task_context, ensure_ascii=False))
        memory_budget = max(0, self.max_approx_chars - extra_size - 128)
        workflow_entries = await self.memory.workflow_memory(workflow_id)
        selected: list[MemoryEntry] = []
        dependency_ids = set(task.depends_on)
        for entry in workflow_entries:
            is_dependency = entry.task_id in dependency_ids
            is_agent_relevant = agent in entry.relevant_agents
            is_root_request = (
                task.task_id == workflow_id and entry.memory_type == MemoryType.USER_REQUEST
            ) or (agent in {AgentName.CEO, AgentName.PLANNER} and
                  entry.memory_type == MemoryType.USER_REQUEST)
            is_qa_input = agent == AgentName.QA and entry.memory_type in {
                MemoryType.USER_REQUEST, MemoryType.SPECIALIST_OUTPUT, MemoryType.TASK_RESULT,
            }
            if is_dependency or is_agent_relevant or is_root_request or is_qa_input:
                selected.append(entry)

        # Dependency outputs are prioritized, followed by relevance and recency.
        selected.sort(
            key=lambda entry: (
                entry.task_id not in dependency_ids,
                -entry.importance,
                -entry.created_at.timestamp(),
            )
        )
        bounded: list[MemoryEntry] = []
        total_chars = 0
        for entry in selected:
            if len(bounded) >= self.max_entries:
                break
            encoded = entry.model_dump_json()
            remaining = memory_budget - total_chars
            if len(encoded) > remaining:
                if remaining <= 128:
                    continue
                skeleton_size = len(entry.model_copy(update={"content": {}}).model_dump_json())
                preview_budget = max(0, remaining - skeleton_size - 96)
                if preview_budget == 0:
                    continue
                preview = json.dumps(entry.content, ensure_ascii=False)[:preview_budget]
                entry = entry.model_copy(update={
                    "content": {"truncated": True, "preview": preview}
                })
                encoded = entry.model_dump_json()
                if len(encoded) > remaining:
                    continue
            bounded.append(entry)
            total_chars += len(encoded)

        dependency_results: dict[str, dict[str, object]] = {}
        for entry in bounded:
            if entry.task_id in dependency_ids and entry.memory_type in {
                MemoryType.TASK_RESULT, MemoryType.SPECIALIST_OUTPUT,
            }:
                dependency_results[str(entry.task_id)] = entry.content
        return AgentContextPackage(
            workflow_id=workflow_id,
            task_id=task.task_id,
            agent=agent,
            entries=bounded,
            dependency_results=dependency_results,
            task_context=safe_task_context,
            approximate_chars=total_chars + extra_size,
        )


def _sanitize(value: object) -> object:
    """Remove credential-shaped fields and redact common token strings."""
    if isinstance(value, dict):
        return {
            str(key): _sanitize(item)
            for key, item in value.items()
            if not _SENSITIVE_KEY.search(str(key))
        }
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub("[REDACTED]", value)
    return value


default_memory = WorkflowMemory()

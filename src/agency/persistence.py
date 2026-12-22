"""Agency persistence boundaries and SQLite implementation.

The repository contract is deliberately expressed in domain models so a later
PostgreSQL implementation can replace SQLite without changing orchestration.
"""

import asyncio
import logging
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import UUID

from dotenv import dotenv_values

from agency.contracts import (
    AgentName,
    AgentState,
    AgencyEvent,
    GmailReply,
    Notification,
    Task,
    WorkflowState,
)

logger = logging.getLogger(__name__)

# Bump when additive tables/indexes change. Existing databases are backed up
# before the automatic, additive migration runs.
SCHEMA_VERSION = 3
_REQUIRED_TABLES = {
    "tasks", "agents", "workflows", "events", "notifications", "gmail_replies",
}


class AgencyRepository(Protocol):
    async def initialize(self) -> None: ...
    async def load_snapshot(self) -> tuple[list[Task], list[AgentState], list[WorkflowState]]: ...
    async def save_task(self, task: Task) -> None: ...
    async def save_agent(self, agent: AgentState) -> None: ...
    async def save_workflow(self, workflow: WorkflowState) -> None: ...
    async def get_task(self, task_id: UUID) -> Task | None: ...
    async def list_tasks(self) -> list[Task]: ...
    async def get_workflow(self, workflow_id: UUID) -> WorkflowState | None: ...
    async def list_workflows(self) -> list[WorkflowState]: ...
    async def list_agents(self) -> list[AgentState]: ...
    async def append_event(self, event: AgencyEvent) -> AgencyEvent: ...
    async def list_events(
        self, limit: int, workflow_id: UUID | None = None,
        agent_id: AgentName | None = None,
    ) -> list[AgencyEvent]: ...
    async def save_notification(self, notification: Notification) -> None: ...
    async def list_notifications(
        self, limit: int = 100, unread_only: bool = False,
    ) -> list[Notification]: ...
    async def save_gmail_reply(self, reply: GmailReply) -> None: ...
    async def list_gmail_replies(self, limit: int = 50) -> list[GmailReply]: ...


def configured_database_path() -> str:
    env_path = os.environ.get("AGENCY_STATE_DB_PATH")
    if env_path:
        return env_path
    values = dotenv_values(".env")
    return str(values.get("AGENCY_STATE_DB_PATH") or "data/agency.sqlite3")


class SQLiteAgencyRepository:
    """Local, transactional SQLite persistence with one connection per operation."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path or configured_database_path())
        self._init_lock = asyncio.Lock()
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self._init_lock:
            if not self._initialized:
                await asyncio.to_thread(self._initialize_sync)
                self._initialized = True

    def _connect(self) -> sqlite3.Connection:
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize_sync(self) -> None:
        database_path: Path | None = None
        if self.path != ":memory:":
            database_path = Path(self.path).expanduser().resolve()
            if database_path.exists() and database_path.stat().st_size > 0:
                # sqlite3.Connection's context manager commits but does not
                # close, which leaks file handles on Windows.
                with closing(sqlite3.connect(database_path)) as check:
                    tables = {
                        row[0] for row in check.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    version = int(check.execute("PRAGMA user_version").fetchone()[0])
                migration_needed = bool(tables) and (
                    version < SCHEMA_VERSION or not (_REQUIRED_TABLES <= tables)
                )
                if migration_needed:
                    # Backup first; never migrate an existing agency database
                    # without a restorable copy beside it.
                    backup_path = self._backup_database(database_path)
                    logger.info(
                        "Existing database backed up before additive migration",
                        extra={"backup_path": str(backup_path), "from_version": version,
                               "to_version": SCHEMA_VERSION},
                    )
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    workflow_id TEXT,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_tasks_workflow ON tasks(workflow_id);
                CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status);
                CREATE TABLE IF NOT EXISTS agents (
                    agent_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflows (
                    workflow_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_workflows_status ON workflows(status);
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT UNIQUE NOT NULL,
                    workflow_id TEXT,
                    task_id TEXT,
                    agent_id TEXT,
                    event_type TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_events_workflow_sequence
                    ON events(workflow_id, sequence DESC);
                CREATE INDEX IF NOT EXISTS ix_events_agent_sequence
                    ON events(agent_id, sequence DESC);
                CREATE TABLE IF NOT EXISTS notifications (
                    notification_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    read INTEGER NOT NULL DEFAULT 0,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_notifications_created
                    ON notifications(created_at DESC);
                CREATE TABLE IF NOT EXISTS gmail_replies (
                    message_id TEXT PRIMARY KEY,
                    received_at TEXT,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_gmail_replies_received
                    ON gmail_replies(received_at DESC);
                """
            )
            if database_path is not None:
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _backup_database(database_path: Path) -> Path:
        backup_dir = database_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        suffix = database_path.suffix or ".sqlite3"
        destination = backup_dir / f"{database_path.stem}-pre-migration-{timestamp}{suffix}"
        counter = 1
        while destination.exists():
            destination = backup_dir / (
                f"{database_path.stem}-pre-migration-{timestamp}-{counter}{suffix}"
            )
            counter += 1
        source = sqlite3.connect(database_path)
        try:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        return destination

    async def _run(self, function, *args):
        await self.initialize()
        return await asyncio.to_thread(function, *args)

    async def load_snapshot(self) -> tuple[list[Task], list[AgentState], list[WorkflowState]]:
        def read():
            with self._connection() as connection:
                tasks = [Task.model_validate_json(row[0]) for row in connection.execute(
                    "SELECT payload FROM tasks ORDER BY rowid"
                )]
                agents = [AgentState.model_validate_json(row[0]) for row in connection.execute(
                    "SELECT payload FROM agents ORDER BY agent_id"
                )]
                workflows = [WorkflowState.model_validate_json(row[0]) for row in connection.execute(
                    "SELECT payload FROM workflows ORDER BY rowid"
                )]
            return tasks, agents, workflows
        return await self._run(read)

    async def save_task(self, task: Task) -> None:
        await self._run(self._save_task, task.model_dump_json())

    def _save_task(self, payload: str) -> None:
        task = Task.model_validate_json(payload)
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO tasks(task_id, workflow_id, status, payload) VALUES(?,?,?,?) "
                "ON CONFLICT(task_id) DO UPDATE SET workflow_id=excluded.workflow_id, "
                "status=excluded.status, payload=excluded.payload",
                (str(task.task_id), str(task.workflow_id) if task.workflow_id else None,
                 task.status.value, payload),
            )

    async def save_agent(self, agent: AgentState) -> None:
        await self._run(self._save_agent, agent.model_dump_json())

    def _save_agent(self, payload: str) -> None:
        agent = AgentState.model_validate_json(payload)
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO agents(agent_id, payload) VALUES(?,?) "
                "ON CONFLICT(agent_id) DO UPDATE SET payload=excluded.payload",
                (agent.agent.value, payload),
            )

    async def save_workflow(self, workflow: WorkflowState) -> None:
        await self._run(self._save_workflow, workflow.model_dump_json())

    def _save_workflow(self, payload: str) -> None:
        workflow = WorkflowState.model_validate_json(payload)
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO workflows(workflow_id, status, payload) VALUES(?,?,?) "
                "ON CONFLICT(workflow_id) DO UPDATE SET status=excluded.status, payload=excluded.payload",
                (str(workflow.workflow_id), workflow.status.value, payload),
            )

    async def get_task(self, task_id: UUID) -> Task | None:
        return await self._run(self._get_one, "tasks", "task_id", str(task_id), Task)

    async def get_workflow(self, workflow_id: UUID) -> WorkflowState | None:
        return await self._run(
            self._get_one, "workflows", "workflow_id", str(workflow_id), WorkflowState
        )

    def _get_one(self, table: str, key: str, value: str, model):
        with self._connection() as connection:
            row = connection.execute(
                f"SELECT payload FROM {table} WHERE {key}=?", (value,)
            ).fetchone()
        return model.model_validate_json(row[0]) if row else None

    async def list_tasks(self) -> list[Task]:
        return await self._list_models("tasks", Task)

    async def list_workflows(self) -> list[WorkflowState]:
        return await self._list_models("workflows", WorkflowState)

    async def list_agents(self) -> list[AgentState]:
        return await self._list_models("agents", AgentState)

    async def _list_models(self, table: str, model):
        def read():
            with self._connection() as connection:
                rows = connection.execute(f"SELECT payload FROM {table} ORDER BY rowid").fetchall()
            return [model.model_validate_json(row[0]) for row in rows]
        return await self._run(read)

    async def append_event(self, event: AgencyEvent) -> AgencyEvent:
        return await self._run(self._append_event, event.model_dump_json())

    def _append_event(self, payload: str) -> AgencyEvent:
        event = AgencyEvent.model_validate_json(payload)
        with self._connection() as connection:
            cursor = connection.execute(
                "INSERT INTO events(event_id, workflow_id, task_id, agent_id, event_type, timestamp, payload) "
                "VALUES(?,?,?,?,?,?,?)",
                (str(event.event_id), str(event.workflow_id) if event.workflow_id else None,
                 str(event.task_id) if event.task_id else None,
                 event.agent_id.value if event.agent_id else None,
                 event.event_type.value, event.timestamp.isoformat(), payload),
            )
            sequence = int(cursor.lastrowid)
            event = event.model_copy(update={"sequence": sequence})
            connection.execute(
                "UPDATE events SET payload=? WHERE sequence=?",
                (event.model_dump_json(), sequence),
            )
        return event

    async def list_events(
        self, limit: int, workflow_id: UUID | None = None,
        agent_id: AgentName | None = None,
    ) -> list[AgencyEvent]:
        return await self._run(self._list_events, limit, workflow_id, agent_id)

    def _list_events(self, limit: int, workflow_id: UUID | None, agent_id: AgentName | None):
        clauses, params = [], []
        if workflow_id is not None:
            clauses.append("workflow_id=?")
            params.append(str(workflow_id))
        if agent_id is not None:
            clauses.append("agent_id=?")
            params.append(agent_id.value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT payload FROM events{where} ORDER BY sequence DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [AgencyEvent.model_validate_json(row[0]) for row in reversed(rows)]

    async def save_notification(self, notification: Notification) -> None:
        await self._run(self._save_notification, notification.model_dump_json())

    def _save_notification(self, payload: str) -> None:
        notification = Notification.model_validate_json(payload)
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO notifications(notification_id, created_at, read, payload) "
                "VALUES(?,?,?,?) ON CONFLICT(notification_id) DO UPDATE SET "
                "read=excluded.read, payload=excluded.payload",
                (str(notification.notification_id), notification.created_at.isoformat(),
                 1 if notification.read else 0, payload),
            )

    async def list_notifications(
        self, limit: int = 100, unread_only: bool = False,
    ) -> list[Notification]:
        return await self._run(self._list_notifications, limit, unread_only)

    def _list_notifications(self, limit: int, unread_only: bool) -> list[Notification]:
        where = " WHERE read=0" if unread_only else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT payload FROM notifications{where} "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [Notification.model_validate_json(row[0]) for row in rows]

    async def save_gmail_reply(self, reply: GmailReply) -> None:
        await self._run(self._save_gmail_reply, reply.model_dump_json())

    def _save_gmail_reply(self, payload: str) -> None:
        reply = GmailReply.model_validate_json(payload)
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO gmail_replies(message_id, received_at, payload) "
                "VALUES(?,?,?) ON CONFLICT(message_id) DO UPDATE SET "
                "received_at=excluded.received_at, payload=excluded.payload",
                (reply.message_id,
                 reply.received_at.isoformat() if reply.received_at else None,
                 payload),
            )

    async def list_gmail_replies(self, limit: int = 50) -> list[GmailReply]:
        return await self._run(self._list_gmail_replies, limit)

    def _list_gmail_replies(self, limit: int) -> list[GmailReply]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT payload FROM gmail_replies "
                "ORDER BY COALESCE(received_at, '') DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [GmailReply.model_validate_json(row[0]) for row in rows]


class InMemoryAgencyRepository:
    """Test adapter implementing the same boundary without disk I/O."""

    def __init__(self) -> None:
        self.tasks: dict[UUID, Task] = {}
        self.agents: dict[AgentName, AgentState] = {}
        self.workflows: dict[UUID, WorkflowState] = {}
        self.events: list[AgencyEvent] = []
        self.notifications: dict[UUID, Notification] = {}
        self.gmail_replies: dict[str, GmailReply] = {}
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        return None

    async def load_snapshot(self):
        async with self._lock:
            return ([v.model_copy(deep=True) for v in self.tasks.values()],
                    [v.model_copy(deep=True) for v in self.agents.values()],
                    [v.model_copy(deep=True) for v in self.workflows.values()])

    async def save_task(self, task: Task) -> None:
        async with self._lock:
            self.tasks[task.task_id] = task.model_copy(deep=True)

    async def save_agent(self, agent: AgentState) -> None:
        async with self._lock:
            self.agents[agent.agent] = agent.model_copy(deep=True)

    async def save_workflow(self, workflow: WorkflowState) -> None:
        async with self._lock:
            self.workflows[workflow.workflow_id] = workflow.model_copy(deep=True)

    async def get_task(self, task_id: UUID) -> Task | None:
        async with self._lock:
            value = self.tasks.get(task_id)
            return value.model_copy(deep=True) if value else None

    async def list_tasks(self) -> list[Task]:
        return (await self.load_snapshot())[0]

    async def get_workflow(self, workflow_id: UUID) -> WorkflowState | None:
        async with self._lock:
            value = self.workflows.get(workflow_id)
            return value.model_copy(deep=True) if value else None

    async def list_workflows(self) -> list[WorkflowState]:
        return (await self.load_snapshot())[2]

    async def list_agents(self) -> list[AgentState]:
        return (await self.load_snapshot())[1]

    async def append_event(self, event: AgencyEvent) -> AgencyEvent:
        async with self._lock:
            event = event.model_copy(update={"sequence": len(self.events) + 1})
            self.events.append(event)
            return event.model_copy(deep=True)

    async def list_events(self, limit, workflow_id=None, agent_id=None):
        async with self._lock:
            items = [e for e in self.events
                     if (workflow_id is None or e.workflow_id == workflow_id)
                     and (agent_id is None or e.agent_id == agent_id)]
            return [e.model_copy(deep=True) for e in items[-limit:]]

    async def save_notification(self, notification: Notification) -> None:
        async with self._lock:
            self.notifications[notification.notification_id] = notification.model_copy(deep=True)

    async def list_notifications(self, limit: int = 100, unread_only: bool = False):
        async with self._lock:
            items = [item for item in self.notifications.values()
                     if not unread_only or not item.read]
            items.sort(key=lambda item: item.created_at, reverse=True)
            return [item.model_copy(deep=True) for item in items[:limit]]

    async def save_gmail_reply(self, reply: GmailReply) -> None:
        async with self._lock:
            self.gmail_replies[reply.message_id] = reply.model_copy(deep=True)

    async def list_gmail_replies(self, limit: int = 50):
        async with self._lock:
            items = sorted(
                self.gmail_replies.values(),
                key=lambda item: item.received_at or item.discovered_at,
                reverse=True,
            )
            return [item.model_copy(deep=True) for item in items[:limit]]

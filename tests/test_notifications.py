"""In-app operational notifications and safe additive database migration."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agency import api
from agency.contracts import (
    AgentName,
    AgentResult,
    AgentTask,
    TaskRequest,
    Task,
)
from agency.orchestration import OrchestrationService
from agency.persistence import (
    SCHEMA_VERSION,
    InMemoryAgencyRepository,
    SQLiteAgencyRepository,
)
from agency.state import AgencyState


async def _run_completed_workflow(state: AgencyState) -> object:
    root = await state.create_task(TaskRequest(message="Prepare a one-page brief", source="office"))

    async def executor(agent: AgentName, task: AgentTask) -> AgentResult:
        phase = task.context.get("phase")
        if agent == AgentName.CEO and phase == "intake":
            return AgentResult(agent=agent, summary="Plan", output={"requires_planning": True})
        if agent == AgentName.PLANNER:
            return AgentResult(agent=agent, summary="Plan", output={"plan": {"steps": [{
                "step_id": "draft", "description": "Draft the brief",
                "agent": "content", "depends_on": [],
            }]}})
        if agent == AgentName.CEO and phase == "route_review":
            return AgentResult(agent=agent, summary="Approved")
        if agent == AgentName.CONTENT:
            return AgentResult(agent=agent, summary="Draft ready")
        if agent == AgentName.QA:
            return AgentResult(agent=agent, summary="Pass", output={"review": {
                "passed": True, "issues": [], "retry_step_ids": [],
            }})
        return AgentResult(agent=agent, summary="Final brief")

    await OrchestrationService(state, executor).run(root.task_id)
    return root


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_workflow_and_approval_create_in_app_notifications(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        root = await _run_completed_workflow(state)
        notifications = await state.list_notifications(limit=50)
        categories = [item.category for item in notifications]
        self.assertIn("workflow", categories)
        self.assertIn("approval", categories)
        self.assertTrue(any("approval" in item.title.lower() for item in notifications))
        self.assertEqual(await state.unread_notification_count(), len(notifications))

        target = notifications[0]
        updated = await state.mark_notification_read(target.notification_id)
        self.assertTrue(updated.read)
        self.assertEqual(await state.unread_notification_count(), len(notifications) - 1)
        unread = await state.list_notifications(unread_only=True)
        self.assertNotIn(target.notification_id, [item.notification_id for item in unread])

        workflow = await state.get_workflow(root.task_id)
        approved = await state.approve_workflow(workflow.workflow_id, reviewer="Alex")
        await state.deliver_workflow(workflow.workflow_id, customer="Acme")
        titles = [item.title for item in await state.list_notifications(limit=50)]
        self.assertIn("Deliverable approved", titles)
        self.assertIn("Deliverable released to customer", titles)

    async def test_notifications_persist_across_restart_and_api_marks_read(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "agency.sqlite3"
            state = AgencyState(SQLiteAgencyRepository(db_path))
            await _run_completed_workflow(state)
            before = await state.list_notifications(limit=50)
            self.assertGreaterEqual(len(before), 2)

            restarted = AgencyState(SQLiteAgencyRepository(db_path))
            await restarted.initialize()
            after = await restarted.list_notifications(limit=50)
            self.assertEqual(len(after), len(before))
            target = after[0]
            with patch.object(api, "state", restarted):
                listed = await api.get_notifications(limit=50, unread_only=False)
                self.assertEqual(len(listed), len(before))
                read = await api.read_notification(target.notification_id)
                self.assertTrue(read.read)
                response = await api.read_all_notifications()
                self.assertEqual(response["updated"], len(before) - 1)
            self.assertEqual(await restarted.unread_notification_count(), 0)

            third = AgencyState(SQLiteAgencyRepository(db_path))
            await third.initialize()
            self.assertEqual(await third.unread_notification_count(), 0)

    async def test_existing_database_is_backed_up_before_additive_migration(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "agency.sqlite3"
            legacy_task = Task(description="Legacy persisted workflow")
            connection = sqlite3.connect(db_path)
            connection.executescript(
                """
                CREATE TABLE tasks (
                    task_id TEXT PRIMARY KEY,
                    workflow_id TEXT,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE agents (agent_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE workflows (
                    workflow_id TEXT PRIMARY KEY, status TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT UNIQUE NOT NULL,
                    workflow_id TEXT, task_id TEXT, agent_id TEXT,
                    event_type TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL
                );
                """
            )
            connection.execute(
                "INSERT INTO tasks(task_id, workflow_id, status, payload) VALUES(?,?,?,?)",
                (str(legacy_task.task_id), str(legacy_task.task_id),
                 legacy_task.status.value, legacy_task.model_dump_json()),
            )
            connection.commit()
            connection.close()

            repository = SQLiteAgencyRepository(db_path)
            await repository.initialize()

            backups = list((db_path.parent / "backups").glob("agency-pre-migration-*.sqlite3"))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as backup:
                backup_tables = {
                    row[0] for row in backup.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertNotIn("notifications", backup_tables)
                backup_count = backup.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            self.assertEqual(backup_count, 1)

            with closing(sqlite3.connect(db_path)) as migrated:
                migrated_tables = {
                    row[0] for row in migrated.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertIn("notifications", migrated_tables)
                self.assertEqual(
                    migrated.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
                )
            state = AgencyState(SQLiteAgencyRepository(db_path))
            await state.initialize()
            recovered = await state.get_task(legacy_task.task_id)
            self.assertEqual(recovered.description, "Legacy persisted workflow")

            # Already migrated databases do not create additional backups.
            await SQLiteAgencyRepository(db_path).initialize()
            backups_after = list(
                (db_path.parent / "backups").glob("agency-pre-migration-*.sqlite3")
            )
            self.assertEqual(len(backups_after), 1)


if __name__ == "__main__":
    unittest.main()

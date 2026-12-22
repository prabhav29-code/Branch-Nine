"""Read-only Gmail reply monitoring for Pam; off by default, mock-tested only."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

from agency import api
from agency.config import Settings
from agency.contracts import AgentName, GmailReply, GmailStatus
from agency.gmail_monitor import (
    GmailMonitor,
    fetch_recent_replies,
    gmail_configured,
)
from agency.persistence import InMemoryAgencyRepository, SQLiteAgencyRepository
from agency.state import AgencyState


def _settings(**overrides) -> Settings:
    values = dict(
        openrouter_api_key=None,
        models={agent: "test/model" for agent in AgentName},
        voice_text_model="test/voice",
        provider_timeout_seconds=5.0,
    )
    values.update(overrides)
    return Settings(**values)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self, limit: int = -1) -> bytes:
        if limit is None or limit < 0:
            return self._body
        return self._body[:limit]


class GmailMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_is_off_by_default_and_poll_does_not_touch_network(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        monitor = GmailMonitor()
        with patch("agency.gmail_monitor.urlopen") as mocked_urlopen:
            status = await monitor.start(state, _settings())
            self.assertFalse(status.enabled)
            self.assertFalse(status.configured)
            self.assertFalse(status.running)
            self.assertTrue(status.read_only)
            result = await monitor.poll_once()
            mocked_urlopen.assert_not_called()
        self.assertFalse(result.polled)
        self.assertIn("disabled", result.reason.lower())
        self.assertEqual(result.status.stored_messages, 0)

    async def test_enabled_without_credentials_reports_error_and_never_calls_network(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        monitor = GmailMonitor()
        settings = _settings(gmail_monitor_enabled=True, gmail_client_id="client-id")
        with patch("agency.gmail_monitor.urlopen") as mocked_urlopen:
            status = await monitor.start(state, settings)
            self.assertTrue(status.enabled)
            self.assertFalse(status.configured)
            self.assertFalse(status.running)
            self.assertIn("missing", (status.last_error or "").lower())
            result = await monitor.poll_once()
            mocked_urlopen.assert_not_called()
        self.assertFalse(result.polled)
        self.assertIn("incomplete", result.reason.lower())

    def test_fetch_recent_replies_is_read_only_and_parses_metadata(self) -> None:
        settings = _settings(
            gmail_monitor_enabled=True,
            gmail_client_id="client-id",
            gmail_client_secret="client-secret",
            gmail_refresh_token="refresh-token",
            gmail_lookback_days=5,
            gmail_max_messages=10,
        )
        self.assertTrue(gmail_configured(settings))
        requests = []

        def fake_urlopen(request, timeout):
            requests.append(request)
            url = request.full_url
            if url == "https://oauth2.googleapis.com/token":
                payload = parse_qs(request.data.decode("utf-8"))
                self.assertEqual(payload["grant_type"], ["refresh_token"])
                self.assertEqual(payload["refresh_token"], ["refresh-token"])
                return _FakeResponse({
                    "access_token": "access-token-123",
                    "scope": "https://www.googleapis.com/auth/gmail.readonly",
                })
            if "/messages?" in url:
                self.assertIn("in%3Ainbox", url)
                self.assertIn("newer_than%3A5d", url)
                return _FakeResponse({"messages": [{"id": "msg-1"}, {"id": "msg-2"}]})
            if "/messages/msg-1?" in url:
                self.assertIn("format=metadata", url)
                return _FakeResponse({
                    "id": "msg-1",
                    "threadId": "thread-1",
                    "snippet": "Thanks, approved.",
                    "internalDate": "1766400000000",
                    "payload": {"headers": [
                        {"name": "From", "value": "Dana <dana@acme.example>"},
                        {"name": "To", "value": "pam@agency.example"},
                        {"name": "Subject", "value": "Re: Proposal"},
                        {"name": "Date", "value": "Mon, 22 Dec 2026 10:00:00 +0000"},
                    ]},
                })
            if "/messages/msg-2?" in url:
                return _FakeResponse({
                    "id": "msg-2",
                    "threadId": "thread-2",
                    "snippet": "Can we adjust the scope?",
                    "internalDate": "1766390000000",
                    "payload": {"headers": [
                        {"name": "From", "value": "Sam <sam@globex.example>"},
                        {"name": "Subject", "value": "Re: Proposal"},
                    ]},
                })
            raise AssertionError(f"Unexpected Gmail URL: {url}")

        with patch("agency.gmail_monitor.urlopen", side_effect=fake_urlopen):
            replies = fetch_recent_replies(settings, timeout=5.0)

        self.assertEqual([reply.message_id for reply in replies], ["msg-1", "msg-2"])
        self.assertEqual(replies[0].sender, "Dana <dana@acme.example>")
        self.assertEqual(replies[0].subject, "Re: Proposal")
        self.assertEqual(replies[0].snippet, "Thanks, approved.")
        self.assertIsNotNone(replies[0].received_at)
        self.assertEqual(requests[0].get_method(), "POST")
        for request in requests[1:]:
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("Authorization"), "Bearer access-token-123")
        for request in requests:
            self.assertNotIn("/send", request.full_url)
            self.assertNotIn("/drafts", request.full_url)
            self.assertNotIn("modify", request.full_url)

    def test_token_without_readonly_scope_is_rejected_before_reading_mail(self) -> None:
        settings = _settings(
            gmail_monitor_enabled=True,
            gmail_client_id="client-id",
            gmail_client_secret="client-secret",
            gmail_refresh_token="refresh-token",
        )
        requests = []

        def fake_urlopen(request, timeout):
            requests.append(request.full_url)
            return _FakeResponse({
                "access_token": "access-token-123",
                "scope": "https://mail.google.com/",
            })

        with patch("agency.gmail_monitor.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(ValueError) as raised:
                fetch_recent_replies(settings)
        self.assertIn("gmail.readonly", str(raised.exception))
        self.assertEqual(requests, ["https://oauth2.googleapis.com/token"])

    async def test_poll_persists_new_replies_once_notifies_pam_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "agency.sqlite3"
            state = AgencyState(SQLiteAgencyRepository(db_path))
            monitor = GmailMonitor()
            settings = _settings(
                gmail_monitor_enabled=True,
                gmail_client_id="client-id",
                gmail_client_secret="super-secret-client-value",
                gmail_refresh_token="super-secret-refresh-value",
            )
            reply = GmailReply(
                message_id="gmail-msg-1",
                thread_id="thread-1",
                sender="Dana <dana@acme.example>",
                recipients="pam@agency.example",
                subject="Re: Proposal",
                snippet="Approved — go ahead.",
            )
            await monitor.start(state, settings)
            with patch("agency.gmail_monitor.gmail_configured", return_value=True), \
                 patch("agency.gmail_monitor.fetch_recent_replies", return_value=[reply]):
                first = await monitor.poll_once()
                second = await monitor.poll_once()

            self.assertTrue(first.polled)
            self.assertEqual(first.new_messages, 1)
            self.assertEqual(first.status.stored_messages, 1)
            self.assertTrue(second.polled)
            self.assertEqual(second.new_messages, 0)
            self.assertEqual(second.status.stored_messages, 1)

            stored = await state.list_gmail_replies()
            self.assertEqual([item.message_id for item in stored], ["gmail-msg-1"])
            notifications = await state.list_notifications(limit=20)
            gmail_notifications = [item for item in notifications if item.category == "gmail"]
            self.assertEqual(len(gmail_notifications), 1)
            self.assertEqual(gmail_notifications[0].agent_id, AgentName.CONTENT)
            self.assertIn("New Gmail reply for Pam", gmail_notifications[0].title)
            events = await state.recent_events(limit=50)
            self.assertTrue(any(
                event.event_type.value == "gmail_reply_received"
                and event.agent_id == AgentName.CONTENT for event in events
            ))

            # Restarting loads the persisted replies and does not duplicate them.
            restarted = AgencyState(SQLiteAgencyRepository(db_path))
            await restarted.initialize()
            self.assertEqual(await restarted.gmail_reply_count(), 1)
            self.assertEqual((await restarted.list_gmail_replies())[0].subject, "Re: Proposal")

            # Errors never disclose credentials and leave a safe status message.
            def fail(*_args, **_kwargs):
                raise RuntimeError(
                    "token super-secret-refresh-value / super-secret-client-value rejected"
                )

            with patch("agency.gmail_monitor.gmail_configured", return_value=True), \
                 patch("agency.gmail_monitor.fetch_recent_replies", side_effect=fail):
                failed = await monitor.poll_once()
            self.assertFalse(failed.polled)
            self.assertNotIn("super-secret", failed.reason or "")
            self.assertNotIn("super-secret", failed.status.last_error or "")
            self.assertIn("REDACTED", failed.reason or "")

    async def test_api_exposes_status_replies_and_poll_without_sending(self) -> None:
        state = AgencyState(InMemoryAgencyRepository())
        monitor = GmailMonitor()
        settings = _settings()
        await monitor.start(state, settings)
        with patch.object(api, "state", state), patch.object(api, "gmail_monitor", monitor):
            status = await api.get_gmail_status()
            self.assertIsInstance(status, GmailStatus)
            self.assertFalse(status.enabled)
            self.assertEqual(await api.get_gmail_replies(limit=10), [])
            result = await api.poll_gmail()
            self.assertFalse(result.polled)
            self.assertEqual(result.new_messages, 0)


if __name__ == "__main__":
    unittest.main()

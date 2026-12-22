"""Read-only Gmail reply monitoring for Pam.

Disabled by default. No send, draft, delete, or modify calls exist in this
module: it only exchanges a refresh token, lists inbox message IDs, and reads
message metadata for new replies. Credentials come from `.env` / settings and
are never logged.
"""

import asyncio
import json
import logging
from contextlib import suppress
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from agency.config import Settings
from agency.contracts import GmailPollResult, GmailReply, GmailStatus
from agency.events import safe_event_value
from agency.state import AgencyState

logger = logging.getLogger(__name__)

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
_MAX_GMAIL_RESPONSE_BYTES = 2 * 1024 * 1024
_READ_ONLY_NOTE = (
    "Read-only Gmail monitoring (gmail.readonly). No emails are sent, drafted, "
    "deleted, or marked read."
)


def gmail_configured(settings: Settings) -> bool:
    return bool(
        settings.gmail_client_id
        and settings.gmail_client_secret
        and settings.gmail_refresh_token
    )


def _read_json(request: Request, timeout: float) -> dict:
    with urlopen(request, timeout=timeout) as response:
        body = response.read(_MAX_GMAIL_RESPONSE_BYTES + 1)
    if len(body) > _MAX_GMAIL_RESPONSE_BYTES:
        raise ValueError("Gmail response exceeded size limit")
    decoded = json.loads(body.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("Gmail returned an unexpected response shape")
    return decoded


def _gmail_post_form(url: str, fields: dict[str, str], timeout: float) -> dict:
    request = Request(
        url,
        data=urlencode(fields).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    return _read_json(request, timeout)


def _gmail_get_json(url: str, access_token: str, timeout: float) -> dict:
    request = Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    return _read_json(request, timeout)


def _safe_gmail_error(exc: Exception, settings: Settings | None) -> str:
    status = exc.code if isinstance(exc, HTTPError) else None
    if status is not None:
        message = f"Gmail API request failed (HTTP {status})"
    elif isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        message = "Gmail API request timed out"
    elif isinstance(exc, URLError):
        message = "Gmail API network error"
    else:
        message = str(exc) or type(exc).__name__
    message = str(safe_event_value(message))[:500]
    if settings is not None:
        for secret in (
            settings.gmail_client_secret,
            settings.gmail_refresh_token,
        ):
            if secret:
                message = message.replace(secret, "[REDACTED]")
    return message


def fetch_recent_replies(settings: Settings, timeout: float = 30.0) -> list[GmailReply]:
    """Fetch recent inbox message metadata using read-only Gmail endpoints."""
    if not gmail_configured(settings):
        raise ValueError("Gmail credentials are incomplete")
    token = _gmail_post_form(_GOOGLE_TOKEN_URL, {
        "client_id": settings.gmail_client_id or "",
        "client_secret": settings.gmail_client_secret or "",
        "refresh_token": settings.gmail_refresh_token or "",
        "grant_type": "refresh_token",
    }, timeout)
    access_token = token.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise ValueError("Gmail token response did not include an access token")
    scope = token.get("scope")
    if isinstance(scope, str) and scope:
        granted = scope.split()
        if not any(
            part == "https://www.googleapis.com/auth/gmail.readonly"
            or part.endswith("/gmail.readonly")
            for part in granted
        ):
            # The agency never calls write endpoints, but refuse to run if the
            # supplied refresh token was not granted the read-only scope.
            raise ValueError("Gmail refresh token does not include the gmail.readonly scope")

    list_query = urlencode({
        "maxResults": settings.gmail_max_messages,
        "q": f"in:inbox newer_than:{settings.gmail_lookback_days}d",
    })
    listing = _gmail_get_json(
        f"{_GMAIL_API_BASE}/messages?{list_query}", access_token, timeout
    )
    message_ids = []
    for item in listing.get("messages", []) or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
            message_ids.append(item["id"])
        if len(message_ids) >= settings.gmail_max_messages:
            break

    replies: list[GmailReply] = []
    for message_id in message_ids:
        metadata_query = urlencode([
            ("format", "metadata"),
            ("metadataHeaders", "From"),
            ("metadataHeaders", "To"),
            ("metadataHeaders", "Subject"),
            ("metadataHeaders", "Date"),
        ])
        message = _gmail_get_json(
            f"{_GMAIL_API_BASE}/messages/{message_id}?{metadata_query}",
            access_token, timeout,
        )
        headers = {}
        payload = message.get("payload")
        if isinstance(payload, dict):
            for header in payload.get("headers", []) or []:
                if isinstance(header, dict) and isinstance(header.get("name"), str):
                    headers[header["name"].lower()] = str(header.get("value") or "")
        received_at = None
        internal_date = message.get("internalDate")
        if internal_date is not None:
            try:
                received_at = datetime.fromtimestamp(
                    int(str(internal_date)) / 1000, tz=timezone.utc
                )
            except (TypeError, ValueError, OverflowError, OSError):
                received_at = None
        replies.append(GmailReply(
            message_id=str(message.get("id") or message_id),
            thread_id=str(message.get("threadId")) if message.get("threadId") else None,
            sender=headers.get("from", "")[:500],
            recipients=headers.get("to", "")[:500],
            subject=headers.get("subject", "")[:500],
            snippet=str(message.get("snippet") or "")[:1000],
            received_at=received_at,
        ))
    replies.sort(
        key=lambda item: item.received_at or item.discovered_at, reverse=True
    )
    return replies


class GmailMonitor:
    """Owns the optional background polling task and exposes its status."""

    def __init__(self) -> None:
        self._state: AgencyState | None = None
        self._settings: Settings | None = None
        self._task: asyncio.Task | None = None
        self._last_check_at: datetime | None = None
        self._last_error: str | None = None
        self._new_messages_last_poll = 0
        self._stored_messages = 0

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _build_status(self) -> GmailStatus:
        settings = self._settings
        enabled = bool(settings and settings.gmail_monitor_enabled)
        configured = bool(settings and gmail_configured(settings))
        error = self._last_error
        if enabled and not configured and not error:
            error = "Gmail monitoring is enabled but credentials are incomplete."
        return GmailStatus(
            enabled=enabled,
            configured=configured,
            running=self.running,
            read_only=True,
            user_email=settings.gmail_user_email if settings else None,
            poll_seconds=settings.gmail_poll_seconds if settings else 60,
            lookback_days=settings.gmail_lookback_days if settings else 3,
            last_check_at=self._last_check_at,
            last_error=error,
            new_messages_last_poll=self._new_messages_last_poll,
            stored_messages=self._stored_messages,
            note=_READ_ONLY_NOTE,
        )

    async def status(self) -> GmailStatus:
        if self._state is not None:
            self._stored_messages = await self._state.gmail_reply_count()
        return self._build_status()

    async def start(self, state: AgencyState, settings: Settings) -> GmailStatus:
        await self.stop()
        self._state = state
        self._settings = settings
        self._last_check_at = None
        self._last_error = None
        self._new_messages_last_poll = 0
        self._stored_messages = await state.gmail_reply_count()
        if not settings.gmail_monitor_enabled:
            return self._build_status()
        if not gmail_configured(settings):
            self._last_error = (
                "Gmail monitoring is enabled but GMAIL_CLIENT_ID, "
                "GMAIL_CLIENT_SECRET, or GMAIL_REFRESH_TOKEN is missing."
            )
            logger.warning("Gmail monitoring not started; credentials are incomplete")
            return self._build_status()
        self._task = asyncio.create_task(self._run_loop())
        return self._build_status()

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _run_loop(self) -> None:
        while True:
            await self.poll_once()
            settings = self._settings
            interval = settings.gmail_poll_seconds if settings else 60
            await asyncio.sleep(interval)

    async def poll_once(self) -> GmailPollResult:
        settings = self._settings
        state = self._state
        if settings is None or state is None:
            return GmailPollResult(
                polled=False, reason="Gmail monitor is not initialized.",
                status=self._build_status(),
            )
        if not settings.gmail_monitor_enabled:
            return GmailPollResult(
                polled=False, reason="Gmail monitoring is disabled.",
                status=await self.status(),
            )
        if not gmail_configured(settings):
            self._last_error = "Gmail credentials are incomplete."
            return GmailPollResult(
                polled=False, reason=self._last_error, status=await self.status(),
            )
        self._last_check_at = datetime.now(timezone.utc)
        try:
            replies = await asyncio.to_thread(
                fetch_recent_replies, settings, min(settings.provider_timeout_seconds, 30.0)
            )
            created = 0
            for reply in replies:
                _stored, is_new = await state.record_gmail_reply(reply)
                if is_new:
                    created += 1
            self._new_messages_last_poll = created
            self._last_error = None
            self._stored_messages = await state.gmail_reply_count()
            logger.info(
                "Gmail read-only check completed",
                extra={"new_messages": created, "checked_messages": len(replies)},
            )
            return GmailPollResult(
                polled=True, new_messages=created, status=await self.status(),
            )
        except Exception as exc:
            self._new_messages_last_poll = 0
            self._last_error = _safe_gmail_error(exc, settings)
            self._stored_messages = await state.gmail_reply_count()
            logger.warning(
                "Gmail read-only check failed",
                extra={"error": self._last_error, "error_type": type(exc).__name__},
            )
            return GmailPollResult(
                polled=False, new_messages=0, reason=self._last_error,
                status=await self.status(),
            )


gmail_monitor = GmailMonitor()

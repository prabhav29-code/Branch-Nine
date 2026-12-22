# Changes

This project was updated in place (not rebuilt). The original `agency-upload.zip` contained every required source/config/test file, so no required project files were missing. All original model assignments were preserved, including `CEO_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free`.

## Changed files and why

### Configuration and CLI
- `.env.example` — added commented placeholders for the optional direct NVIDIA fallback (`NVIDIA_API_KEY`, `NVIDIA_BASE_URL`, `NVIDIA_MODEL`) and the optional read-only Gmail monitor (`GMAIL_MONITOR_ENABLED`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `GMAIL_USER_EMAIL`, `GMAIL_POLL_SECONDS`, `GMAIL_LOOKBACK_DAYS`, `GMAIL_MAX_MESSAGES`). All original `*_MODEL` assignments are unchanged and no secret values are present.
- `src/agency/config.py` — loads/validates NVIDIA and Gmail settings from `.env`/environment; falls back to `.env.example` when `.env` is absent so the app can boot in a degraded no-key mode; retains `CEO_MODEL` and all other model assignments.
- `src/agency/cli.py` — added the missing `if __name__ == "__main__": main()` guard so the documented `python -m agency.cli serve` and `python -m agency.cli check-config` commands actually work; startup does not require `OPENROUTER_API_KEY` and prints a degraded-mode notice when it is missing.

### Workflow, approval, notifications, and persistence
- `src/agency/contracts.py` — added approval status/fields and approve/reject/deliver request models; added `Notification` contracts/event types; added Creed Q&A models and read-only Gmail reply/status/poll models.
- `src/agency/state.py` — added human approval lifecycle (`request_delivery_approval`, `approve_workflow`, `reject_workflow`, `deliver_workflow`, `list_pending_approvals`); delivery is refused unless explicitly approved by a human. Added persisted in-app notification operations, Gmail reply ingestion (which notifies Pam/operator), and related events.
- `src/agency/persistence.py` — automatic additive SQLite migration (`SCHEMA_VERSION = 3`) that backs up an existing database to `data/backups/agency-pre-migration-*.sqlite3` before adding the `notifications` and `gmail_replies` tables; replaced connection context-manager usage with `closing(...)` to fix Windows file-handle leaks; added repository methods for notifications and Gmail replies.
- `src/agency/orchestration.py` — removed duplicated QA log calls; requested human approval when a non-greeting workflow completes; extended specialist-route correction so customer/prospect/lead/market discovery is routed to Dwight (research) while writing tasks still go to content.
- `src/agency/agents/research.py` — Dwight now handles customer/prospect/market discovery and qualification with cited public sources, explicit limitations, and a ban on inventing contacts or searches.
- `src/agency/agents/planner.py` — planner is instructed to route market research and customer/prospect discovery to research.
- `src/agency/agents/ceo.py` — CEO routing instructions state that customer/prospect/market discovery belongs to research (Dwight).

### Provider fallback
- `src/agency/providers.py` — implemented the three-hop fallback chain: OpenRouter → OmniRoute (only when configured) → NVIDIA’s own OpenAI-compatible API (`NVIDIA_BASE_URL`, `NVIDIA_MODEL`). NVIDIA is used for eligible transient/transport failures and HTTP 402; tool-dependent roles (`research`, `builder`, `data`) reject unverifiable tool evidence from chat-only fallbacks instead of fabricating results; credential values are redacted from recorded errors/attempts.
- `src/agency/api.py` — added `POST /creed/ask`, `GET /gmail/status`, `GET /gmail/replies`, and `POST /gmail/poll`; starts/stops the optional Gmail monitor in the FastAPI lifespan; retains all existing routes and SSE stream.
- `src/agency/monitoring.py` — added deterministic Creed Q&A that answers only from persisted tasks/workflows/agents/events/notifications/Gmail replies, includes evidence and record counts, and explicitly says when nothing matches; kept the existing monitor report.

### Creed and Gmail additions
- `src/agency/gmail_monitor.py` (new) — optional background read-only Gmail monitor for Pam. Disabled by default; requires `GMAIL_MONITOR_ENABLED=true` plus client ID/secret/refresh token; exchanges a refresh token, checks for the `gmail.readonly` scope, and only calls Gmail `messages.list`/`messages.get` with metadata format. There are no send/draft/delete/modify calls. New messages are persisted once and create in-app notifications/events for Pam. Credentials are never logged and are redacted from errors.

### Frontend (`/office`)
- `frontend/index.html` — added the Human approval, Notifications, Ask Creed, and Pam Gmail monitor panels; added an inline favicon to avoid the browser’s `/favicon.ico` 404.
- `frontend/js/agents.js` — Dwight’s displayed role now reads “Research & customer discovery”.
- `frontend/js/api.js` — snapshot now also loads notifications, approvals, Gmail status, and Gmail replies; added approve/reject/deliver, mark-read, Creed question, and Gmail poll calls.
- `frontend/js/events.js` — subscribes to the new approval, delivery, notification, and Gmail SSE event types.
- `frontend/js/store.js` — added notification/approval/Gmail/Creed fields to the initial store.
- `frontend/js/main.js` — wires the new panels and actions, including human approval/release, marking notifications read, asking Creed, and triggering a read-only Gmail check. The approval panel uses the full workflow list so approved items awaiting customer release stay visible.
- `frontend/js/panels.js` — added escaped renderers for approval cards, notifications, Creed threads with evidence, and Gmail status/replies; fixed earlier mojibake characters (`·`, `→`) in existing text.
- `frontend/styles.css` — added styles for the new panels, responsive layout rules, and mobile tap-target sizing.

### Tests
- `tests/frontend.test.mjs` (changed) — added tests for approval/notification/Creed/Gmail rendering, API wiring, event subscriptions, `/office` markup, snapshot loading, and Dwight’s discovery role.
- `tests/test_approval.py` (new) — human approval gate, delivery blocking, rejection, persistence, and API enforcement.
- `tests/test_notifications.py` (new) — in-app notifications, mark-read, persistence across restart, and legacy DB backup before additive migration.
- `tests/test_nvidia_fallback.py` (new) — NVIDIA third-hop fallback, 402 handling, key redaction, and refusal to fake tool evidence.
- `tests/test_workflow_repair.py` (new) — offline proof of CEO → planner → specialist → QA rejection → CEO repair → QA retry/pass → monitor → final result.
- `tests/test_customer_discovery.py` (new) — Dwight customer-discovery instructions and planner role-correction routing.
- `tests/test_creed.py` (new) — Creed answers from persisted tasks/workflows/approvals/notifications/Gmail replies, no invented answers, restart persistence, and API validation.
- `tests/test_gmail_monitor.py` (new) — default-off/credentials-missing behavior, mocked read-only Gmail API calls and scope check, deduplicated persistence, Pam notifications, secret redaction, and API routes.
- `tests/test_cli.py` (new) — verifies `python -m agency.cli check-config` runs and succeeds.
- `tests/test_config_template.py` (new) — verifies `.env.example` preserves model assignments, has new placeholders with no secrets, and validates Gmail bounds.

### Documentation and data
- `CHANGES.md` (new) — this change log.
- `SETUP.md` (new) — beginner Windows/PowerShell setup, launch, test, approval, NVIDIA, and Gmail instructions.
- `data/agency.sqlite3` — automatically migrated when the updated app first started: backup created at `data/backups/agency-pre-migration-20261222T070222311098Z.sqlite3`; existing row counts were preserved (27 tasks, 9 agents, 11 workflows, 179 events) and empty `notifications`/`gmail_replies` tables were added. The migrated database is included in the delivered zip; the backup, WAL/SHM sidecars, and temporary files are not.

## Packaging notes

- Delivered zip excludes: `.env` (contains a real OpenRouter key), `.venv`/`.venv-win`, `__pycache__`, `*.pyc`, `.pytest_cache`, `github-upload` (stale nested copy with old `.git`), `agency-upload.zip`, stale `test-results.txt`, `data/backups`, and SQLite `-wal`/`-shm` sidecars.
- Generated `src/multi_agent_agency.egg-info/` metadata from the original zip is not shipped; it is regenerated by `pip install -e .`.
- `data/agency.sqlite3` is included in its migrated, checkpointed state so existing data is preserved.

## Live testing notes

- Verified live (no external API calls): local server boot, `/health`, `/office/`, frontend/backend snapshot and SSE connection, migration backup/data preservation, read-only Gmail disabled status/poll behavior, Creed endpoint, and a full human approval → release flow through the actual `/office` UI and API using a temporary seeded database.
- Verified clean extraction of the delivered zip in a fresh directory: all 89 Python tests and 28 Node tests passed, `pip install -e .` succeeded in a brand-new `.venv-win`, and the app booted from the clean extract (without `.env`) with `/health`, `/office/`, model mapping, tasks, agents, and Creed all responding.
- Not tested live: real OpenRouter, OmniRoute, or NVIDIA API calls; real Gmail OAuth/refresh-token exchange or Gmail API access; live voice transcription/speech. Those paths are covered by mocked/offline tests only. No email is sent to customers by this project: “deliver” records the approved release in the agency database; wiring an actual customer email/portal transport is out of scope.
- A full CEO/planner/specialist/QA/repair workflow with real models was not run live to avoid using API credits; it is proven by the offline orchestration test.

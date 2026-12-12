# Multi-Agent AI Agency

Python backend skeleton for a modular agency whose agents use OpenRouter. Each
agent has its own model setting, while sharing the API key loaded from `.env`.
Model IDs are configurable per role through environment settings.

## Windows setup and startup

Use Windows CPython 3.12 for `.venv-win`; the MSYS Python distribution is not a
compatible base interpreter for this environment. The current workspace has a
verified `.venv-win` using Python 3.12.10. Run its interpreter directly from
PowerShell:

```powershell
.venv-win\Scripts\python.exe --version
.venv-win\Scripts\python.exe -m pip install -e .
.venv-win\Scripts\python.exe -m agency.cli check-config
.venv-win\Scripts\python.exe -m agency.cli serve
```

Keep the existing local `.env` if it is already configured. Only when no local
`.env` exists, create it from the template, then set the OpenRouter key and
approved model variables locally:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Open `http://127.0.0.1:8000/office/` on the laptop. The backend command is the
installed `agency serve` entry point; `agency check-config` validates required
models without requiring a key for configuration-only use.

The backend owns durable task, workflow, agent lifecycle, result, and event state.
Open the live pixel-art office at `/office/` after starting the API.
SQLite is the default local store at `data/agency.sqlite3`; set
`AGENCY_STATE_DB_PATH` in the process environment or `.env` to change the path.
The repository boundary in `agency.persistence` lets a PostgreSQL adapter replace
SQLite without changing orchestration. Workflow memory remains behind its
separate repository abstraction.

State and office-ready event contracts are defined by `AgencyOverview`,
`WorkflowState`, `AgentState`, `Task`, and `AgencyEvent`. Agent states include
idle, queued, working, waiting, completed, failed, and retrying. The API exposes
`/agency`, `/monitor`, `/agents`, `/tasks`, `/tasks/active`, `/workflows`,
`/tasks/{task_id}/result`, `/events`, per-agent activity, and `/events/stream`
(SSE). Agent records include a semantic location, current task/work, progress,
workflow ID, and latest event ID/type. Planned tasks include workflow step
position and dependency IDs. Clients can fetch
recent durable event history over HTTP, then consume live updates over SSE.
Events are persisted before they are published. Slow SSE clients receive a
bounded latest-event queue and can recover missed items through `/events`.

`/monitor` derives activity directly from structured state; it does not call a
model for routine status reporting. Independent specialist steps execute in
parallel, while dependency steps wait until their prerequisite results are
recorded. Only one task for a named agent runs at a time because agent status
represents one current assignment per role. The office is a same-origin canvas
frontend with original programmatically drawn sprites; it does not download
external artwork or fonts. Both laptop and phone clients use the same API,
SQLite state, and SSE stream. A phone can open the laptop's `/office/` page on
the same network when the server is started with a LAN bind address, for example
`agency serve --host 0.0.0.0`. For phone microphone access, use a trusted HTTPS
certificate; browsers generally restrict microphone access on insecure LAN
origins. Uvicorn can be started with `--ssl-certfile` and `--ssl-keyfile` CLI
options for a provided certificate. The default `.env` host remains loopback.

Michael's chat and voice transcripts both create ordinary `/tasks` workflows.
The task source and request text are persisted, so the conversation is
reconstructed from SQLite-backed workflow and task records after a page refresh.
Voice capture uses `POST /voice/transcriptions` and the configured
`VOICE_TEXT_MODEL`; speech playback uses `POST /voice/speech` and the configured
Voice agent model. Both requests pass through the centralized OpenRouter
provider. Microphone permission, transcription, and speech playback are
optional; typed chat and the office remain available if any voice step fails.

## Optional live OpenRouter check

Normal tests use mocked execution and never contact OpenRouter. For a manual
smoke call, provide `OPENROUTER_API_KEY` and the configured `CEO_MODEL` through
`.env` or process environment, then explicitly opt in:

```powershell
$env:AGENCY_RUN_OPENROUTER_INTEGRATION = "1"
.venv-win\Scripts\python.exe scripts\openrouter_smoke.py
```

The smoke script exits without sending a request unless the opt-in variable is
set to `1`.

Agency tasks, workflows, agent state, and events survive application restarts.
The current worker execution remains in-process: persisted active tasks are
visible after restart but are not automatically resumed. Workflow memory is
currently process-local and remains bounded by the existing context builder.

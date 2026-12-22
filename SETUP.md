# Setup Guide (Windows / PowerShell)

This guide assumes you extracted the project zip to a folder, for example:

```powershell
cd "$HOME\Downloads\multi-model-agency"
```

You never need to paste API keys into this chat or commit them. Keys go only in your local `.env` file, which is not included in the delivered zip.

## 1. What you need

- Windows 10 or 11 with PowerShell.
- Python 3.11 or newer (the tested environment uses Python 3.12).
- Optional: Node.js 18+ if you want to run the frontend JavaScript tests. The backend and `/office` UI do not need Node.js at runtime.

Check your versions:

```powershell
python --version
node --version
```

If `python --version` does not work, try `py --version` and use `py` instead of `python` in the commands below.

## 2. Create/activate the virtual environment (`.venv-win`)

If you already have the `.venv-win` folder from before, you can skip to step 3. Otherwise, the recommended Windows command is:

```powershell
py -3.12 -m venv .venv-win
```

If `py` is not available, use `python -m venv .venv-win` instead. Then confirm the Windows virtual-environment executable exists:

```powershell
Test-Path .\.venv-win\Scripts\python.exe
```

This should print `True`. If it prints `False` and you see a `bin` folder instead of `Scripts` inside `.venv-win`, your `python` command is likely an MSYS/Git Python rather than the standard Windows Python. Delete `.venv-win` (`Remove-Item -Recurse -Force .venv-win`) and create it with `py -3.12 -m venv .venv-win`, or use the full path to your python.org Python executable.

Activate it for this PowerShell window:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv-win\Scripts\Activate.ps1
```

If activation is blocked or you prefer not to activate it, the commands in this guide also work by calling the Python executable directly:

```powershell
.\.venv-win\Scripts\python.exe --version
```

## 3. Install the project

With the virtual environment activated (or using `.venv-win\Scripts\python.exe -m pip` if not activated):

```powershell
python -m pip install --upgrade pip
python -m pip install -e .
```

## 4. Create your `.env` file

Copy the template:

```powershell
Copy-Item .env.example .env
notepad .env
```

At minimum, set your OpenRouter key:

```dotenv
OPENROUTER_API_KEY=PASTE_YOUR_OPENROUTER_KEY_HERE
```

Keep the existing model assignments as they are, in particular Michael's model:

```dotenv
CEO_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free
```

Save and close Notepad. Never share `.env` or send its contents to anyone.

### Optional: OmniRoute gateway (second fallback hop)

If you already run a local OmniRoute gateway, fill in:

```dotenv
OMNIROUTE_BASE_URL=http://127.0.0.1:YOUR_PORT
OMNIROUTE_API_KEY=PASTE_YOUR_OMNIROUTE_KEY_HERE
```

Leave `OMNIROUTE_BASE_URL` blank if you do not use OmniRoute. OpenRouter is always tried first.

### Optional: NVIDIA direct Nemotron fallback (third fallback hop)

The fallback order is:

1. OpenRouter (primary)
2. OmniRoute (only if configured)
3. NVIDIA's own API, using Nemotron (only if `NVIDIA_API_KEY` is set)

To enable the third hop, get an API key from NVIDIA (build.nvidia.com) and set:

```dotenv
NVIDIA_API_KEY=PASTE_YOUR_NVIDIA_KEY_HERE
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
NVIDIA_MODEL=nvidia/nemotron-3-ultra-550b-a55b
```

Notes:

- The NVIDIA direct API model name does not use the OpenRouter `:free` suffix. Michael's primary OpenRouter assignment stays `CEO_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free`.
- Leave `NVIDIA_API_KEY` blank to disable this fallback.
- NVIDIA is a chat-only fallback. Tool-dependent roles (Dwight/research, Ryan/builder, Oscar/data) will return a clear error instead of pretending a web search or hosted shell ran when they are served by a chat-only fallback.

### Optional: Pam read-only Gmail reply monitor (off by default)

The Gmail monitor is **off** until you both enable it and supply credentials. It is strictly read-only: it never sends, drafts, deletes, or marks emails as read. It only lists recent inbox messages and reads metadata (`From`, `To`, `Subject`, `Date`, snippet) for new messages, storing them and creating in-app notifications for Pam.

1. Go to <https://console.cloud.google.com/> and create or select a project.
2. Enable the **Gmail API**: **APIs & Services → Library → Gmail API → Enable**.
3. Configure the OAuth consent screen (**APIs & Services → OAuth consent screen**):
   - Choose **External** (or **Internal** if you use a Google Workspace organization).
   - Add your Gmail address as a **Test user** while the app is in Testing mode.
   - Add the scope `https://www.googleapis.com/auth/gmail.readonly`.
4. Create credentials: **APIs & Services → Credentials → Create credentials → OAuth client ID**.
   - Application type: **Web application**.
   - Under **Authorized redirect URIs**, add: `https://developers.google.com/oauthplayground`
   - Copy the **Client ID** and **Client secret**.
5. Get a refresh token using Google's OAuth 2.0 Playground:
   - Open <https://developers.google.com/oauthplayground/>.
   - Click the **gear icon** (top right), tick **Use your own OAuth credentials**, and paste your Client ID and Client secret. Close the settings panel.
   - In **Step 1**, enter this scope: `https://www.googleapis.com/auth/gmail.readonly`
   - Click **Authorize APIs**, sign in with the Gmail account you want Pam to monitor, and allow read-only access.
   - In **Step 2**, click **Exchange authorization code for tokens**.
   - Copy the **Refresh token** shown in the response.
6. Put the values in `.env`:

```dotenv
GMAIL_MONITOR_ENABLED=true
GMAIL_CLIENT_ID=PASTE_YOUR_CLIENT_ID_HERE
GMAIL_CLIENT_SECRET=PASTE_YOUR_CLIENT_SECRET_HERE
GMAIL_REFRESH_TOKEN=PASTE_YOUR_REFRESH_TOKEN_HERE
GMAIL_USER_EMAIL=your.mailbox@gmail.com
GMAIL_POLL_SECONDS=60
GMAIL_LOOKBACK_DAYS=3
GMAIL_MAX_MESSAGES=20
```

7. Restart the app (see step 6). In `/office`, the **Pam · Gmail monitor** panel should show **Monitoring**. You can also click **Check now**.

Notes:

- `GMAIL_POLL_SECONDS` must be between 15 and 3600; `GMAIL_LOOKBACK_DAYS` between 1 and 30; `GMAIL_MAX_MESSAGES` between 1 and 100.
- If the refresh token was not granted the `gmail.readonly` scope, the check is refused safely and the panel shows the error without exposing credentials.
- If the app is in Testing mode, Google may expire refresh tokens after about 7 days; re-authorize to get a new refresh token if that happens.
- To stop monitoring, set `GMAIL_MONITOR_ENABLED=false` (or blank out the credentials) and restart. You can also leave the flag `false` and change nothing else.

## 5. Verify configuration and run the tests

From the project folder:

```powershell
.\.venv-win\Scripts\python.exe -m agency.cli check-config
```

Expected output:

```text
Model configuration is valid. API key was not required or read.
```

Run the Python tests:

```powershell
.\.venv-win\Scripts\python.exe -m unittest discover -s tests
```

Expected final lines:

```text
Ran 89 tests in ...s

OK
```

Some test names deliberately exercise failure paths and print lines such as `Model execution failed`; that is expected. Windows PowerShell sometimes paints Python's test progress on stderr in red or reports a `NativeCommandError`; what matters is the final `OK` and that the command ends normally. If you want to double-check the exit code:

```powershell
.\.venv-win\Scripts\python.exe -m unittest discover -s tests
Write-Output "Python tests exit code: $LASTEXITCODE"
```

Run the frontend tests (needs Node.js):

```powershell
node --test tests/frontend.test.mjs
```

Expected summary includes:

```text
ℹ tests 28
ℹ pass 28
ℹ fail 0
```

## 6. Start the app and open the office

```powershell
.\.venv-win\Scripts\python.exe -m agency.cli serve
```

(The installed shortcut `agency serve` also works when the virtual environment is activated.)

Leave that PowerShell window open while using the app. Then open your browser to:

```text
http://127.0.0.1:8000/office/
```

Useful checks:

- `http://127.0.0.1:8000/health` should return `{"status":"ok"}`.
- `http://127.0.0.1:8000/office/` shows the live office; the top bar should say **Live · agency connected**.
- If you changed `AGENCY_API_PORT` in `.env`, use that port in the URLs above.

To stop the server, click the PowerShell window and press `Ctrl+C`.

### First-start database migration (your existing data)

The project stores state in `data/agency.sqlite3`. On first start with this updated version, the database is migrated automatically **after** a backup is written to:

```text
data\backups\agency-pre-migration-<timestamp>.sqlite3
```

The migration is additive (it adds `notifications` and `gmail_replies` tables) and preserves existing tasks/agents/workflows/events. The existing database in this delivery was migrated successfully with row counts preserved. Do not delete the backup until you have confirmed everything looks right.

If you ever need to roll back: stop the server, copy the backup file back to `data\agency.sqlite3`, and delete `data\agency.sqlite3-wal` and `data\agency.sqlite3-shm` first if they exist.

## 7. Using the new `/office` features

- **Human approval:** When a non-greeting workflow finishes, it is marked **Awaiting approval** and nothing is released to a customer yet. In the **Human approval** panel, enter/confirm the Reviewer name, then click **Approve** or **Reject**. After approval, type the customer name in **Customer (for release)** and click **Release to customer**. Rejected or unapproved items cannot be released. Release is recorded in the agency database only; this project does not send customer emails.
- **Notifications:** In-app alerts appear in the **Notifications** panel for workflow completion, approval requests/decisions, deliveries, provider fallbacks, and new Gmail replies. Mark items read individually or with **Mark all read**. No notification emails are sent.
- **Ask Creed:** Type a question such as `What failed?`, `What is waiting for approval?`, or `What was delivered to customers?`. Creed answers from real persisted records and shows evidence/counts; it will say when nothing matches rather than inventing an answer.
- **Pam · Gmail monitor:** Shows off/monitoring status, stored replies, and a **Check now** button when enabled. No emails are sent.
- **Dwight:** Research now covers external research plus customer/prospect discovery and qualification, with cited public sources and no invented contact details.

## 8. Troubleshooting

- **`python` is not recognized:** install Python 3.11+ from python.org and tick “Add python.exe to PATH”, or use `py -3.12` instead of `python`.
- **`.venv-win` has `bin` instead of `Scripts`, or `Scripts\python.exe` is missing:** the `python` command probably points to an MSYS/Git/MSYS2 Python. Delete `.venv-win` and create it with `py -3.12 -m venv .venv-win` (or the python.org `python.exe`), then verify `Test-Path .\.venv-win\Scripts\python.exe` prints `True`.
- **Activate.ps1 cannot be loaded:** run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in the same window, then run `.\.venv-win\Scripts\Activate.ps1`. Or skip activation and call `.\.venv-win\Scripts\python.exe` directly.
- **`OPENROUTER_API_KEY is not set; the office will start in degraded mode.`** The UI and local records still load, but submitting a task to the AI models will fail until you add the key to `.env` and restart.
- **Port 8000 already in use:** change `AGENCY_API_PORT=8001` in `.env` and restart, then open `http://127.0.0.1:8001/office/`.
- **`python -m agency.cli` appears to do nothing:** make sure you are using this updated project (the CLI entry point guard was fixed in this update) and that you run from the project root with `.venv-win\Scripts\python.exe`.
- **Gmail panel says credentials missing / incomplete:** set `GMAIL_MONITOR_ENABLED=true`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, and `GMAIL_REFRESH_TOKEN` in `.env`, then restart. The server must be restarted to pick up `.env` changes.
- **Gmail panel reports an HTTP error:** confirm the Gmail API is enabled, the OAuth client ID/secret match the client used to create the refresh token, the mailbox is added as a test user if the app is in Testing mode, and the token has the `gmail.readonly` scope.
- **NVIDIA fallback never runs:** confirm `NVIDIA_API_KEY` is set and non-empty in `.env` and restart. Check `NVIDIA_BASE_URL`/`NVIDIA_MODEL` values; leave them at their examples if unsure.
- **Tests look noisy/red but end with `OK`:** that is expected on Windows PowerShell because of test names that exercise failures and Python stderr progress output. The final `OK` line and exit code 0 mean all tests passed.

## 9. What was not tested live

- Real OpenRouter, OmniRoute, or NVIDIA API calls (no credits/keys were used for live model calls).
- Real Gmail OAuth and Gmail API access (tested with mocked HTTP responses only).
- Real voice transcription/speech.
- A real-model end-to-end workflow run (the CEO → planner → specialist → QA → repair → final workflow is proven with an offline mocked executor).

All of the above code paths have automated offline/mocked tests. The local app boot, database migration, `/office` connection, approval/release flow, Creed endpoint, notifications, and Gmail-off behavior were verified live locally.

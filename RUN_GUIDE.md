# GitPilot — Run Guide (beginner friendly)

You will run **three things**, each in its **own terminal window**:

| # | What | Terminal | Port |
|---|------|----------|------|
| 1 | PostgreSQL + pgvector (database) | **Terminal A** (Docker) | 5432 |
| 2 | FastAPI backend | **Terminal B** (inside `backend/`) | 8000 |
| 3 | Next.js frontend | **Terminal C** (inside `frontend/`) | 3000 |

Commands are given for **macOS/Linux** (bash/zsh) and **Windows PowerShell**. Where nothing is
marked, the command is the same on both.

---

## 1. Install the required software

| Software | Version | Check it with |
|---|---|---|
| Python | 3.11 or newer (3.12 tested) | `python3 --version` (macOS/Linux) · `python --version` (Windows) |
| Node.js (includes npm) | 20 or newer (22 tested) | `node --version` |
| Docker Desktop (or Docker Engine + Compose) | any recent | `docker --version` and `docker compose version` |
| Git (optional) | any | `git --version` |

Download: <https://www.python.org/downloads/> · <https://nodejs.org/> · <https://www.docker.com/products/docker-desktop/>

> Windows: during Python setup tick **"Add python.exe to PATH"**.
> No Docker? You can install PostgreSQL 16 + the pgvector extension yourself (see
> [Common errors](#17-common-errors-and-solutions)) — but Docker is much easier.

## 2. Extract the ZIP

Unzip `GitPilot-Python-Complete.zip`. You get a folder `GitPilot/` containing `frontend/`,
`backend/`, `docker-compose.yml`, this guide and `README.md`.

```bash
# macOS / Linux
unzip GitPilot-Python-Complete.zip && cd GitPilot
```
```powershell
# Windows PowerShell
Expand-Archive GitPilot-Python-Complete.zip -DestinationPath . ; cd GitPilot
```

## 3–4. Start PostgreSQL with pgvector (Docker Compose) — **Terminal A**

From the `GitPilot/` folder:

```bash
docker compose up -d db
docker compose ps        # STATUS should become "healthy" after ~10 seconds
```

This runs the official `pgvector/pgvector:pg16` image with a database `gitpilot`
(user `gitpilot`, password `gitpilot`) **and** a second database `gitpilot_test` for the tests.
The `vector` extension itself is enabled automatically by the database migration in step 11.
You can close Terminal A; the database keeps running. Stop it later with `docker compose down`
(add `-v` to also delete the data).

## 5–6. Create a Python virtual environment and install dependencies — **Terminal B**

```bash
# macOS / Linux
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
```powershell
# Windows PowerShell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
> PowerShell says *"running scripts is disabled"*? Run once:
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again.

Your prompt now starts with `(.venv)`. Keep using this same terminal for the backend.

## 7. Create the backend `.env`

```bash
# macOS / Linux (in backend/)
cp .env.example .env
```
```powershell
# Windows PowerShell (in backend\)
Copy-Item .env.example .env
```

Generate the two secrets and paste them into `.env`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
(on Windows use `python` for all of them)

* first output  → `SECRET_KEY=`
* second output → `TOKEN_ENCRYPTION_KEY=`

The app **refuses to start** while these are empty or placeholders — that is intentional.
Open `.env` in any text editor; steps 8–10 fill in the rest.

## 8–9. Create a GitHub OAuth application

1. Open <https://github.com/settings/developers> → **OAuth Apps** → **New OAuth App**.
2. Fill in:
   * **Application name:** `GitPilot (local)`
   * **Homepage URL:** `http://localhost:3000`
   * **Authorization callback URL:** `http://localhost:3000/login/oauth2/code/github`
     ← this exact value, port **3000** (the frontend), because the browser talks to the frontend and
     Next.js forwards `/login/*` to the backend. It must match `GITHUB_REDIRECT_URI` in `.env`.
3. Click **Register application**, then **Generate a new client secret**.
4. Put them in `backend/.env`:
   ```
   GITHUB_CLIENT_ID=<Client ID>
   GITHUB_CLIENT_SECRET=<the secret you just generated>
   ```
GitPilot asks GitHub for the scopes `repo` and `read:user` (needed to read private repositories).

## 10. Configure OpenAI

Create a key at <https://platform.openai.com/api-keys> and set in `backend/.env`:

```
OPENAI_API_KEY=sk-...
```
Models default to `gpt-5.4-mini` (chat) and `text-embedding-3-small` (embeddings). Change
`OPENAI_CHAT_MODEL` if your account does not have the chat model (for example `gpt-4o-mini`).
Indexing a repository calls the embeddings API and so **costs a small amount of money**.

## 11. Run the database migrations — **Terminal B**

```bash
alembic upgrade head
```
Expected: lines ending in `Running upgrade  -> 0001, Initial schema ...`. This creates all tables
and enables pgvector. (Safe to run again; it does nothing if already up to date.)

## 12. Start the FastAPI server — **Terminal B**

```bash
uvicorn app.main:app --reload --port 8000
```
Leave it running. Check: <http://localhost:8000/health> → `{"status":"UP"}`
(interactive API docs: <http://localhost:8000/docs>).

> Run the backend as a **single process** (no `--workers N`): indexing jobs live inside the process.

## 13–15. Configure and start the frontend — **Terminal C**

```bash
# macOS / Linux
cd frontend
cp .env.example .env.local
npm install
npm run dev
```
```powershell
# Windows PowerShell
cd frontend
Copy-Item .env.example .env.local
npm install
npm run dev
```
`.env.local` can stay as copied: `NEXT_PUBLIC_API_BASE_URL` empty (same-origin requests through
Next.js rewrites — required so the login cookie works) and the backend URL defaults to
`http://localhost:8000`. To point at another backend set `BACKEND_URL=...` in `.env.local`
(restart `npm run dev` after changing it; for `npm run build` set it *before* building).

> The frontend downloads the Geist font from Google Fonts at build/dev time, so it needs internet access.

Open **<http://localhost:3000>**.

## 16. Verify that everything works

1. Landing page loads → click **Connect with GitHub** → authorize → you land on the dashboard.
2. Reload the page → you are still signed in.
3. Your repositories appear. Click **Index this repository** on a **small** repo → the progress bar advances → status **READY**.
4. Open the repo's chat → ask *"How does authentication work?"* → the answer streams in token by token,
   with citations (file path + line range).
5. Reload → the conversation is still there.
6. Account menu → **Log out** → you are sent to the login page; going back to `/dashboard` redirects to login.

Run the automated backend tests any time (database from step 3 must be running):

```bash
cd backend && pip install -r requirements-dev.txt && python -m pytest tests -q
```

## 17. Common errors and solutions

| Symptom | Cause / fix |
|---|---|
| Backend exits with `secret_key … must be set to a real random value` | Fill `SECRET_KEY` and `TOKEN_ENCRYPTION_KEY` in `backend/.env` (step 7). |
| `Connection refused` / `could not connect` on port 5432 | Database not running: `docker compose up -d db`, wait until `docker compose ps` says *healthy*. |
| `extension "vector" is not available` | Your PostgreSQL has no pgvector. Use the Docker database from step 3, or install pgvector (`CREATE EXTENSION vector;` must work). |
| `password authentication failed` | `DATABASE_URL` user/password differ from the database's. Defaults: `gitpilot` / `gitpilot`. |
| Clicking *Connect with GitHub* shows JSON `503 … GitHub OAuth is not configured` | Set `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET`, restart the backend. |
| GitHub page says *redirect_uri is not associated with this application* | The callback URL in your GitHub OAuth app must be exactly `http://localhost:3000/login/oauth2/code/github` and equal `GITHUB_REDIRECT_URI`. |
| Redirected to `/login?error=oauth_failed` | State cookie missing/expired (try again, don't open the login link in a different browser) or wrong client secret. See the backend log line `GitHub login failed: …`. |
| Login works but you bounce back to the login page | You are calling the backend directly from another origin. Keep `NEXT_PUBLIC_API_BASE_URL` empty and use <http://localhost:3000>, not :8000. |
| Frontend shows network errors on every call | Backend not running on `BACKEND_URL` (default `http://localhost:8000`). Restart `npm run dev` after changing `.env.local`. |
| Indexing ends `FAILED` with an OpenAI message | Check `OPENAI_API_KEY`, billing/quota, and that the model exists for your account. Fix, then press **Retry**. |
| Indexing `FAILED`: *No indexable source files* / *repository is empty* | The repo has no supported source files (see README) or no commits. |
| Indexing `FAILED`: *rate limit* | GitHub API limit hit; wait and retry. |
| Repo stuck at INDEXING after you restarted the backend | On startup such repos are marked `FAILED` ("interrupted"); press Retry. |
| Chat: *"Repository is not ready for chat"* | Index the repository first and wait for READY. |
| Chat answer never appears / `503 OpenAI is not configured` | `OPENAI_API_KEY` missing. |
| `Set-ExecutionPolicy` error / `Activate.ps1 cannot be loaded` (Windows) | Step 5–6 note. |
| `pip install` fails building a package on Windows | Use Python 3.11–3.13 from python.org; upgrade pip: `python -m pip install --upgrade pip`. |
| Port already in use | Change ports: `uvicorn … --port 8001` + `BACKEND_URL=http://localhost:8001`; `npm run dev -- -p 3001` + update `FRONTEND_URL`, `CORS_ALLOWED_ORIGINS`, `GITHUB_REDIRECT_URI` and the GitHub app callback URL. |

**Using your own PostgreSQL instead of Docker:** install PostgreSQL 16 and pgvector, create a database
and user, set `DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DBNAME` and run `alembic upgrade head`.
(Hosted databases such as Neon/Supabase work; `?sslmode=require` URLs are supported.) Use a **new,
empty** database — do not reuse the old Spring Boot database, its tables have a different layout.

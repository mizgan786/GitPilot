# GitPilot

Chat with your GitHub repositories. Sign in with GitHub, index a repo, ask questions in plain English, and get
streamed answers with exact file and line citations.

**Stack:** Next.js 16 · FastAPI · LangGraph · LangChain · PostgreSQL + pgvector · SQLAlchemy/Alembic · OpenAI · SSE

## Features

- GitHub OAuth login with server-side sessions
- Sync and browse your repositories (public and private)
- Background indexing: file filtering, line-aware chunking, OpenAI embeddings stored in pgvector
- Retrieval-augmented chat with token-by-token streaming over SSE
- Citations that point to the exact file and line range
- Persistent chat history per repository

## Project structure

```
GitPilot/
├── frontend/            Next.js app (UI)
├── backend/             FastAPI app, Alembic migrations, tests
├── docker-compose.yml   PostgreSQL 16 + pgvector
├── RUN_GUIDE.md         step-by-step setup (start here)
└── README.md
```

**→ To run it locally, follow [RUN_GUIDE.md](RUN_GUIDE.md).**

## Architecture

```
Browser ──► Next.js :3000 ──(rewrites /api /oauth2 /login)──► FastAPI :8000 ──► PostgreSQL + pgvector
 same-origin ⇒ first-party DEVPILOT_SESSION cookie                │
                                                                  ├─► GitHub OAuth + REST API (httpx)
                                                                  └─► OpenAI (LangChain: embeddings + chat)
```

```
backend/app
├── main.py              FastAPI app, CORS, routers, lifespan (recovers interrupted indexing jobs)
├── core/                config (pydantic-settings), Fernet token encryption, session/state security,
│                        error format, DI container
├── api/                 auth.py (OAuth + session), repos.py, chat.py (SSE), deps.py
├── models/              SQLAlchemy models: users, auth_sessions, repositories, chat_sessions,
│                        chat_messages, code_chunks (pgvector)
├── schemas/             Pydantic models serialised as camelCase for the frontend
├── services/
│   ├── github/          async GitHub client (pagination, retries, rate-limit handling)
│   ├── indexing/        file filter, line-aware chunker, indexing pipeline + background jobs
│   ├── rag/             pgvector store, retriever, prompts, citations
│   └── user_service / repo_service / chat_service
├── agents/              LangGraph chat workflow (state, nodes, graph)
├── database/            async engine / session factory
└── utils/               SSE framing, helpers
backend/alembic/         database migrations
backend/tests/           automated tests (real PostgreSQL + pgvector; GitHub & OpenAI mocked)
```

### Chat workflow (LangGraph)

```
START → validate_session → retrieve_context → build_prompt → generate_answer → END
```

`ChatState` carries the user id, repository id, session id, question, retrieved documents, citations, prompt
context and the generated response. `validate_session` checks ownership and that the repo is `READY`, and
persists the user message. `generate_answer` streams LLM tokens through LangGraph's custom stream writer, which
the chat service turns into SSE frames. To extend the workflow, add a node in `agents/nodes.py` and wire it in
`agents/chat_graph.py`.

### Streaming (SSE)

`POST /api/chat/sessions/{id}/messages` returns `text/event-stream`:

| event | data (always JSON) |
|---|---|
| `user_message` | message object |
| `token` | JSON string, e.g. `"Hello"` |
| `assistant_message` | message object (with `citations`) |
| `done` | `"[DONE]"` |
| `error` | `{"message": "..."}`, followed by an aborted connection; the frontend shows a "Message failed" toast |

If the browser aborts the request (Stop), the partial answer generated so far is saved.

## API

| Method & path | Notes |
|---|---|
| `GET /oauth2/authorization/github` | redirect to GitHub (scopes `read:user repo`, signed `state` cookie) |
| `GET /login/oauth2/code/github` | callback → sets `DEVPILOT_SESSION` (HttpOnly) → redirects to `FRONTEND_URL/auth/callback` (or `/login?error=oauth_failed`) |
| `GET /api/auth/login-url` · `GET /api/auth/me` · `POST /api/auth/logout` (204) | |
| `GET /api/repos?refresh=true` | sync with GitHub (paginated, upsert, no duplicates) and list |
| `GET /api/repos/{id}` · `GET /api/repos/{id}/status` | |
| `POST /api/repos/{id}/index` | **202**, returns immediately; indexing continues in the background (also used to retry) |
| `POST /api/chat/sessions` · `GET /api/chat/sessions?repositoryId=` | |
| `GET /api/chat/sessions/{id}` | message history |
| `POST /api/chat/sessions/{id}/messages` | SSE stream |
| `GET /health` | liveness + DB check |

Errors are JSON `{status, error, message, timestamp}`. Another user's resource is always `404`, never `403`.
Unauthenticated requests get `401`; validation errors get `400`.

## Security

- **GitHub tokens:** Fernet-encrypted in the database, never returned by any endpoint, never logged.
- **Sessions:** random 256-bit cookie value; only its SHA-256 is stored; server-side expiry (default 7 days);
  logout deletes the row so a replayed cookie fails. The cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` via `COOKIE_SECURE`.
- **OAuth `state`:** signed, time-limited and bound to the browser by cookie.
- **CSRF:** SameSite cookie plus an `Origin` check on all state-changing `/api` requests.
- **Isolation:** every query is scoped by the owning user; vector retrieval filters on `repository_id` **and** `user_id`.
- **Error hygiene:** responses never contain internal exception text; API-key-like strings are redacted from stored indexing errors.

## Design notes

- **Line-aware chunking:** chunks record real start/end line numbers, so every citation points to an exact file and
  line range. Chunks are about 800 characters with 100 overlap and prefer blank-line boundaries.
- **Exact vector search:** retrieval is exact cosine similarity scoped to a single repository (no HNSW index). With a
  per-repository filter, an ANN index can return fewer than *k* rows when other repositories dominate it, so exact
  search is correct, isolated and fast at repository scale. Revisit (partitioning, pgvector ≥0.8 iterative scans)
  for very large deployments.
- **Clear failure states:** a repository with no indexable files ends `FAILED` with a clear message. Repos left
  `INDEXING` by a crash or restart are marked `FAILED` at startup so they can be retried.
- **Bounded concurrency:** files are fetched with small bounded concurrency (`GITHUB_FETCH_CONCURRENCY`, default 4).
- **Grounded answers:** each question is answered from retrieved context only. Top-k is 8, embedding batch size is 32,
  and files over 100 KB are skipped.
- **Streaming through the proxy:** `next.config.ts` reads the backend URL from `BACKEND_URL` (default
  `http://localhost:8000`) and sets `compress: false` so SSE isn't buffered by Next's gzip.

## Indexed file types

Source, doc and config files by extension (`java kt ts tsx js jsx py go rs rb php c h cpp cs swift md json yaml sql sh html css vue svelte …`
plus `Dockerfile` / `Makefile`), excluding `node_modules .git dist build target .next vendor __pycache__ .idea .vscode coverage out`,
lock files, dot-files and files over 100 KB. See `backend/app/services/indexing/file_filter.py`.

## Testing

The backend test suite runs against a real PostgreSQL + pgvector database, with GitHub and OpenAI mocked:

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest tests -q
```

It covers auth and sessions, protected endpoints, repository sync and ownership, the indexing workflow
(progress, filters, failures, retry), chunking, vector retrieval and isolation, chat sessions, message
persistence, SSE structure, and LangGraph execution and error handling. The Alembic migration matches the models
(`alembic check`).

## Notes

- Run the backend as a **single process** (no `--workers N`); indexing jobs live inside the process.
- Indexing a repository calls the OpenAI embeddings API and costs a small amount of money.
- The frontend downloads the Geist font from Google Fonts at build and dev time, so it needs internet access.
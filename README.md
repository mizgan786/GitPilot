# GitPilot — Python edition

Chat with your GitHub repositories. GitHub login → index a repo → ask questions → streamed answers with
file/line citations.

This is the original Next.js frontend with the Spring Boot backend **re-implemented in Python**:
FastAPI · LangGraph · LangChain · PostgreSQL + pgvector · SQLAlchemy/Alembic · OpenAI · SSE.

```
GitPilot/
├── frontend/            Next.js 16 app (original UI; only next.config.ts + .env.example changed)
├── backend/             FastAPI app, Alembic migrations, tests
├── docker-compose.yml   PostgreSQL 16 + pgvector
├── RUN_GUIDE.md         step-by-step setup (start here)
└── README.md
```

**→ To run it, follow [RUN_GUIDE.md](RUN_GUIDE.md).**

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
├── schemas/             Pydantic models serialised as camelCase = the frontend's exact contract
├── services/
│   ├── github/          async GitHub client (pagination, retries, rate-limit handling)
│   ├── indexing/        file filter, line-aware chunker, indexing pipeline + background jobs
│   ├── rag/             pgvector store, retriever, prompts, citations
│   ├── user_service / repo_service / chat_service
├── agents/              LangGraph chat workflow (state, nodes, graph)
├── database/            async engine / session factory
└── utils/               SSE framing, helpers
backend/alembic/         migration 0001 (checked against the models: `alembic check` = no drift)
backend/tests/           109 tests (real PostgreSQL+pgvector; GitHub & OpenAI mocked)
```

### Chat = a compiled LangGraph

```
START → validate_session → retrieve_context → build_prompt → generate_answer → END
```
`ChatState` carries user id, repository id, session id, question, retrieved documents, citations, prompt
context and the generated response. `validate_session` checks ownership + READY and persists the user
message; `generate_answer` streams LLM tokens through LangGraph's custom stream writer, which the chat
service turns into SSE frames. Add a node in `agents/nodes.py` and wire it in `agents/chat_graph.py` to extend it.

### Streaming (SSE) contract
`POST /api/chat/sessions/{id}/messages` → `text/event-stream`:

| event | data (always JSON) |
|---|---|
| `user_message` | message object |
| `token` | JSON string, e.g. `"Hello"` |
| `assistant_message` | message object (with `citations`) |
| `done` | `"[DONE]"` |
| `error` *(extra)* | `{"message": "..."}`, followed by an aborted connection; the bundled frontend shows its "Message failed" toast |

If the browser aborts (Stop), the partial answer generated so far is saved.

## API (same paths, fields and casing as the Spring backend)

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

Errors are JSON `{status, error, message, timestamp}` (the frontend reads `message`). Another user's resource
is always `404`, never `403`. Unauthenticated → `401`. Validation errors → `400`.

## Security notes
* GitHub tokens: Fernet-encrypted in the DB, never returned by any endpoint, never logged.
* Sessions: random 256-bit cookie value; only its SHA-256 is stored; server-side expiry (default 7 days);
  logout deletes the row (replaying the old cookie fails). Cookie is `HttpOnly`, `SameSite=Lax`, `Secure` via `COOKIE_SECURE`.
* OAuth `state` is signed, time-limited and bound to the browser by cookie.
* CSRF: SameSite cookie **plus** an `Origin` check on all state-changing `/api` requests.
* Every query is scoped by the owning user; vector retrieval filters on `repository_id` **and** `user_id`.
* Error responses never contain internal exception text; API-key-like strings are redacted from stored indexing errors.

## Differences from the Java implementation (deliberate)
* Chunks now record real **start/end line numbers** (the Java chunker never set them, so citations had no lines).
  Chunking is line-aware (≈800 chars, 100 overlap, prefers blank-line boundaries).
* Vector search is exact cosine over one repository (no HNSW index). With a per-repository filter an ANN
  index can return fewer than *k* rows when other repositories dominate it; exact search is correct,
  isolated and fast at repository scale. Revisit (partitioning / pgvector ≥0.8 iterative scans) for very large deployments.
* A repository with **no indexable files** ends `FAILED` with a clear message (Java: `READY` with 0 chunks).
* Repos left `INDEXING` by a crash/restart are marked `FAILED` at startup so they can be retried.
* Files are fetched with small bounded concurrency (`GITHUB_FETCH_CONCURRENCY`, default 4).
* Prompts, top-k (8), batch size (32), file filters, size limit (100 KB), models and status/role values are unchanged.
  As in the original, each question is answered from retrieved context only (no chat history is sent to the model).
* `next.config.ts`: backend URL is now `BACKEND_URL` (default `http://localhost:8000`) and `compress: false`
  so SSE isn't buffered by Next's gzip. Besides `frontend/.env.example`, no other frontend file was changed.

## Indexed file types
Source/doc/config files by extension (`java kt ts tsx js jsx py go rs rb php c h cpp cs swift md json yaml sql sh html css vue svelte …`
plus `Dockerfile`/`Makefile`), excluding `node_modules .git dist build target .next vendor __pycache__ .idea .vscode coverage out`,
lock files, dot-files and files over 100 KB. See `backend/app/services/indexing/file_filter.py`.

## What has and has not been verified
Verified in the build environment:
* **109 automated backend tests pass** against a real PostgreSQL 16 + pgvector (also from a fresh venv built only from `requirements-dev.txt`).
  They cover auth/sessions/logout, protected endpoints, repo sync & ownership, indexing workflow/progress/filters/failures/retry,
  chunking, vector retrieval + isolation, chat sessions, message persistence, SSE structure, LangGraph execution and error handling.
  Mutation checks confirmed the isolation tests fail if ownership filters are removed.
* Alembic migration applies, matches the models (`alembic check`), and downgrades/upgrades cleanly.
* Real end-to-end run (uvicorn + `next start` + Postgres, driven by curl **through the Next.js rewrites**): OAuth redirects and cookies,
  `/api/auth/me`, repo sync, 202 indexing, chat session, **incremental token streaming through the proxy**, history persistence,
  logout, Stop (partial answer saved) and mid-stream failure.
* Frontend `npm ci` + production `next build` (TypeScript + lint) succeed with the new config.

**Not verified** (needs your credentials / network, unavailable here — please run the checklist in RUN_GUIDE §16):
* Real GitHub OAuth and the real GitHub API (mocked in tests; the harness used a fake GitHub).
* Real OpenAI embeddings/chat (fake embeddings and a scripted streaming model were used, so retrieval *quality* with
  `text-embedding-3-small` and the `gpt-5.4-mini` model were not exercised).
* `docker compose up` (no Docker in the build environment; the compose file's YAML parses, and the same migration was run on a local Postgres 16 + pgvector 0.6).
* The frontend build was checked with the Google-Fonts import stubbed, because the build sandbox could not reach fonts.googleapis.com
  (the delivered `layout.tsx` is unchanged and needs internet at build time).
* Interactive use of the UI in a real browser.

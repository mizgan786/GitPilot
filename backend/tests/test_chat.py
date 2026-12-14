"""Chat sessions, message persistence, LangGraph workflow and SSE streaming."""

from __future__ import annotations

import uuid

from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import select

from app.models import ChatMessage, Repository
from tests.conftest import wait_for
from tests.fakes import make_repo, parse_sse

AUTH_PY = "def verify_password(user, password):\n    return hash_password(password) == user.password_hash\n"
DB_PY = "def connect_database(url):\n    return create_engine(url)\n"
FILES = {"src/auth.py": AUTH_PY, "src/db.py": DB_PY}
SSE_FIELDS = {"id", "role", "content", "citations", "createdAt"}


async def ready_repo(env, client, gh_token_user=1, name="alice/app", repo_id=10, files=FILES):
    env.github.repos[f"gho_fake_token_{gh_token_user}"] = [make_repo(repo_id, name)]
    env.github.add_repo_files(name, files)
    repo = (await client.get("/api/repos")).json()[0]
    await client.post(f"/api/repos/{repo['id']}/index")

    async def ready():
        return (await client.get(f"/api/repos/{repo['id']}/status")).json()["indexStatus"] == "READY"

    await wait_for(ready)
    return repo


async def new_session(client, repo_id, title=None):
    body = {"repositoryId": repo_id, **({"title": title} if title else {})}
    r = await client.post("/api/chat/sessions", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def ask(client, session_id, content):
    r = await client.post(f"/api/chat/sessions/{session_id}/messages", json={"content": content})
    return r


async def test_cannot_create_session_before_repo_is_ready(env, alice):
    env.github.repos["gho_fake_token_1"] = [make_repo(10, "alice/app")]
    repo = (await alice.get("/api/repos")).json()[0]
    r = await alice.post("/api/chat/sessions", json={"repositoryId": repo["id"]})
    assert r.status_code == 400 and "indexed" in r.json()["message"]


async def test_session_crud_shapes_and_ordering(env, alice):
    repo = await ready_repo(env, alice)
    s1 = await new_session(alice, repo["id"])
    assert set(s1) == {"id", "repositoryId", "title", "createdAt"}
    assert s1["title"] == "Chat with alice/app" and s1["repositoryId"] == repo["id"]
    assert s1["createdAt"].endswith("Z")
    s2 = await new_session(alice, repo["id"], "My title")
    assert s2["title"] == "My title"

    listed = (await alice.get(f"/api/chat/sessions?repositoryId={repo['id']}")).json()
    assert [s["id"] for s in listed] == [s2["id"], s1["id"]]  # newest first
    assert (await alice.get(f"/api/chat/sessions/{s1['id']}")).json() == []


async def test_session_validation_errors(env, alice):
    repo = await ready_repo(env, alice)
    assert (await alice.post("/api/chat/sessions", json={})).status_code == 400
    assert (await alice.post("/api/chat/sessions", json={"repositoryId": "nope"})).status_code == 400
    assert (await alice.post("/api/chat/sessions", json={"repositoryId": str(uuid.uuid4())})).status_code == 404
    assert (await alice.post("/api/chat/sessions", json={"repositoryId": repo["id"], "title": "x" * 201})).status_code == 400
    assert (await alice.get(f"/api/chat/sessions?repositoryId={uuid.uuid4()}")).status_code == 404
    assert (await alice.get("/api/chat/sessions")).status_code == 400  # repositoryId required


async def test_sse_stream_events_order_json_payloads_and_persistence(env, alice):
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])

    r = await ask(alice, sess["id"], "How is the password verified?")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "no-cache" in r.headers["cache-control"] and r.headers["x-accel-buffering"] == "no"

    events = parse_sse(r.text)  # JSON.parse on every payload, like the frontend
    names = [e for e, _ in events]
    assert names[0] == "user_message" and names[-2:] == ["assistant_message", "done"]
    assert names[1:-2] == ["token"] * 5
    user_msg, assistant_msg = events[0][1], events[-2][1]
    assert set(user_msg) == SSE_FIELDS and user_msg["role"] == "USER"
    assert user_msg["content"] == "How is the password verified?" and user_msg["citations"] == []
    tokens = [d for e, d in events if e == "token"]
    assert all(isinstance(t, str) for t in tokens) and tokens == ["Hello", " from", " the", " model", "."]
    assert set(assistant_msg) == SSE_FIELDS and assistant_msg["role"] == "ASSISTANT"
    assert assistant_msg["content"] == "".join(tokens)
    assert events[-1] == ("done", "[DONE]")

    cites = assistant_msg["citations"]
    assert cites and all(set(c) == {"filePath", "startLine", "endLine", "language"} for c in cites)
    auth = next(c for c in cites if c["filePath"] == "src/auth.py")
    assert (auth["startLine"], auth["endLine"], auth["language"]) == (1, 2, "py")

    history = (await alice.get(f"/api/chat/sessions/{sess['id']}")).json()  # "after reload"
    assert [m["role"] for m in history] == ["USER", "ASSISTANT"]
    assert history[0]["id"] == user_msg["id"] and history[1]["id"] == assistant_msg["id"]
    assert history[1]["content"] == assistant_msg["content"] and history[1]["citations"] == cites
    assert history[0]["createdAt"] <= history[1]["createdAt"] and history[1]["createdAt"].endswith("Z")


async def test_prompt_uses_only_this_repositories_retrieved_context(env, alice, bob):
    repo = await ready_repo(env, alice)
    env.github.repos["gho_fake_token_2"] = [make_repo(20, "bob/app")]
    env.github.add_repo_files("bob/app", {"secret.py": "BOBS_SECRET_PASSWORD_LOGIC verify password hash"})
    bob_repo = (await bob.get("/api/repos")).json()[0]
    await bob.post(f"/api/repos/{bob_repo['id']}/index")
    await wait_for(lambda: _ready(bob, bob_repo["id"]))

    sess = await new_session(alice, repo["id"])
    await ask(alice, sess["id"], "how is the password verified and hashed")

    system, human = env.model.received[-1]
    assert "alice/app" in system.content
    assert "ONLY the provided code context" in system.content and "unsure" in system.content
    assert human.content.startswith("Code context:\n") and "User question:\nhow is the password verified" in human.content
    assert "verify_password" in human.content and "// File: src/auth.py (lines 1-2)" in human.content
    assert "BOBS_SECRET" not in human.content  # never another user's / repo's code


async def _ready(client, repo_id) -> bool:
    return (await client.get(f"/api/repos/{repo_id}/status")).json()["indexStatus"] == "READY"


async def test_langgraph_is_the_actual_workflow(env, alice):
    graph = env.container.chat._graph
    assert isinstance(graph, CompiledStateGraph)
    nodes = set(graph.get_graph().nodes)
    assert {"validate_session", "retrieve_context", "build_prompt", "generate_answer"} <= nodes

    # Spy on the retriever to prove a streamed answer really executed the graph nodes in order.
    order = []
    retriever = env.container.chat._deps.retriever
    original = retriever.retrieve

    async def spy(**kw):
        order.append(("retrieve", kw["question"]))
        return await original(**kw)

    object.__setattr__(retriever, "retrieve", spy)
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    await ask(alice, sess["id"], "connect database")
    assert order == [("retrieve", "connect database")]
    assert len(env.model.received) == 1


async def test_blank_and_oversized_messages_rejected_before_streaming(env, alice):
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    for content in ("", "   ", "x" * 8001):
        r = await ask(alice, sess["id"], content)
        assert r.status_code == 400 and r.json()["status"] == 400
    assert (await alice.get(f"/api/chat/sessions/{sess['id']}")).json() == []


async def test_chat_blocked_if_repository_stops_being_ready(env, alice):
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    async with env.container.session_factory() as db:
        r = await db.get(Repository, uuid.UUID(repo["id"]))
        r.index_status = "INDEXING"
        await db.commit()
    resp = await ask(alice, sess["id"], "hello?")
    assert resp.status_code == 400 and resp.headers["content-type"].startswith("application/json")
    assert not env.model.received


async def test_users_cannot_read_or_write_other_users_chats(env, alice, bob):
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    await ask(alice, sess["id"], "secret question about auth")

    assert (await bob.get(f"/api/chat/sessions/{sess['id']}")).status_code == 404
    assert (await ask(bob, sess["id"], "intruder")).status_code == 404
    assert (await bob.get(f"/api/chat/sessions?repositoryId={repo['id']}")).status_code == 404
    assert (await bob.post("/api/chat/sessions", json={"repositoryId": repo["id"]})).status_code == 404
    async with env.container.session_factory() as db:
        contents = [m.content for m in (await db.execute(select(ChatMessage))).scalars()]
    assert "intruder" not in contents


async def test_model_failure_mid_stream_emits_error_and_saves_no_assistant_message(env, alice):
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    env.model.fail_after = 2
    r = await ask(alice, sess["id"], "explain auth")
    events = parse_sse(r.text)
    names = [e for e, _ in events]
    assert names[:3] == ["user_message", "token", "token"] and names[-1] == "error"
    assert "assistant_message" not in names and "done" not in names
    assert "sk-abcdef" not in events[-1][1]["message"]  # secrets redacted
    history = (await alice.get(f"/api/chat/sessions/{sess['id']}")).json()
    assert [m["role"] for m in history] == ["USER"]


async def test_empty_model_response_is_an_error(env, alice):
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    env.model.tokens = ["  "]
    events = parse_sse((await ask(alice, sess["id"], "q")).text)
    assert events[-1][0] == "error" and "assistant_message" not in [e for e, _ in events]


async def test_client_abort_keeps_partial_answer(env, alice):
    """Stop button: closing the stream mid-answer must not lose what was generated."""
    repo = await ready_repo(env, alice)
    sess = await new_session(alice, repo["id"])
    env.model.delay = 0.05
    env.model.tokens = [f"t{i} " for i in range(40)]
    async with env.container.session_factory() as db:
        from app.models import User

        user = (await db.execute(select(User))).scalar_one()

    gen = env.container.chat.stream_reply(user.id, uuid.UUID(sess["id"]), "long answer please")
    got = []
    async for frame in gen:
        got.append(frame)
        if sum(f.startswith("event: token") for f in got) == 3:
            break
    await gen.aclose()  # what Starlette does when the browser disconnects

    history = (await alice.get(f"/api/chat/sessions/{sess['id']}")).json()
    assert [m["role"] for m in history] == ["USER", "ASSISTANT"]
    assert history[1]["content"].startswith("t0 t1 t2") and len(history[1]["content"]) < 40 * 3

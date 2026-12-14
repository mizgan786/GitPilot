"""Indexing workflow: async start, progress, filtering, pgvector storage, retries, failures."""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import func, select, text

from app.models import CodeChunkRow, IndexStatus, Repository
from tests.conftest import wait_for
from tests.fakes import make_repo

FULL = "alice/app"

PY = "def add(a, b):\n    return a + b\n\n\ndef greet(name):\n    return 'hi ' + name\n"
FILES = {
    "src/main.py": PY,
    "README.md": "# App\n\nSmall demo application.\n",
    "Dockerfile": "FROM python:3.12\nCMD python main.py\n",
    # --- all of these must be excluded ---
    "node_modules/lib/index.js": "module.exports = 1;",
    "dist/bundle.js": "var a=1;",
    "build/out.js": "var b=1;",
    "target/x.java": "class X {}",
    ".next/cache.js": "x",
    "vendor/dep.go": "package dep",
    "__pycache__/m.py": "x",
    ".idea/ws.xml": "<a/>",
    ".vscode/settings.json": "{}",
    "coverage/report.json": "{}",
    "out/gen.ts": "x",
    "package-lock.json": "{}",
    "yarn.lock": "x",
    ".env": "SECRET=1",
    ".gitignore": "x",
    "logo.png": "binary",
    "noextension": "text",
    "big.js": ("var x = 1;\n", 200_000),  # reported size over the 100 KB limit
}
ELIGIBLE = {"src/main.py", "README.md", "Dockerfile"}


async def setup_repo(env, client, files=FILES, repo_id=10, name=FULL):
    env.github.repos["gho_fake_token_1"] = [make_repo(repo_id, name)]
    env.github.add_repo_files(name, files)
    repo = (await client.get("/api/repos")).json()[0]
    return repo


async def status(client, repo_id):
    return (await client.get(f"/api/repos/{repo_id}/status")).json()


async def wait_status(client, repo_id, wanted):
    async def check():
        return (await status(client, repo_id))["indexStatus"] in wanted

    await wait_for(check)
    return await status(client, repo_id)


async def db_chunks(env, repo_id):
    async with env.container.session_factory() as db:
        return list(
            (await db.execute(select(CodeChunkRow).where(CodeChunkRow.repository_id == uuid.UUID(repo_id)))).scalars()
        )


async def test_indexing_pipeline_filters_files_and_stores_embeddings(env, alice):
    repo = await setup_repo(env, alice)
    r = await alice.post(f"/api/repos/{repo['id']}/index")
    assert r.status_code == 202
    assert r.json()["indexStatus"] == "INDEXING"

    final = await wait_status(alice, repo["id"], {"READY", "FAILED"})
    assert final["indexStatus"] == "READY", final
    assert set(env.github.file_fetches) == ELIGIBLE  # only eligible files were downloaded
    assert final["filesTotal"] == len(ELIGIBLE) == final["filesProcessed"]
    assert final["indexedAt"] is not None and final["errorMessage"] is None

    chunks = await db_chunks(env, repo["id"])
    assert final["chunkCount"] == len(chunks) > 0
    assert {c.file_path for c in chunks} == ELIGIBLE
    main = next(c for c in chunks if c.file_path == "src/main.py")
    assert (main.language, main.chunk_index, main.start_line, main.end_line) == ("py", 0, 1, 6)
    assert next(c for c in chunks if c.file_path == "Dockerfile").language == "dockerfile"
    assert next(c for c in chunks if c.file_path == "README.md").language == "md"
    assert all(c.user_id for c in chunks)

    # Vectors really live in pgvector with the right dimensionality.
    async with env.container.session_factory() as db:
        dims = (await db.execute(text("SELECT DISTINCT vector_dims(embedding) FROM code_chunks"))).scalars().all()
    assert dims == [1536]


async def test_index_returns_immediately_and_progress_updates_while_running(env, alice):
    many = {f"src/f{i:02d}.py": f"def fn_{i}():\n    return {i}\n" for i in range(12)}
    repo = await setup_repo(env, alice, many)

    env.github.gate = asyncio.Event()  # block GitHub file downloads after 8 files (two full batches)
    env.github.gate_after = 8
    r = await asyncio.wait_for(alice.post(f"/api/repos/{repo['id']}/index"), timeout=5)
    assert r.status_code == 202  # returned although indexing cannot finish yet

    async def midway():
        s = await status(alice, repo["id"])
        return s["filesTotal"] == 12 and 0 < s["filesProcessed"] < 12

    await wait_for(midway)
    mid = await status(alice, repo["id"])
    assert mid["indexStatus"] == "INDEXING" and mid["indexedAt"] is None

    env.github.gate.set()
    final = await wait_status(alice, repo["id"], {"READY", "FAILED"})
    assert final["indexStatus"] == "READY" and final["filesProcessed"] == 12


async def test_reindex_replaces_vectors_without_duplicates(env, alice):
    repo = await setup_repo(env, alice)
    await alice.post(f"/api/repos/{repo['id']}/index")
    first = await wait_status(alice, repo["id"], {"READY"})
    count_first = len(await db_chunks(env, repo["id"]))

    await alice.post(f"/api/repos/{repo['id']}/index")
    second = await wait_status(alice, repo["id"], {"READY"})
    assert len(await db_chunks(env, repo["id"])) == count_first == second["chunkCount"] == first["chunkCount"]


async def test_large_repo_is_embedded_in_batches_of_32(env, alice):
    big = {f"src/m{i:03d}.py": "\n".join(f"def func_{i}_{j}():\n    return {j}" for j in range(30)) for i in range(20)}
    repo = await setup_repo(env, alice, big)
    await alice.post(f"/api/repos/{repo['id']}/index")
    final = await wait_status(alice, repo["id"], {"READY", "FAILED"})
    assert final["indexStatus"] == "READY"
    batches = env.embeddings.document_batches
    assert max(batches) == 32 and all(b == 32 for b in batches[:-1])
    assert sum(batches) == final["chunkCount"] > 32


async def test_second_concurrent_index_request_is_rejected(env, alice):
    repo = await setup_repo(env, alice)
    env.github.gate = asyncio.Event()
    assert (await alice.post(f"/api/repos/{repo['id']}/index")).status_code == 202
    again = await alice.post(f"/api/repos/{repo['id']}/index")
    assert again.status_code == 400 and "already being indexed" in again.json()["message"]
    env.github.gate.set()
    await wait_status(alice, repo["id"], {"READY"})


async def test_failure_when_github_tree_unavailable_then_retry_succeeds(env, alice):
    repo = await setup_repo(env, alice)
    env.github.trees[FULL] = 409  # empty repository
    await alice.post(f"/api/repos/{repo['id']}/index")
    failed = await wait_status(alice, repo["id"], {"FAILED", "READY"})
    assert failed["indexStatus"] == "FAILED" and failed["errorMessage"]
    assert failed["chunkCount"] == 0 and failed["indexedAt"] is None

    env.github.add_repo_files(FULL, FILES)  # repository now has content
    retry = await alice.post(f"/api/repos/{repo['id']}/index")  # retry a FAILED repo
    assert retry.status_code == 202
    ok = await wait_status(alice, repo["id"], {"READY", "FAILED"})
    assert ok["indexStatus"] == "READY" and ok["errorMessage"] is None


async def test_embedding_failure_marks_failed_cleans_up_and_redacts_secrets(env, alice):
    repo = await setup_repo(env, alice)
    env.embeddings.fail_with = RuntimeError("Incorrect API key provided: sk-proj-abcdef123456XYZ")
    await alice.post(f"/api/repos/{repo['id']}/index")
    failed = await wait_status(alice, repo["id"], {"FAILED", "READY"})
    assert failed["indexStatus"] == "FAILED"
    assert "sk-proj" not in failed["errorMessage"] and "[redacted]" in failed["errorMessage"]
    assert await db_chunks(env, repo["id"]) == []


async def test_unreadable_single_file_is_skipped_not_fatal(env, alice):
    repo = await setup_repo(env, alice)
    env.github.files[(FULL, "README.md")] = 500
    await alice.post(f"/api/repos/{repo['id']}/index")
    final = await wait_status(alice, repo["id"], {"READY", "FAILED"})
    assert final["indexStatus"] == "READY"
    assert final["filesTotal"] == final["filesProcessed"] == 3  # processed = attempted
    assert {c.file_path for c in await db_chunks(env, repo["id"])} == {"src/main.py", "Dockerfile"}


async def test_repo_without_indexable_files_fails_with_clear_message(env, alice):
    repo = await setup_repo(env, alice, {"logo.png": "x", "node_modules/a.js": "x"})
    await alice.post(f"/api/repos/{repo['id']}/index")
    final = await wait_status(alice, repo["id"], {"FAILED", "READY"})
    assert final["indexStatus"] == "FAILED" and "No indexable" in final["errorMessage"]


async def test_other_users_cannot_index_my_repo(env, alice, bob):
    repo = await setup_repo(env, alice)
    r = await bob.post(f"/api/repos/{repo['id']}/index")
    assert r.status_code == 404
    assert env.github.file_fetches == []


async def test_server_restart_marks_interrupted_jobs_failed(env, alice):
    repo = await setup_repo(env, alice)
    async with env.container.session_factory() as db:
        r = await db.get(Repository, uuid.UUID(repo["id"]))
        r.index_status = IndexStatus.INDEXING
        await db.commit()
    assert await env.container.indexing.recover_interrupted() == 1
    s = await status(alice, repo["id"])
    assert s["indexStatus"] == "FAILED" and "restart" in s["errorMessage"]
    # ...and it can be retried
    assert (await alice.post(f"/api/repos/{repo['id']}/index")).status_code == 202
    await wait_status(alice, repo["id"], {"READY"})


async def test_shutdown_cancels_running_job_and_marks_failed(env, alice):
    repo = await setup_repo(env, alice)
    env.github.gate = asyncio.Event()  # job will hang on GitHub
    await alice.post(f"/api/repos/{repo['id']}/index")
    await wait_for(lambda: _fetch_started(env))
    await env.container.indexing.shutdown()
    s = await status(alice, repo["id"])
    assert s["indexStatus"] == "FAILED" and "shutting down" in s["errorMessage"]


async def _fetch_started(env) -> bool:
    return len(env.github.file_fetches) > 0


async def test_chunk_rows_cascade_when_repository_deleted(env, alice):
    repo = await setup_repo(env, alice)
    await alice.post(f"/api/repos/{repo['id']}/index")
    await wait_status(alice, repo["id"], {"READY"})
    async with env.container.session_factory() as db:
        await db.execute(text("DELETE FROM repositories WHERE id = :i"), {"i": repo["id"]})
        await db.commit()
        assert (await db.execute(select(func.count()).select_from(CodeChunkRow))).scalar_one() == 0

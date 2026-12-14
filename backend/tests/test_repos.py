"""Repository sync, listing, details, status and ownership."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.models import Repository
from tests.fakes import make_repo

REPO_FIELDS = {
    "id", "githubRepoId", "owner", "name", "fullName", "isPrivate", "defaultBranch", "language",
    "htmlUrl", "description", "indexStatus", "indexedAt", "chunkCount", "filesTotal",
    "filesProcessed", "errorMessage",
}
STATUS_FIELDS = {
    "repositoryId", "indexStatus", "filesTotal", "filesProcessed", "chunkCount", "indexedAt",
    "errorMessage",
}


def seed(env, token_user: int, repos):
    env.github.repos[f"gho_fake_token_{token_user}"] = repos


async def test_sync_returns_exact_frontend_shape(env, alice):
    seed(env, 1, [make_repo(10, "alice/zeta", private=True, description="d"), make_repo(11, "Alice/alpha", language=None)])
    r = await alice.get("/api/repos?refresh=true")
    assert r.status_code == 200
    items = r.json()
    assert [i["fullName"] for i in items] == ["Alice/alpha", "alice/zeta"]  # case-insensitive order
    for item in items:
        assert set(item) == REPO_FIELDS
        uuid.UUID(item["id"])
    zeta = items[1]
    assert zeta["isPrivate"] is True and zeta["owner"] == "alice" and zeta["name"] == "zeta"
    assert zeta["indexStatus"] == "PENDING" and zeta["indexedAt"] is None
    assert (zeta["chunkCount"], zeta["filesTotal"], zeta["filesProcessed"]) == (0, 0, 0)
    assert zeta["errorMessage"] is None and zeta["description"] == "d"
    assert items[0]["language"] is None


async def test_sync_requests_owner_collaborator_and_org_repos_and_paginates(env, alice):
    seed(env, 1, [make_repo(i, f"alice/repo{i:03d}") for i in range(1, 251)])
    r = await alice.get("/api/repos")  # refresh defaults to true
    assert len(r.json()) == 250
    assert [p["page"] for p in env.github.repo_list_params] == ["1", "2", "3"]
    assert all(p["affiliation"] == "owner,collaborator,organization_member" for p in env.github.repo_list_params)


async def test_sync_is_idempotent_and_updates_metadata_but_keeps_index_state(env, alice):
    seed(env, 1, [make_repo(10, "alice/app", description="old", language="Python")])
    first = (await alice.get("/api/repos?refresh=true")).json()[0]

    async with env.container.session_factory() as db:
        repo = await db.get(Repository, uuid.UUID(first["id"]))
        repo.index_status, repo.chunk_count, repo.files_total = "READY", 5, 3
        await db.commit()

    seed(env, 1, [make_repo(10, "alice/app", description="new", language="Go", branch="develop", private=True)])
    again = (await alice.get("/api/repos?refresh=true")).json()
    assert len(again) == 1 and again[0]["id"] == first["id"]  # same row, no duplicate
    assert again[0]["description"] == "new" and again[0]["language"] == "Go"
    assert again[0]["defaultBranch"] == "develop" and again[0]["isPrivate"] is True
    assert again[0]["indexStatus"] == "READY" and again[0]["chunkCount"] == 5

    async with env.container.session_factory() as db:
        assert (await db.execute(select(func.count()).select_from(Repository))).scalar_one() == 1


async def test_sync_deduplicates_repos_returned_twice_by_github(env, alice):
    seed(env, 1, [make_repo(10, "alice/app"), make_repo(10, "alice/app")])
    assert len((await alice.get("/api/repos")).json()) == 1


async def test_refresh_false_reads_database_only(env, alice):
    seed(env, 1, [make_repo(10, "alice/app")])
    await alice.get("/api/repos?refresh=true")
    env.github.calls.clear()
    r = await alice.get("/api/repos?refresh=false")
    assert [i["fullName"] for i in r.json()] == ["alice/app"]
    assert env.github.calls == []


async def test_get_repo_and_status(env, alice):
    seed(env, 1, [make_repo(10, "alice/app")])
    repo = (await alice.get("/api/repos")).json()[0]
    got = await alice.get(f"/api/repos/{repo['id']}")
    assert got.status_code == 200 and got.json() == repo
    status = await alice.get(f"/api/repos/{repo['id']}/status")
    assert status.status_code == 200
    assert set(status.json()) == STATUS_FIELDS
    assert status.json()["repositoryId"] == repo["id"] and status.json()["indexStatus"] == "PENDING"


async def test_unknown_and_malformed_ids(alice):
    missing = await alice.get(f"/api/repos/{uuid.uuid4()}")
    assert missing.status_code == 404 and missing.json()["message"] == "Repository not found"
    bad = await alice.get("/api/repos/not-a-uuid")
    assert bad.status_code == 400 and "repo_id" in bad.json()["message"]


async def test_users_cannot_see_or_touch_each_others_repositories(env, alice, bob):
    seed(env, 1, [make_repo(10, "alice/private-app", private=True)])
    seed(env, 2, [make_repo(20, "bob/app")])
    alice_repo = (await alice.get("/api/repos")).json()[0]
    await bob.get("/api/repos")

    assert [r["fullName"] for r in (await bob.get("/api/repos?refresh=false")).json()] == ["bob/app"]
    for path, method in [("", "GET"), ("/status", "GET"), ("/index", "POST")]:
        r = await bob.request(method, f"/api/repos/{alice_repo['id']}{path}")
        assert r.status_code == 404, (method, path)
    assert env.github.file_fetches == []  # bob's attempt never reached the indexer


async def test_expired_github_token_maps_to_401(env, alice):
    # Token no longer known to GitHub -> GitHub answers 401 -> we ask the user to sign in again.
    env.github.profiles.clear()
    r = await alice.get("/api/repos?refresh=true")
    assert r.status_code == 401 and "sign in again" in r.json()["message"]

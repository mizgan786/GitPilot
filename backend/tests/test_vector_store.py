"""Retrieval is restricted to one repository of one user, ranked by cosine similarity."""

from __future__ import annotations

import uuid

from app.models import Repository, User
from app.services.indexing.chunker import ChunkData
from app.services.rag.vector_store import PgVectorStore
from tests.fakes import FakeEmbeddings

emb = FakeEmbeddings()


async def make_user_repo(db, gh_id, name):
    user = User(id=uuid.uuid4(), github_id=gh_id, github_username=name, display_name=name, access_token="x")
    db.add(user)
    await db.flush()
    repo = Repository(id=uuid.uuid4(), user_id=user.id, github_repo_id=gh_id, owner=name, name="r",
                      full_name=f"{name}/r", default_branch="main")
    db.add(repo)
    await db.flush()
    return user, repo


async def add(db, store, user, repo, path, text):
    c = ChunkData(path, "py", 0, 1, 3, text)
    await store.add_chunks(db, repository_id=repo.id, user_id=user.id, chunks=[c], vectors=[emb.vectorize(text)])


async def test_search_ranks_by_cosine_and_is_scoped_to_repository_and_user(env):
    store = PgVectorStore()
    async with env.container.session_factory() as db:
        ua, ra = await make_user_repo(db, 1, "alice")
        ra2 = Repository(id=uuid.uuid4(), user_id=ua.id, github_repo_id=99, owner="alice", name="r2",
                         full_name="alice/r2", default_branch="main")
        db.add(ra2)
        ub, rb = await make_user_repo(db, 2, "bob")
        await db.flush()

        await add(db, store, ua, ra, "auth.py", "login password hash verify user session")
        await add(db, store, ua, ra, "math.py", "matrix multiply tensor numeric kernel")
        await add(db, store, ua, ra2, "other_repo.py", "login password hash verify user session")  # same user, other repo
        await add(db, store, ub, rb, "bobs.py", "login password hash verify user session")  # other user

        q = emb.vectorize("how is the password hashed on login")
        hits = await store.similarity_search(db, repository_id=ra.id, user_id=ua.id, query_vector=q, k=8)
        assert [h.file_path for h in hits] == ["auth.py", "math.py"]  # only this repo; best first
        assert hits[0].distance < hits[1].distance
        assert 0 <= hits[0].distance <= 2

        # Right repo id but the wrong user must return nothing (defence in depth).
        assert await store.similarity_search(db, repository_id=ra.id, user_id=ub.id, query_vector=q, k=8) == []
        bob_hits = await store.similarity_search(db, repository_id=rb.id, user_id=ub.id, query_vector=q, k=8)
        assert [h.file_path for h in bob_hits] == ["bobs.py"]


async def test_top_k_limits_results(env):
    store = PgVectorStore()
    async with env.container.session_factory() as db:
        u, r = await make_user_repo(db, 1, "alice")
        for i in range(12):
            await add(db, store, u, r, f"f{i}.py", f"word{i} shared token")
        hits = await store.similarity_search(db, repository_id=r.id, user_id=u.id,
                                             query_vector=emb.vectorize("shared token"), k=8)
        assert len(hits) == 8
        assert await store.delete_repository(db, r.id) == 12

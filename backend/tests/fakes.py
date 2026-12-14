"""Test doubles for the external services (GitHub, OpenAI). No network is ever used."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import PrivateAttr

DIMS = 1536


# ------------------------------------------------------------------ embeddings
class FakeEmbeddings(Embeddings):
    """Deterministic bag-of-words embeddings: texts sharing words are close in cosine space."""

    def __init__(self) -> None:
        self.document_batches: list[int] = []
        self.queries: list[str] = []
        self.fail_with: Exception | None = None

    @staticmethod
    def vectorize(text: str) -> list[float]:
        vec = [0.0] * DIMS
        for word in re.findall(r"[a-z0-9_]+", text.lower()):
            h = int(hashlib.md5(word.encode()).hexdigest(), 16)
            vec[h % DIMS] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if self.fail_with:
            raise self.fail_with
        self.document_batches.append(len(texts))
        return [self.vectorize(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        if self.fail_with:
            raise self.fail_with
        self.queries.append(text)
        return self.vectorize(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)


# ------------------------------------------------------------------- chat model
class ScriptedChatModel(BaseChatModel):
    """Streams a fixed list of tokens; can fail part-way; records the prompts it received."""

    tokens: list[str] = ["Hello", " from", " the", " model", "."]
    fail_after: int | None = None
    delay: float = 0.0
    _received: list[list[BaseMessage]] = PrivateAttr(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    @property
    def received(self) -> list[list[BaseMessage]]:
        return self._received

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self._received.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=AIMessageChunk(content="".join(self.tokens)))])

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        self._received.append(list(messages))
        for i, token in enumerate(self.tokens):
            if self.fail_after is not None and i >= self.fail_after:
                raise RuntimeError("upstream model exploded (key sk-abcdef123456789)")
            if self.delay:
                await asyncio.sleep(self.delay)
            yield ChatGenerationChunk(message=AIMessageChunk(content=token))


# ----------------------------------------------------------------------- GitHub
def make_repo(
    repo_id: int,
    full_name: str,
    *,
    private: bool = False,
    language: str | None = "Python",
    branch: str = "main",
    description: str | None = None,
) -> dict[str, Any]:
    return {
        "id": repo_id,
        "name": full_name.split("/")[1],
        "full_name": full_name,
        "private": private,
        "default_branch": branch,
        "language": language,
        "html_url": f"https://github.com/{full_name}",
        "description": description,
        "owner": {"login": full_name.split("/")[0]},
    }


class FakeGitHub:
    """In-memory GitHub: OAuth token exchange, /user, /user/repos, trees and file contents."""

    def __init__(self) -> None:
        self.profiles: dict[str, dict[str, Any]] = {}  # access token -> profile
        self.codes: dict[str, str] = {}  # oauth code -> access token
        self.repos: dict[str, list[dict[str, Any]]] = {}  # access token -> repos
        self.trees: dict[str, dict[str, Any] | int] = {}  # full_name -> tree (or HTTP status)
        self.files: dict[tuple[str, str], str | int] = {}  # (full_name, path) -> text (or HTTP status)
        self.calls: list[tuple[str, str]] = []
        self.repo_list_params: list[dict[str, str]] = []
        self.file_fetches: list[str] = []
        self.gate: asyncio.Event | None = None  # when set, file fetches wait for it
        self.gate_after: int = 0  # let this many file fetches through before blocking
        self.token_exchange_error: str | None = None

    # -- setup helpers
    def add_user(self, gh_id: int, login: str, name: str | None = None) -> tuple[str, str]:
        token = f"gho_fake_token_{gh_id}"
        code = f"code-{gh_id}"
        self.profiles[token] = {
            "id": gh_id,
            "login": login,
            "name": name,
            "avatar_url": f"https://avatars.example/{gh_id}.png",
        }
        self.codes[code] = token
        return code, token

    def add_repo_files(self, full_name: str, files: dict[str, str | tuple[str, int]]) -> None:
        """files: path -> text, or path -> (text, reported_size)."""
        entries = []
        for path, value in files.items():
            text, size = (value, len(value.encode())) if isinstance(value, str) else value
            entries.append({"path": path, "type": "blob", "size": size})
            self.files[(full_name, path)] = text
        entries.append({"path": "src", "type": "tree"})
        self.trees[full_name] = {"sha": "abc", "tree": entries, "truncated": False}

    # -- transport
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        path = url.path
        self.calls.append((request.method, path))

        if url.host == "github.com" and path == "/login/oauth/access_token":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            if self.token_exchange_error:
                return httpx.Response(200, json={"error": self.token_exchange_error})
            token = self.codes.get(form.get("code", ""))
            if not token:
                return httpx.Response(200, json={"error": "bad_verification_code"})
            return httpx.Response(200, json={"access_token": token, "scope": "read:user,repo", "token_type": "bearer"})

        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        if token not in self.profiles:
            return httpx.Response(401, json={"message": "Bad credentials"})

        if path == "/user":
            return httpx.Response(200, json=self.profiles[token])

        if path == "/user/repos":
            params = dict(url.params)
            self.repo_list_params.append(params)
            page, per_page = int(params.get("page", 1)), int(params.get("per_page", 30))
            items = self.repos.get(token, [])
            return httpx.Response(200, json=items[(page - 1) * per_page : page * per_page])

        m = re.fullmatch(r"/repos/([^/]+)/([^/]+)/git/trees/([^/]+)", path)
        if m:
            tree = self.trees.get(f"{m[1]}/{m[2]}")
            if isinstance(tree, int):
                return httpx.Response(tree, json={"message": "Git Repository is empty."})
            if tree is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=tree)

        m = re.fullmatch(r"/repos/([^/]+)/([^/]+)/contents/(.+)", path)
        if m:
            full_name, file_path = f"{m[1]}/{m[2]}", m[3]  # url.path is already percent-decoded
            self.file_fetches.append(file_path)
            if self.gate is not None and len(self.file_fetches) > self.gate_after:
                await self.gate.wait()
            value = self.files.get((full_name, file_path))
            if value is None:
                return httpx.Response(404, json={"message": "Not Found"})
            if isinstance(value, int):
                return httpx.Response(value, json={"message": "boom"})
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.encodebytes(value.encode()).decode(),
                },
            )
        return httpx.Response(404, json={"message": f"unhandled {path}"})


# -------------------------------------------------------------------------- SSE
def parse_sse(body: str) -> list[tuple[str, Any]]:
    """Parse an SSE body exactly like the frontend does (blank-line framing + JSON.parse)."""
    events: list[tuple[str, Any]] = []
    for part in body.split("\n\n"):
        if not part.strip():
            continue
        event, data_lines = "message", []
        for line in part.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
    return events

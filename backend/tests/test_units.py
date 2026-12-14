"""Pure unit tests: file filter, chunker, encryption, config, DB URL handling."""

from __future__ import annotations

import pytest

from app.core.encryption import TokenCipher, TokenDecryptionError
from app.database.session import normalize_database_url
from app.services.indexing.chunker import chunk_text
from app.services.indexing.file_filter import detect_language, is_eligible

MAX = 102_400


@pytest.mark.parametrize("path", [
    "src/Main.java", "a/b/c.tsx", "README.md", "Dockerfile", "sub/Makefile", "pom.xml",
    "app.PY", "styles/site.scss", "x/y/z.vue", "config.yaml", "db/schema.sql", "run.sh",
])
def test_eligible_paths(path):
    assert is_eligible(path, 10, MAX)


@pytest.mark.parametrize("path", [
    "node_modules/a.js", "src/node_modules/a.js", ".git/config", "dist/a.js", "build/a.js",
    "target/A.java", ".next/a.js", "vendor/a.go", "__pycache__/a.py", ".idea/a.xml",
    ".vscode/a.json", "coverage/a.json", "out/a.ts", "package-lock.json", "a/yarn.lock",
    "pnpm-lock.yaml", "composer.lock", "Cargo.lock", "poetry.lock", ".env", ".gitignore",
    "image.png", "archive.zip", "noextension", "", "SRC/Node_Modules/x.js",
])
def test_ineligible_paths(path):
    assert not is_eligible(path, 10, MAX)


def test_size_limit_is_inclusive_at_100kb():
    assert is_eligible("a.py", MAX, MAX)
    assert not is_eligible("a.py", MAX + 1, MAX)


def test_language_detection():
    assert detect_language("a/b/Main.java") == "java"
    assert detect_language("Dockerfile") == "dockerfile"
    assert detect_language("x/Makefile") == "makefile"
    assert detect_language("LICENSE") == "text"


def test_chunker_line_ranges_overlap_and_size():
    text = "\n".join(f"line{i:03d} " + "x" * 40 for i in range(1, 101))
    chunks = chunk_text("f.py", text, "py", chunk_size=800, overlap=100)
    assert chunks[0].start_line == 1 and chunks[-1].end_line == 100
    assert all(len(c.content) <= 800 for c in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.start_line <= prev.end_line  # overlap
        assert nxt.start_line > prev.start_line  # progress
    # content really corresponds to the recorded lines
    lines = text.split("\n")
    for c in chunks:
        assert c.content == "\n".join(lines[c.start_line - 1 : c.end_line])


def test_chunker_prefers_blank_line_boundaries():
    block = "\n".join(f"    statement_{i} = {i}" for i in range(18))
    text = f"def a():\n{block}\n\ndef b():\n{block}\n"
    chunks = chunk_text("f.py", text, "py", chunk_size=500, overlap=0)
    assert chunks[0].content.rstrip().endswith("statement_17 = 17")  # cut at the blank line, not mid-function


def test_chunker_edge_cases():
    assert chunk_text("a.py", "", "py") == []
    assert chunk_text("a.py", "  \n\n ", "py") == []
    assert chunk_text("a.py", "bin\x00ary", "py") == []
    assert chunk_text("a.py", None, "py") == []
    single = chunk_text("a.py", "x = 1\n", "py")
    assert len(single) == 1 and (single[0].start_line, single[0].end_line) == (1, 1)
    crlf = chunk_text("a.py", "a = 1\r\nb = 2\r\n", "py")
    assert crlf[0].content == "a = 1\nb = 2"
    long_line = chunk_text("m.js", "z" * 2000, "js", chunk_size=800)
    assert len(long_line) == 3 and all(c.start_line == 1 == c.end_line for c in long_line)
    with pytest.raises(ValueError):
        chunk_text("a.py", "x", "py", chunk_size=100, overlap=100)


def test_embedding_text_includes_path_and_lines():
    c = chunk_text("src/a.py", "x = 1", "py")[0]
    assert c.embedding_text().startswith("File: src/a.py (lines 1-1)\n")


def test_token_cipher_roundtrip_and_key_handling():
    from cryptography.fernet import Fernet

    for key in (Fernet.generate_key().decode(), "any long passphrase that is not a fernet key"):
        cipher = TokenCipher(key)
        enc = cipher.encrypt("gho_secret")
        assert "gho_secret" not in enc and cipher.decrypt(enc) == "gho_secret"
        assert cipher.encrypt("gho_secret") != enc  # random IV
    with pytest.raises(TokenDecryptionError):
        TokenCipher("a different passphrase!!").decrypt(enc)


def test_settings_reject_placeholder_and_short_secrets():
    from tests.conftest import make_settings

    for bad in ("change-me", "short"):
        with pytest.raises(ValueError):
            make_settings(secret_key=bad)
    with pytest.raises(ValueError):
        make_settings(cookie_samesite="none", cookie_secure=False)
    assert make_settings(cors_allowed_origins="http://a.com/, http://b.com").cors_origins == ["http://a.com", "http://b.com"]


def test_database_url_normalisation():
    url, args = normalize_database_url("postgresql://u:p@h:5432/db")
    assert url == "postgresql+asyncpg://u:p@h:5432/db" and args == {}
    url, args = normalize_database_url("postgres://u:p@h/db?sslmode=require&channel_binding=require&application_name=x")
    assert url == "postgresql+asyncpg://u:p@h/db?application_name=x" and args == {"ssl": True}


def test_blank_optional_credentials_are_treated_as_unset():
    from tests.conftest import make_settings

    s = make_settings(openai_api_key="", github_client_id=" ", github_client_secret="")
    assert s.openai_api_key is None and s.github_client_id is None and s.github_client_secret is None


async def test_chat_model_and_embeddings_without_key_give_clear_503():
    import pytest

    from app.core.container import openai_chat_model_factory, openai_embeddings_factory
    from app.core.errors import ServiceUnavailableError
    from tests.conftest import make_settings

    s = make_settings(openai_api_key="")
    for factory in (openai_chat_model_factory(s), openai_embeddings_factory(s)):
        with pytest.raises(ServiceUnavailableError, match="OPENAI_API_KEY"):
            factory()

"""Which repository files get indexed. Ported 1:1 from the Java ``CodeFileFilter``."""

from __future__ import annotations

SKIP_DIR_PARTS = frozenset(
    {
        "node_modules", ".git", "dist", "build", "target", ".next", "vendor",
        "__pycache__", ".idea", ".vscode", "coverage", "out",
    }
)

ALLOWED_EXTENSIONS = frozenset(
    {
        "java", "kt", "kts", "scala",
        "ts", "tsx", "js", "jsx", "mjs", "cjs",
        "py", "go", "rs", "rb", "php",
        "c", "h", "cpp", "hpp", "cs",
        "swift", "m", "mm",
        "md", "mdx", "txt",
        "yml", "yaml", "json", "toml", "xml",
        "properties", "gradle", "sql",
        "sh", "bash", "zsh",
        "dockerfile", "makefile",
        "html", "css", "scss", "sass",
        "vue", "svelte",
    }
)

SKIP_FILENAMES = frozenset(
    {
        "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
        "composer.lock", "cargo.lock", "poetry.lock",
    }
)


def is_eligible(path: str | None, size_bytes: int, max_file_bytes: int) -> bool:
    if not path or not path.strip():
        return False
    lower = path.replace("\\", "/").lower()

    if any(part in SKIP_DIR_PARTS for part in lower.split("/")):
        return False

    file_name = lower[lower.rfind("/") + 1 :]
    if file_name in SKIP_FILENAMES:
        return False
    if file_name.startswith("."):
        return False
    if size_bytes > max_file_bytes:
        return False
    if file_name in ("dockerfile", "makefile"):
        return True

    dot = file_name.rfind(".")
    if dot < 0:
        return False
    return file_name[dot + 1 :] in ALLOWED_EXTENSIONS


def detect_language(path: str) -> str:
    file_name = path.lower()[path.rfind("/") + 1 :]
    if file_name == "dockerfile":
        return "dockerfile"
    if file_name == "makefile":
        return "makefile"
    dot = file_name.rfind(".")
    if dot < 0:
        return "text"
    return file_name[dot + 1 :]

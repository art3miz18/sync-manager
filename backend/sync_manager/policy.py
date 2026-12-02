"""Portable project paths and exclusions shared with browser clients."""
import fnmatch
import re
import unicodedata
from dataclasses import dataclass

MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 5000
MAX_ENTRIES = 20_000
IGNORE = (
    ".git", ".env", ".env.*", ".envrc", ".secrets", "secrets", "secrets.*",
    "credentials.json", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
    ".venv", "venv", "virtualenv", ".virtualenv", "node_modules", "__pycache__",
    ".cache", "cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ds_store",
    "thumbs.db", ".sync-manager-*", "*.safetensors", "*.gguf", "*.ckpt",
    "*.onnx", "*.pth", "*.pt", "*.h5", "pytorch_model*.bin", "*.weights",
)
RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.I)
HASH = re.compile(r"^[a-f0-9]{64}$")


@dataclass
class Problem(Exception):
    status: int
    message: str


def parts(path: str) -> tuple[str, ...]:
    segments = tuple(path.split("/"))
    if len(path.encode("utf-8", errors="replace")) > 1024 or len(segments) > 32 or any(
        not name or name in (".", "..")
        or len(name.encode("utf-8", errors="replace")) > 255
        or name.endswith((" ", ".")) or RESERVED.match(name)
        or any(ord(c) < 32 or 127 <= ord(c) <= 159 or unicodedata.category(c) == "Cs"
               or c in '<>:"\\|?*' for c in name)
        for name in segments
    ):
        raise Problem(400, "Path is invalid or incompatible with Windows.")
    return segments


def ignored(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name.casefold(), pattern) for pattern in IGNORE)


def project_parts(path: str) -> tuple[str, ...]:
    result = parts(path)
    if any(ignored(name) for name in result):
        raise Problem(400, "Path is excluded by the project ignore policy.")
    return result


def fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold().rstrip(". ")


def digest_header(value: str | None, *, missing: bool = False) -> str | None:
    if missing and value == "-":
        return None
    if value is None or not HASH.fullmatch(value):
        raise Problem(400, "A valid SHA-256 precondition is required.")
    return value

"""Document resolution and reading for the knowledge providers, raising InvalidDocument."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from pathguard import resolve_within

from .config import MAX_LOCAL_DOCUMENT_BYTES
from .errors import InvalidDocument



def resolve_document(source_root: Path, path: str, *, allowed_extensions: frozenset[str]) -> Path:
    return resolve_within(source_root, path, allowed_extensions=allowed_extensions, must_exist=False, error=InvalidDocument)



def read_document(candidate: Path, label: str, *, decoder: Callable[[bytes], str] | None = None) -> str:
    """Read a resolved document as UTF-8, refusing anything past the size bound.

    Source trees hold multi-megabyte binaries; one read must not load them.

    ``decoder`` replaces the strict read for a format that carries its own
    encoding, such as a saved page, so the size bound and the refusals stay
    in one place instead of being restated by each caller that needs one.
    """
    try:
        size = candidate.stat().st_size
    except OSError as exc:
        raise InvalidDocument(f"Unable to read document: {label}") from exc

    if size > MAX_LOCAL_DOCUMENT_BYTES:
        raise InvalidDocument(f"Document exceeds the maximum readable size ({MAX_LOCAL_DOCUMENT_BYTES} bytes): {label}")

    try:
        if decoder is not None:
            return decoder(candidate.read_bytes())

        return candidate.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidDocument(f"Document is not valid UTF-8: {label}") from exc
    except OSError as exc:
        raise InvalidDocument(f"Unable to read document: {label}") from exc



def bounded_read(source: str, path: str, content: str, max_chars: int) -> dict[str, Any]:
    """The tool-shaped read result both providers return, cut to ``max_chars``."""
    truncated = len(content) > max_chars
    content = content[:max_chars]
    return {"source": source, "path": path, "content": content, "truncated": truncated, "content_chars": len(content)}

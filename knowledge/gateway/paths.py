"""Document resolution for the knowledge providers, raising InvalidDocument."""

from __future__ import annotations

from pathlib import Path

from pathguard import resolve_within

from .errors import InvalidDocument



def resolve_document(source_root: Path, path: str, *, allowed_extensions: frozenset[str]) -> Path:
    return resolve_within(source_root, path, allowed_extensions=allowed_extensions, must_exist=False, error=InvalidDocument)

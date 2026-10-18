"""
Document resolution for the knowledge providers.

The containment rules live in the shared :mod:`pathguard`; this adds only
the knowledge-specific error type, so a refused read reports as an
InvalidDocument like every other knowledge failure.
"""

from __future__ import annotations

from pathlib import Path

from pathguard import resolve_within, validate_relative_path  # noqa: F401

from .errors import InvalidDocument


def resolve_document(
    source_root: Path,
    path: str,
    *,
    allowed_extensions: frozenset[str],
) -> Path:
    """Resolve a readable document inside ``source_root``."""
    return resolve_within(
        source_root,
        path,
        allowed_extensions=allowed_extensions,
        must_exist=False,
        error=InvalidDocument,
    )

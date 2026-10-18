"""
Knowledge Gateway configuration.

Two things live here: where Grimoire keeps its data, and which files the
gateway is willing to serve. The second is a security policy, not a
preference -- see :data:`DOCUMENT_EXTENSIONS`.
"""

from __future__ import annotations

import os
from pathlib import Path

# ----------------------------------------------------------------------
# Grimoire endpoint
#
# The gateway only ever speaks to a loopback Grimoire. The base URL is
# derived from the allowed host and port rather than restated, so the two
# cannot drift apart.
# ----------------------------------------------------------------------

ALLOWED_HOST = "127.0.0.1"
ALLOWED_PORT = 8000

GRIMOIRE_BASE_URL = f"http://{ALLOWED_HOST}:{ALLOWED_PORT}"


# ----------------------------------------------------------------------
# Grimoire data layout
#
# Resolved the same way grimoire_app.config does, so the gateway's local
# fast path reads the same tree the running server serves. Getting this
# wrong is not fatal -- reads fall back to Grimoire over HTTP -- but it
# silently loses the fast path, so the environment overrides are honoured.
# ----------------------------------------------------------------------


def _grimoire_home() -> Path:
    override = os.environ.get("GRIMOIRE_HOME")

    if override:
        return Path(override).expanduser()

    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")

    return Path(base) / "grimoire"


GRIMOIRE_ROOT = _grimoire_home()

GRIMOIRE_DATA_DIR = Path(
    os.environ.get("GRIMOIRE_DATA", GRIMOIRE_ROOT / "data")
).expanduser()

GRIMOIRE_SOURCES_DIR = GRIMOIRE_DATA_DIR / "sources"


# ----------------------------------------------------------------------
# Document policy
#
# Mirrors grimoire_app.config.DOC_EXT, whose own comment explains why it
# exists: "document types only, so an exposed server cannot be used to read
# .git/config, .env, keys, source, etc."
#
# The gateway reads local files directly for speed, which bypasses
# Grimoire's own check, so the same allowlist has to be enforced here. Every
# source directory is a git clone; without this, knowledge_read(source, path)
# would serve .git/config and anything else sitting in the tree.
#
# Keep in step with Grimoire when upgrading it.
# ----------------------------------------------------------------------

#: Text formats the gateway can safely decode and return itself.
LOCAL_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".markdown",
        ".mdx",
        ".rst",
        ".yml",
        ".yaml",
        ".txt",
        ".csv",
        ".json",
        ".adoc",
        ".tkape",
        ".mkape",
    }
)

#: Formats Grimoire has to render for us: PDFs need text extraction and
#: notebooks need converting to Markdown. They are valid documents, but the
#: local fast path must defer to /doc rather than return raw bytes.
RENDERED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".ipynb"})

#: Everything the gateway will serve, by any route.
DOCUMENT_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS | RENDERED_EXTENSIONS


# ----------------------------------------------------------------------
# Local knowledge
#
# The operator's own material, kept in the project's knowledge/ directory.
# It is deliberately independent of Grimoire: files are never moved, never
# copied, and never registered in Grimoire's manifest. Manhattan indexes
# them itself, so knowledge/ belongs to the operator and Grimoire stays one
# source among several.
#
# Each immediate subdirectory is one source, named after the folder.
# ----------------------------------------------------------------------

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent

#: Subdirectories of knowledge/ that hold code, not documents.
EXCLUDED_KNOWLEDGE_DIRS: frozenset[str] = frozenset(
    {
        "gateway",
        "offensive-security",
        "__pycache__",
    }
)

#: Manhattan's own full-text index. Written only by the operator running
#: knowledge-index; the agent has no path that writes here.
KNOWLEDGE_INDEX_PATH = (
    Path(os.environ.get("MANHATTAN_STATE_DIR", Path.home() / ".local" / "state" / "manhattan"))
    .expanduser()
    / "knowledge.db"
)

#: Directory names skipped when walking a local source.
SKIPPED_SUBDIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".github",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        ".idea",
        ".vscode",
    }
)

#: Extensions indexed from local sources. PDFs and images can live in
#: knowledge/ but are not indexed: extracting PDF text would mean running a
#: subprocess, and the local model reads text only.
INDEXABLE_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS


# ----------------------------------------------------------------------
# Limits
# ----------------------------------------------------------------------

DEFAULT_LIMIT = 5
MAX_LIMIT = 8

MAX_DOCUMENT_CHARS = 8_000
MAX_CONTEXT_CHARS = 24_000

#: Maximum characters in a search snippet.
MAX_SNIPPET_CHARS = 600

HTTP_TIMEOUT = 5

#: Ceiling on a locally read document, mirroring the HTTP response cap. The
#: source tree contains multi-megabyte binaries and archives; without this a
#: single read could pull tens of megabytes into memory.
MAX_LOCAL_DOCUMENT_BYTES = 2_000_000

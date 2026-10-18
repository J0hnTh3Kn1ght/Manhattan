"""Knowledge Gateway configuration: Grimoire's location and the document policy."""

from __future__ import annotations

from os import environ
from pathlib import Path

# ----------------------------------------------------------------------
# Grimoire endpoint
#
# Loopback only. The URL is derived from host and port so they cannot drift.
# ----------------------------------------------------------------------

ALLOWED_HOST = "127.0.0.1"
ALLOWED_PORT = 8000

GRIMOIRE_BASE_URL = f"http://{ALLOWED_HOST}:{ALLOWED_PORT}"



# ----------------------------------------------------------------------
# Grimoire data layout
#
# Resolved like grimoire_app.config, so the local fast path reads the tree
# the server serves. A mismatch only loses the fast path; reads fall back
# to HTTP.
# ----------------------------------------------------------------------



def _grimoire_home() -> Path:
    override = environ.get("GRIMOIRE_HOME")

    if override:
        return Path(override).expanduser()

    base = environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")

    return Path(base) / "grimoire"



GRIMOIRE_ROOT = _grimoire_home()

GRIMOIRE_DATA_DIR = Path(environ.get("GRIMOIRE_DATA", GRIMOIRE_ROOT / "data")).expanduser()

GRIMOIRE_SOURCES_DIR = GRIMOIRE_DATA_DIR / "sources"


# ----------------------------------------------------------------------
# Document policy
#
# Mirrors grimoire_app.config.DOC_EXT. Local reads bypass Grimoire's own
# check, and every source is a git clone, so without this allowlist
# knowledge_read could serve .git/config, .env or keys.
#
# Keep in step with Grimoire when upgrading it.
# ----------------------------------------------------------------------

#: Text formats the gateway decodes and returns itself.
LOCAL_TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".mdx", ".rst", ".yml", ".yaml", ".txt", ".csv", ".json", ".adoc", ".tkape", ".mkape"})

#: Rendered by Grimoire (text extraction, notebook conversion), never read raw.
RENDERED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".ipynb"})

DOCUMENT_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS | RENDERED_EXTENSIONS


# ----------------------------------------------------------------------
# Local knowledge
#
# The operator's own documents in knowledge/, one source per subdirectory,
# indexed by Manhattan and never registered with Grimoire.
# ----------------------------------------------------------------------

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent

#: Subdirectories of knowledge/ that hold code, not documents.
EXCLUDED_KNOWLEDGE_DIRS: frozenset[str] = frozenset({"gateway", "offensive-security", "__pycache__"})

#: Written only by knowledge-index; the agent has no path that writes here.
KNOWLEDGE_INDEX_PATH = Path(environ.get("MANHATTAN_STATE_DIR", Path.home() / ".local" / "state" / "manhattan")).expanduser() / "knowledge.db"

SKIPPED_SUBDIRS: frozenset[str] = frozenset({".git", ".github", "__pycache__", "node_modules", ".venv", "venv", ".idea", ".vscode"})

#: PDFs and images may live in knowledge/ but are not indexed locally.
INDEXABLE_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS


# ----------------------------------------------------------------------
# Limits
# ----------------------------------------------------------------------

DEFAULT_LIMIT = 5
MAX_LIMIT = 8

MAX_DOCUMENT_CHARS = 8_000
MAX_CONTEXT_CHARS = 24_000

MAX_SNIPPET_CHARS = 600

HTTP_TIMEOUT = 5

#: Source trees hold multi-megabyte binaries; one read must not load them.
MAX_LOCAL_DOCUMENT_BYTES = 2_000_000

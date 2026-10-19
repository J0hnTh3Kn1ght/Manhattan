"""Knowledge Gateway configuration: Grimoire's location and the document policy."""

from __future__ import annotations

from os import environ
from pathlib import Path

from pathguard import STATE_DIR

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



def _grimoire_data() -> Path:
    """GRIMOIRE_DATA, else GRIMOIRE_HOME/data, else $XDG_DATA_HOME/grimoire/data."""
    if "GRIMOIRE_DATA" in environ:
        return Path(environ["GRIMOIRE_DATA"]).expanduser()

    home = environ.get("GRIMOIRE_HOME")
    home = Path(home).expanduser() if home else Path(environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "grimoire"

    return home / "data"



GRIMOIRE_SOURCES_DIR = _grimoire_data() / "sources"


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
KNOWLEDGE_INDEX_PATH = STATE_DIR / "knowledge.db"

SKIPPED_SUBDIRS: frozenset[str] = frozenset({".git", ".github", "__pycache__", "node_modules", ".venv", "venv", ".idea", ".vscode"})


# ----------------------------------------------------------------------
# Limits
# ----------------------------------------------------------------------

DEFAULT_LIMIT = 5
MAX_LIMIT = 8

# Tool reads, also declared in the knowledge_read schema and bounding
# agent.read_chars. read() itself stays lossless.
MIN_TOOL_READ_CHARS = 1_000
DEFAULT_TOOL_READ_CHARS = 12_000
MAX_TOOL_READ_CHARS = 16_000

MAX_SNIPPET_CHARS = 600

HTTP_TIMEOUT = 5

MAX_LOCAL_DOCUMENT_BYTES = 2_000_000

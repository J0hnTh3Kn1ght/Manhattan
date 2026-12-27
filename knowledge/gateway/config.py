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

#: Source files a local folder may hold. A cloned tool is mostly code with one
#: README, so indexing documents alone loses almost all of it.
#:
#: Grimoire indexes none of these, so the set is Manhattan's alone and stays
#: out of DOCUMENT_EXTENSIONS, which must keep mirroring Grimoire's DOC_EXT.
#: None of them admits a secret the document allowlist was holding back:
#: .env carries its own suffix, and a key or .git/config has none at all.
LOCAL_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".asm", ".bash", ".bat", ".c", ".cc", ".cmd", ".cpp", ".cs", ".go", ".h", ".hpp", ".java",
        ".js", ".jsx", ".kt", ".lua", ".mjs", ".nse", ".php", ".pl", ".ps1", ".psd1", ".psm1",
        ".py", ".rb", ".rs", ".rules", ".s", ".sh", ".sql", ".swift", ".ts", ".tsx", ".vbs",
        ".yar", ".yara", ".zsh",
    }
)

#: Saved pages, the commonest way a corpus arrives that is not a git clone.
#: Reduced to their text on the way in and on the way out, by gateway.markup.
LOCAL_MARKUP_EXTENSIONS: frozenset[str] = frozenset({".html", ".htm", ".xhtml"})

#: What a local source indexes and serves. PDFs and notebooks are absent on
#: purpose: only Grimoire renders them, and it never sees a local source.
LOCAL_DOCUMENT_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS | LOCAL_CODE_EXTENSIONS | LOCAL_MARKUP_EXTENSIONS

#: A minified bundle is one unreadable line that would dominate the index.
MINIFIED_MARKER = ".min."

#: The only formats where a leading "#" is a heading and not a comment. YAML,
#: shell and Python all open comments with it, so a generated-file banner or a
#: shebang would otherwise be indexed as the document's title.
HEADING_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".mdx"})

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

#: Longer than this and the page put its first paragraph in <title>. Here and
#: not in markup.py because both title paths bound themselves by it: a saved
#: page's <title> and a Markdown file's first heading.
MAX_TITLE_CHARS = 200

HTTP_TIMEOUT = 5

MAX_LOCAL_DOCUMENT_BYTES = 2_000_000

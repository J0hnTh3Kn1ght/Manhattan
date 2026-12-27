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
# Resolved like grimoire_app.config, so the local fast path reads the tree the server serves.
# A mismatch only loses the fast path, and reads fall back to HTTP.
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
# HTML
#
# Shared by both parsers: markup.py reduces a saved page, gateway.py reduces Grimoire's own HTML.
# They disagree on nothing a reader would notice, so one list is maintained instead of two that drift.
# ----------------------------------------------------------------------

# Code, styling or inert markup, never prose.
# Not "head": nothing in it reaches handle_data uncovered, and real pages leave it unclosed, which swallowed everything after it.
HTML_DISCARDED_ELEMENTS: frozenset[str] = frozenset({"script", "style", "noscript", "template", "svg"})

# End a line of prose, or "<li>one</li><li>two</li>" indexes as "onetwo".
HTML_BLOCK_ELEMENTS: frozenset[str] = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
        "main", "nav", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th",
        "thead", "tr", "ul",
    }
)


# ----------------------------------------------------------------------
# Document policy
#
# Mirrors grimoire_app.config.DOC_EXT. Local reads bypass Grimoire's own check, and every source is a git clone.
# Without this allowlist knowledge_read could serve .git/config, .env or keys.
#
# Keep in step with Grimoire when upgrading it.
# ----------------------------------------------------------------------

# Text formats the gateway decodes and returns itself.
LOCAL_TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".mdx", ".rst", ".yml", ".yaml", ".txt", ".csv", ".json", ".adoc", ".tkape", ".mkape"})

# Rendered by Grimoire (text extraction, notebook conversion), never read raw.
RENDERED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".ipynb"})

DOCUMENT_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS | RENDERED_EXTENSIONS


# ----------------------------------------------------------------------
# Local knowledge
#
# The operator's own documents in knowledge/, one source per subdirectory, indexed by Manhattan and never registered with Grimoire.
# ----------------------------------------------------------------------

# Source files a local folder may hold
LOCAL_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".asm", ".bash", ".bat", ".c", ".cc", ".cmd", ".cpp", ".cs", ".go", ".h", ".hpp", ".java",
        ".js", ".jsx", ".kt", ".lua", ".mjs", ".nse", ".php", ".pl", ".ps1", ".psd1", ".psm1",
        ".py", ".rb", ".rs", ".rules", ".s", ".sh", ".sql", ".swift", ".ts", ".tsx", ".vbs",
        ".yar", ".yara", ".zsh",
    }
)

# Saved pages, the commonest corpus that is not a git clone. Reduced to text on the way in and out, by gateway.markup.
LOCAL_MARKUP_EXTENSIONS: frozenset[str] = frozenset({".html", ".htm", ".xhtml"})

# What a local source indexes and serves. PDFs and notebooks are absent: only Grimoire renders them, and it never sees a local source.
LOCAL_DOCUMENT_EXTENSIONS: frozenset[str] = LOCAL_TEXT_EXTENSIONS | LOCAL_CODE_EXTENSIONS | LOCAL_MARKUP_EXTENSIONS

# A minified bundle is one unreadable line that would dominate the index.
MINIFIED_MARKER = ".min."

HEADING_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".mdx"})

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent

# Subdirectories of knowledge/ that hold code, not documents.
EXCLUDED_KNOWLEDGE_DIRS: frozenset[str] = frozenset({"gateway", "offensive-security", "__pycache__"})

# Written only by knowledge-index.
KNOWLEDGE_INDEX_PATH = STATE_DIR / "knowledge.db"

SKIPPED_SUBDIRS: frozenset[str] = frozenset({".git", ".github", "__pycache__", "node_modules", ".venv", "venv", ".idea", ".vscode"})


# ----------------------------------------------------------------------
# Limits
# ----------------------------------------------------------------------

DEFAULT_LIMIT = 5
MAX_LIMIT = 8

# Tool reads, also declared in the knowledge_read schema and bounding agent.read_chars. read() itself stays lossless.
MIN_TOOL_READ_CHARS = 1_000
DEFAULT_TOOL_READ_CHARS = 12_000
MAX_TOOL_READ_CHARS = 16_000

MAX_SNIPPET_CHARS = 600

# Longer than this and the page put its first paragraph in <title>.
# Here, not in markup.py, because both title paths use it: <title> and a Markdown heading.
MAX_TITLE_CHARS = 200

HTTP_TIMEOUT = 5

MAX_LOCAL_DOCUMENT_BYTES = 2_000_000



def _bounded_count(value: int, name: str, ceiling: int) -> int:
    """A positive integer, clamped to ``ceiling``. Raises ValueError naming the argument."""
    # bool subclasses int: limit=True must not mean one result.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer.")

    if value < 1:
        raise ValueError(f"{name} must be greater than zero.")

    return min(value, ceiling)



def bounded_limit(limit: int) -> int:
    """A result count both providers accept. The schema's own maximum is advisory."""
    return _bounded_count(limit, "limit", MAX_LIMIT)



def bounded_max_chars(max_chars: int | None) -> int:
    """A tool read size. ``None`` asks for the default rather than the ceiling."""
    if max_chars is None:
        return DEFAULT_TOOL_READ_CHARS

    return _bounded_count(max_chars, "max_chars", MAX_TOOL_READ_CHARS)

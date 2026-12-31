"""Workspace policy. Everything here narrows what a write can touch."""

from __future__ import annotations

from pathlib import Path

from pathguard import STATE_DIR

# Each immediate subdirectory is one project. The Manhattan source is outside it, so the agent cannot edit its own boundary.
WORKSPACE_DIR = Path(__file__).resolve().parent.parent / "projects"

# Never entered, even inside a project. `.git` hooks run on ordinary git commands and would turn a write into execution.
FORBIDDEN_DIRS: frozenset[str] = frozenset({".git", ".hg", ".svn", ".ssh", ".gnupg", ".venv", "venv", "node_modules", "__pycache__"})

# Secrets, or files other tools execute without anyone reviewing them.
FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {".env", ".envrc", ".netrc", ".bashrc", ".bash_profile", ".profile", ".zshrc", "authorized_keys", "id_rsa", "id_ed25519", "known_hosts"}
)

# Key material, and formats meant to be executed or loaded.
FORBIDDEN_SUFFIXES: frozenset[str] = frozenset({".pem", ".key", ".p12", ".pfx", ".crt", ".so", ".dll", ".dylib", ".exe", ".bin", ".pyc"})

# Ordinary project text.
# Not an execution boundary: the approval diff is what tells wanted code from unwanted code.
WRITABLE_EXTENSIONS: frozenset[str] = frozenset(
    {
        # code
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".c", ".h",
        ".cpp", ".hpp", ".cc", ".java", ".kt", ".rb", ".php", ".lua", ".sql", ".r", ".swift",
        ".scala", ".ex",
        # shell and config
        ".sh", ".bash", ".zsh", ".fish", ".ps1", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg",
        ".conf", ".env_example",
        # markup and text
        ".md", ".markdown", ".rst", ".txt", ".csv", ".tsv", ".html", ".htm", ".css", ".scss",
        ".xml", ".svg",
    }
)

WRITABLE_NAMES: frozenset[str] = frozenset(
    {"Makefile", "Dockerfile", "Justfile", "Procfile", "README", "LICENSE", "CHANGELOG", ".gitignore", ".dockerignore", ".editorconfig"}
)

MAX_WRITE_BYTES = 256_000

MAX_READ_BYTES = 2_000_000

# Bounds a runaway loop and the number of approval prompts.
MAX_WRITES_PER_TURN = 20

# Edits in one workspace_edit call, so its diff stays reviewable.
MAX_EDITS_PER_CALL = 32

# Files one listing or search looks at, readable or not.
MAX_SCAN_FILES = 20_000

# Bounds a search on a slow disk.
MAX_SEARCH_SECONDS = 10

# A one-character query matches almost every file.
MIN_SEARCH_CHARS = 2

# Matching lines one search returns. The caller bounds their size.
MAX_SEARCH_RESULTS = 200

# Characters kept of a matching line.
MAX_SEARCH_LINE_CHARS = 200

# Outside the project, out of reach of its symlinks and of its git status.
BACKUP_DIR = STATE_DIR / "workspace-backups"

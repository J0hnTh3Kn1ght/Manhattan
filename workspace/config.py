"""Workspace policy. Everything here narrows what a write can touch."""

from __future__ import annotations

from pathlib import Path

from pathguard import STATE_DIR

#: Each immediate subdirectory is one project. The Manhattan source is
#: outside it, so the agent cannot edit its own boundary.
WORKSPACE_DIR = Path(__file__).resolve().parent.parent / "projects"

#: Never entered, even inside a project. `.git` hooks run on ordinary git
#: commands and would turn a write into execution.
FORBIDDEN_DIRS: frozenset[str] = frozenset({".git", ".hg", ".svn", ".ssh", ".gnupg", ".venv", "venv", "node_modules", "__pycache__"})

#: Secrets, or files other tools execute without anyone reviewing them.
FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {".env", ".envrc", ".netrc", ".bashrc", ".bash_profile", ".profile", ".zshrc", "authorized_keys", "id_rsa", "id_ed25519", "known_hosts"}
)

#: Key material, and formats meant to be executed or loaded.
FORBIDDEN_SUFFIXES: frozenset[str] = frozenset({".pem", ".key", ".p12", ".pfx", ".crt", ".so", ".dll", ".dylib", ".exe", ".bin", ".pyc"})

#: An allowlist of ordinary project text. It is not an execution boundary:
#: .sh, .py and Makefile are allowed, and the approval diff is what tells
#: wanted code from unwanted code.
WRITABLE_EXTENSIONS: frozenset[str] = frozenset(
    {
        # code
        ".py",
        ".pyi",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".go",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".java",
        ".kt",
        ".rb",
        ".php",
        ".lua",
        ".sql",
        ".r",
        ".swift",
        ".scala",
        ".ex",
        # shell and config
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".toml",
        ".yaml",
        ".yml",
        ".json",
        ".ini",
        ".cfg",
        ".conf",
        ".env_example",
        # markup and text
        ".md",
        ".markdown",
        ".rst",
        ".txt",
        ".csv",
        ".tsv",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".xml",
        ".svg",
    }
)

WRITABLE_NAMES: frozenset[str] = frozenset(
    {"Makefile", "Dockerfile", "Justfile", "Procfile", "README", "LICENSE", "CHANGELOG", ".gitignore", ".dockerignore", ".editorconfig"}
)

MAX_WRITE_BYTES = 256_000

MAX_READ_BYTES = 512_000

#: Bounds a runaway loop and the number of approval prompts.
MAX_WRITES_PER_TURN = 20

#: Edits applied by one workspace_edit call. Bounds a malformed request and
#: keeps the resulting diff reviewable.
MAX_EDITS_PER_CALL = 32

MAX_LIST_ENTRIES = 400

#: A one-character query matches almost every file and still costs a full scan.
MIN_SEARCH_CHARS = 2

#: Files one search looks at, readable or not. Bounds the walk itself, so a
#: tree of binaries cannot be traversed to the end for free.
MAX_SEARCH_FILES = 600

#: Matching lines one search returns. Bounds what it adds to the context.
MAX_SEARCH_RESULTS = 60

#: Characters of match data one search may return. The count above is not a
#: bound on size: 60 clipped lines serialize past the model's tool-result cap,
#: and a search result has no free-text field, so the agent layer refuses an
#: oversized one whole instead of trimming it. The search bounds itself.
MAX_SEARCH_PAYLOAD_CHARS = 6_000

#: A matching line is clipped to this: a minified bundle is one very long line.
MAX_SEARCH_LINE_CHARS = 200

#: Outside the project, so a planted symlink cannot redirect the copy and
#: backups do not show up in the project's git status.
BACKUP_DIR = STATE_DIR / "workspace-backups"

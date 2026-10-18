"""
Workspace configuration.

This is a security policy, not a preference. Everything here narrows what a
write can touch, and widening any of it is a deliberate decision about what
the model is allowed to do to your disk.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Root of the writable area. Each immediate subdirectory is one project.
#: Nothing outside this tree is reachable, including the Manhattan source
#: itself -- the agent must not be able to edit its own boundary.
WORKSPACE_DIR = Path(__file__).resolve().parent.parent / "projects"

#: Directories never entered, even inside a project. `.git` matters most:
#: its hooks execute on ordinary git commands, which would turn a file write
#: into code execution the agent is otherwise denied.
FORBIDDEN_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".ssh",
        ".gnupg",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
    }
)

#: Filenames never written, whatever the directory. These hold secrets or
#: are executed by other tools without anyone looking at them again.
FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".envrc",
        ".netrc",
        ".bashrc",
        ".bash_profile",
        ".profile",
        ".zshrc",
        "authorized_keys",
        "id_rsa",
        "id_ed25519",
        "known_hosts",
    }
)

#: Suffixes never written: key material, and formats whose whole purpose is
#: to be executed or loaded by something else.
FORBIDDEN_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".crt",
        ".so",
        ".dll",
        ".dylib",
        ".exe",
        ".bin",
        ".pyc",
    }
)

#: Text formats the agent may write. An allowlist rather than a denylist:
#: the question "can the model create this kind of file" should have a
#: readable answer, and new formats should be added on purpose.
#:
#: Note what this list is *not*: it is not an execution boundary. It permits
#: .sh, .py and Makefile, all of which the operator may later run. Nothing
#: here can tell wanted code from unwanted code -- the approval diff is what
#: does that. The list exists to keep the agent to ordinary project text, so
#: it cannot drop a binary, a key, or some format nobody will read.
WRITABLE_EXTENSIONS: frozenset[str] = frozenset(
    {
        # code
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
        ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".cc", ".java", ".kt",
        ".rb", ".php", ".lua", ".sql", ".r", ".swift", ".scala", ".ex",
        # shell and config
        ".sh", ".bash", ".zsh", ".fish", ".ps1",
        ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".conf", ".env_example",
        # markup and text
        ".md", ".markdown", ".rst", ".txt", ".csv", ".tsv",
        ".html", ".htm", ".css", ".scss", ".xml", ".svg",
    }
)

#: Extensionless files that are still ordinary project text.
WRITABLE_NAMES: frozenset[str] = frozenset(
    {
        "Makefile",
        "Dockerfile",
        "Justfile",
        "Procfile",
        "README",
        "LICENSE",
        "CHANGELOG",
        ".gitignore",
        ".dockerignore",
        ".editorconfig",
    }
)

#: Largest file the agent may write, in bytes.
MAX_WRITE_BYTES = 256_000

#: Largest file the agent may read back from a project.
MAX_READ_BYTES = 512_000

#: Most files a single turn may write. Bounds the damage of a runaway loop
#: and keeps an approval prompt from becoming an endless stream.
MAX_WRITES_PER_TURN = 20

#: Entries returned by one listing.
MAX_LIST_ENTRIES = 400

#: Where previous versions are kept. Outside the project on purpose: writing
#: them beside the file let a planted symlink redirect the copy out of the
#: tree, and littered the operator's git status with hidden files.
BACKUP_DIR = (
    Path(os.environ.get("MANHATTAN_STATE_DIR", Path.home() / ".local" / "state" / "manhattan"))
    .expanduser()
    / "workspace-backups"
)

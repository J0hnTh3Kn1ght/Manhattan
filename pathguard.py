"""Safe path resolution shared by every filesystem boundary, and the state directory they write under.

Symlinks are refused outright, so an extension check made on the requested
name always applies to the file that is actually opened.
"""

from __future__ import annotations

from os import environ
from re import ASCII, fullmatch
from pathlib import Path, PurePosixPath

#: Input history, transcripts, workspace backups and the knowledge index.
#: MANHATTAN_STATE_DIR moves all of them at once.
STATE_DIR = Path(environ.get("MANHATTAN_STATE_DIR", "").strip() or Path.home() / ".local" / "state" / "manhattan").expanduser()





class UnsafePath(ValueError):
    """Raised when a path cannot be resolved safely inside its root."""





def validate_segment_name(value: str, *, label: str = "name", strip: bool = True, allow_leading_dot: bool = True) -> str:
    """Validate a single directory name: a knowledge source or a project.

    ``strip`` tolerates padding; the workspace disables it so a listed project
    name is always one that can be opened.
    """
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string.")

    if strip:
        value = value.strip()

    if not value:
        raise ValueError(f"{label} cannot be empty.")

    if len(value) > 128:
        raise ValueError(f"{label} exceeds the maximum length of 128 characters.")

    # "." resolves to the containing root and would read across every source.
    if value in {".", ".."}:
        raise ValueError(f"Invalid {label}.")

    if not fullmatch(r"[\w.-]+", value, ASCII):
        raise ValueError(f"Invalid {label}.")

    if not allow_leading_dot and value.startswith("."):
        raise ValueError(f"Invalid {label}.")

    return value



def validate_relative_path(path: str) -> PurePosixPath:
    """Validate a path as a string, before touching the filesystem."""
    if not isinstance(path, str):
        raise ValueError("path must be a string.")

    if len(path) > 2048:
        raise ValueError("path exceeds the maximum length of 2048 characters.")

    # Shown in the write-approval prompt: control, format and separator
    # characters could forge lines or disguise the filename there.
    if not path.isprintable():
        raise ValueError("path contains a control or invisible character.")

    path = path.strip()

    if not path:
        raise ValueError("path cannot be empty.")

    pure = PurePosixPath(path.replace("\\", "/"))

    if pure.is_absolute():
        raise ValueError("Absolute paths are not allowed.")

    if ".." in pure.parts:
        raise ValueError("Parent-directory traversal is not allowed.")

    if not pure.parts:
        raise ValueError("path cannot be empty.")

    return pure



def resolve_within(root: Path, path: str, *, allowed_extensions: frozenset[str] | None = None, must_exist: bool = True, error: type[Exception] = UnsafePath) -> Path:
    """Resolve ``path`` inside ``root`` without following any symlink, or raise ``error``.

    ``must_exist=False`` is the write case: the file may be new, but every
    existing component leading to it is still checked.
    """
    try:
        relative = validate_relative_path(path)
    except ValueError as exc:
        raise error(str(exc)) from exc

    if allowed_extensions is not None:
        if relative.suffix.lower() not in allowed_extensions:
            raise error(f"Not an allowed file type. Allowed: {', '.join(sorted(allowed_extensions))}.")

    # Each component is checked, so a link anywhere on the path is caught. With
    # links and ".." refused, the walked path is already the real one.
    probe = root.resolve()

    try:
        for part in relative.parts:
            probe = probe / part

            if probe.is_symlink():
                raise error("Symbolic links are not allowed.")

        if must_exist and not probe.exists():
            raise error("No such file.")
    except OSError as exc:
        # ENAMETOOLONG, EACCES on a parent directory, and the like.
        raise error(f"Path cannot be inspected: {exc.strerror or exc}.") from exc

    return probe

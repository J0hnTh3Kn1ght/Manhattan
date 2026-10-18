"""
Safe path resolution, shared by every Manhattan boundary.

Each capability that touches the filesystem faces the same problem: turn a
model-supplied ``(root, relative path)`` pair into a real path, without that
path ever being something other than an intended file inside the intended
tree.

It lives in one place because a boundary that duplicates its containment
logic eventually disagrees with itself. Symlinks are refused outright: an
in-tree ``notes.md -> .git/config`` link would otherwise pass an extension
check made on the requested name and serve the git config.

Reading and writing share the resolution rules. They differ only in whether
the file has to exist yet.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

MAX_PATH_LENGTH = 2048


class UnsafePath(ValueError):
    """Raised when a path cannot be resolved safely inside its root."""


#: Characters allowed in a source or project name.
_NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
)

MAX_NAME_LENGTH = 128


def validate_segment_name(
    value: str,
    *,
    label: str = "name",
    strip: bool = True,
    allow_leading_dot: bool = True,
) -> str:
    """
    Validate a single directory name -- a knowledge source or a project.

    One rule in one place. Three copies of this existed, and the containment
    bug they shared (accepting ".", which resolves to the parent root and
    collapses per-source scoping) had to be found and fixed in each.

    ``strip`` is the one real difference between callers: the knowledge
    providers tolerate padding, while the workspace refuses it so a listed
    project name is always one that can actually be opened.
    """
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string.")

    if strip:
        value = value.strip()

    if not value:
        raise ValueError(f"{label} cannot be empty.")

    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(
            f"{label} exceeds the maximum length of {MAX_NAME_LENGTH} characters."
        )

    # "." and ".." pass any character check but are directory references, not
    # names: "." resolves to the containing root and would let one call read
    # across every source.
    if value in {".", ".."}:
        raise ValueError(f"Invalid {label}.")

    if not set(value) <= _NAME_CHARS:
        raise ValueError(f"Invalid {label}.")

    if not allow_leading_dot and value.startswith("."):
        raise ValueError(f"Invalid {label}.")

    return value


def validate_relative_path(path: str) -> PurePosixPath:
    """
    Validate a path as a string, before touching the filesystem.

    Rejects absolute paths, parent traversal, NUL bytes and empty input.
    """
    if not isinstance(path, str):
        raise ValueError("path must be a string.")

    if len(path) > MAX_PATH_LENGTH:
        raise ValueError(
            f"path exceeds the maximum length of {MAX_PATH_LENGTH} characters."
        )

    # The model chooses this string and it is rendered in the write-approval
    # prompt. A newline, ESC, 8-bit CSI (U+009B) or bidi override (U+202E)
    # would let it forge lines or disguise the filename there, defeating the
    # human check the write design depends on. isprintable() refuses every
    # control, format and separator character except the plain space.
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


def resolve_within(
    root: Path,
    path: str,
    *,
    allowed_extensions: frozenset[str] | None = None,
    must_exist: bool = True,
    error: type[Exception] = UnsafePath,
) -> Path:
    """
    Resolve ``path`` to a real location inside ``root``.

    Raises ``error`` unless the result is contained by ``root``, reached
    without following any symbolic link, and (when ``allowed_extensions`` is
    given) carries an allowed suffix.

    Symlinks are refused outright rather than merely contained. A link that
    stays inside the tree is still a way to make one name resolve to a
    different file, which is exactly how the extension allowlist was
    defeated.

    ``must_exist=False`` is the write case: the file itself may be new, but
    every existing component leading to it is still checked.
    """
    try:
        relative = validate_relative_path(path)
    except ValueError as exc:
        raise error(str(exc)) from exc

    if allowed_extensions is not None:
        if relative.suffix.lower() not in allowed_extensions:
            raise error(
                "Not an allowed file type. Allowed: "
                f"{', '.join(sorted(allowed_extensions))}."
            )

    # Walk component by component so a link anywhere along the path is
    # caught, not just one on the final name. With links refused and ".."
    # rejected above, the walked path is already the real one: no resolve()
    # or containment re-check can fail after this.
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

"""
The writable workspace.

Manhattan's only route to modifying disk, and deliberately a narrow one:

* writes are confined to ``projects/<project>/`` and cannot escape it;
* symlinks are refused, so no link can redirect a write out of the tree;
* ``.git`` and friends are never entered, so the agent cannot author a hook
  that runs *unprompted* on the operator's next ordinary git command;
* secrets and binaries are refused by name and by suffix;
* every write is proposed to an :class:`ApprovalPolicy` first;
* the previous content is kept, so any change can be undone.

What this does and does not guarantee, stated plainly:

The agent cannot execute anything. It has no shell, and nothing in this
module runs a subprocess.

It *can* author files the operator may later run themselves -- a shell
script, a Makefile, a Python module. That is the point of a coding bridge,
and no allowlist can separate "code you asked for" from "code you did not"
by file type. What separates them is the approval step: the operator reads
the diff before it lands. The ``.git`` exclusion is narrower and different
in kind -- it covers the case where *no one* looks again, because the file
runs on a command the operator thinks is unrelated.
"""

from __future__ import annotations

import os
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pathguard import (
    resolve_within,
    validate_relative_path,
    validate_segment_name,
)

from .approval import ApprovalPolicy, DenyAll, WriteRequest
from .config import (
    BACKUP_DIR,
    FORBIDDEN_DIRS,
    FORBIDDEN_NAMES,
    FORBIDDEN_SUFFIXES,
    MAX_LIST_ENTRIES,
    MAX_READ_BYTES,
    MAX_WRITE_BYTES,
    MAX_WRITES_PER_TURN,
    WORKSPACE_DIR,
    WRITABLE_EXTENSIONS,
    WRITABLE_NAMES,
)
from .errors import WorkspaceRefused, WriteDenied


def _current_umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


@dataclass(frozen=True)
class WriteResult:
    """What a completed write did."""

    project: str
    path: str
    created: bool
    bytes_written: int
    backup: Path | None


def _validate_project(project: str) -> str:
    """
    Validate a project name.

    Does not strip, unlike the knowledge side: a name is either exactly a
    directory in the workspace or it is not one. Accepting " demo " and
    resolving it to "demo" let the listing advertise names that then failed
    to open.
    """
    return validate_segment_name(
        project,
        label="project name",
        strip=False,
        allow_leading_dot=False,
    )


def _is_permitted(relative: Path) -> bool:
    """True when the path is one the agent may see and write. Never raises."""
    try:
        _check_writable_name(relative)
    except WorkspaceRefused:
        return False

    return True


def _check_writable_name(relative: Path) -> None:
    """Refuse paths that are secrets, binaries, or executed by other tools."""
    for part in relative.parts[:-1]:
        if part in FORBIDDEN_DIRS or part.startswith("."):
            raise WorkspaceRefused(
                f"Writes are not allowed inside {part}/."
            )

    name = relative.name

    if name in FORBIDDEN_NAMES:
        raise WorkspaceRefused(f"{name} is not a file the agent may write.")

    suffix = relative.suffix.lower()

    if suffix in FORBIDDEN_SUFFIXES:
        raise WorkspaceRefused(f"{suffix} files are not writable.")

    if name in WRITABLE_NAMES:
        return

    if suffix not in WRITABLE_EXTENSIONS:
        raise WorkspaceRefused(
            "Not a writable file type. The agent writes ordinary project "
            "text: source, config, and documentation."
        )


class Workspace:
    """Read and write the operator's projects, under approval."""

    def __init__(
        self,
        root: Path | None = None,
        approval: ApprovalPolicy | None = None,
    ) -> None:
        self.root = (root or WORKSPACE_DIR).resolve()
        #: Refusing by default matters: a front-end that forgets to supply a
        #: policy gets no writes, rather than unreviewed ones.
        self.approval: ApprovalPolicy = approval or DenyAll()
        #: ``project/path`` of every file saved this turn, in order.
        self.turn_writes: list[str] = []

    # ------------------------------------------------------------------
    # Turn accounting
    # ------------------------------------------------------------------

    def begin_turn(self) -> None:
        self.turn_writes = []

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def projects(self) -> tuple[str, ...]:
        if not self.root.is_dir():
            return ()

        found = []

        for entry in sorted(self.root.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue

            if entry.name.startswith(".") or entry.name in FORBIDDEN_DIRS:
                continue

            try:
                found.append(_validate_project(entry.name))
            except ValueError:
                continue

        return tuple(found)

    def _project_root(self, project: str) -> Path:
        project = _validate_project(project)
        candidate = self.root / project

        if candidate.is_symlink():
            raise WorkspaceRefused("Symbolic links are not allowed.")

        candidate = candidate.resolve()

        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise WorkspaceRefused("Project escapes the workspace root.") from exc

        if not candidate.is_dir():
            raise WorkspaceRefused(f"Unknown project: {project}")

        return candidate

    # ------------------------------------------------------------------
    # Listing
    # ------------------------------------------------------------------

    def list_files(self, project: str) -> list[dict[str, Any]]:
        """List the files in a project, skipping what cannot be written."""
        root = self._project_root(project)
        entries: list[dict[str, Any]] = []
        stack = [root]

        while stack and len(entries) < MAX_LIST_ENTRIES:
            directory = stack.pop()

            try:
                children = sorted(directory.iterdir())
            except OSError:
                continue

            for child in children:
                if child.is_symlink():
                    continue

                if child.is_dir():
                    if child.name in FORBIDDEN_DIRS or child.name.startswith("."):
                        continue

                    stack.append(child)
                    continue

                relative = child.relative_to(root)

                # Listing a file the agent may never touch only tells it the
                # secret exists and invites a read it cannot have.
                if not _is_permitted(relative):
                    continue

                try:
                    size = child.stat().st_size
                except OSError:
                    continue

                entries.append(
                    {
                        "path": relative.as_posix(),
                        "bytes": size,
                    }
                )

                if len(entries) >= MAX_LIST_ENTRIES:
                    break

        entries.sort(key=lambda item: item["path"])
        return entries

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def read(self, project: str, path: str) -> str:
        """
        Read a project file.

        Reading is bounded by the same rules as writing: the agent should
        not be able to use the workspace to pull secrets out of a project
        either.
        """
        _, _, candidate = self._locate(project, path, must_exist=True)

        if not candidate.is_file():
            raise WorkspaceRefused(f"Not a file: {project}/{path}")

        if candidate.stat().st_size > MAX_READ_BYTES:
            raise WorkspaceRefused(
                f"File exceeds the maximum readable size ({MAX_READ_BYTES} bytes)."
            )

        try:
            return candidate.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceRefused(
                f"Not a UTF-8 text file: {project}/{path}"
            ) from exc
        except OSError as exc:
            raise WorkspaceRefused(f"Unable to read {project}/{path}") from exc

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def _locate(
        self, project: str, path: str, *, must_exist: bool
    ) -> tuple[str, str, Path]:
        """
        Validate once and resolve: ``(project, relative path, real path)``.

        The name rules run before the filesystem is touched, so a refused
        name is refused whether or not the file exists.
        """
        root = self._project_root(project)
        relative = validate_relative_path(path)
        _check_writable_name(Path(*relative.parts))

        candidate = resolve_within(
            root,
            str(relative),
            must_exist=must_exist,
            error=WorkspaceRefused,
        )

        return root.name, str(relative), candidate

    def propose(self, project: str, path: str, content: str) -> WriteRequest:
        """Build the request an approval policy will judge. Writes nothing."""
        return self._prepare(project, path, content)[0]

    def _prepare(
        self, project: str, path: str, content: str
    ) -> tuple[WriteRequest, Path]:
        """
        Resolve once and build the request.

        Resolution is not repeated after approval: re-reading the file then
        could write content that differs from the diff that was approved.
        """
        if not isinstance(content, str):
            raise ValueError("content must be a string.")

        encoded = content.encode("utf-8")

        if len(encoded) > MAX_WRITE_BYTES:
            raise WorkspaceRefused(
                f"Content exceeds the maximum writable size "
                f"({MAX_WRITE_BYTES} bytes)."
            )

        project, path, candidate = self._locate(project, path, must_exist=False)

        if candidate.is_dir():
            raise WorkspaceRefused(f"{project}/{path} is a directory.")

        previous: str | None = None

        if candidate.is_file():
            try:
                previous = candidate.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                # An unreadable existing file would make the diff a lie.
                raise WorkspaceRefused(
                    f"{project}/{path} exists but is not readable UTF-8 text; "
                    "refusing to overwrite it."
                ) from None

        return (
            WriteRequest(
                project=project,
                path=path,
                content=content,
                previous=previous,
            ),
            candidate,
        )

    def write(self, project: str, path: str, content: str) -> WriteResult:
        """
        Propose a write and perform it if the policy approves.

        Raises :class:`WriteDenied` when the operator declines, so the agent
        can tell the model plainly rather than silently doing nothing.
        """
        if len(self.turn_writes) >= MAX_WRITES_PER_TURN:
            raise WorkspaceRefused(
                f"Write limit for this turn reached ({MAX_WRITES_PER_TURN})."
            )

        request, candidate = self._prepare(project, path, content)
        decision = self.approval.review(request)

        if not decision.approved:
            raise WriteDenied(decision.reason or "Declined by the operator.")

        # The operator approved a specific diff. If the file changed while
        # they were reading it, that diff no longer describes this write.
        try:
            current = (
                candidate.read_text(encoding="utf-8") if candidate.is_file() else None
            )
        except (UnicodeDecodeError, OSError):
            current = ""  # unreadable now: certainly not what was approved

        if current != request.previous:
            raise WorkspaceRefused(
                f"{request.project}/{request.path} changed while the diff was "
                "under review; nothing was written. Read it again."
            )

        backup = self._backup(request, candidate)
        candidate.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_write(candidate, content)

        self.turn_writes.append(f"{request.project}/{request.path}")

        return WriteResult(
            project=request.project,
            path=request.path,
            created=request.is_new,
            bytes_written=request.byte_count,
            backup=backup,
        )

    @staticmethod
    def _atomic_write(candidate: Path, content: str) -> None:
        """
        Write through a temporary file in the same directory.

        The temporary name is random and opened with O_EXCL|O_NOFOLLOW. With
        a predictable name, a planted
        ``.<name>.manhattan-tmp -> ~/.ssh/authorized_keys`` symlink would be
        followed, putting model-authored content outside the workspace.
        Every path derived from the validated one has to be opened as
        carefully as the validated one itself.

        mkstemp creates the file 0600, and os.replace keeps that mode, so the
        mode is set explicitly: an existing file keeps its own (a script
        stays executable), a new one gets the umask default like any editor.
        """
        try:
            mode = stat.S_IMODE(candidate.stat().st_mode) & 0o777
        except FileNotFoundError:
            mode = 0o666 & ~_current_umask()

        descriptor, temporary_name = tempfile.mkstemp(
            dir=candidate.parent,
            prefix=f".{candidate.name}.",
            suffix=".manhattan-tmp",
        )
        temporary = Path(temporary_name)

        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), mode)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())

            os.replace(temporary, candidate)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def _backup(self, request: WriteRequest, candidate: Path) -> Path | None:
        """
        Keep the previous version, for undo.

        Backups live outside the project, under the Manhattan state
        directory: beside the file, a planted ``.<name>.<stamp>.bak`` symlink
        could redirect the copy out of the tree, and every edit would add a
        hidden file to the operator's git status.
        """
        if request.previous is None:
            return None

        stamp = time.strftime("%Y%m%d-%H%M%S-") + f"{time.time_ns() % 1_000_000:06d}"
        target = (
            BACKUP_DIR
            / request.project
            / f"{request.path.replace('/', '%2F')}.{stamp}.bak"
        )

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(request.previous, encoding="utf-8")
        except OSError:
            return None

        return target

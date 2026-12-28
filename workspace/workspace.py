"""The writable workspace.

Writes are confined to ``projects/<project>/``, refuse symlinks, ``.git``,
secrets and binaries, go through an :class:`ApprovalPolicy`, and keep the
previous version. Nothing here executes anything.

``.git`` is excluded because its hooks run on later, unrelated commands that
no one reviews. Other code the operator may run is covered by the diff.
"""

from __future__ import annotations

from collections import deque
from os import fchmod, fdopen, fsync, replace, umask
from stat import S_IMODE
from tempfile import mkstemp
from time import strftime, time_ns
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from pathguard import resolve_within, validate_relative_path, validate_segment_name

from .approval import ApprovalPolicy, DenyAll, WriteRequest
from .config import (
    BACKUP_DIR,
    FORBIDDEN_DIRS,
    FORBIDDEN_NAMES,
    FORBIDDEN_SUFFIXES,
    MAX_EDITS_PER_CALL,
    MAX_LIST_ENTRIES,
    MAX_READ_BYTES,
    MAX_SEARCH_FILES,
    MAX_SEARCH_LINE_CHARS,
    MAX_SEARCH_PAYLOAD_CHARS,
    MAX_SEARCH_RESULTS,
    MAX_WRITE_BYTES,
    MAX_WRITES_PER_TURN,
    MIN_SEARCH_CHARS,
    WORKSPACE_DIR,
    WRITABLE_EXTENSIONS,
    WRITABLE_NAMES,
)
from .errors import WorkspaceRefused, WriteDenied



def _current_umask() -> int:
    mask = umask(0)
    umask(mask)
    return mask





@dataclass(frozen=True)
class WriteResult:
    project: str
    path: str
    created: bool
    bytes_written: int
    backup: Path | None





def _validate_project(project: str) -> str:
    """Validate a project name without stripping: it must be exactly a directory."""
    return validate_segment_name(project, label="project name", strip=False, allow_leading_dot=False)



def _is_permitted(relative: Path) -> bool:
    try:
        _check_writable_name(relative)
    except WorkspaceRefused:
        return False

    return True



def _check_writable_name(relative: Path) -> None:
    for part in relative.parts[:-1]:
        if part in FORBIDDEN_DIRS or part.startswith("."):
            raise WorkspaceRefused(f"Writes are not allowed inside {part}/.")

    name = relative.name

    if name in FORBIDDEN_NAMES:
        raise WorkspaceRefused(f"{name} is not a file the agent may write.")

    suffix = relative.suffix.lower()

    if suffix in FORBIDDEN_SUFFIXES:
        raise WorkspaceRefused(f"{suffix} files are not writable.")

    if name in WRITABLE_NAMES:
        return

    if suffix not in WRITABLE_EXTENSIONS:
        raise WorkspaceRefused("Not a writable file type. The agent writes ordinary project text: source, config, and documentation.")



def _clip_line(line: str) -> str:
    """One matching line, trimmed and clipped to a reviewable length."""
    line = line.strip()

    if len(line) <= MAX_SEARCH_LINE_CHARS:
        return line

    return line[: MAX_SEARCH_LINE_CHARS - 1] + "…"



def _entry_chars(entry: dict[str, Any]) -> int:
    """What one match costs in the serialized result.

    The 48 covers the key names, quoting and separators, which outweigh a
    short path.
    """
    return sum(len(str(value)) for value in entry.values()) + 48



def _search_is_full(matches: list[dict[str, Any]], payload_chars: int) -> bool:
    return len(matches) >= MAX_SEARCH_RESULTS or payload_chars >= MAX_SEARCH_PAYLOAD_CHARS



def _apply_edits(original: str, edits: Any) -> str:
    """Apply anchor edits in order, each replacing one unique snippet.

    Validated against ``original`` before anything is proposed, so a malformed
    or non-matching edit fails as a tool error and never reaches approval.
    """
    if not isinstance(edits, (list, tuple)) or not edits:
        raise WorkspaceRefused("Provide a non-empty list of edits, each with old_text and new_text.")

    if len(edits) > MAX_EDITS_PER_CALL:
        raise WorkspaceRefused(f"Too many edits in one call ({len(edits)}); the maximum is {MAX_EDITS_PER_CALL}.")

    text = original

    for position, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict):
            raise WorkspaceRefused(f"Edit {position} is not an object with old_text and new_text.")

        old = edit.get("old_text")
        new = edit.get("new_text")

        if not isinstance(old, str) or not isinstance(new, str):
            raise WorkspaceRefused(f"Edit {position} needs string old_text and new_text.")

        if not old:
            raise WorkspaceRefused(f"Edit {position} has an empty old_text; give the exact text to replace.")

        count = text.count(old)

        if count == 0:
            raise WorkspaceRefused(f"Edit {position} did not match: its old_text is not in the file. Read the file again and copy the text exactly.")

        if count > 1:
            raise WorkspaceRefused(f"Edit {position} is ambiguous: its old_text appears {count} times. Add surrounding lines to make it unique.")

        text = text.replace(old, new, 1)

    return text





class Workspace:
    def __init__(self, root: Path | None = None, approval: ApprovalPolicy | None = None) -> None:
        self.root = (root or WORKSPACE_DIR).resolve()
        # Default deny: a front-end without a policy gets no writes.
        self.approval: ApprovalPolicy = approval or DenyAll()
        # ``project/path`` of every file saved this turn, in order.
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
            # _validate_project refuses dot names, which covers .git and friends.
            if not entry.is_dir() or entry.is_symlink() or entry.name in FORBIDDEN_DIRS:
                continue

            try:
                found.append(_validate_project(entry.name))
            except ValueError:
                continue

        return tuple(found)

    def _project_root(self, project: str, *, must_exist: bool = True) -> Path:
        project = _validate_project(project)
        candidate = self.root / project

        if candidate.is_symlink():
            raise WorkspaceRefused("Symbolic links are not allowed.")

        candidate = candidate.resolve()

        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise WorkspaceRefused("Project escapes the workspace root.") from exc

        # A write may name a project that is not there yet, but never one projects() hides.
        if project in FORBIDDEN_DIRS or (not candidate.is_dir() and (must_exist or candidate.exists())):
            raise WorkspaceRefused(f"Unknown project: {project}")

        return candidate

    # ------------------------------------------------------------------
    # Listing
    # ------------------------------------------------------------------

    def _walk_files(self, root: Path) -> Iterator[tuple[Path, Path, bool]]:
        """Every file under ``root``, as ``(path, path relative to root, may the agent touch it)``.

        Breadth first, so a caller that stops early loses the deepest files
        rather than whole top-level folders. Listing and searching share it, so
        neither reaches a file the other cannot.

        Refused files are yielded too, marked false: filtered out here they are
        invisible to a caller bounding its work, and a directory of images gets
        walked to the end for free.
        """
        pending = deque([root])

        while pending:
            directory = pending.popleft()

            try:
                children = sorted(directory.iterdir())
            except OSError:
                continue

            for child in children:
                if child.is_symlink():
                    continue

                if child.is_dir():
                    # Build caches such as cargo's target/ tag themselves; their files would crowd out the sources.
                    if child.name in FORBIDDEN_DIRS or child.name.startswith(".") or (child / "CACHEDIR.TAG").is_file():
                        continue

                    pending.append(child)
                    continue

                relative = child.relative_to(root)

                yield child, relative, _is_permitted(relative)

    def list_files(self, project: str) -> list[dict[str, Any]]:
        root = self._project_root(project)
        entries: list[dict[str, Any]] = []

        for child, relative, permitted in self._walk_files(root):
            # A file the agent may never touch is not even listed.
            if not permitted:
                continue

            try:
                size = child.stat().st_size
            except OSError:
                continue

            entries.append({"path": relative.as_posix(), "bytes": size})

            if len(entries) >= MAX_LIST_ENTRIES:
                break

        entries.sort(key=lambda item: item["path"])
        return entries

    # ------------------------------------------------------------------
    # Searching
    # ------------------------------------------------------------------

    def search(self, query: Any, project: Any = None, case_sensitive: bool = False) -> dict[str, Any]:
        """Find a literal string in project text, reaching exactly what reading reaches.

        Literal, never a pattern: a model-supplied regular expression could
        backtrack for seconds inside the agent process.
        """
        if not isinstance(query, str):
            raise WorkspaceRefused("query must be a string.")

        needle = query.strip()

        if len(needle) < MIN_SEARCH_CHARS:
            raise WorkspaceRefused(f"Give at least {MIN_SEARCH_CHARS} characters to search for.")

        if project in (None, ""):
            roots = [self._project_root(name) for name in self.projects()]
        else:
            roots = [self._project_root(str(project))]

        normalize = str if case_sensitive else str.lower
        comparable = normalize(needle)
        matches: list[dict[str, Any]] = []
        scanned = 0
        truncated = False

        payload_chars = 0

        for root in roots:
            for path, relative, permitted in self._walk_files(root):
                if scanned >= MAX_SEARCH_FILES or _search_is_full(matches, payload_chars):
                    # Another file with the budget spent is the proof that something went unsearched.
                    truncated = True
                    break

                # Counted before the read, and whether or not the agent may touch the file: openable files alone never bound a tree of images.
                scanned += 1

                if not permitted:
                    continue

                try:
                    if path.stat().st_size > MAX_READ_BYTES:
                        continue

                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue

                # One scan of the whole file before paying for a line-by-line pass.
                if comparable not in normalize(text):
                    continue

                for number, line in enumerate(text.splitlines(), start=1):
                    if comparable not in normalize(line):
                        continue

                    # Before appending, not after: a last match landing exactly on the ceiling left nothing behind.
                    if _search_is_full(matches, payload_chars):
                        truncated = True
                        break

                    entry = {"project": root.name, "path": relative.as_posix(), "line": number, "text": _clip_line(line)}
                    payload_chars += _entry_chars(entry)
                    matches.append(entry)

            if truncated:
                break

        return {"query": needle, "matches": matches, "files_scanned": scanned, "truncated": truncated}

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def read(self, project: str, path: str) -> str:
        """Read a project file under the same name rules as writing."""
        _, _, candidate = self._locate(project, path, must_exist=True)

        if not candidate.is_file():
            raise WorkspaceRefused(f"Not a file: {project}/{path}")

        if candidate.stat().st_size > MAX_READ_BYTES:
            raise WorkspaceRefused(f"File exceeds the maximum readable size ({MAX_READ_BYTES} bytes).")

        try:
            return candidate.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceRefused(f"Not a UTF-8 text file: {project}/{path}") from exc
        except OSError as exc:
            raise WorkspaceRefused(f"Unable to read {project}/{path}") from exc

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------

    def _locate(self, project: str, path: str, *, must_exist: bool) -> tuple[str, str, Path]:
        """Validate once and resolve to ``(project, relative path, real path)``."""
        root = self._project_root(project, must_exist=must_exist)
        relative = validate_relative_path(path)
        _check_writable_name(Path(*relative.parts))

        candidate = resolve_within(root, str(relative), must_exist=must_exist, error=WorkspaceRefused)

        return root.name, str(relative), candidate

    def _prepare(self, project: str, path: str, content: str) -> tuple[WriteRequest, Path]:
        """Resolve once and build the request. Never repeated after approval."""
        if not isinstance(content, str):
            raise ValueError("content must be a string.")

        encoded = content.encode("utf-8")

        if len(encoded) > MAX_WRITE_BYTES:
            raise WorkspaceRefused(f"Content exceeds the maximum writable size ({MAX_WRITE_BYTES} bytes).")

        project, path, candidate = self._locate(project, path, must_exist=False)

        if candidate.is_dir():
            raise WorkspaceRefused(f"{project}/{path} is a directory.")

        parent = next(parent for parent in candidate.parents if parent.exists())

        if not parent.is_dir():
            raise WorkspaceRefused(f"{parent.name} is a file, so {project}/{path} cannot be created inside it.")

        previous: str | None = None

        if candidate.is_file():
            try:
                previous = candidate.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                # An unreadable existing file would make the diff a lie.
                raise WorkspaceRefused(f"{project}/{path} exists but is not readable UTF-8 text; refusing to overwrite it.") from None

        if content == previous:
            raise WorkspaceRefused(f"{project}/{path} already has exactly this content.")

        new_project = not (self.root / project).is_dir()

        return (WriteRequest(project=project, path=path, content=content, previous=previous, new_project=new_project), candidate)

    def write(self, project: str, path: str, content: str) -> WriteResult:
        """Propose a write and perform it if approved. Raises :class:`WriteDenied` otherwise."""
        if len(self.turn_writes) >= MAX_WRITES_PER_TURN:
            raise WorkspaceRefused(f"Write limit for this turn reached ({MAX_WRITES_PER_TURN}).")

        request, candidate = self._prepare(project, path, content)
        decision = self.approval.review(request)

        if not decision.approved:
            raise WriteDenied(decision.reason or "Declined by the operator.")

        # The approved diff no longer describes the write if the file changed meanwhile.
        try:
            current = candidate.read_text(encoding="utf-8") if candidate.is_file() else None
        except (UnicodeDecodeError, OSError):
            current = ""  # unreadable now: certainly not what was approved

        if current != request.previous:
            raise WorkspaceRefused(f"{request.project}/{request.path} changed while the diff was under review; nothing was written. Read it again.")

        backup = self._backup(request, candidate)
        candidate.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_write(candidate, content)

        self.turn_writes.append(f"{request.project}/{request.path}")

        return WriteResult(project=request.project, path=request.path, created=request.is_new, bytes_written=request.byte_count, backup=backup)

    def edit(self, project: str, path: str, edits: Any) -> WriteResult:
        """Apply targeted edits to an existing file, then write it like any other change.

        Only an existing file is edited. A new file goes through :meth:`write`.
        The edits are resolved to final content and handed to :meth:`write`, so
        the diff, approval, race check and backup are exactly the same.
        """
        original = self.read(project, path)
        updated = _apply_edits(original, edits)

        if updated == original:
            raise WorkspaceRefused("The edits leave the file unchanged.")

        return self.write(project, path, updated)

    @staticmethod
    def _atomic_write(candidate: Path, content: str) -> None:
        """Write through a temporary file in the same directory.

        The temporary name is random and opened O_EXCL|O_NOFOLLOW, so a planted
        symlink cannot redirect it. mkstemp creates 0600, so the mode is set
        explicitly: an existing file keeps its own, a new one gets the umask default.
        """
        try:
            mode = S_IMODE(candidate.stat().st_mode) & 0o777
        except FileNotFoundError:
            mode = 0o666 & ~_current_umask()

        descriptor, temporary_name = mkstemp(dir=candidate.parent, prefix=f".{candidate.name}.", suffix=".manhattan-tmp")
        temporary = Path(temporary_name)

        try:
            with fdopen(descriptor, "w", encoding="utf-8") as handle:
                fchmod(handle.fileno(), mode)
                handle.write(content)
                handle.flush()
                fsync(handle.fileno())

            replace(temporary, candidate)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def _backup(self, request: WriteRequest, candidate: Path) -> Path | None:
        """Keep the previous version for undo, outside the project."""
        if request.previous is None:
            return None

        stamp = strftime("%Y%m%d-%H%M%S-") + f"{time_ns() % 1_000_000:06d}"
        target = BACKUP_DIR / request.project / f"{request.path.replace('/', '%2F')}.{stamp}.bak"

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(request.previous, encoding="utf-8")
        except OSError:
            return None

        return target

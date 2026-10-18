"""Incremental Markdown block splitting.

Text accumulates until a safe boundary (a blank line outside a fence, or a
fence's closing delimiter); completed blocks are printed once and only the
unfinished tail is redrawn, as plain text.
"""

from __future__ import annotations

from re import compile as re_compile
from dataclasses import dataclass, field

FENCE_PATTERN = re_compile(r"^(\s{0,3})(`{3,}|~{3,})(.*)$")



def _fence_info(line: str) -> tuple[str, str] | None:
    """``(delimiter, info string)`` if ``line`` opens or closes a fence."""
    match = FENCE_PATTERN.match(line)

    if match is None:
        return None

    return match.group(2), match.group(3).strip()





@dataclass
class MarkdownStream:
    buffer: str = ""
    # Scan state, so each feed only looks at lines it has not seen yet.
    _scanned: int = field(default=0, init=False)
    _fence: str | None = field(default=None, init=False)
    _saw_content: bool = field(default=False, init=False)

    # -- feeding ---------------------------------------------------------

    def feed(self, text: str) -> list[str]:
        """Add ``text`` and return any blocks that became complete."""
        if not text:
            return []

        self.buffer += text
        return self._drain()

    def flush(self) -> list[str]:
        """Return every remaining block. Call once the message is complete."""
        blocks = self._drain()
        remainder = self.buffer.strip("\n")

        self.reset()

        if remainder.strip():
            blocks.append(remainder)

        return blocks

    def reset(self) -> None:
        self.buffer = ""
        self._restart_scan()

    def _restart_scan(self) -> None:
        self._scanned = 0
        self._fence = None
        self._saw_content = False

    # -- inspection ------------------------------------------------------

    @property
    def empty(self) -> bool:
        return not self.buffer.strip()

    def tail(self, max_lines: int = 0) -> str:
        """The uncommitted text, limited to the last ``max_lines`` for display."""
        pending = self.buffer.strip("\n")

        if not pending:
            return ""

        if max_lines <= 0:
            return pending

        lines = pending.split("\n")

        if len(lines) <= max_lines:
            return pending

        return "\n".join(lines[-max_lines:])

    # -- splitting -------------------------------------------------------

    def _drain(self) -> list[str]:
        blocks: list[str] = []

        while True:
            split_at = self._next_boundary()

            if split_at is None:
                break

            block = self.buffer[:split_at].strip("\n")
            self.buffer = self.buffer[split_at:].lstrip("\n")
            self._restart_scan()

            if block.strip():
                blocks.append(block)

        return blocks

    def _next_boundary(self) -> int | None:
        """Index just past the first committable block, or ``None``.

        An unterminated last line is never a boundary: more text may follow.
        """
        offset = self._scanned

        while True:
            end = self.buffer.find("\n", offset)

            if end < 0:
                self._scanned = offset
                return None

            line = self.buffer[offset:end]
            offset = end + 1
            info = _fence_info(line)

            if self._fence is not None:
                # Inside a fence only a matching delimiter closes it.
                if info is not None and info[0][0] == self._fence[0] and len(info[0]) >= len(self._fence):
                    return offset

                continue

            if info is not None:
                self._fence = info[0]
                self._saw_content = True
                continue

            if not line.strip():
                if self._saw_content:
                    return offset

                continue

            self._saw_content = True

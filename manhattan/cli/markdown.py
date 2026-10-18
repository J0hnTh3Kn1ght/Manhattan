"""
Incremental Markdown block splitting.

Rendering Markdown while it streams is a trade-off: a full re-render on every
token is correct but expensive and flickers badly over a slow terminal, while
rendering per token destroys block structure.

Manhattan splits the difference. Text accumulates until a *safe* boundary is
reached, at which point the completed block is committed and printed once,
permanently. Only the unfinished tail lives in the live region, and it is
shown as plain text so no re-parsing happens at refresh rate.

Safe boundaries:

* a blank line outside a fenced code block;
* the closing delimiter of a fenced code block.

This module is pure text processing -- no terminal, no rich, no I/O -- so the
behaviour that matters most for correctness can be tested directly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

FENCE_PATTERN = re.compile(r"^(\s{0,3})(`{3,}|~{3,})(.*)$")


def _fence_info(line: str) -> tuple[str, str] | None:
    """Return ``(delimiter, info string)`` if ``line`` opens/closes a fence."""
    match = FENCE_PATTERN.match(line)

    if match is None:
        return None

    return match.group(2), match.group(3).strip()


@dataclass
class MarkdownStream:
    """
    Accumulates streamed text and yields committed Markdown blocks.

    Usage::

        stream = MarkdownStream()
        for token in tokens:
            for block in stream.feed(token):
                render(block)
            update_live(stream.tail())
        for block in stream.flush():
            render(block)
    """

    buffer: str = ""
    # Scan state, so each feed looks only at lines it has not seen yet
    # instead of rescanning a long code block on every token.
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
        """
        The uncommitted text, optionally limited to the last ``max_lines``.

        Truncation is display-only: the buffer keeps everything, so the
        committed block is always complete and correctly structured.
        """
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
        """
        Index just past the first committable block, or ``None``.

        Only complete lines are considered: the final line of the buffer is
        never a boundary unless it is terminated, because more text may be
        about to arrive. Scanning resumes where the previous call stopped.
        """
        offset = self._scanned

        while True:
            end = self.buffer.find("\n", offset)

            if end < 0:
                # Incomplete trailing line: resume here when more arrives.
                self._scanned = offset
                return None

            line = self.buffer[offset:end]
            offset = end + 1
            info = _fence_info(line)

            if self._fence is not None:
                # Inside a fence: only a matching delimiter closes it.
                if (
                    info is not None
                    and info[0][0] == self._fence[0]
                    and len(info[0]) >= len(self._fence)
                ):
                    return offset

                continue

            if info is not None:
                self._fence = info[0]
                self._saw_content = True
                continue

            if not line.strip():
                if self._saw_content:
                    return offset

                # Leading blank lines: drop them and keep scanning.
                continue

            self._saw_content = True

"""
Terminal state ownership.

The agent can be interrupted at any point, including in the middle of a live
region or a partially written escape sequence. Everything that can leave the
terminal in a strange state is escaped here, and the guard restores it on the
way out -- including after an unhandled exception.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from typing import Iterator, TextIO

# Cursor visible, wrap on, attributes reset, alternate screen off, and
# bracketed paste off. Written directly rather than through a library so
# recovery works even if the library that broke the state is mid-failure.
_RESTORE = "\x1b[?25h\x1b[?7h\x1b[0m\x1b[?2004l"


def supports_ansi(stream: TextIO | None = None) -> bool:
    stream = stream or sys.stdout

    if os.environ.get("TERM") == "dumb":
        return False

    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def restore(stream: TextIO | None = None) -> None:
    """Return the terminal to a sane state. Never raises."""
    stream = stream or sys.stdout

    if not supports_ansi(stream):
        return

    try:
        stream.write(_RESTORE)
        stream.flush()
    except (OSError, ValueError):
        pass


@contextmanager
def terminal_guard(stream: TextIO | None = None) -> Iterator[None]:
    """Restore terminal state on exit, however the block ends."""
    try:
        yield
    finally:
        restore(stream)

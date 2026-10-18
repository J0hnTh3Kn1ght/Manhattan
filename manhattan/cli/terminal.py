"""Terminal state recovery.

A turn can be interrupted mid live region or mid escape sequence; the guard
restores the terminal on the way out, including after an exception.
"""

from __future__ import annotations

from os import environ
import sys
from contextlib import contextmanager
from typing import Iterator, TextIO

# Cursor visible, wrap on, attributes reset, alternate screen and bracketed
# paste off. Written raw so recovery does not depend on the broken library.
_RESTORE = "\x1b[?25h\x1b[?7h\x1b[0m\x1b[?2004l"



def supports_ansi(stream: TextIO | None = None) -> bool:
    stream = stream or sys.stdout

    if environ.get("TERM") == "dumb":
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
    try:
        yield
    finally:
        restore(stream)

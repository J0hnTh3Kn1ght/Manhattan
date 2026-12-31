"""Terminal state recovery.

A turn can be interrupted mid live region or mid escape sequence. The guard
restores the terminal on the way out, including after an exception.
"""

from __future__ import annotations

from os import environ
import sys
from contextlib import contextmanager
from typing import Iterator



def supports_ansi() -> bool:
    if environ.get("TERM") == "dumb":
        return False

    try:
        return bool(sys.stdout.isatty())
    except (AttributeError, ValueError):
        return False



def restore() -> None:
    """Return the terminal to a sane state. Never raises."""
    if not supports_ansi():
        return

    try:
        sys.stdout.write("\x1b[?25h\x1b[?7h\x1b[0m\x1b[?2004l")
        sys.stdout.flush()
    except (OSError, ValueError):
        pass



@contextmanager
def terminal_guard() -> Iterator[None]:
    try:
        yield
    finally:
        restore()

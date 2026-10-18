"""Terminal front-end for the Manhattan agent."""

from __future__ import annotations

from .app import ManhattanApp, main
from .commands import Command, CommandRegistry, build_registry
from .render import ConsoleRenderer

__all__ = [
    "Command",
    "CommandRegistry",
    "ConsoleRenderer",
    "ManhattanApp",
    "build_registry",
    "main",
]

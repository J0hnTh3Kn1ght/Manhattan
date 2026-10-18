"""
Structured agent events.

The agent loop yields these; the renderer consumes them. Nothing in the CLI
parses agent text to work out what is happening, and nothing in the agent
knows what a terminal is. Swapping the renderer for an editor bridge or an
IPC server means implementing a new consumer of this stream and nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Union


@dataclass(frozen=True)
class TurnStarted:
    """A user turn began."""

    prompt: str


@dataclass(frozen=True)
class AssistantStarted:
    """A model call began. ``round_index`` is 0 for the first call."""

    round_index: int


@dataclass(frozen=True)
class AssistantThinking:
    """
    The model emitted internal reasoning.

    The reasoning text is deliberately **not** carried: ``reasoning_content``
    is internal model output and is never rendered. Only the volume is
    reported, so the UI can show that work is happening.
    """

    chars: int


@dataclass(frozen=True)
class AssistantToken:
    """An incremental slice of user-visible assistant text."""

    text: str


@dataclass(frozen=True)
class AssistantFinished:
    """A model call completed."""

    text: str
    finish_reason: str | None = None
    round_index: int = 0


@dataclass(frozen=True)
class ToolStarted:
    """An authorized tool is about to run."""

    call_id: str
    name: str
    title: str
    details: tuple[str, ...] = ()
    #: Raw arguments, shown only in debug mode.
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolFinished:
    """A tool completed successfully."""

    call_id: str
    name: str
    summary: str
    details: tuple[str, ...] = ()
    duration_ms: float = 0.0
    result_chars: int = 0
    #: Raw JSON handed back to the model, shown only in debug mode.
    raw: str | None = None


@dataclass(frozen=True)
class ToolFailed:
    """
    A tool failed.

    The failure is reported to the model as a tool result so the turn can
    recover, and to the renderer as an explicit event.
    """

    call_id: str
    name: str
    error: str
    duration_ms: float = 0.0
    detail: str | None = None


@dataclass(frozen=True)
class AgentNotice:
    """A non-fatal message about the turn (e.g. tool budget exhausted)."""

    message: str


@dataclass(frozen=True)
class AgentError:
    """The turn failed."""

    message: str
    kind: str = "error"
    detail: str | None = None


@dataclass(frozen=True)
class TurnCancelled:
    """The turn was interrupted by the operator."""

    partial_text: str = ""


@dataclass(frozen=True)
class TurnFinished:
    """The turn completed normally."""

    text: str
    rounds: int
    tool_calls: int
    elapsed: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


AgentEvent = Union[
    TurnStarted,
    AssistantStarted,
    AssistantThinking,
    AssistantToken,
    AssistantFinished,
    ToolStarted,
    ToolFinished,
    ToolFailed,
    AgentNotice,
    AgentError,
    TurnCancelled,
    TurnFinished,
]

__all__ = [
    "AgentError",
    "AgentEvent",
    "AgentNotice",
    "AssistantFinished",
    "AssistantStarted",
    "AssistantThinking",
    "AssistantToken",
    "ToolFailed",
    "ToolFinished",
    "ToolStarted",
    "TurnCancelled",
    "TurnFinished",
    "TurnStarted",
]

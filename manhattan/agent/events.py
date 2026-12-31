"""Structured agent events: the loop yields them, a front-end consumes them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Union





@dataclass(frozen=True)
class TurnStarted:
    """The prompt was accepted and the turn is running."""

@dataclass(frozen=True)
class AssistantStarted:
    """``round_index`` is 0 for the first model call of a turn."""

    round_index: int

@dataclass(frozen=True)
class AssistantReading:
    """The server is reading again a conversation it had already read."""

    percent: int

@dataclass(frozen=True)
class AssistantThinking:
    """The model is reasoning. The text is never rendered."""

@dataclass(frozen=True)
class AssistantWriting:
    """The model is emitting a tool call's arguments, such as a file to write.

    Carries only the running total of argument characters.
    """

    chars: int
    tool: str | None = None

@dataclass(frozen=True)
class AssistantToken:
    text: str

@dataclass(frozen=True)
class AssistantFinished:
    text: str

@dataclass(frozen=True)
class ToolStarted:
    name: str
    title: str
    details: tuple[str, ...] = ()
    # Raw arguments, shown only in debug mode.
    arguments: dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class ToolFinished:
    summary: str
    details: tuple[str, ...] = ()
    duration_ms: float = 0.0
    result_chars: int = 0
    # Raw JSON handed back to the model, shown only in debug mode.
    raw: str | None = None

@dataclass(frozen=True)
class ToolFailed:
    """Reported to the model as a tool result too, so the turn can recover."""

    error: str
    detail: str | None = None

@dataclass(frozen=True)
class AgentNotice:
    message: str

@dataclass(frozen=True)
class AgentError:
    message: str
    kind: str = "error"
    detail: str | None = None

@dataclass(frozen=True)
class TurnCancelled:
    """The operator interrupted the turn."""

@dataclass(frozen=True)
class TurnFinished:
    rounds: int
    tool_calls: int
    elapsed: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None





AgentEvent = Union[
    TurnStarted,
    AssistantStarted,
    AssistantReading,
    AssistantThinking,
    AssistantWriting,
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

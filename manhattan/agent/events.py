"""Structured agent events: the loop yields them, a front-end consumes them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Union





@dataclass(frozen=True)
class TurnStarted:
    prompt: str

@dataclass(frozen=True)
class AssistantStarted:
    """``round_index`` is 0 for the first model call of a turn."""

    round_index: int

@dataclass(frozen=True)
class AssistantThinking:
    """The model is reasoning. Only the volume is carried, and reasoning text is never rendered."""

    chars: int

@dataclass(frozen=True)
class AssistantWriting:
    """The model is emitting a tool call's arguments, such as a file to write.

    Only the running total of argument characters is carried, so a long
    whole-file write shows progress instead of a frozen spinner.
    """

    chars: int
    tool: str | None = None

@dataclass(frozen=True)
class AssistantToken:
    text: str

@dataclass(frozen=True)
class AssistantFinished:
    text: str
    finish_reason: str | None = None
    round_index: int = 0

@dataclass(frozen=True)
class ToolStarted:
    call_id: str
    name: str
    title: str
    details: tuple[str, ...] = ()
    # Raw arguments, shown only in debug mode.
    arguments: dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class ToolFinished:
    call_id: str
    name: str
    summary: str
    details: tuple[str, ...] = ()
    duration_ms: float = 0.0
    result_chars: int = 0
    # Raw JSON handed back to the model, shown only in debug mode.
    raw: str | None = None

@dataclass(frozen=True)
class ToolFailed:
    """Reported to the model as a tool result too, so the turn can recover."""

    call_id: str
    name: str
    error: str
    duration_ms: float = 0.0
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
    partial_text: str = ""

@dataclass(frozen=True)
class TurnFinished:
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

__all__ = [
    "AgentError",
    "AgentEvent",
    "AgentNotice",
    "AssistantFinished",
    "AssistantStarted",
    "AssistantThinking",
    "AssistantToken",
    "AssistantWriting",
    "ToolFailed",
    "ToolFinished",
    "ToolStarted",
    "TurnCancelled",
    "TurnFinished",
    "TurnStarted",
]

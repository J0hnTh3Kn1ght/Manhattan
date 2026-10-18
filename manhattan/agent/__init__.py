"""
Manhattan agent core.

Front-end independent: this package contains the conversation state, the
model transport, authorized tool dispatch and the orchestration loop. It
never imports terminal code, so an editor bridge or IPC service can reuse it
unchanged.
"""

from __future__ import annotations

from .cancellation import Cancellation
from .conversation import ContextStats, Conversation, Message, ToolCall
from .errors import (
    ManhattanError,
    ProtocolError,
    ToolError,
    TransportError,
    TurnCancelled,
)
from .loop import Agent
from .model import ChatTransport, LlamaServerClient, ServerInfo, StreamDelta
from .prompts import SYSTEM_PROMPT, build_system_prompt
from .tools import ToolRegistry, ToolOutcome, ToolPresentation

__all__ = [
    "Agent",
    "Cancellation",
    "ChatTransport",
    "ContextStats",
    "Conversation",
    "ToolRegistry",
    "LlamaServerClient",
    "ManhattanError",
    "Message",
    "ProtocolError",
    "SYSTEM_PROMPT",
    "ServerInfo",
    "StreamDelta",
    "ToolCall",
    "ToolError",
    "ToolOutcome",
    "ToolPresentation",
    "TransportError",
    "TurnCancelled",
    "build_system_prompt",
]

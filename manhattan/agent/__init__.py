"""Manhattan agent core: conversation, model transport, tools and the loop.

Front-end independent. It never imports terminal code.
"""

from __future__ import annotations

from .cancellation import Cancellation
from .conversation import ContextStats, Conversation, Message, ToolCall
from .errors import ManhattanError, ProtocolError, TransportError, TurnCancelled
from .loop import Agent
from .model import ChatTransport, LlamaServerClient, ServerInfo, StreamDelta
from .prompts import build_system_prompt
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
    "ServerInfo",
    "StreamDelta",
    "ToolCall",
    "ToolOutcome",
    "ToolPresentation",
    "TransportError",
    "TurnCancelled",
    "build_system_prompt",
]

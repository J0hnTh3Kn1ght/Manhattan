"""Agent-layer exceptions.

``message`` is shown to the operator; ``detail`` only in debug mode.
"""

from __future__ import annotations





class ManhattanError(RuntimeError):
    kind = "error"

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail





class TransportError(ManhattanError):
    """llama-server is unreachable, timed out, or returned an HTTP error."""

    kind = "transport"

class RequestRejected(ManhattanError):
    """llama-server is running but refused the request.

    Kept apart from TransportError so the operator is not told to start a
    backend that is already running.
    """

    kind = "rejected"





class ContextOverflow(RequestRejected):
    """The conversation no longer fits in the model's context window."""

    kind = "context"

    def __init__(self, message: str, detail: str | None = None, *, prompt_tokens: int | None = None, context_size: int | None = None) -> None:
        super().__init__(message, detail)
        self.prompt_tokens = prompt_tokens
        self.context_size = context_size





class ProtocolError(ManhattanError):
    """llama-server returned a malformed or unexpected response."""

    kind = "protocol"

class ToolError(ManhattanError):
    """A tool call could not be executed."""

    kind = "tool"





class TurnCancelled(ManhattanError):
    """The current turn was cancelled by the operator."""

    kind = "cancelled"

    def __init__(self, message: str = "Cancelled.") -> None:
        super().__init__(message)

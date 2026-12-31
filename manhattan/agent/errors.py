"""Agent-layer exceptions.

``message`` is shown to the operator, ``detail`` only in debug mode.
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
    """llama-server is running but refused the request."""

    kind = "rejected"





class ContextOverflow(RequestRejected):
    """The conversation no longer fits in the model's context window."""

    kind = "context"





class ProtocolError(ManhattanError):
    """llama-server returned a malformed or unexpected response."""

    kind = "protocol"





class TurnCancelled(ManhattanError):
    """The current turn was cancelled by the operator."""

    def __init__(self) -> None:
        super().__init__("Cancelled.")

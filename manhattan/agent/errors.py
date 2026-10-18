"""Agent-layer exceptions.

These carry a short, user-facing ``message`` and an optional ``detail``
string reserved for debug mode. The CLI never prints a traceback in normal
mode; it prints ``message`` and, when ``/debug`` is on, ``detail``.
"""

from __future__ import annotations


class ManhattanError(RuntimeError):
    """Base class for recoverable agent errors."""

    #: Short identifier used by the renderer and tests.
    kind = "error"

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail


class TransportError(ManhattanError):
    """llama-server is unreachable, timed out, or returned an HTTP error."""

    kind = "transport"


class RequestRejected(ManhattanError):
    """
    llama-server is running but refused the request.

    Distinct from :class:`TransportError` on purpose: telling the operator to
    start a backend that is already running sends them the wrong way.
    """

    kind = "rejected"


class ContextOverflow(RequestRejected):
    """The conversation no longer fits in the model's context window."""

    kind = "context"

    def __init__(
        self,
        message: str,
        detail: str | None = None,
        *,
        prompt_tokens: int | None = None,
        context_size: int | None = None,
    ) -> None:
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

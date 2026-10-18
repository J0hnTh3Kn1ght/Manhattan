"""
Model transport.

The only thing this module knows about is llama-server's OpenAI-compatible
``/v1/chat/completions`` endpoint. It performs no orchestration and holds no
conversation state: it turns a request into a stream of :class:`StreamDelta`
values and nothing more.

Network access is confined to the loopback endpoint validated by
:mod:`manhattan.security`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from http.client import HTTPException
from typing import Any, Iterator, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..config import ModelConfig
from ..security import require_local_endpoint
from .cancellation import Cancellation
from .conversation import ToolCall
from .errors import (
    ContextOverflow,
    ManhattanError,
    ProtocolError,
    RequestRejected,
    TransportError,
    TurnCancelled,
)


#: Keys that define what a request *is*, as opposed to how it samples.
#: extra_params may never set these: tool_choice would re-enable tools on the
#: final round the agent loop deliberately runs without them.
STRUCTURAL_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "messages",
        "model",
        "stream",
        "stream_options",
        "tool_choice",
        "tools",
        "parallel_tool_calls",
    }
)


@dataclass(frozen=True)
class StreamDelta:
    """One incremental update from the model."""

    content: str = ""
    #: Internal model reasoning. Never rendered; carried so the agent can
    #: report activity and so it can be dropped deliberately rather than by
    #: accident.
    reasoning: str = ""
    tool_call_deltas: tuple[dict[str, Any], ...] = ()
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None


@dataclass
class ServerInfo:
    """What the CLI can learn about the running backend."""

    reachable: bool
    endpoint: str
    model: str | None = None
    context_tokens: int | None = None
    error: str | None = None


class ChatTransport(Protocol):
    """Interface the agent loop depends on. Tests substitute a fake."""

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        cancellation: Cancellation | None = None,
        allow_tools: bool = True,
    ) -> Iterator[StreamDelta]:
        ...

    def server_info(self) -> ServerInfo:
        ...


class ToolCallAssembler:
    """
    Reassembles streamed tool-call fragments.

    llama-server may deliver a tool call whole or split across deltas, with
    the function name in one chunk and arguments trickling in afterwards.
    Fragments are keyed by ``index`` when present, falling back to arrival
    order.
    """

    def __init__(self) -> None:
        self._slots: dict[int, dict[str, Any]] = {}
        self._order: list[int] = []

    def feed(self, deltas: tuple[dict[str, Any], ...]) -> None:
        for delta in deltas:
            if not isinstance(delta, dict):
                continue

            index = delta.get("index")

            if not isinstance(index, int):
                index = len(self._order) if not self._order else self._order[-1]

            slot = self._slots.get(index)

            if slot is None:
                slot = {"id": "", "name": "", "arguments": ""}
                self._slots[index] = slot
                self._order.append(index)

            call_id = delta.get("id")

            if isinstance(call_id, str) and call_id:
                slot["id"] = call_id

            function = delta.get("function")

            if isinstance(function, dict):
                name = function.get("name")

                if isinstance(name, str) and name:
                    slot["name"] = name

                arguments = function.get("arguments")

                if isinstance(arguments, str):
                    slot["arguments"] += arguments

    @property
    def has_calls(self) -> bool:
        return bool(self._slots)

    def build(self) -> tuple[ToolCall, ...]:
        calls: list[ToolCall] = []

        for position, index in enumerate(self._order):
            slot = self._slots[index]
            name = slot["name"].strip()

            if not name:
                continue

            call_id = slot["id"] or f"call_{position}"
            calls.append(
                ToolCall(
                    id=call_id,
                    name=name,
                    arguments=slot["arguments"] or "{}",
                )
            )

        return tuple(calls)


def _parse_sse_payload(payload: str) -> dict[str, Any] | None:
    """Decode one SSE ``data:`` payload, or ``None`` for the terminator."""
    if payload == "[DONE]":
        return None

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ProtocolError(
            "llama-server sent a malformed streaming chunk.",
            detail=f"{exc}: {payload[:400]}",
        ) from exc

    if not isinstance(data, dict):
        raise ProtocolError(
            "llama-server sent an unexpected streaming chunk.",
            detail=payload[:400],
        )

    return data


def delta_from_chunk(chunk: dict[str, Any]) -> StreamDelta:
    """Translate one OpenAI-shaped streaming chunk into a :class:`StreamDelta`."""
    usage = chunk.get("usage")
    usage = usage if isinstance(usage, dict) else None

    choices = chunk.get("choices")

    if not isinstance(choices, list) or not choices:
        # Usage-only chunks (stream_options.include_usage) carry no choices.
        return StreamDelta(usage=usage)

    choice = choices[0]

    if not isinstance(choice, dict):
        raise ProtocolError("llama-server sent an invalid choice object.")

    finish_reason = choice.get("finish_reason")
    finish_reason = finish_reason if isinstance(finish_reason, str) else None

    # Streaming responses use `delta`; some builds emit a final `message`.
    payload = choice.get("delta")

    if not isinstance(payload, dict):
        payload = choice.get("message")

    if not isinstance(payload, dict):
        return StreamDelta(finish_reason=finish_reason, usage=usage)

    content = payload.get("content")
    content = content if isinstance(content, str) else ""

    reasoning = payload.get("reasoning_content")

    if not isinstance(reasoning, str):
        reasoning = payload.get("reasoning")
        reasoning = reasoning if isinstance(reasoning, str) else ""

    raw_calls = payload.get("tool_calls")
    tool_call_deltas: tuple[dict[str, Any], ...] = ()

    if isinstance(raw_calls, list):
        tool_call_deltas = tuple(item for item in raw_calls if isinstance(item, dict))

    return StreamDelta(
        content=content,
        reasoning=reasoning,
        tool_call_deltas=tool_call_deltas,
        finish_reason=finish_reason,
        usage=usage,
    )


@dataclass
class LlamaServerClient:
    """Streaming client for a local llama-server instance."""

    config: ModelConfig
    #: Extra *sampling* parameters (top_k, min_p, repeat_penalty, ...).
    #: Applied before the structural keys and filtered to non-structural
    #: names, so this cannot re-enable tools on a round the loop
    #: deliberately runs without them, or swap out the messages.
    extra_params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Re-validate here: the transport is the last place the endpoint can
        # be changed before a socket is opened.
        self.config.endpoint = require_local_endpoint(self.config.endpoint)

    # -- request building ----------------------------------------------

    def build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        allow_tools: bool,
        stream: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}

        # Sampling extras first, and never the keys that define what the
        # request *is*: tool_choice in here would re-enable tools on the
        # final round, and messages/model would replace them wholesale.
        payload.update(
            {
                key: value
                for key, value in self.extra_params.items()
                if key not in STRUCTURAL_PAYLOAD_KEYS
            }
        )

        payload.update({
            "model": self.config.name,
            "messages": messages,
            "temperature": self.config.temperature,
            "top_p": self.config.top_p,
            "max_tokens": self.config.max_output_tokens,
            "stream": stream,
        })

        if stream:
            payload["stream_options"] = {"include_usage": True}

        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto" if allow_tools else "none"
            # Sequential tool use keeps the event stream and the transcript
            # easy to reason about on a single-slot local server.
            payload["parallel_tool_calls"] = False

        return payload

    # -- streaming -----------------------------------------------------

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        cancellation: Cancellation | None = None,
        allow_tools: bool = True,
    ) -> Iterator[StreamDelta]:
        payload = self.build_payload(messages, tools, allow_tools=allow_tools)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        request = Request(
            self.config.chat_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
        )

        if cancellation is not None:
            cancellation.raise_if_cancelled()

        try:
            response = urlopen(request, timeout=self.config.request_timeout)
        except HTTPError as exc:
            raise _rejection_error(exc) from exc
        except URLError as exc:
            raise TransportError(
                "Unable to reach llama-server.",
                detail=str(exc.reason),
            ) from exc
        except TimeoutError as exc:
            raise TransportError(
                "llama-server did not respond in time.",
                detail=str(exc),
            ) from exc

        try:
            if cancellation is None:
                yield from self._read_stream(response)
            else:
                with cancellation.attach(response.close):
                    yield from self._read_stream(response, cancellation)
        finally:
            try:
                response.close()
            except Exception:  # noqa: BLE001 - teardown must not mask errors
                pass

    def _read_stream(
        self,
        response: Any,
        cancellation: Cancellation | None = None,
    ) -> Iterator[StreamDelta]:
        while True:
            if cancellation is not None and cancellation.cancelled:
                raise TurnCancelled()

            try:
                raw_line = response.readline()
            except Exception as exc:  # noqa: BLE001 - see below
                # Cancelling closes the socket while this read is in flight.
                # http.client does not expect that and can surface it as
                # almost anything (OSError, ValueError, or an AttributeError
                # from its own torn-down internals), so once cancellation has
                # been requested every failure here is the orderly stop we
                # asked for.
                if cancellation is not None and cancellation.cancelled:
                    raise TurnCancelled() from exc

                if isinstance(exc, (OSError, ValueError, HTTPException)):
                    raise TransportError(
                        "The connection to llama-server was interrupted.",
                        detail=str(exc),
                    ) from exc

                raise

            if not raw_line:
                return

            try:
                line = raw_line.decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise ProtocolError(
                    "llama-server sent a non-UTF-8 stream.",
                    detail=str(exc),
                ) from exc

            if not line or line.startswith(":") or line.startswith("event:"):
                continue

            if not line.startswith("data:"):
                continue

            chunk = _parse_sse_payload(line[5:].strip())

            if chunk is None:
                return

            error = chunk.get("error")

            if isinstance(error, dict):
                raise TransportError(
                    _error_message(error),
                    detail=json.dumps(error, ensure_ascii=False)[:600],
                )

            yield delta_from_chunk(chunk)

    # -- introspection --------------------------------------------------

    def server_info(self) -> ServerInfo:
        """Best-effort backend probe. Never raises."""
        try:
            request = Request(
                self.config.props_url,
                method="GET",
                headers={"Accept": "application/json"},
            )

            with urlopen(request, timeout=self.config.connect_timeout) as response:
                data = json.loads(response.read(1_000_000).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            return ServerInfo(
                reachable=False,
                endpoint=self.config.endpoint,
                error=str(reason),
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return ServerInfo(
                reachable=False,
                endpoint=self.config.endpoint,
                error=f"invalid /props response: {exc}",
            )

        if not isinstance(data, dict):
            return ServerInfo(
                reachable=True,
                endpoint=self.config.endpoint,
                error="unexpected /props response",
            )

        model = data.get("model_path") or data.get("model")

        if isinstance(model, str):
            model = model.rsplit("/", 1)[-1]
            model = model[: -len(".gguf")] if model.endswith(".gguf") else model
        else:
            model = None

        context_tokens = data.get("n_ctx")

        if not isinstance(context_tokens, int):
            settings = data.get("default_generation_settings")
            if isinstance(settings, dict):
                candidate = settings.get("n_ctx")
                context_tokens = candidate if isinstance(candidate, int) else None
            else:
                context_tokens = None

        return ServerInfo(
            reachable=True,
            endpoint=self.config.endpoint,
            model=model,
            context_tokens=context_tokens,
        )


def _rejection_error(exc: HTTPError) -> ManhattanError:
    """
    Turn an HTTP error from llama-server into the right agent error.

    A running server that refuses a request is a different problem from one
    that cannot be reached, and context overflow is different again -- it is
    the operator's most common failure and the only one with an obvious fix.
    """
    body = _read_error_body(exc)
    error: dict[str, Any] = {}

    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
            error = parsed["error"]
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    kind = error.get("type")
    message = error.get("message")
    message = message.strip() if isinstance(message, str) else ""

    overflowed = kind == "exceed_context_size_error" or (
        "context size" in message.lower() and "exceed" in message.lower()
    )

    if overflowed:
        prompt_tokens = error.get("n_prompt_tokens")
        context_size = error.get("n_ctx")

        if isinstance(prompt_tokens, int) and isinstance(context_size, int):
            summary = (
                f"The conversation no longer fits in the model's context "
                f"window ({prompt_tokens} of {context_size} tokens)."
            )
        else:
            summary = (
                "The conversation no longer fits in the model's context window."
            )

        return ContextOverflow(
            summary,
            detail=body,
            prompt_tokens=prompt_tokens if isinstance(prompt_tokens, int) else None,
            context_size=context_size if isinstance(context_size, int) else None,
        )

    headline = (
        f"llama-server rejected the request (HTTP {exc.code})."
        if not message
        else f"llama-server rejected the request: {message}"
    )

    return RequestRejected(headline, detail=body)


def _error_message(error: dict[str, Any]) -> str:
    message = error.get("message")

    if isinstance(message, str) and message.strip():
        return f"llama-server error: {message.strip()}"

    return "llama-server reported an error."


def _read_error_body(exc: HTTPError) -> str:
    try:
        return exc.read(4096).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return str(exc.reason)

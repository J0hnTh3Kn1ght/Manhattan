"""Model transport for llama-server's ``/v1/chat/completions`` endpoint.

Turns a request into a stream of :class:`StreamDelta`.
"""

from __future__ import annotations

from json import dumps, JSONDecodeError, loads
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPResponse
from socket import SHUT_RDWR
from typing import Any, Iterator
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from ..config import ModelConfig
from ..security import require_local_endpoint
from .cancellation import Cancellation
from .conversation import ToolCall
from .errors import ContextOverflow, ManhattanError, ProtocolError, RequestRejected, TransportError





@dataclass(frozen=True)
class StreamDelta:
    content: str = ""
    # Never rendered; carried so activity can be reported.
    reasoning: str = ""
    tool_call_deltas: tuple[dict[str, Any], ...] = ()
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    # Share of the prompt read so far, sent before the first token.
    prompt_percent: int | None = None
    # Tokens in the whole prompt, and how many of them the server kept from the last one.
    prompt_total: int = 0
    prompt_cached: int = 0

@dataclass
class ServerInfo:
    reachable: bool
    model: str | None = None
    context_tokens: int | None = None
    error: str | None = None





class ToolCallAssembler:
    """Reassembles streamed tool-call fragments.

    A call may arrive whole or split across deltas. Fragments are keyed by
    ``index`` when present, falling back to arrival order.
    """

    def __init__(self) -> None:
        # In arrival order.
        self._slots: dict[int, dict[str, Any]] = {}

    def feed(self, deltas: tuple[dict[str, Any], ...]) -> None:
        for delta in deltas:
            if not isinstance(delta, dict):
                continue

            index = delta.get("index")

            if not isinstance(index, int):
                index = next(reversed(self._slots), 0)

            slot = self._slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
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

    def progress(self) -> tuple[int, str | None]:
        """Argument characters gathered so far, and the name of the call still receiving them."""
        total = 0
        active: str | None = None

        for slot in self._slots.values():
            total += len(slot["arguments"])
            name = slot["name"].strip()

            if name:
                active = name

        return total, active

    def build(self) -> tuple[ToolCall, ...]:
        calls: list[ToolCall] = []

        for position, slot in enumerate(self._slots.values()):
            name = slot["name"].strip()

            if not name:
                continue

            call_id = slot["id"] or f"call_{position}"
            calls.append(ToolCall(id=call_id, name=name, arguments=slot["arguments"] or "{}"))

        return tuple(calls)





def _parse_sse_payload(payload: str) -> dict[str, Any] | None:
    """Decode one SSE ``data:`` payload, or ``None`` for the terminator."""
    if payload == "[DONE]":
        return None

    try:
        data = loads(payload)
    except JSONDecodeError as exc:
        raise ProtocolError("llama-server sent a malformed streaming chunk.", detail=f"{exc}: {payload[:400]}") from exc

    if not isinstance(data, dict):
        raise ProtocolError("llama-server sent an unexpected streaming chunk.", detail=payload[:400])

    return data



def delta_from_chunk(chunk: dict[str, Any]) -> StreamDelta:
    usage = chunk.get("usage")
    usage = usage if isinstance(usage, dict) else None

    progress = chunk.get("prompt_progress")

    if isinstance(progress, dict):
        total, cached, processed = (progress.get(key) for key in ("total", "cache", "processed"))

        # Counted without the cached part, which costs no time.
        if all(isinstance(value, int) for value in (total, cached, processed)) and total > cached:
            return StreamDelta(prompt_percent=100 * (processed - cached) // (total - cached), prompt_total=total, prompt_cached=cached)

    choices = chunk.get("choices")

    if not isinstance(choices, list) or not choices:
        # Usage-only chunks (stream_options.include_usage) carry no choices.
        return StreamDelta(usage=usage)

    choice = choices[0]

    if not isinstance(choice, dict):
        raise ProtocolError("llama-server sent an invalid choice object.")

    finish_reason = choice.get("finish_reason")
    finish_reason = finish_reason if isinstance(finish_reason, str) else None

    # A streaming chunk carries `delta`, and a final one may carry `message`.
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

    return StreamDelta(content=content, reasoning=reasoning, tool_call_deltas=tool_call_deltas, finish_reason=finish_reason, usage=usage)





@dataclass
class LlamaServerClient:
    config: ModelConfig

    def __post_init__(self) -> None:
        self.config.endpoint = require_local_endpoint(self.config.endpoint)

    def build_payload(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, *, allow_tools: bool, max_tokens: int | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.config.name,
            "messages": messages,
            "temperature": self.config.temperature,
            "top_p": self.config.top_p,
            "max_tokens": max_tokens or self.config.max_output_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            # llama-server's own field: progress events while it reads the prompt.
            "return_progress": True,
        }

        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto" if allow_tools else "none"

        return payload

    def stream_chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, *, cancellation: Cancellation | None = None, allow_tools: bool = True, max_tokens: int | None = None) -> Iterator[StreamDelta]:
        cancellation = cancellation or Cancellation()
        payload = self.build_payload(messages, tools, allow_tools=allow_tools, max_tokens=max_tokens)
        body = dumps(payload, ensure_ascii=False).encode("utf-8")

        url = urlsplit(self.config.chat_url)
        # A direct connection, so the conversation never goes through a proxy.
        connection = HTTPConnection(url.hostname, url.port or 80, timeout=self.config.request_timeout)
        link = None

        try:
            connection.connect()
            # Kept here, since the connection lets go of its socket once the headers arrive.
            link = connection.sock

            # On Ctrl+C the socket is shut down, which ends a blocked read.
            with cancellation.attach(lambda: link.shutdown(SHUT_RDWR)):
                connection.request("POST", url.path, body, {"Content-Type": "application/json", "Accept": "text/event-stream"})

                with connection.getresponse() as response:
                    if response.status != 200:
                        raise _rejection_error(response)

                    yield from self._read_stream(response, cancellation)
        except TimeoutError as exc:
            raise TransportError("llama-server did not respond in time.", detail=str(exc)) from exc
        except (OSError, HTTPException) as exc:
            cancellation.raise_if_cancelled()
            raise TransportError("The connection to llama-server was interrupted." if link else "Unable to reach llama-server.", detail=str(exc)) from exc
        finally:
            connection.close()

    def _read_stream(self, response: HTTPResponse, cancellation: Cancellation) -> Iterator[StreamDelta]:
        while True:
            raw_line = response.readline()
            # A cancelled read ends like a finished one.
            cancellation.raise_if_cancelled()

            if not raw_line:
                raise HTTPException("The stream ended before [DONE].")

            try:
                line = raw_line.decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise ProtocolError("llama-server sent a non-UTF-8 stream.", detail=str(exc)) from exc

            # Comments (":"), "event:" lines and keep-alive blanks carry no payload.
            if not line.startswith("data:"):
                continue

            chunk = _parse_sse_payload(line[5:].strip())

            if chunk is None:
                return

            error = chunk.get("error")

            if isinstance(error, dict):
                raise TransportError(_error_message(error), detail=dumps(error, ensure_ascii=False)[:600])

            yield delta_from_chunk(chunk)

    def server_info(self) -> ServerInfo:
        """Best-effort backend probe. Never raises."""
        try:
            request = Request(self.config.props_url, method="GET", headers={"Accept": "application/json"})

            # Loopback requests never go through a proxy.
            with build_opener(ProxyHandler({})).open(request, timeout=self.config.connect_timeout) as response:
                data = loads(response.read(1_000_000).decode("utf-8"))
        # OSError covers URLError, HTTPError and timeouts.
        except (OSError, HTTPException) as exc:
            return ServerInfo(reachable=False, error=str(getattr(exc, "reason", exc)) or type(exc).__name__)
        # Undecodable bytes and invalid JSON are both ValueErrors.
        except ValueError as exc:
            return ServerInfo(reachable=False, error=f"invalid /props response: {exc}")

        if not isinstance(data, dict):
            return ServerInfo(reachable=True, error="unexpected /props response")

        model = data.get("model_path") or data.get("model")
        model = model.rsplit("/", 1)[-1].removesuffix(".gguf") if isinstance(model, str) else None

        context_tokens = data.get("n_ctx")

        # n_ctx may come only inside the default generation settings.
        if not isinstance(context_tokens, int):
            settings = data.get("default_generation_settings")
            context_tokens = settings.get("n_ctx") if isinstance(settings, dict) else None

        return ServerInfo(reachable=True, model=model, context_tokens=context_tokens if isinstance(context_tokens, int) else None)





def _rejection_error(response: HTTPResponse) -> ManhattanError:
    """Map an HTTP error from llama-server to the right agent error."""
    body = _read_error_body(response)
    error: dict[str, Any] = {}

    try:
        parsed = loads(body)
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
            error = parsed["error"]
    except ValueError:
        pass

    kind = error.get("type")
    message = error.get("message")
    message = message.strip() if isinstance(message, str) else ""

    overflowed = kind == "exceed_context_size_error" or ("context size" in message.lower() and "exceed" in message.lower())

    if overflowed:
        prompt_tokens = error.get("n_prompt_tokens")
        context_size = error.get("n_ctx")

        if isinstance(prompt_tokens, int) and isinstance(context_size, int):
            summary = f"The conversation no longer fits in the model's context window ({prompt_tokens} of {context_size} tokens)."
        else:
            summary = "The conversation no longer fits in the model's context window."

        return ContextOverflow(summary, detail=body)

    headline = f"llama-server rejected the request (HTTP {response.status})." if not message else f"llama-server rejected the request: {message}"

    return RequestRejected(headline, detail=body)



def _error_message(error: dict[str, Any]) -> str:
    message = error.get("message")

    if isinstance(message, str) and message.strip():
        return f"llama-server error: {message.strip()}"

    return "llama-server reported an error."



def _read_error_body(response: HTTPResponse) -> str:
    try:
        return response.read(4096).decode("utf-8", "replace")
    except Exception:
        return str(response.reason)

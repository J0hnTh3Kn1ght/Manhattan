"""Transport: SSE decoding, tool-call assembly, request shape, cancellation."""

from __future__ import annotations

import io
import json

import pytest

from manhattan.agent.cancellation import Cancellation
from manhattan.agent.errors import ProtocolError, TransportError, TurnCancelled
from manhattan.agent.model import (
    LlamaServerClient,
    ToolCallAssembler,
    delta_from_chunk,
)
from manhattan.config import ModelConfig
from manhattan.security import SecurityViolation


class FakeResponse:
    """A minimal stand-in for the object urlopen returns."""

    def __init__(self, lines: list[str]) -> None:
        self._stream = io.BytesIO("".join(lines).encode("utf-8"))
        self.closed = False

    def readline(self) -> bytes:
        if self.closed:
            raise ValueError("I/O operation on closed file.")

        return self._stream.readline()

    def close(self) -> None:
        self.closed = True


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n"


def content_chunk(text: str) -> dict:
    return {"choices": [{"index": 0, "delta": {"content": text}}]}


def client() -> LlamaServerClient:
    return LlamaServerClient(ModelConfig())


# -- chunk decoding ------------------------------------------------------


def test_content_delta_is_decoded():
    delta = delta_from_chunk(content_chunk("hello"))
    assert delta.content == "hello"
    assert delta.reasoning == ""


def test_reasoning_is_separated_from_content():
    delta = delta_from_chunk(
        {"choices": [{"delta": {"reasoning_content": "internal", "content": "out"}}]}
    )

    assert delta.reasoning == "internal"
    assert delta.content == "out"


def test_non_streaming_message_shape_is_accepted():
    delta = delta_from_chunk(
        {"choices": [{"message": {"content": "whole answer"}, "finish_reason": "stop"}]}
    )

    assert delta.content == "whole answer"
    assert delta.finish_reason == "stop"


def test_usage_only_chunk_has_no_choices():
    delta = delta_from_chunk({"choices": [], "usage": {"prompt_tokens": 7}})
    assert delta.usage == {"prompt_tokens": 7}


def test_invalid_choice_object_is_a_protocol_error():
    with pytest.raises(ProtocolError):
        delta_from_chunk({"choices": ["nonsense"]})


# -- tool-call assembly --------------------------------------------------


def test_assembler_joins_fragments():
    assembler = ToolCallAssembler()
    assembler.feed(
        ({"index": 0, "id": "c1", "function": {"name": "knowledge_search"}},)
    )
    assembler.feed(({"index": 0, "function": {"arguments": '{"query": "ss'}},))
    assembler.feed(({"index": 0, "function": {"arguments": 'rf"}'}},))

    calls = assembler.build()

    assert len(calls) == 1
    assert calls[0].name == "knowledge_search"
    assert calls[0].parsed_arguments() == {"query": "ssrf"}


def test_assembler_handles_missing_index_and_id():
    assembler = ToolCallAssembler()
    assembler.feed(({"function": {"name": "knowledge_read", "arguments": "{}"}},))

    calls = assembler.build()

    assert calls[0].id == "call_0"
    assert calls[0].name == "knowledge_read"


def test_assembler_skips_nameless_calls():
    assembler = ToolCallAssembler()
    assembler.feed(({"index": 0, "function": {"arguments": "{}"}},))

    assert assembler.build() == ()


# -- stream reading ------------------------------------------------------


def test_stream_stops_at_done_marker():
    response = FakeResponse(
        [sse(content_chunk("a")), "\n", ": comment\n", sse(content_chunk("b")), "data: [DONE]\n"]
    )

    deltas = list(client()._read_stream(response))

    assert "".join(d.content for d in deltas) == "ab"


def test_stream_rejects_malformed_json():
    response = FakeResponse(["data: {not json\n"])

    with pytest.raises(ProtocolError):
        list(client()._read_stream(response))


def test_stream_surfaces_server_side_errors():
    response = FakeResponse([sse({"error": {"message": "context overflow"}})])

    with pytest.raises(TransportError) as excinfo:
        list(client()._read_stream(response))

    assert "context overflow" in excinfo.value.message


def test_closed_socket_during_cancellation_is_a_clean_stop():
    response = FakeResponse([sse(content_chunk("a"))])
    cancellation = Cancellation()

    stream = client()._read_stream(response, cancellation)
    assert next(stream).content == "a"

    cancellation.cancel()
    response.close()

    with pytest.raises(TurnCancelled):
        next(stream)


def test_broken_socket_without_cancellation_is_a_transport_error():
    response = FakeResponse([sse(content_chunk("a"))])
    response.close()

    with pytest.raises(TransportError):
        list(client()._read_stream(response, Cancellation()))


# -- request shape -------------------------------------------------------


def test_payload_enables_streaming_and_sequential_tools():
    tools = [{"type": "function", "function": {"name": "knowledge_search"}}]
    payload = client().build_payload([], tools, allow_tools=True)

    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["tool_choice"] == "auto"
    assert payload["parallel_tool_calls"] is False


def test_payload_disables_tools_on_the_final_round():
    tools = [{"type": "function", "function": {"name": "knowledge_search"}}]
    payload = client().build_payload([], tools, allow_tools=False)

    assert payload["tool_choice"] == "none"


def test_payload_omits_tools_when_there_are_none():
    payload = client().build_payload([], None, allow_tools=True)

    assert "tools" not in payload
    assert "tool_choice" not in payload


# -- boundary ------------------------------------------------------------


def test_remote_endpoints_are_refused():
    config = ModelConfig(endpoint="http://example.com:8080")

    with pytest.raises(SecurityViolation):
        LlamaServerClient(config)


def test_server_info_reports_an_unreachable_backend():
    config = ModelConfig(endpoint="http://127.0.0.1:9", connect_timeout=0.25)
    info = LlamaServerClient(config).server_info()

    assert info.reachable is False
    assert info.error


def test_torn_down_internals_during_cancellation_are_a_clean_stop():
    """Closing the socket from a signal handler makes http.client raise
    AttributeError from its own half-dismantled state; that must read as a
    cancellation, not a crash."""

    class Exploding:
        def readline(self):
            raise AttributeError("'NoneType' object has no attribute 'peek'")

        def close(self):
            pass

    cancellation = Cancellation()
    cancellation.cancel()

    with pytest.raises(TurnCancelled):
        list(client()._read_stream(Exploding(), cancellation))


def test_http_protocol_errors_become_transport_errors():
    from http.client import IncompleteRead

    class Truncated:
        def readline(self):
            raise IncompleteRead(b"partial")

        def close(self):
            pass

    with pytest.raises(TransportError):
        list(client()._read_stream(Truncated(), Cancellation()))


def test_genuinely_unexpected_errors_are_not_swallowed():
    class Broken:
        def readline(self):
            raise ZeroDivisionError("bug")

        def close(self):
            pass

    with pytest.raises(ZeroDivisionError):
        list(client()._read_stream(Broken(), Cancellation()))


# -- rejection classification --------------------------------------------


def _http_error(body: str, code: int = 400):
    from urllib.error import HTTPError

    return HTTPError("http://127.0.0.1:8080", code, "Bad Request", {}, io.BytesIO(body.encode()))


def test_context_overflow_is_its_own_error():
    from manhattan.agent.errors import ContextOverflow
    from manhattan.agent.model import _rejection_error

    body = json.dumps(
        {
            "error": {
                "code": 400,
                "message": "request (8246 tokens) exceeds the available context size (8192 tokens), try increasing it",
                "type": "exceed_context_size_error",
                "n_prompt_tokens": 8246,
                "n_ctx": 8192,
            }
        }
    )

    error = _rejection_error(_http_error(body))

    assert isinstance(error, ContextOverflow)
    assert error.kind == "context"
    assert error.prompt_tokens == 8246
    assert error.context_size == 8192
    # The operator must not be told to start a backend that is already up.
    assert "8246 of 8192" in error.message
    assert "ai-start" not in error.message


def test_other_rejections_are_not_reported_as_unreachable():
    from manhattan.agent.errors import RequestRejected
    from manhattan.agent.model import _rejection_error

    body = json.dumps({"error": {"message": "unknown field 'nope'", "type": "invalid_request"}})
    error = _rejection_error(_http_error(body))

    assert isinstance(error, RequestRejected)
    assert error.kind == "rejected"
    assert "unknown field" in error.message


def test_unparseable_rejection_bodies_still_produce_a_clean_error():
    from manhattan.agent.errors import RequestRejected
    from manhattan.agent.model import _rejection_error

    error = _rejection_error(_http_error("<html>502</html>", code=502))

    assert isinstance(error, RequestRejected)
    assert "HTTP 502" in error.message

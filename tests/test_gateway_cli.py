"""The gateway's operator CLI."""

from __future__ import annotations

import json

import pytest

from knowledge.gateway import cli
from knowledge.gateway.gateway import GrimoireUnavailable


class StubGateway:
    """Records calls and returns fixed data."""

    instances: list["StubGateway"] = []

    def __init__(self, base_url: str | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.error: BaseException | None = None
        StubGateway.instances.append(self)

    def _record(self, name: str, kwargs: dict):
        self.calls.append((name, kwargs))

        if self.error is not None:
            raise self.error

    def search(self, **kwargs):
        self._record("search", kwargs)
        return [{"source": "s", "path": "p.md", "title": "T", "snippet": "x"}]

    def read(self, **kwargs):
        self._record("read", kwargs)
        return "# Document\n\nBody."

    def read_for_tool(self, **kwargs):
        self._record("read_for_tool", kwargs)
        return {
            "source": "s",
            "path": "p.md",
            "content": "Bounded body.",
            "truncated": True,
            "content_chars": 13,
        }

    def retrieve(self, **kwargs):
        self._record("retrieve", kwargs)
        return [{"source": "s", "path": "p.md", "content": "Body."}]

    def retrieve_text(self, **kwargs):
        self._record("retrieve_text", kwargs)
        return "===== KNOWLEDGE DOCUMENT 1 ====="

    def describe(self):
        self._record("describe", {})
        return {
            "local": {
                "root": "/home/u/Manhattan-AI/knowledge",
                "indexed": True,
                "sources": {"rust": 3},
                "documents": 3,
                "available_sources": ["rust"],
            },
            "grimoire": {
                "endpoint": "http://127.0.0.1:8000",
                "available": True,
                "detail": "available",
            },
        }


@pytest.fixture
def stub(monkeypatch):
    StubGateway.instances.clear()
    monkeypatch.setattr(cli, "KnowledgeBase", StubGateway)
    return StubGateway


def last(stub) -> StubGateway:
    return stub.instances[-1]


def test_search_emits_json(stub, capsys):
    assert cli.main(["search", "ssrf", "--limit", "3"]) == cli.EXIT_OK

    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["source"] == "s"
    assert last(stub).calls[0][1]["limit"] == 3


def test_read_prints_raw_text_by_default(stub, capsys):
    assert cli.main(["read", "s", "p.md"]) == cli.EXIT_OK

    out = capsys.readouterr().out
    assert "# Document" in out
    assert last(stub).calls[0][0] == "read"


def test_read_json_uses_the_tool_shaped_response(stub, capsys):
    assert cli.main(["read", "s", "p.md", "--json"]) == cli.EXIT_OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["truncated"] is True
    assert last(stub).calls[0][0] == "read_for_tool"


def test_read_max_chars_bounds_the_output(stub, capsys):
    assert cli.main(["read", "s", "p.md", "--max-chars", "500"]) == cli.EXIT_OK

    name, kwargs = last(stub).calls[0]
    assert name == "read_for_tool"
    assert kwargs["max_chars"] == 500
    assert capsys.readouterr().out.strip() == "Bounded body."


def test_retrieve_text_renders_one_block(stub, capsys):
    assert cli.main(["retrieve", "ssrf", "--text"]) == cli.EXIT_OK

    assert "KNOWLEDGE DOCUMENT" in capsys.readouterr().out
    assert last(stub).calls[0][0] == "retrieve_text"


def test_status_reports_both_sources(stub, capsys):
    assert cli.main(["status"]) == cli.EXIT_OK

    out = capsys.readouterr().out
    assert "Local:" in out
    assert "rust: 3" in out
    assert "Grimoire:  available" in out
    assert ".md" in out


def test_status_reports_an_unreachable_grimoire(stub, capsys):
    def offline(self):
        return {
            "local": {
                "root": "/k",
                "indexed": False,
                "sources": {},
                "documents": 0,
                "available_sources": ["rust"],
            },
            "grimoire": {
                "endpoint": "http://127.0.0.1:8000",
                "available": False,
                "detail": "connection refused",
            },
        }

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(StubGateway, "describe", offline)

        # Neither source can answer, so this is a genuine failure.
        assert cli.main(["status"]) == cli.EXIT_ERROR

    out = capsys.readouterr().out
    assert "unavailable (connection refused)" in out
    assert "not indexed yet" in out


def test_status_is_ok_with_local_knowledge_alone(stub, capsys):
    def local_only(self):
        return {
            "local": {
                "root": "/k",
                "indexed": True,
                "sources": {"rust": 2},
                "documents": 2,
                "available_sources": ["rust"],
            },
            "grimoire": {
                "endpoint": "http://127.0.0.1:8000",
                "available": False,
                "detail": "connection refused",
            },
        }

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(StubGateway, "describe", local_only)

        # Local knowledge alone is a usable state.
        assert cli.main(["status"]) == cli.EXIT_OK


def test_gateway_errors_are_reported_without_a_traceback(stub, capsys):
    def failing_init(self, base_url=None):
        StubGateway.instances.append(self)
        self.calls = []
        self.error = GrimoireUnavailable("Grimoire is down")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(StubGateway, "__init__", failing_init)

        assert cli.main(["search", "ssrf"]) == cli.EXIT_ERROR

    captured = capsys.readouterr()
    assert "ERROR: Grimoire is down" in captured.err
    assert "Traceback" not in captured.err


def test_a_bad_endpoint_does_not_escape_as_a_traceback(monkeypatch, capsys):
    """Constructing the gateway validates the endpoint and can raise."""

    def exploding(base_url=None):
        raise ValueError("Grimoire base URL must be exactly http://127.0.0.1:8000.")

    monkeypatch.setattr(cli, "KnowledgeBase", exploding)

    assert cli.main(["search", "ssrf"]) == cli.EXIT_ERROR
    assert "ERROR:" in capsys.readouterr().err


def test_missing_command_is_a_usage_error():
    with pytest.raises(SystemExit) as excinfo:
        cli.main([])

    assert excinfo.value.code == cli.EXIT_USAGE

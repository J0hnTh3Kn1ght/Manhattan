"""Shared test fixtures.

Nothing here touches the network, llama-server, or Grimoire: the transport
and the gateway are both substituted by fakes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterator, Sequence

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from manhattan.agent.cancellation import Cancellation  # noqa: E402
from manhattan.agent.model import ServerInfo, StreamDelta  # noqa: E402
from manhattan.config import Config  # noqa: E402


def text_deltas(text: str, chunk: int = 8) -> list[StreamDelta]:
    """Split ``text`` into content deltas, ending with a stop reason."""
    pieces = [text[index : index + chunk] for index in range(0, len(text), chunk)]
    deltas = [StreamDelta(content=piece) for piece in pieces]
    deltas.append(StreamDelta(finish_reason="stop"))
    return deltas


def tool_call_deltas(
    name: str,
    arguments: dict[str, Any],
    call_id: str = "call_1",
    *,
    split: bool = True,
) -> list[StreamDelta]:
    """Produce deltas describing one tool call, optionally fragmented."""
    encoded = json.dumps(arguments)

    if not split:
        return [
            StreamDelta(
                tool_call_deltas=(
                    {
                        "index": 0,
                        "id": call_id,
                        "function": {"name": name, "arguments": encoded},
                    },
                ),
            ),
            StreamDelta(finish_reason="tool_calls"),
        ]

    midpoint = len(encoded) // 2

    return [
        StreamDelta(
            tool_call_deltas=(
                {
                    "index": 0,
                    "id": call_id,
                    "function": {"name": name, "arguments": encoded[:midpoint]},
                },
            ),
        ),
        StreamDelta(
            tool_call_deltas=(
                {"index": 0, "function": {"arguments": encoded[midpoint:]}},
            ),
        ),
        StreamDelta(finish_reason="tool_calls"),
    ]


class FakeTransport:
    """
    A scripted :class:`manhattan.agent.model.ChatTransport`.

    Each entry in ``rounds`` is either a list of deltas to stream or an
    exception to raise, which covers the failure paths without a server.
    """

    def __init__(
        self,
        rounds: Sequence[Sequence[StreamDelta] | BaseException],
        info: ServerInfo | None = None,
    ) -> None:
        self.rounds = list(rounds)
        self.calls: list[dict[str, Any]] = []
        self.info = info or ServerInfo(
            reachable=True,
            endpoint="http://127.0.0.1:8080",
            model="test-model",
            context_tokens=8192,
        )
        #: Set to a callable to run side effects mid-stream (e.g. cancel).
        self.on_delta = None

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        cancellation: Cancellation | None = None,
        allow_tools: bool = True,
    ) -> Iterator[StreamDelta]:
        self.calls.append(
            {
                "messages": [dict(message) for message in messages],
                "tools": tools,
                "allow_tools": allow_tools,
            }
        )

        if not self.rounds:
            raise AssertionError("FakeTransport ran out of scripted rounds.")

        scripted = self.rounds.pop(0)

        if isinstance(scripted, BaseException):
            raise scripted

        for index, delta in enumerate(scripted):
            if cancellation is not None:
                cancellation.raise_if_cancelled()

            if self.on_delta is not None:
                self.on_delta(index, cancellation)

            yield delta

    def server_info(self) -> ServerInfo:
        return self.info


class FakeGateway:
    """Stands in for :class:`knowledge.gateway.KnowledgeGateway`."""

    def __init__(
        self,
        results: list[dict[str, Any]] | None = None,
        document: str = "# Document\n\nBody text.",
        error: BaseException | None = None,
    ) -> None:
        self.results = results if results is not None else [
            {
                "source": "payloadsallthethings",
                "title": "SSRF",
                "category": "wikis",
                "path": "Server Side Request Forgery/README.md",
                "snippet": "Server Side Request Forgery notes.",
            }
        ]
        self.document = document
        self.error = error
        self.searches: list[dict[str, Any]] = []
        self.reads: list[dict[str, Any]] = []

    def search(
        self,
        query: str,
        category: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        if self.error is not None:
            raise self.error

        self.searches.append({"query": query, "category": category, "limit": limit})
        return self.results[:limit]

    def search_for_tool(
        self,
        query: str,
        category: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        return {
            "query": query,
            "category": category,
            "results": self.search(query, category, limit),
        }

    def read(self, source: str, path: str) -> str:
        if self.error is not None:
            raise self.error

        self.reads.append({"source": source, "path": path})
        return self.document

    def describe(self) -> dict[str, Any]:
        """Mirrors KnowledgeBase.describe, which owns the liveness probe."""
        available = self.error is None

        return {
            "local": {
                "root": "/fake/knowledge",
                "indexed": False,
                "sources": {},
                "documents": 0,
                "available_sources": [],
            },
            "grimoire": {
                "endpoint": "http://127.0.0.1:8000",
                "available": available,
                "detail": "available" if available else str(self.error),
            },
        }

    def read_for_tool(
        self,
        source: str,
        path: str,
        max_chars: int = 12_000,
    ) -> dict[str, Any]:
        content = self.read(source, path)
        truncated = len(content) > max_chars

        return {
            "source": source,
            "path": path,
            "content": content[:max_chars],
            "truncated": truncated,
            "content_chars": min(len(content), max_chars),
        }


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """
    Keep every test out of the operator's real state directory.

    Workspace backups and the local knowledge index default to
    ~/.local/state/manhattan; without this the suite quietly deposited .bak
    files there on each run.
    """
    state = tmp_path / "state"
    monkeypatch.setenv("MANHATTAN_STATE_DIR", str(state))

    from knowledge.gateway import local as local_module
    from workspace import workspace as workspace_module

    monkeypatch.setattr(
        workspace_module, "BACKUP_DIR", state / "workspace-backups"
    )
    monkeypatch.setattr(
        local_module, "KNOWLEDGE_INDEX_PATH", state / "knowledge.db"
    )

    return state


@pytest.fixture
def config(isolated_state) -> Config:
    config = Config()
    config.history.state_dir = isolated_state
    config.ui.color = False
    config.ui.spinner = False
    config.history.persist_input = False
    config.history.persist_session = False
    return config


@pytest.fixture
def gateway() -> FakeGateway:
    return FakeGateway()

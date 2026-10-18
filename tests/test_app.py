"""
Application-level behaviour: wiring, interruption policy and error handling.

The prompt is driven through a prompt_toolkit pipe input so the read/eval
loop can be exercised without a real terminal.
"""

from __future__ import annotations

import io

import pytest
from conftest import FakeGateway, FakeTransport, text_deltas
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from knowledge.tools import KnowledgeToolDispatcher
from manhattan.agent.errors import TransportError
from manhattan.agent.loop import Agent
from manhattan.agent.model import ServerInfo
from manhattan.agent.tools import ToolRegistry
from manhattan.cli.app import ManhattanApp
from manhattan.cli.commands import Command
from manhattan.cli.render import MANHATTAN_THEME


@pytest.fixture
def app_session():
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            yield pipe


def build_app(config, rounds=(), gateway=None, info=None):
    console = Console(
        file=io.StringIO(),
        width=88,
        theme=MANHATTAN_THEME,
        no_color=True,
        highlight=False,
    )
    app = ManhattanApp(config, console=console)

    # Swap the live transport and gateway for scripted fakes.
    app.transport = FakeTransport(list(rounds), info=info)
    app.tools = ToolRegistry(
        config.agent,
        dispatcher=KnowledgeToolDispatcher(gateway or FakeGateway()),
    )
    app.agent = Agent(config, app.transport, app.tools)

    return app


def output(app) -> str:
    return app.ui.console.file.getvalue()


def test_app_wires_agent_transport_and_tools(config, app_session):
    app = ManhattanApp(config)

    assert app.agent.transport is app.transport
    assert app.agent.tools is app.tools
    assert app.tools.names == ("knowledge_search", "knowledge_read")
    assert len(app.commands) >= 12


def test_a_turn_renders_through_the_app(config, app_session):
    app = build_app(config, [text_deltas("Local answer.")])

    app.run_turn("hello")

    assert "Local answer." in output(app)
    assert len(app.agent.conversation.visible_messages()) == 2


def test_backend_failure_is_reported_without_a_traceback(config, app_session):
    app = build_app(config, [TransportError("Unable to reach llama-server.", "refused")])

    app.run_turn("hello")
    text = output(app)

    assert "Unable to reach llama-server." in text
    assert "ai-start" in text
    assert "Traceback" not in text


def test_unknown_command_suggests_alternatives(config, app_session):
    app = build_app(config)

    assert app.run_command("/contxt") is False
    assert "/context" in output(app)


def test_a_failing_command_does_not_crash_the_app(config, app_session):
    app = build_app(config)

    def explode(context):
        raise RuntimeError("handler bug")

    app.commands._by_name["status"] = Command(
        name="status",
        summary="",
        handler=explode,
    )

    assert app.run_command("/status") is False
    assert "/status failed" in output(app)


def test_exit_command_stops_the_loop(config, app_session):
    app = build_app(config)

    assert app.run_command("/exit") is True


def test_first_interrupt_cancels_and_second_escalates(config, app_session):
    app = build_app(config)
    app._turn_interrupts = 0

    app._on_sigint(2, None)
    assert app.agent.cancellation.cancelled is True

    with pytest.raises(KeyboardInterrupt):
        app._on_sigint(2, None)


def test_interrupted_turn_leaves_the_conversation_usable(config, app_session):
    def cancel_early(index, cancellation):
        if index == 1 and cancellation is not None:
            cancellation.cancel()

    app = build_app(config, [text_deltas("abcdefghij" * 4, chunk=10)])
    app.transport.on_delta = cancel_early

    app.run_turn("write something long")

    assert "Interrupted" in output(app)

    # No unanswered tool calls, and the next turn can proceed.
    for message in app.agent.conversation.messages:
        if message.role == "assistant":
            assert message.tool_calls == ()


def test_status_reports_backend_and_knowledge(config, app_session):
    app = build_app(config)
    app.show_status()
    text = output(app)

    assert "Endpoint" in text
    assert "127.0.0.1:8080" in text
    assert "knowledge_search" in text


def test_status_reports_an_offline_backend(config, app_session):
    app = build_app(
        config,
        info=ServerInfo(
            reachable=False,
            endpoint="http://127.0.0.1:8080",
            error="Connection refused",
        ),
    )
    app.show_status()

    assert "offline" in output(app)


def test_knowledge_status_survives_a_broken_gateway(config, app_session):
    app = build_app(config, gateway=FakeGateway(error=RuntimeError("grimoire down")))

    available, detail = app.knowledge_status()

    assert available is False
    assert "grimoire down" in detail


def test_knowledge_status_reports_local_knowledge_alone(config, app_session, monkeypatch):
    app = build_app(config)

    monkeypatch.setattr(
        app.tools.knowledge_gateway,
        "describe",
        lambda: {
            "local": {
                "root": "/k",
                "indexed": True,
                "documents": 4,
                "sources": {"rust": 4},
                "available_sources": ["rust"],
            },
            "grimoire": {
                "endpoint": "http://127.0.0.1:8000",
                "available": False,
                "detail": "refused",
            },
        },
    )

    available, detail = app.knowledge_status()

    # Local knowledge alone still counts as available.
    assert available is True
    assert "4 local documents" in detail
    assert "Grimoire unavailable" in detail


def test_context_hint_is_hidden_on_an_empty_session(config, app_session):
    app = build_app(config, [text_deltas("hi")])

    assert app._context_hint() == ""

    app.run_turn("hello")
    assert app._context_hint().startswith("ctx ")


def test_session_is_not_written_when_persistence_is_off(config, app_session, tmp_path):
    config.history.state_dir = tmp_path
    app = build_app(config, [text_deltas("hi")])

    app.run_turn("hello")
    app._shutdown()

    assert not (tmp_path / "sessions").exists()


def test_unexpected_failures_never_show_a_traceback(config, app_session):
    app = build_app(config, [ZeroDivisionError("bug in a lower layer")])

    app.run_turn("hello")
    text = output(app)

    assert "The turn failed unexpectedly." in text
    assert "Traceback" not in text
    assert "ZeroDivisionError" not in text


def test_debug_mode_shows_the_traceback(config, app_session):
    config.debug = True
    app = build_app(config, [ZeroDivisionError("bug in a lower layer")])

    app.run_turn("hello")

    assert "ZeroDivisionError" in output(app)

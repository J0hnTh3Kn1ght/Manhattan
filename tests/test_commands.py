"""Command registry, parsing, completion and handler behaviour."""

from __future__ import annotations

import io

import pytest
from conftest import FakeGateway, FakeTransport, text_deltas

from knowledge.tools import KnowledgeToolDispatcher
from manhattan.agent.loop import Agent
from manhattan.agent.tools import ToolRegistry
from manhattan.cli.commands import (
    Command,
    CommandContext,
    CommandRegistry,
    UnknownCommand,
    build_registry,
)
from manhattan.cli.render import MANHATTAN_THEME, ConsoleRenderer
from rich.console import Console


class StubApp:
    """A ManhattanApp with the terminal parts removed."""

    def __init__(self, config, gateway=None, transport=None):
        self.config = config
        self.commands = build_registry()
        self.tools = ToolRegistry(
            config.agent,
            dispatcher=KnowledgeToolDispatcher(gateway or FakeGateway()),
        )
        self.transport = transport or FakeTransport([])
        self.agent = Agent(config, self.transport, self.tools)

        self.console = Console(
            file=io.StringIO(),
            width=100,
            theme=MANHATTAN_THEME,
            no_color=True,
            highlight=False,
        )
        self.ui = ConsoleRenderer(config, console=self.console)

        self.config_path = None
        self.cli_overrides: dict[str, str] = {}
        self.banners = 0
        self.status_calls = 0
        self.config_changes = 0
        self.saved = None

    # -- app surface used by handlers --------------------------------

    def show_banner(self):
        self.banners += 1

    def show_status(self):
        self.status_calls += 1

    def on_config_changed(self):
        self.config_changes += 1

    def save_session(self):
        return self.saved

    def rebuild_tools(self):
        self.tools_rebuilt = getattr(self, "tools_rebuilt", 0) + 1

    # -- test helpers -------------------------------------------------

    def run(self, line):
        command, argv, raw = self.commands.parse(line)
        return command.handler(CommandContext(app=self, argv=argv, raw=raw))

    @property
    def output(self):
        return self.console.file.getvalue()


@pytest.fixture
def app(config):
    return StubApp(config)


# -- registry mechanics ----------------------------------------------


def test_every_documented_command_exists():
    registry = build_registry()
    expected = {
        "help",
        "clear",
        "reset",
        "history",
        "model",
        "context",
        "tools",
        "knowledge",
        "config",
        "status",
        "debug",
        "exit",
    }

    assert expected <= {command.name for command in registry}


def test_aliases_resolve_to_the_same_command():
    registry = build_registry()

    assert registry.resolve("q") is registry.resolve("exit")
    assert registry.resolve("kb") is registry.resolve("knowledge")
    assert registry.resolve("?") is registry.resolve("help")


def test_duplicate_registration_is_rejected():
    registry = CommandRegistry()
    registry.register(Command(name="a", summary="", handler=lambda ctx: None))

    with pytest.raises(ValueError):
        registry.register(
            Command(name="b", summary="", handler=lambda ctx: None, aliases=("a",))
        )


def test_unknown_command_suggests_near_matches():
    registry = build_registry()

    with pytest.raises(UnknownCommand) as excinfo:
        registry.resolve("histry")

    assert "history" in excinfo.value.suggestions


def test_command_detection():
    registry = build_registry()

    assert registry.is_command("/help")
    assert registry.is_command("  /help  ")
    assert not registry.is_command("tell me about /help")
    # "//" escapes a literal leading slash.
    assert not registry.is_command("//not-a-command")


def test_parse_splits_quoted_arguments():
    registry = build_registry()
    command, argv, raw = registry.parse('/knowledge read src "path with spaces.md"')

    assert command.name == "knowledge"
    assert argv == ["read", "src", "path with spaces.md"]
    assert raw == 'read src "path with spaces.md"'


def test_parse_tolerates_unbalanced_quotes():
    registry = build_registry()
    _, argv, _ = registry.parse('/knowledge search "ssrf')

    # shlex raises on the unbalanced quote; whitespace splitting takes over.
    assert argv == ["search", '"ssrf']


# -- completion --------------------------------------------------------


def test_completion_of_command_names():
    registry = build_registry()
    names = [text for text, _ in registry.complete("/he")]

    assert names == ["/help"]


def test_completion_includes_descriptions():
    registry = build_registry()
    candidates = dict(registry.complete("/co"))

    assert "/context" in candidates
    assert candidates["/context"]


def test_completion_of_command_arguments():
    registry = build_registry()

    assert [text for text, _ in registry.complete("/config ")] == [
        "set",
        "get",
        "save",
    ]
    assert "ui.color" in [text for text, _ in registry.complete("/config set ui.")]
    assert [text for text, _ in registry.complete("/config set ui.color ")] == [
        "true",
        "false",
    ]
    assert [text for text, _ in registry.complete("/knowledge ")] == ["search", "read"]


def test_plain_text_has_no_completions():
    registry = build_registry()

    assert registry.complete("what is ssrf") == []
    assert registry.complete("/nonexistent foo") == []


# -- handlers ----------------------------------------------------------


def test_help_lists_commands_and_key_bindings(app):
    app.run("/help")

    assert "/context" in app.output
    assert "Alt+Enter" in app.output


def test_help_for_one_command(app):
    app.run("/help knowledge")

    assert "/knowledge search" in app.output
    assert "/kb" in app.output


def test_clear_empties_the_conversation(app):
    app.agent.conversation.add_user("hello")
    app.run("/clear")

    assert app.agent.conversation.visible_messages() == ()
    assert app.banners == 1


def test_reset_clears_and_reloads(app):
    app.agent.conversation.add_user("hello")
    app.run("/reset")

    assert app.agent.conversation.visible_messages() == ()
    assert "reset" in app.output.lower()
    assert app.tools_rebuilt == 1


def test_config_set_applies_and_notifies(app):
    app.run("/config set model.temperature 0.7")

    assert app.config.model.temperature == pytest.approx(0.7)
    assert app.config_changes == 1


def test_config_set_rejects_out_of_range_values(app):
    app.run("/config set model.temperature 9")

    assert app.config.model.temperature == pytest.approx(0.2)
    assert "between" in app.output


def test_config_set_refuses_frozen_keys(app):
    app.run("/config set model.endpoint http://example.com")

    assert app.config.model.endpoint == "http://127.0.0.1:8080"
    assert "cannot be changed" in app.output


def test_config_set_rejects_unknown_keys(app):
    app.run("/config set nope 1")

    assert "Unknown setting" in app.output


def test_config_listing_shows_current_values(app):
    app.run("/config")

    assert "ui.color" in app.output
    assert "agent.max_tool_rounds" in app.output


def test_debug_toggles_and_accepts_explicit_state(app):
    app.run("/debug")
    assert app.config.debug is True

    app.run("/debug off")
    assert app.config.debug is False


def test_tools_lists_only_authorized_tools(app):
    app.run("/tools")

    assert "knowledge_search" in app.output
    assert "knowledge_read" in app.output
    assert "No shell" in app.output


def test_context_reports_usage(app):
    app.agent.conversation.add_user("hello")
    app.run("/context")

    assert "window" in app.output
    assert "8192" in app.output


def test_history_lists_and_shows_messages(app):
    app.agent.conversation.add_user("first question")
    app.agent.conversation.add_assistant("first answer")

    app.run("/history")
    assert "first question" in app.output

    app.run("/history 2")
    assert "first answer" in app.output


def test_history_rejects_bad_indexes(app):
    app.agent.conversation.add_user("only one")

    app.run("/history 9")
    assert "does not exist" in app.output

    app.run("/history abc")
    assert "Not a message number" in app.output


def test_history_save_explains_when_persistence_is_off(app):
    app.agent.conversation.add_user("hello")
    app.run("/history save")

    assert "persistence is off" in app.output.lower()


def test_history_save_with_nothing_to_save_does_not_blame_persistence(app):
    app.config.history.persist_session = True
    app.run("/history save")

    assert "persistence is off" not in app.output.lower()
    assert "nothing to save" in app.output.lower()


def test_knowledge_search_uses_the_gateway(config):
    gateway = FakeGateway()
    app = StubApp(config, gateway=gateway)

    app.run("/knowledge search ssrf localhost")

    assert gateway.searches[0]["query"] == "ssrf localhost"
    assert "payloadsallthethings" in app.output


def test_knowledge_read_renders_the_document(config):
    gateway = FakeGateway(document="# Title\n\nSome body.")
    app = StubApp(config, gateway=gateway)

    app.run("/knowledge read patts SSRF/README.md")

    assert gateway.reads[0]["path"] == "SSRF/README.md"
    assert "Some body" in app.output


def test_knowledge_requires_arguments(app):
    app.run("/knowledge search")
    assert "Usage" in app.output

    app.run("/knowledge read onlysource")
    assert "Usage" in app.output


def test_knowledge_reports_gateway_failure(config):
    app = StubApp(config, gateway=FakeGateway(error=RuntimeError("grimoire down")))

    app.run("/knowledge search ssrf")

    assert "Search failed" in app.output or "unavailable" in app.output


def test_status_delegates_to_the_app(app):
    app.run("/status")

    assert app.status_calls == 1


def test_exit_signals_shutdown(app):
    assert app.run("/exit").exit is True
    assert app.run("/q").exit is True


def test_model_reports_configuration(config):
    app = StubApp(config, transport=FakeTransport([text_deltas("x")]))
    app.run("/model")

    assert "GLM-4.7-Flash-Q4_K" in app.output
    assert "127.0.0.1:8080" in app.output

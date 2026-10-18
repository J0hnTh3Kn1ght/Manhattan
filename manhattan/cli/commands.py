"""
Slash-command system.

Commands are registered objects, not branches in a dispatch chain: each one
carries its own name, aliases, usage, help text and argument completer, and
the registry is the single source of truth for the help screen, the
completer and parsing.
"""

from __future__ import annotations

import difflib
import functools
import shlex
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Iterator, Sequence

from knowledge.gateway import GatewayError

from ..agent.conversation import Message
from ..config import (
    SETTINGS,
    SETTINGS_BY_KEY,
    USER_CONFIG_FILE,
    Config,
    ConfigError,
    apply_setting,
    dump_toml,
    get_setting,
    load_config,
)
from ..security import FORBIDDEN_TOOLS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .app import ManhattanApp


@dataclass
class CommandContext:
    """Everything a command handler is allowed to touch."""

    app: "ManhattanApp"
    argv: list[str]
    raw: str

    @property
    def config(self) -> Config:
        return self.app.config

    @property
    def ui(self):  # -> ConsoleRenderer
        return self.app.ui

    @property
    def agent(self):  # -> Agent
        return self.app.agent


@dataclass(frozen=True)
class CommandResult:
    """What the app should do after a command runs."""

    exit: bool = False


CONTINUE = CommandResult()
EXIT = CommandResult(exit=True)

Handler = Callable[[CommandContext], CommandResult | None]
ArgCompleter = Callable[["CommandContext | None", list[str]], Sequence[str]]


@dataclass(frozen=True)
class Command:
    """A single slash command."""

    name: str
    summary: str
    handler: Handler
    aliases: tuple[str, ...] = ()
    usage: str = ""
    completer: ArgCompleter | None = None

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)

    def complete(self, argv: list[str]) -> Sequence[str]:
        if self.completer is None:
            return ()

        return self.completer(None, argv)


class UnknownCommand(LookupError):
    """Raised when no command matches. Carries close matches for the hint."""

    def __init__(self, name: str, suggestions: Sequence[str] = ()) -> None:
        super().__init__(name)
        self.name = name
        self.suggestions = tuple(suggestions)


@dataclass
class CommandRegistry:
    """Ordered registry of slash commands."""

    _commands: list[Command] = field(default_factory=list)
    _by_name: dict[str, Command] = field(default_factory=dict)

    def register(self, command: Command) -> Command:
        for name in command.names:
            if name in self._by_name:
                raise ValueError(f"Duplicate command name: {name}")

            self._by_name[name] = command

        self._commands.append(command)
        return command

    def __iter__(self) -> Iterator[Command]:
        return iter(self._commands)

    def __len__(self) -> int:
        return len(self._commands)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_name))

    def get(self, name: str) -> Command | None:
        return self._by_name.get(name)

    def resolve(self, name: str) -> Command:
        command = self._by_name.get(name)

        if command is not None:
            return command

        raise UnknownCommand(
            name,
            difflib.get_close_matches(name, self._by_name, n=3, cutoff=0.6),
        )

    # -- parsing ---------------------------------------------------------

    @staticmethod
    def is_command(line: str) -> bool:
        stripped = line.strip()
        # A lone "/" is a typo, not a command; "//" escapes a literal slash.
        return stripped.startswith("/") and not stripped.startswith("//")

    def parse(self, line: str) -> tuple[Command, list[str], str]:
        """
        Split a command line into ``(command, argv, raw_arguments)``.

        Raises :class:`UnknownCommand` for an unrecognized name.
        """
        stripped = line.strip()[1:]
        name, _, rest = stripped.partition(" ")
        rest = rest.strip()

        command = self.resolve(name.strip().lower())

        try:
            argv = shlex.split(rest)
        except ValueError:
            # Unbalanced quotes: fall back to whitespace splitting rather
            # than rejecting the line.
            argv = rest.split()

        return command, argv, rest

    # -- completion ------------------------------------------------------

    def complete(self, line: str) -> list[tuple[str, str]]:
        """
        Completion candidates for ``line`` as ``(text, description)`` pairs.

        Returns command names while the first word is being typed, and
        delegates to the command afterwards.
        """
        stripped = line.lstrip()

        if not stripped.startswith("/"):
            return []

        body = stripped[1:]

        if " " not in body:
            prefix = body.lower()
            return [
                (f"/{command.name}", command.summary)
                for command in self._commands
                if command.name.startswith(prefix)
                or any(alias.startswith(prefix) for alias in command.aliases)
            ]

        name, _, rest = body.partition(" ")
        command = self._by_name.get(name.strip().lower())

        if command is None:
            return []

        argv = rest.split()
        current = "" if rest.endswith(" ") else (argv[-1] if argv else "")
        completed = argv[:-1] if current else argv

        return [
            (candidate, "")
            for candidate in command.complete(completed)
            if candidate.startswith(current)
        ]


# ----------------------------------------------------------------------
# Handlers
# ----------------------------------------------------------------------


def _handle_help(context: CommandContext) -> CommandResult:
    ui = context.ui
    registry = context.app.commands

    if context.argv:
        try:
            command = registry.resolve(context.argv[0].lstrip("/").lower())
        except UnknownCommand as exc:
            report_unknown(ui, exc)
            return CONTINUE

        rows = [("usage", command.usage or f"/{command.name}")]

        if command.aliases:
            rows.append(("aliases", ", ".join(f"/{a}" for a in command.aliases)))

        rows.append(("about", command.summary))
        ui.print_section(f"/{command.name}", rows)
        return CONTINUE

    rows = []

    for command in registry:
        label = f"/{command.name}"

        if command.aliases:
            label += " (" + ", ".join(f"/{a}" for a in command.aliases) + ")"

        rows.append((label, command.summary))

    ui.print_section("Commands", rows)
    ui.print_section(
        "Input",
        [
            ("Enter", "send"),
            ("Alt+Enter / Ctrl+J", "new line"),
            ("\\ at end of line", "continue on the next line"),
            ("Ctrl+C", "interrupt the current turn"),
            ("Ctrl+D", "exit"),
            ("Tab", "complete a command"),
            ("Up / Down", "recall previous prompts"),
        ],
    )
    return CONTINUE


def _handle_clear(context: CommandContext) -> CommandResult:
    context.agent.clear()

    if context.ui.interactive:
        context.ui.console.clear()

    context.app.show_banner()
    context.ui.dim("Conversation cleared.")
    return CONTINUE


def _reload_config(live: Config, fresh: Config) -> None:
    """
    Copy reloaded values into the live config object.

    Sub-objects are mutated rather than replaced because the transport and
    the renderer hold references to them. The endpoint and model name are
    deliberately not reloaded: they are fixed for the process lifetime.
    """
    for name in (
        "display_name",
        "context_tokens",
        "max_output_tokens",
        "temperature",
        "top_p",
        "request_timeout",
        "connect_timeout",
    ):
        setattr(live.model, name, getattr(fresh.model, name))

    for section in ("agent", "ui", "history"):
        source = getattr(fresh, section)
        target = getattr(live, section)

        for key, value in vars(source).items():
            setattr(target, key, value)

    live.debug = fresh.debug
    live.source_files = fresh.source_files


def _handle_reset(context: CommandContext) -> CommandResult:
    ui = context.ui

    try:
        # Reload the file the process was started with; bare load_config()
        # would rediscover the defaults and silently swap a --config run's
        # settings for someone else's.
        fresh = load_config(context.app.config_path)
    except ConfigError as exc:
        ui.error("Configuration could not be reloaded.", str(exc))
        ui.dim("Keeping the current settings.")
        fresh = None

    if fresh is not None:
        _reload_config(context.config, fresh)

        # The file does not know about --debug or --no-color, so reapply
        # them; otherwise /reset quietly undoes how the session was started.
        for key, value in context.app.cli_overrides.items():
            try:
                apply_setting(context.config, key, value)
            except ConfigError:
                pass

        # agent.workspace_enabled decides which tools exist at all.
        context.app.rebuild_tools()

    context.agent.reset()

    if ui.interactive:
        ui.console.clear()

    context.app.show_banner()
    ui.dim("Session reset: conversation cleared and configuration reloaded.")
    return CONTINUE


def _message_preview(message: Message, width: int = 68) -> str:
    if message.tool_calls:
        names = ", ".join(call.name for call in message.tool_calls)
        return f"[tool call: {names}]"

    text = " ".join((message.content or "").split())

    if not text:
        return "[empty]"

    if len(text) <= width:
        return text

    return text[: width - 1] + "…"


def _handle_history(context: CommandContext) -> CommandResult:
    ui = context.ui
    agent = context.agent
    argv = context.argv

    if argv and argv[0] == "save":
        if not context.config.history.persist_session:
            ui.dim(
                "Session persistence is off. Enable it with "
                "`/config set history.persist_session true`."
            )
            return CONTINUE

        # None here means nothing to save, or a failure save_session has
        # already reported.
        record = context.app.save_session()

        if record is not None:
            ui.dim(f"Saved {record.messages} messages to {record.path}")
        elif not agent.conversation.visible_messages():
            ui.dim("Nothing to save yet.")

        return CONTINUE

    messages = agent.conversation.visible_messages()

    if not messages:
        ui.dim("No messages in this session yet.")
        return CONTINUE

    if argv:
        try:
            index = int(argv[0])
        except ValueError:
            ui.error(f"Not a message number: {argv[0]}")
            return CONTINUE

        if not 1 <= index <= len(messages):
            ui.error(f"Message {index} does not exist (1-{len(messages)}).")
            return CONTINUE

        message = messages[index - 1]
        ui.print_section(
            f"Message {index} · {message.role}",
            [("tokens", str(message.estimated_tokens))],
        )
        ui.blank()

        if message.role == "assistant" and message.content:
            ui.markdown(message.content)
        elif message.content:
            ui.info(message.content)

        for call in message.tool_calls:
            ui.dim(f"  tool call: {call.name} {call.arguments}")

        return CONTINUE

    rows = []

    for index, message in enumerate(messages, start=1):
        rows.append((f"{index:>3}  {message.role}", _message_preview(message)))

    ui.print_section(f"Session history ({len(messages)} messages)", rows)
    ui.dim("  /history <n> shows one message in full.")
    return CONTINUE


def _handle_model(context: CommandContext) -> CommandResult:
    config = context.config
    info = context.agent.server_info()

    rows = [
        ("configured", config.model.display_name),
        ("api name", config.model.name),
        ("endpoint", config.model.endpoint),
        ("temperature", f"{config.model.temperature:g}"),
        ("top_p", f"{config.model.top_p:g}"),
        ("max output", f"{config.model.max_output_tokens} tokens"),
        ("context", f"{config.model.context_tokens} tokens"),
    ]

    if info.reachable:
        rows.append(("loaded", info.model or "unknown"))

        if info.context_tokens:
            rows.append(("server context", f"{info.context_tokens} tokens"))
    else:
        rows.append(("backend", f"unreachable ({info.error})"))

    context.ui.print_section("Model", rows)

    if info.reachable and info.context_tokens:
        if info.context_tokens != config.model.context_tokens:
            context.ui.dim(
                "  Configured context differs from the server; "
                "`/config set model.context_tokens "
                f"{info.context_tokens}` keeps accounting accurate."
            )

    return CONTINUE


def _handle_context(context: CommandContext) -> CommandResult:
    stats = context.agent.context_stats()
    config = context.config

    measured = (
        f"{stats.last_prompt_tokens} tokens (server)"
        if stats.last_prompt_tokens is not None
        else f"~{stats.estimated_tokens} tokens (estimated)"
    )

    rows = [
        ("used", f"{measured}  ·  {stats.percent}% of usable window"),
        ("window", f"{stats.limit} tokens"),
        ("reserved for output", f"{stats.reserved_output} tokens"),
        ("usable", f"{stats.usable} tokens"),
        ("messages", str(stats.messages)),
        (
            "breakdown",
            f"{stats.user_messages} user · "
            f"{stats.assistant_messages} assistant · "
            f"{stats.tool_messages} tool",
        ),
        (
            "estimated split",
            f"system ~{stats.system_tokens} · "
            f"conversation ~{stats.conversation_tokens} · "
            f"tools ~{stats.tool_tokens}",
        ),
    ]

    if stats.largest_tool_result:
        rows.append(
            ("largest tool result", f"{stats.largest_tool_result} chars")
        )

    context.ui.print_section("Context", rows)

    if stats.ratio >= config.agent.context_warn_ratio:
        context.ui.notice(
            "  Context is nearly full. /clear starts a fresh conversation."
        )

    return CONTINUE


def _handle_tools(context: CommandContext) -> CommandResult:
    registry = context.app.tools
    rows = []

    for name in registry.names:
        description = registry.describe_tool(name)
        rows.append((name, " ".join(description.split())))

    context.ui.print_section(f"Authorized tools ({len(rows)})", rows)

    if registry.workspace is not None:
        context.ui.dim(
            "  Knowledge is read-only. Writes are limited to projects/ and "
            "each one needs your approval. No shell or network tools exist."
        )
    else:
        context.ui.dim(
            "  Read-only, mediated by the Knowledge Gateway. No shell, "
            "filesystem, or network tools exist."
        )

    if context.config.debug:
        context.ui.print_section(
            "Explicitly forbidden",
            [("names", ", ".join(sorted(FORBIDDEN_TOOLS)))],
        )

    return CONTINUE


def _handle_knowledge(context: CommandContext) -> CommandResult:
    ui = context.ui
    argv = context.argv

    if not argv:
        ui.print_section(
            "Knowledge",
            [
                ("/knowledge search <query>", "search the local corpus"),
                ("/knowledge read <source> <path>", "read one document"),
            ],
        )
        ui.dim("  Browsing uses the same read-only gateway as the model.")
        return CONTINUE

    action = argv[0].lower()

    try:
        gateway = context.app.tools.knowledge_gateway
    except Exception as exc:  # noqa: BLE001 - reported, never raised at the user
        ui.error("The Knowledge Gateway is unavailable.", str(exc))
        return CONTINUE

    if action == "search":
        query = " ".join(argv[1:]).strip()

        if not query:
            ui.error("Usage: /knowledge search <query>")
            return CONTINUE

        try:
            results = gateway.search(
                query=query,
                limit=context.config.agent.search_limit,
            )
        except (GatewayError, ValueError) as exc:
            ui.error(f"Search failed: {exc}")
            return CONTINUE
        except Exception as exc:  # noqa: BLE001 - browsing must not crash the CLI
            ui.error("Search failed unexpectedly.", f"{type(exc).__name__}: {exc}")
            ui.dim(f"  {exc}")
            return CONTINUE

        if not results:
            ui.dim("No results.")
            return CONTINUE

        ui.print_section(f"{len(results)} results", [])

        for index, item in enumerate(results, start=1):
            ui.info(f"{index:>2}. {item.get('title') or item.get('path')}")
            ui.dim(f"    {item.get('source')} / {item.get('path')}")

            snippet = item.get("snippet")

            if snippet:
                ui.dim(f"    {snippet[:180]}")

        return CONTINUE

    if action == "read":
        if len(argv) < 3:
            ui.error("Usage: /knowledge read <source> <path>")
            return CONTINUE

        source = argv[1]
        path = " ".join(argv[2:])

        try:
            document = gateway.read_for_tool(
                source=source,
                path=path,
                max_chars=context.config.agent.read_chars,
            )
        except (GatewayError, ValueError) as exc:
            ui.error(f"Unable to read the document: {exc}")
            return CONTINUE
        except Exception as exc:  # noqa: BLE001 - browsing must not crash the CLI
            ui.error("Unable to read the document.", f"{type(exc).__name__}: {exc}")
            ui.dim(f"  {exc}")
            return CONTINUE

        ui.print_section(
            f"{source} / {path}",
            [
                ("size", f"{document.get('content_chars', 0)} chars"),
                ("truncated", "yes" if document.get("truncated") else "no"),
            ],
        )
        ui.blank()
        ui.markdown(str(document.get("content", "")))
        return CONTINUE

    ui.error(f"Unknown knowledge action: {action}")
    return CONTINUE


def _handle_config(context: CommandContext) -> CommandResult:
    ui = context.ui
    config = context.config
    argv = context.argv

    if not argv:
        rows = [
            (setting.key, f"{get_setting(config, setting.key)}")
            for setting in SETTINGS
        ]
        ui.print_section("Configuration", rows)

        if config.source_files:
            ui.dim(
                "  loaded from "
                + ", ".join(str(path) for path in config.source_files)
            )
        else:
            ui.dim("  using built-in defaults")

        ui.dim("  /config set <key> <value> · /config save")
        return CONTINUE

    action = argv[0].lower()

    if action == "set":
        if len(argv) < 3:
            ui.error("Usage: /config set <key> <value>")
            return CONTINUE

        key = argv[1]
        value = " ".join(argv[2:])

        try:
            applied = apply_setting(config, key, value)
        except ConfigError as exc:
            ui.error(str(exc))
            return CONTINUE

        ui.dim(f"{key} = {applied}")
        context.app.on_config_changed()
        return CONTINUE

    if action == "save":
        target = USER_CONFIG_FILE

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(dump_toml(config), encoding="utf-8")
        except OSError as exc:
            ui.error("Unable to write the configuration file.", str(exc))
            return CONTINUE

        ui.dim(f"Saved to {target}")
        return CONTINUE

    if action == "get":
        if len(argv) < 2:
            ui.error("Usage: /config get <key>")
            return CONTINUE

        try:
            ui.info(f"{argv[1]} = {get_setting(config, argv[1])}")
        except ConfigError as exc:
            ui.error(str(exc))

        return CONTINUE

    ui.error(f"Unknown config action: {action}")
    return CONTINUE


def _handle_status(context: CommandContext) -> CommandResult:
    context.app.show_status()
    return CONTINUE


def _handle_debug(context: CommandContext) -> CommandResult:
    config = context.config
    argv = context.argv

    if argv:
        try:
            apply_setting(config, "debug", argv[0])
        except ConfigError as exc:
            context.ui.error(str(exc))
            return CONTINUE
    else:
        config.debug = not config.debug

    state = "on" if config.debug else "off"
    context.ui.dim(f"Debug mode {state}.")

    if config.debug:
        context.ui.dim(
            "  Showing tool arguments, raw results, timings and token counts."
        )

    return CONTINUE


def _handle_exit(context: CommandContext) -> CommandResult:
    return EXIT


# ----------------------------------------------------------------------
# Argument completers
# ----------------------------------------------------------------------


def _complete_config(_: CommandContext | None, argv: list[str]) -> Sequence[str]:
    if not argv:
        return ("set", "get", "save")

    if argv[0] in {"set", "get"} and len(argv) == 1:
        return tuple(SETTINGS_BY_KEY)

    if argv[0] == "set" and len(argv) == 2:
        setting = SETTINGS_BY_KEY.get(argv[1])

        if setting is not None and setting.parse.__name__ == "_as_bool":
            return ("true", "false")

    return ()


def _complete_knowledge(_: CommandContext | None, argv: list[str]) -> Sequence[str]:
    if not argv:
        return ("search", "read")

    return ()


def _complete_history(_: CommandContext | None, argv: list[str]) -> Sequence[str]:
    if not argv:
        return ("save",)

    return ()


def _complete_debug(_: CommandContext | None, argv: list[str]) -> Sequence[str]:
    if not argv:
        return ("on", "off")

    return ()


@functools.cache
def _command_names() -> tuple[str, ...]:
    return tuple(command.name for command in build_registry())


def _complete_help(_: CommandContext | None, argv: list[str]) -> Sequence[str]:
    if not argv:
        return _command_names()

    return ()


def report_unknown(ui, exc: UnknownCommand) -> None:
    ui.error(f"Unknown command: /{exc.name}")

    if exc.suggestions:
        hint = ", ".join(f"/{name}" for name in exc.suggestions)
        ui.dim(f"  Did you mean {hint}?")
    else:
        ui.dim("  /help lists the available commands.")


# ----------------------------------------------------------------------
# Registry construction
# ----------------------------------------------------------------------


def build_registry() -> CommandRegistry:
    """Build the standard Manhattan command set."""
    registry = CommandRegistry()

    registry.register(
        Command(
            name="help",
            summary="Show commands and key bindings.",
            handler=_handle_help,
            aliases=("?",),
            usage="/help [command]",
            completer=_complete_help,
        )
    )
    registry.register(
        Command(
            name="clear",
            summary="Clear the conversation, keeping settings.",
            handler=_handle_clear,
            aliases=("new",),
            usage="/clear",
        )
    )
    registry.register(
        Command(
            name="reset",
            summary="Reset the session and reload configuration from disk.",
            handler=_handle_reset,
            usage="/reset",
        )
    )
    registry.register(
        Command(
            name="history",
            summary="Inspect the conversation in this session.",
            handler=_handle_history,
            usage="/history [n|save]",
            completer=_complete_history,
        )
    )
    registry.register(
        Command(
            name="model",
            summary="Show model and sampling parameters.",
            handler=_handle_model,
            usage="/model",
        )
    )
    registry.register(
        Command(
            name="context",
            summary="Show context window usage.",
            handler=_handle_context,
            usage="/context",
        )
    )
    registry.register(
        Command(
            name="tools",
            summary="List the authorized tools.",
            handler=_handle_tools,
            usage="/tools",
        )
    )
    registry.register(
        Command(
            name="knowledge",
            summary="Search or read the local knowledge base directly.",
            handler=_handle_knowledge,
            aliases=("kb",),
            usage="/knowledge search <query> | /knowledge read <source> <path>",
            completer=_complete_knowledge,
        )
    )
    registry.register(
        Command(
            name="config",
            summary="Show or change settings.",
            handler=_handle_config,
            usage="/config [set <key> <value> | get <key> | save]",
            completer=_complete_config,
        )
    )
    registry.register(
        Command(
            name="status",
            summary="Show backend, knowledge and session status.",
            handler=_handle_status,
            usage="/status",
        )
    )
    registry.register(
        Command(
            name="debug",
            summary="Toggle developer output.",
            handler=_handle_debug,
            usage="/debug [on|off]",
            completer=_complete_debug,
        )
    )
    registry.register(
        Command(
            name="exit",
            summary="Leave Manhattan.",
            handler=_handle_exit,
            aliases=("quit", "q"),
            usage="/exit",
        )
    )

    return registry

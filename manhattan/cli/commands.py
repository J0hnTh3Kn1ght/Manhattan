"""Slash commands. The registry is the single source for help, completion and parsing."""

from __future__ import annotations

from difflib import get_close_matches
from functools import cache
from pathlib import Path
from shlex import split
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, Callable, Iterator, Sequence

from knowledge.gateway import GatewayError

from ..agent.conversation import Message
from ..config import FROZEN_KEYS, SETTINGS, SETTINGS_BY_KEY, USER_CONFIG_FILE, Config, ConfigError, apply_setting, config_sections, dump_toml, get_setting, load_config, load_files
from ..security import FORBIDDEN_TOOLS
from .hardware import detail_rows
from .history import SessionStore

if TYPE_CHECKING:
    from .app import ManhattanApp





@dataclass
class CommandContext:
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
    exit: bool = False





CONTINUE = CommandResult()

Handler = Callable[[CommandContext], CommandResult | None]
ArgCompleter = Callable[[list[str]], Sequence[str]]





@dataclass(frozen=True)
class Command:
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
        return self.completer(argv) if self.completer is not None else ()





class UnknownCommand(LookupError):
    """Raised when no command matches. Carries close matches for the hint."""

    def __init__(self, name: str, suggestions: Sequence[str] = ()) -> None:
        super().__init__(name)
        self.name = name
        self.suggestions = tuple(suggestions)





@dataclass
class CommandRegistry:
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

    def resolve(self, name: str) -> Command:
        command = self._by_name.get(name)

        if command is not None:
            return command

        raise UnknownCommand(name, get_close_matches(name, self._by_name, n=3, cutoff=0.6))

    # parsing

    @staticmethod
    def is_command(line: str) -> bool:
        stripped = line.strip()
        # A lone "/" is a typo; "//" escapes a literal slash.
        return stripped.startswith("/") and not stripped.startswith("//")

    def parse(self, line: str) -> tuple[Command, list[str], str]:
        stripped = line.strip()[1:]
        name, _, rest = stripped.partition(" ")
        rest = rest.strip()

        command = self.resolve(name.strip().lower())

        try:
            argv = split(rest)
        except ValueError:
            # Unbalanced quotes fall back to whitespace splitting.
            argv = rest.split()

        return command, argv, rest

    # completion

    def complete(self, line: str) -> list[tuple[str, str]]:
        """``(text, description)`` pairs: command names for the first word, then the command's own."""
        stripped = line.lstrip()

        if not stripped.startswith("/"):
            return []

        body = stripped[1:]

        if " " not in body:
            prefix = body.lower()
            return [
                (f"/{command.name}", command.summary)
                for command in self._commands
                if command.name.startswith(prefix) or any(alias.startswith(prefix) for alias in command.aliases)
            ]

        name, _, rest = body.partition(" ")
        command = self._by_name.get(name.strip().lower())

        if command is None:
            return []

        argv = rest.split()
        current = "" if rest.endswith(" ") else (argv[-1] if argv else "")
        completed = argv[:-1] if current else argv

        return [(candidate, "") for candidate in command.complete(completed) if candidate.startswith(current)]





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



def _handle_cmd(context: CommandContext) -> CommandResult:
    # context.raw keeps the quoting and whitespace the shell re-reads; the shlex-split argv has lost both.
    context.app.run_os_cmd(context.raw)
    return CONTINUE



def _handle_clear(context: CommandContext) -> CommandResult:
    context.agent.clear()

    if context.ui.interactive:
        context.ui.console.clear()

    context.app.show_banner()
    context.ui.dim("Conversation cleared.")
    return CONTINUE



def _reload_config(live: Config, fresh: Config) -> None:
    """Copy reloaded values into the live config, except the frozen keys.

    Sub-objects are mutated because the transport and renderer hold references to them.
    """
    for name, source in config_sections(fresh).items():
        target = getattr(live, name)

        for item in fields(source):
            if f"{name}.{item.name}" not in FROZEN_KEYS:
                setattr(target, item.name, getattr(source, item.name))

    live.debug = fresh.debug
    live.source_files = fresh.source_files



def _handle_reset(context: CommandContext) -> CommandResult:
    ui = context.ui

    try:
        # The file the process started with, not rediscovered defaults.
        fresh = load_config(context.app.config_path)
    except ConfigError as exc:
        ui.error("Configuration could not be reloaded.", str(exc))
        ui.dim("Keeping the current settings.")
        fresh = None

    if fresh is not None:
        _reload_config(context.config, fresh)

        # The file does not know about --debug or --no-color.
        for key, value in context.app.cli_overrides.items():
            try:
                apply_setting(context.config, key, value)
            except ConfigError:
                pass

        # agent.workspace_enabled decides which tools exist at all.
        context.app.rebuild_tools()
        context.app.reload_styles()
        context.app.on_config_changed()
        context.app.session_settings.clear()

    context.agent.clear()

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



def _session_preview(path: Path, width: int = 60) -> str:
    """Message count and the first user line of a saved session, for the /history load list."""
    try:
        messages = SessionStore.read_messages(path)
    except (OSError, ValueError):
        return "[unreadable]"

    first = next((m.get("content") for m in messages if isinstance(m, dict) and m.get("role") == "user" and m.get("content")), "")
    snippet = " ".join((first or "").split())[:width]

    return f"{len(messages)} messages · {snippet}" if snippet else f"{len(messages)} messages"



def _sessions_named(saved: list[Path], target: str) -> list[Path]:
    """Saved sessions ``target`` refers to, as a list position or as a timestamp. 
    
    The timestamp may be partial, but must be at least four digits to avoid matching a list position."""
    if target.isdigit() and 1 <= int(target) <= len(saved):
        return [saved[int(target) - 1]]

    digits = "".join(character for character in target if character.isdigit())

    if len(digits) < 4:
        return []

    return [path for path in saved if digits in path.stem.replace("-", "")]



def _history_load(context: CommandContext, argv: list[str]) -> CommandResult:
    ui = context.ui
    saved = context.app.sessions.saved_sessions()

    if not saved:
        ui.dim("No saved sessions found. Enable persistence with `/config set history.persist_session true`.")
        return CONTINUE

    if not argv:
        rows = [(f"{index:>3}  {path.stem}", _session_preview(path)) for index, path in enumerate(saved, start=1)]
        ui.print_section(f"Saved sessions ({len(saved)})", rows)
        ui.dim("  /history load <n|last|timestamp> restores one into this session.")
        return CONTINUE

    target = argv[0]

    if target == "last":
        chosen = saved[-1]
    else:
        matches = _sessions_named(saved, target)

        if not matches:
            ui.error(f"No session {target}.", f"Run `/history load` for the {len(saved)} on disk.")
            return CONTINUE

        if len(matches) > 1:
            ui.error(f"{target} matches {len(matches)} sessions.", "Use the number from `/history load`, or the full timestamp.")
            return CONTINUE

        chosen = matches[0]

    restored = context.app.load_session(chosen)

    if restored is not None:
        ui.dim(f"Loaded {restored} messages from {chosen.name}; the previous conversation was replaced.")

    return CONTINUE



def _handle_history(context: CommandContext) -> CommandResult:
    ui = context.ui
    agent = context.agent
    argv = context.argv

    if argv and argv[0] == "save":
        if not context.config.history.persist_session:
            ui.dim("Session persistence is off. Enable it with `/config set history.persist_session true`.")
            return CONTINUE

        # None: nothing to save, or a failure save_session already reported.
        record = context.app.save_session()

        if record is not None:
            ui.dim(f"Saved {record.messages} messages to {record.path}")
        elif not agent.conversation.visible_messages():
            ui.dim("Nothing to save yet.")

        return CONTINUE

    if argv and argv[0] == "load":
        return _history_load(context, argv[1:])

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
        ui.print_section(f"Message {index} · {message.role}", [("tokens", str(message.estimated_tokens(context.config.model.chars_per_token)))])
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



def _handle_retry(context: CommandContext) -> CommandResult:
    conversation = context.agent.conversation
    content = conversation.last_user_content()

    if content is None:
        context.ui.dim("Nothing to retry yet.")
        return CONTINUE

    conversation.drop_last_exchange()
    context.app.run_turn(content)
    return CONTINUE



def _handle_undo(context: CommandContext) -> CommandResult:
    if context.agent.conversation.drop_last_exchange():
        context.ui.dim("Removed the last exchange.")
    else:
        context.ui.dim("Nothing to undo.")

    return CONTINUE



def _handle_model(context: CommandContext) -> CommandResult:
    config = context.config
    info = context.agent.server_info()
    window = context.agent.context_stats().limit
    source = "reported by llama-server" if context.agent.server_context else "model.context_tokens; the server reports none"

    rows = [
        ("configured", config.model.display_name),
        ("api name", config.model.name),
        ("endpoint", config.model.endpoint),
        ("temperature", f"{config.model.temperature:g}"),
        ("top_p", f"{config.model.top_p:g}"),
        ("max output", f"{config.model.max_output_tokens} tokens"),
        ("context", f"{window} tokens ({source})"),
    ]

    if info.reachable:
        rows.append(("loaded", info.model or "unknown"))
    else:
        rows.append(("backend", f"unreachable ({info.error})"))

    context.ui.print_section("Model", rows)
    return CONTINUE



def _handle_context(context: CommandContext) -> CommandResult:
    stats = context.agent.context_stats()
    config = context.config

    measured = f"{stats.used_tokens} tokens (server)" if stats.last_prompt_tokens is not None else f"~{stats.estimated_tokens} tokens (estimated)"

    rows = [
        ("used", f"{measured}  ·  {stats.percent}% of usable window"),
        ("window", f"{stats.limit} tokens"),
        ("reserved for output", f"{stats.reserved_output} tokens"),
        ("usable", f"{stats.usable} tokens"),
        ("messages", str(stats.messages)),
        ("breakdown", f"{stats.user_messages} user · {stats.assistant_messages} assistant · {stats.tool_messages} tool"),
        ("estimated split", f"system ~{stats.system_tokens} · conversation ~{stats.conversation_tokens} · tools ~{stats.tool_tokens}"),
    ]

    if stats.largest_tool_result:
        rows.append(("largest tool result", f"{stats.largest_tool_result} chars"))

    context.ui.print_section("Context", rows)

    if stats.ratio >= config.agent.context_warn_ratio:
        context.ui.notice("  Context is nearly full: older tool results are trimmed as needed, and /clear starts a fresh conversation.")

    return CONTINUE



def _handle_tools(context: CommandContext) -> CommandResult:
    registry = context.app.tools
    rows = []

    for name in registry.names:
        description = registry.describe_tool(name)
        rows.append((name, " ".join(description.split())))

    context.ui.print_section(f"Authorized tools ({len(rows)})", rows)

    if registry.workspace is not None:
        context.ui.dim("  Knowledge is read-only. Writes are limited to projects/ and each one needs your approval. No shell or network tools exist.")
    else:
        context.ui.dim("  Read-only, mediated by the Knowledge Gateway. No shell, filesystem, or network tools exist.")

    if context.config.debug:
        context.ui.print_section("Explicitly forbidden", [("names", ", ".join(sorted(FORBIDDEN_TOOLS)))])

    return CONTINUE



def _handle_knowledge(context: CommandContext) -> CommandResult:
    ui = context.ui
    argv = context.argv

    if not argv:
        ui.print_section("Knowledge", [("/knowledge search <query>", "search the local corpus"), ("/knowledge read <source> <path>", "read one document")])
        ui.dim("  Browsing uses the same read-only gateway as the model.")
        return CONTINUE

    action = argv[0].lower()

    try:
        gateway = context.app.tools.knowledge_gateway
    except Exception as exc:  # noqa: BLE001
        ui.error("The Knowledge Gateway is unavailable.", str(exc))
        return CONTINUE

    if action == "search":
        query = " ".join(argv[1:]).strip()

        if not query:
            ui.error("Usage: /knowledge search <query>")
            return CONTINUE

        try:
            results = gateway.search(query=query, limit=context.config.agent.search_limit)
        except (GatewayError, ValueError) as exc:
            ui.error(f"Search failed: {exc}")
            return CONTINUE
        except Exception as exc:  # noqa: BLE001
            ui.error(f"Search failed unexpectedly: {exc}", type(exc).__name__)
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
            document = gateway.read_for_tool(source=source, path=path, max_chars=context.config.agent.read_chars)
        except (GatewayError, ValueError) as exc:
            ui.error(f"Unable to read the document: {exc}")
            return CONTINUE
        except Exception as exc:  # noqa: BLE001
            ui.error(f"Unable to read the document: {exc}", type(exc).__name__)
            return CONTINUE

        ui.print_section(
            f"{source} / {path}", [("size", f"{document.get('content_chars', 0)} chars"), ("truncated", "yes" if document.get("truncated") else "no")]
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
        rows = [(setting.key, f"{get_setting(config, setting.key)}") for setting in SETTINGS]
        ui.print_section("Configuration", rows)

        if config.source_files:
            ui.dim("  loaded from " + ", ".join(str(path) for path in config.source_files))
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

        context.app.session_settings[key] = value
        ui.dim(f"{key} = {applied}")
        context.app.on_config_changed()
        return CONTINUE

    if action == "save":
        target = USER_CONFIG_FILE

        # The files plus this session's /config set changes, against the files beneath the user file.
        # Flags and MANHATTAN_* last one session and stay out.
        try:
            saved = load_files(config.source_files)

            for key, raw in context.app.session_settings.items():
                apply_setting(saved, key, raw)

            beneath = [path for path in config.source_files if path.resolve() != target.resolve()]
            text = dump_toml(saved, baseline=load_files(beneath))
        except ConfigError as exc:
            ui.error(f"Nothing was saved: {exc}")
            return CONTINUE

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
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
            ui.dim(f"  {SETTINGS_BY_KEY[argv[1]].description}")
        except ConfigError as exc:
            ui.error(str(exc))

        return CONTINUE

    ui.error(f"Unknown config action: {action}")
    return CONTINUE



def _handle_status(context: CommandContext) -> CommandResult:
    context.app.show_status()
    return CONTINUE



def _handle_hardware(context: CommandContext) -> CommandResult:
    context.ui.print_section("Hardware", detail_rows(context.app.hardware.snapshot()))

    if not context.config.hardware_monitoring.enabled:
        context.ui.dim("  The status bars are off; /config set hardware_monitoring.enabled true shows them.")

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

    context.app.session_settings["debug"] = "true" if config.debug else "false"
    state = "on" if config.debug else "off"
    context.ui.dim(f"Debug mode {state}.")

    if config.debug:
        context.ui.dim("  Showing tool arguments, raw results, timings and token counts.")

    return CONTINUE



def _handle_exit(context: CommandContext) -> CommandResult:
    return CommandResult(exit=True)



# ----------------------------------------------------------------------
# Argument completers
# ----------------------------------------------------------------------



def _complete_config(argv: list[str]) -> Sequence[str]:
    if not argv:
        return ("set", "get", "save")

    if argv[0] in {"set", "get"} and len(argv) == 1:
        return tuple(SETTINGS_BY_KEY)

    if argv[0] == "set" and len(argv) == 2:
        setting = SETTINGS_BY_KEY.get(argv[1])

        if setting is not None and setting.parse.__name__ == "_as_bool":
            return ("true", "false")

    return ()



def _first_argument(*choices: str) -> ArgCompleter:
    """A completer that offers ``choices`` for the first argument and nothing after it."""
    return lambda argv: () if argv else choices



@cache
def _command_names() -> tuple[str, ...]:
    return tuple(command.name for command in build_registry())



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
    registry = CommandRegistry()

    registry.register(
        Command(name="help", summary="Show commands and key bindings.", handler=_handle_help, aliases=("?",), usage="/help [command]", completer=lambda argv: () if argv else _command_names())
    )
    registry.register(Command(name="clear", summary="Clear the conversation, keeping settings.", handler=_handle_clear, aliases=("new",), usage="/clear"))
    registry.register(Command(name="reset", summary="Reset the session and reload configuration from disk.", handler=_handle_reset, usage="/reset"))
    registry.register(Command(name="cmd", summary="Run a shell command on the host system.", handler=_handle_cmd, usage="/cmd <command>"))
    registry.register(
        Command(
            name="history", summary="Inspect the conversation in this session.", handler=_handle_history, usage="/history [n | save | load [n|last|timestamp]]", completer=_first_argument("save", "load")
        )
    )
    registry.register(Command(name="retry", summary="Regenerate the response to your last message.", handler=_handle_retry, aliases=("regen",), usage="/retry"))
    registry.register(Command(name="undo", summary="Remove the last message and its response.", handler=_handle_undo, usage="/undo"))
    registry.register(Command(name="model", summary="Show model and sampling parameters.", handler=_handle_model, usage="/model"))
    registry.register(Command(name="context", summary="Show context window usage.", handler=_handle_context, usage="/context"))
    registry.register(Command(name="tools", summary="List the authorized tools.", handler=_handle_tools, usage="/tools"))
    registry.register(
        Command(
            name="knowledge",
            summary="Search or read the local knowledge base directly.",
            handler=_handle_knowledge,
            aliases=("kb",),
            usage="/knowledge search <query> | /knowledge read <source> <path>",
            completer=_first_argument("search", "read"),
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
    registry.register(Command(name="status", summary="Show backend, knowledge and session status.", handler=_handle_status, usage="/status"))
    registry.register(Command(name="hardware", summary="Show GPU, VRAM, RAM and CPU readings.", handler=_handle_hardware, aliases=("hw",), usage="/hardware"))
    registry.register(Command(name="debug", summary="Toggle developer output.", handler=_handle_debug, usage="/debug [on|off]", completer=_first_argument("on", "off")))
    registry.register(Command(name="exit", summary="Leave Manhattan.", handler=_handle_exit, aliases=("quit", "q"), usage="/exit"))

    return registry

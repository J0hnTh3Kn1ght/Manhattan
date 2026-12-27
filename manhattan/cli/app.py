"""The Manhattan terminal application: the read-eval loop, SIGINT policy and terminal lifetime."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace
from signal import SIGINT, signal
import sys
from subprocess import run
from pathlib import Path
from typing import Any, Sequence

from rich.console import Console

from ..agent import Agent, ToolRegistry, LlamaServerClient
from ..agent.conversation import messages_from_transcript
from ..config import Config, ConfigError, apply_setting, load_config
from ..security import SecurityViolation
from workspace import Workspace
from .commands import CommandContext, CommandRegistry, UnknownCommand, build_registry, report_unknown
from .history import SessionRecord, SessionStore, create_input_history
from .input import InputSession, build_prompt_style
from .render import ConsoleRenderer, build_theme
from .approval import AutoDeny, ConsoleApproval
from .hardware import HardwareMonitor
from .terminal import terminal_guard





class ManhattanApp:
    def __init__(self, config: Config, console: Console | None = None, config_path: Path | None = None, cli_overrides: dict[str, str] | None = None) -> None:
        self.config = config
        #: So /reset reloads the same file rather than the defaults.
        self.config_path = config_path
        #: Reapplied after a reload so /reset keeps --debug and --no-color.
        self.cli_overrides = dict(cli_overrides or {})
        #: /config set changes this session; /config save writes them over what the files say.
        self.session_settings: dict[str, str] = {}
        self.prompt_style = build_prompt_style(config.ui.prompt_style)
        self.hardware = HardwareMonitor(lambda: self.config.hardware_monitoring.interval)
        self.ui = ConsoleRenderer(config, console=console, hardware=self.hardware)
        self.commands: CommandRegistry = build_registry()

        self.transport = LlamaServerClient(config.model)
        self.tools = ToolRegistry(config.agent, workspace=self._build_workspace())
        self.agent = Agent(config, self.transport, self.tools)

        self.sessions = SessionStore(config.history)

        self._input: InputSession | None = None
        self._theme_reloaded = False
        self._interrupts_at_prompt = 0
        self._turn_interrupts = 0

    def _build_workspace(self) -> Workspace | None:
        """The writable workspace, or None when writing is off.

        None means the tools are never offered, rather than offered and refused.
        """
        if not self.config.agent.workspace_enabled:
            return None

        # A session that cannot ask must not write.
        if self.ui.interactive:
            policy = ConsoleApproval(self.ui.console, self.config.ui, renderer=self.ui)
        else:
            policy = AutoDeny()

        return Workspace(approval=policy)

    def rebuild_tools(self) -> None:
        self.tools = ToolRegistry(self.config.agent, workspace=self._build_workspace())
        self.agent.tools = self.tools

    def run_os_cmd(self, cmd: str) -> None:
        run(cmd, shell=True, check=False, text=True, stdout=sys.stdout, stderr=sys.stderr, stdin=sys.stdin)

    @property
    def input(self) -> InputSession:
        """Built on first use: it touches stdin, which ``--status`` and ``--prompt`` must not."""
        if self._input is None:
            self._input = InputSession(self.config, self.commands, create_input_history(self.config.history), self.prompt_style, context_hint=self._context_hint, hardware=self.hardware)

        return self._input

    # status helpers

    def _context_hint(self) -> str:
        stats = self.agent.context_stats()

        if stats.messages <= 1:
            return ""

        return f"ctx {stats.percent}%"

    def knowledge_status(self) -> tuple[bool, str]:
        """Summary of both knowledge sources for ``/status``. Never raises."""
        try:
            state = self.tools.knowledge_gateway.describe()
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

        local = state["local"]
        grimoire = state["grimoire"]

        parts: list[str] = []

        if local["indexed"]:
            parts.append(f"{local['documents']} local documents")
        elif local["available_sources"]:
            parts.append("local not indexed")

        parts.append("Grimoire available" if grimoire["available"] else f"Grimoire unavailable ({grimoire['detail']})")

        return bool(local["indexed"] or grimoire["available"]), " · ".join(parts)

    def show_banner(self) -> None:
        info = self.agent.server_info()

        if info.reachable:
            subtitle = f"{info.model or self.config.model.display_name}"
        else:
            subtitle = f"{self.config.model.display_name} · backend offline"

        self.ui.banner(subtitle, hints=("/help for commands · Ctrl+C to interrupt",))

        if not info.reachable:
            self.ui.error("llama-server is not reachable.", info.error)
            self.ui.dim("  Start the backend with `ai-start`, then try again.")

    def show_status(self) -> None:
        info = self.agent.server_info()
        stats = self.agent.context_stats()
        available, detail = self.knowledge_status()

        rows: list[tuple[str, str]] = [
            ("Model", info.model or self.config.model.display_name),
            ("Backend", "llama-server" if info.reachable else "llama-server (offline)"),
            ("Endpoint", self.config.model.endpoint),
            ("Context", f"{stats.limit} tokens · {stats.percent}% used"),
            ("Knowledge", detail if available else f"unavailable ({detail})"),
            ("Tools", f"{len(self.tools.names)} enabled: {', '.join(self.tools.names)}"),
            ("Session", f"{len(self.agent.conversation.visible_messages())} messages · {self.agent.turns} turns"),
            ("Writing", "projects/ (approval required)" if self.tools.workspace is not None else "off (read-only)"),
            ("Debug", "on" if self.config.debug else "off"),
            ("Persistence", "session transcripts on" if self.config.history.persist_session else "off (nothing written to disk)"),
        ]

        if not info.reachable and info.error:
            rows.append(("Backend error", info.error))

        self.ui.print_section("Status", rows)

    def save_session(self) -> SessionRecord | None:
        try:
            return self.sessions.save(self.agent.conversation)
        except OSError as exc:
            self.ui.error("Unable to write the session file.", str(exc))
            return None

    def load_session(self, path: Path) -> int | None:
        """Replace the live conversation with a saved transcript; returns the message count, or None on failure."""
        try:
            entries = self.sessions.read_messages(path)
        except (OSError, ValueError) as exc:
            self.ui.error("Unable to read the session file.", str(exc))
            return None

        self.agent.conversation.restore(messages_from_transcript(entries))
        # A transcript saved mid-turn can end on a tool call with no result the server would reject.
        self.agent.conversation.drop_dangling_tool_calls()
        return len(self.agent.conversation.visible_messages())

    def on_config_changed(self) -> None:
        """Re-apply settings that other components cache."""
        self.ui.console.no_color = not self.config.ui.color

    def reload_styles(self) -> None:
        """Rebuild the theme and prompt style after /reset; an invalid one keeps the current styles."""
        try:
            theme = build_theme(self.config.ui.theme)
            style = build_prompt_style(self.config.ui.prompt_style)
        except ConfigError as exc:
            self.ui.error(f"Styles not reloaded: {exc}")
            return

        # Replaces the theme pushed by an earlier reload; the one built at startup stays underneath.
        if self._theme_reloaded:
            self.ui.console.pop_theme()

        self.ui.console.push_theme(theme)
        self._theme_reloaded = True
        self.prompt_style = style

        if self._input is not None:
            self._input.session.style = style

    # turn execution

    def _on_sigint(self, signum: int, frame: Any) -> None:
        self._turn_interrupts += 1

        if self._turn_interrupts == 1:
            # Cooperative stop: closes the model socket and unwinds the loop.
            self.agent.cancel()
            return

        raise KeyboardInterrupt

    def run_turn(self, text: str) -> None:
        self._turn_interrupts = 0
        # signal.signal may legitimately return None, so None cannot mean "not installed".
        installed = False

        try:
            previous = signal(SIGINT, self._on_sigint)
            installed = True
        except ValueError:
            pass

        turn = self.agent.run_turn(text)

        try:
            for event in turn:
                self.ui.handle(event)
        except KeyboardInterrupt:
            self.agent.cancel()
            self.ui.abort()
            self.ui.notice("Interrupted.")
        except Exception as exc:  # noqa: BLE001
            # Last line of defence: a sentence instead of a traceback, and the session survives.
            self.agent.cancel()
            self.ui.abort()
            self.ui.error("The turn failed unexpectedly.", f"{type(exc).__name__}: {exc}")

            if self.config.debug:
                self.ui.console.print_exception()
        finally:
            turn.close()
            self.ui.abort()

            if installed:
                try:
                    signal(SIGINT, previous)
                except (ValueError, TypeError):
                    pass

        # After every turn, not only at exit: closing the terminal or losing an SSH
        # session ends the process without the shutdown save. A no-op when off.
        self.save_session()

    def run_command(self, line: str) -> bool:
        """Execute a slash command. Returns ``True`` when the app should exit."""
        try:
            command, argv, raw = self.commands.parse(line)
        except UnknownCommand as exc:
            report_unknown(self.ui, exc)
            return False

        context = CommandContext(app=self, argv=argv, raw=raw)

        try:
            result = command.handler(context)
        except KeyboardInterrupt:
            self.ui.notice("Cancelled.")
            return False
        except Exception as exc:  # noqa: BLE001
            self.ui.error(f"/{command.name} failed.", f"{type(exc).__name__}: {exc}")

            if self.config.debug:
                self.ui.console.print_exception()

            return False

        return bool(result and result.exit)

    # main loop

    def run(self) -> int:
        self.show_banner()

        with terminal_guard():
            try:
                return self._loop()
            finally:
                self._shutdown()

    def _loop(self) -> int:
        while True:
            result = self.input.read()

            if result.eof:
                self.ui.dim("Goodbye.")
                return 0

            if result.interrupted:
                self._interrupts_at_prompt += 1

                if self._interrupts_at_prompt >= 2:
                    self.ui.dim("Goodbye.")
                    return 0

                self.ui.dim("Press Ctrl+C again to exit.")
                continue

            self._interrupts_at_prompt = 0
            text = result.text.strip()

            if not text:
                continue

            if self.commands.is_command(text):
                if self.run_command(text):
                    return 0

                continue

            if text.startswith("//"):
                # "//" escapes a literal leading slash.
                text = text[1:]

            self.run_turn(text)

    def _shutdown(self) -> None:
        self.hardware.close()

        if not self.config.history.persist_session:
            return

        record = self.save_session()

        if record is not None:
            self.ui.dim(f"Session saved to {record.path}")

    # one shot

    def run_once(self, prompt: str) -> int:
        with terminal_guard():
            try:
                self.run_turn(prompt)
            finally:
                self._shutdown()

        return 0





def _parse_args(argv: Sequence[str] | None) -> Namespace:
    parser = ArgumentParser(prog="manhattan", description="Manhattan local terminal agent.")
    parser.add_argument("--config", metavar="PATH", help="Configuration file to load instead of the defaults.")
    parser.add_argument("--debug", action="store_true", help="Start with developer output enabled.")
    parser.add_argument("--no-color", action="store_true", help="Disable colour output.")
    parser.add_argument("-p", "--prompt", metavar="TEXT", help="Run a single prompt non-interactively and exit.")
    parser.add_argument("--status", action="store_true", help="Print backend and knowledge status, then exit.")

    return parser.parse_args(argv)



def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)

    config_path = Path(args.config).expanduser() if args.config else None

    try:
        config = load_config(config_path)
    except (ConfigError, SecurityViolation) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    overrides: dict[str, str] = {}

    if args.debug:
        overrides["debug"] = "true"

    if args.no_color:
        overrides["ui.color"] = "false"

    for key, value in overrides.items():
        apply_setting(config, key, value)

    try:
        console = Console(theme=build_theme(config.ui.theme), no_color=not config.ui.color, highlight=False, soft_wrap=False)
        app = ManhattanApp(config, console=console, config_path=config_path, cli_overrides=overrides)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except SecurityViolation as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2

    if args.status:
        app.show_status()
        return 0

    if args.prompt:
        return app.run_once(args.prompt)

    try:
        return app.run()
    except KeyboardInterrupt:
        return 130

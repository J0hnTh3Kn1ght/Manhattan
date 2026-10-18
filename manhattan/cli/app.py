"""
The Manhattan terminal application.

Wiring and policy only: the app owns the read-eval loop, the SIGINT policy
and the lifetime of the terminal. All orchestration lives in
:class:`manhattan.agent.Agent`, and all drawing lives in
:class:`manhattan.cli.render.ConsoleRenderer`.
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path
from typing import Any, Sequence

from rich.console import Console

from ..agent import Agent, ToolRegistry, LlamaServerClient
from ..agent.prompts import SYSTEM_PROMPT
from ..config import Config, ConfigError, apply_setting, load_config
from ..security import SecurityViolation
from workspace import Workspace
from .commands import (
    CommandContext,
    CommandRegistry,
    UnknownCommand,
    build_registry,
    report_unknown,
)
from .history import SessionRecord, SessionStore, create_input_history
from .input import InputSession
from .render import MANHATTAN_THEME, ConsoleRenderer
from .approval import AutoDeny, ConsoleApproval
from .terminal import terminal_guard


class ManhattanApp:
    """Interactive terminal front-end for the Manhattan agent."""

    def __init__(
        self,
        config: Config,
        console: Console | None = None,
        config_path: Path | None = None,
        cli_overrides: dict[str, str] | None = None,
    ) -> None:
        self.config = config
        #: Where the config came from, so /reset reloads the same file
        #: rather than rediscovering the defaults.
        self.config_path = config_path
        #: Settings given on the command line. Reapplied after a reload so
        #: /reset does not quietly discard --debug or --no-color.
        self.cli_overrides = dict(cli_overrides or {})
        self.ui = ConsoleRenderer(config, console=console)
        self.commands: CommandRegistry = build_registry()

        self.transport = LlamaServerClient(config.model)
        self.tools = ToolRegistry(config.agent, workspace=self._build_workspace())
        self.agent = Agent(
            config,
            self.transport,
            self.tools,
            system_prompt=SYSTEM_PROMPT,
        )

        self.sessions = SessionStore(config.history)

        self._input: InputSession | None = None
        self._interrupts_at_prompt = 0
        self._turn_interrupts = 0

    def _build_workspace(self) -> Workspace | None:
        """
        Build the writable workspace, or None when writing is off.

        Returning None means the tools are never offered to the model, which
        is different from offering them and refusing every call: the model
        should not be told about a capability it does not have.
        """
        if not self.config.agent.workspace_enabled:
            return None

        # A session that cannot ask must not write. Piped runs get AutoDeny
        # rather than silent, unreviewed writes.
        if self.ui.interactive:
            policy = ConsoleApproval(self.ui.console, renderer=self.ui)
        else:
            policy = AutoDeny()

        return Workspace(approval=policy)

    def rebuild_tools(self) -> None:
        """Rebuild the tool surface after the configuration was reloaded."""
        self.tools = ToolRegistry(self.config.agent, workspace=self._build_workspace())
        self.agent.tools = self.tools

    @property
    def input(self) -> InputSession:
        """
        The prompt, built on first use.

        Constructing it touches stdin, which one-shot modes (``--status``,
        ``--prompt``) have no reason to do.
        """
        if self._input is None:
            self._input = InputSession(
                self.config,
                self.commands,
                create_input_history(self.config.history),
                context_hint=self._context_hint,
            )

        return self._input

    # -- status helpers ----------------------------------------------------

    def _context_hint(self) -> str:
        stats = self.agent.context_stats()

        if stats.messages <= 1:
            return ""

        return f"ctx {stats.percent}%"

    def knowledge_status(self) -> tuple[bool, str]:
        """
        Summarize both knowledge sources for ``/status``.

        Delegates to :meth:`KnowledgeBase.describe`, which owns the probe, so
        this surface and the gateway CLI cannot disagree. Never raises.
        """
        try:
            state = self.tools.knowledge_gateway.describe()
        except Exception as exc:  # noqa: BLE001 - reported as status
            return False, str(exc)

        local = state["local"]
        grimoire = state["grimoire"]

        parts: list[str] = []

        if local["indexed"]:
            parts.append(f"{local['documents']} local documents")
        elif local["available_sources"]:
            parts.append("local not indexed")

        parts.append(
            "Grimoire available"
            if grimoire["available"]
            else f"Grimoire unavailable ({grimoire['detail']})"
        )

        # Either source alone is a usable state.
        return bool(local["indexed"] or grimoire["available"]), " · ".join(parts)

    def show_banner(self) -> None:
        info = self.transport.server_info()

        if info.reachable:
            subtitle = f"{info.model or self.config.model.display_name}"
        else:
            subtitle = f"{self.config.model.display_name} · backend offline"

        self.ui.banner(subtitle, hints=("/help for commands · Ctrl+C to interrupt",))

        if not info.reachable:
            self.ui.error("llama-server is not reachable.", info.error)
            self.ui.dim("  Start the backend with `ai-start`, then try again.")

    def show_status(self) -> None:
        info = self.transport.server_info()
        stats = self.agent.context_stats()
        available, detail = self.knowledge_status()

        rows: list[tuple[str, str]] = [
            ("Model", info.model or self.config.model.display_name),
            ("Backend", "llama-server" if info.reachable else "llama-server (offline)"),
            ("Endpoint", self.config.model.endpoint),
            (
                "Context",
                f"{self.config.model.context_tokens} tokens · {stats.percent}% used",
            ),
            ("Knowledge", detail if available else f"unavailable ({detail})"),
            ("Tools", f"{len(self.tools.names)} enabled: {', '.join(self.tools.names)}"),
            (
                "Session",
                f"{len(self.agent.conversation.visible_messages())} messages · "
                f"{self.agent.turns} turns",
            ),
            (
                "Writing",
                f"projects/ (approval required)"
                if self.tools.workspace is not None
                else "off (read-only)",
            ),
            ("Debug", "on" if self.config.debug else "off"),
            (
                "Persistence",
                "session transcripts on"
                if self.config.history.persist_session
                else "off (nothing written to disk)",
            ),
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

    def on_config_changed(self) -> None:
        """Re-apply settings that other components cache."""
        self.ui.console.no_color = not self.config.ui.color

    # -- turn execution -----------------------------------------------------

    def _on_sigint(self, signum: int, frame: Any) -> None:
        self._turn_interrupts += 1

        if self._turn_interrupts == 1:
            # Cooperative stop: closes the model socket and unwinds the loop.
            self.agent.cancel()
            return

        # A second Ctrl+C means the operator wants out now.
        raise KeyboardInterrupt

    def run_turn(self, text: str) -> None:
        """Run one agent turn with interruption handling."""
        self._turn_interrupts = 0
        # A separate flag, because signal.signal legitimately returns None
        # when no Python handler was installed, so None cannot mean "not
        # installed".
        installed = False

        try:
            previous = signal.signal(signal.SIGINT, self._on_sigint)
            installed = True
        except ValueError:
            # Not on the main thread; fall back to KeyboardInterrupt only.
            pass

        turn = self.agent.run_turn(text)

        try:
            for event in turn:
                self.ui.handle(event)
        except KeyboardInterrupt:
            self.agent.cancel()
            self.ui.abort()
            self.ui.notice("Interrupted.")
        except Exception as exc:  # noqa: BLE001 - last line of defence
            # Nothing below should reach here; if it does, the operator gets
            # a sentence rather than a traceback, and the session survives.
            self.agent.cancel()
            self.ui.abort()
            self.ui.error(
                "The turn failed unexpectedly.",
                f"{type(exc).__name__}: {exc}",
            )

            if self.config.debug:
                self.ui.console.print_exception()
        finally:
            turn.close()
            self.ui.abort()

            if installed:
                try:
                    signal.signal(signal.SIGINT, previous)
                except (ValueError, TypeError):
                    pass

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
        except Exception as exc:  # noqa: BLE001 - a command must not crash the app
            self.ui.error(f"/{command.name} failed.", f"{type(exc).__name__}: {exc}")

            if self.config.debug:
                self.ui.console.print_exception()

            return False

        return bool(result and result.exit)

    # -- main loop -----------------------------------------------------------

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
        if not self.config.history.persist_session:
            return

        record = self.save_session()

        if record is not None:
            self.ui.dim(f"Session saved to {record.path}")

    # -- one-shot ------------------------------------------------------------

    def run_once(self, prompt: str) -> int:
        """Run a single turn and exit. Used for scripted/non-interactive runs."""
        with terminal_guard():
            try:
                self.run_turn(prompt)
            finally:
                # Same teardown as the interactive loop, so a --prompt run
                # with persistence on keeps its transcript.
                self._shutdown()

        return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="manhattan",
        description="Manhattan-AI local terminal agent.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Configuration file to load instead of the defaults.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Start with developer output enabled.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable colour output.",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        metavar="TEXT",
        help="Run a single prompt non-interactively and exit.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print backend and knowledge status, then exit.",
    )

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

    console = Console(
        theme=MANHATTAN_THEME,
        no_color=not config.ui.color,
        highlight=False,
        soft_wrap=False,
    )

    try:
        app = ManhattanApp(
            config,
            console=console,
            config_path=config_path,
            cli_overrides=overrides,
        )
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

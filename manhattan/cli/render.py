"""
Terminal rendering.

The renderer is a pure consumer of :mod:`manhattan.agent.events`. It holds no
agent state and makes no decisions about what the agent does, which is what
makes it replaceable: a different front-end implements ``handle()`` and
nothing in the agent changes.

Streaming strategy: completed Markdown blocks are printed once and scroll
away normally; only the unfinished tail sits in a small live region. There is
no full-screen redraw, which keeps the UI usable over a slow link.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from rich.console import Console, ConsoleOptions, RenderResult
from rich.live import Live
from rich.markdown import Heading, Markdown
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from ..agent import events as ev
from ..config import Config
from .markdown import MarkdownStream

# Blue for identity and values, grey for detail, green/red kept for state so
# success and failure stay readable at a glance.
#
# Colours are pinned by number rather than by name so they match
# scripts/lib/manhattan-ui.sh exactly: 39 DeepSkyBlue1 for identity,
# 75 SteelBlue1 for values. Rich degrades both on smaller palettes.
MANHATTAN_THEME = Theme(
    {
        "manhattan.label": "bold color(39)",
        "manhattan.user": "bold",
        "manhattan.tool": "color(75)",
        "manhattan.ok": "green",
        "manhattan.fail": "red",
        "manhattan.detail": "dim",
        "manhattan.notice": "yellow",
        "manhattan.status": "dim",
        "manhattan.key": "color(75)",
        "markdown.h1": "bold",
        "markdown.h2": "bold",
        "markdown.h3": "bold",
        "markdown.h4": "bold",
        "markdown.code": "bold",
        "markdown.link": "underline",
    }
)

RUNNING = "●"  # ●
SUCCESS = "✓"  # ✓
FAILURE = "✗"  # ✗

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

# Short, actionable hints for the failures an operator can actually fix.
ERROR_HINTS: dict[str, str] = {
    "transport": "Start the backend with `ai-start`, then try again.",
    "protocol": "llama-server returned something unexpected; /debug shows the payload.",
    "rejected": "The backend is running but refused this request; /debug shows why.",
    "context": (
        "Use /clear to start a fresh conversation, or lower agent.read_chars "
        "so retrieved documents take less room."
    ),
}


class _LeftHeading(Heading):
    """Markdown headings, left-aligned and unboxed."""

    LEVEL_ALIGN: dict[str, str] = {}


class ManhattanMarkdown(Markdown):
    """Markdown with Manhattan's heading treatment."""

    elements = {**Markdown.elements, "heading_open": _LeftHeading}


@dataclass
class WorkingIndicator:
    """A one-line activity indicator with elapsed time."""

    label: str
    started: float
    animate: bool = True

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        elapsed = time.monotonic() - self.started

        if self.animate:
            frame = SPINNER_FRAMES[int(elapsed * 10) % len(SPINNER_FRAMES)]
        else:
            frame = "·"

        suffix = f"  {elapsed:.0f}s" if elapsed >= 1.0 else ""
        yield Text(f"{frame} {self.label}{suffix}", style="manhattan.status")


class ConsoleRenderer:
    """Renders agent events to a terminal."""

    def __init__(self, config: Config, console: Console | None = None) -> None:
        self.config = config
        self.console = console or Console(
            theme=MANHATTAN_THEME,
            no_color=not config.ui.color,
            highlight=False,
            soft_wrap=False,
        )

        self._live: Live | None = None
        self._stream = MarkdownStream()
        self._status: str = "Working"
        self._status_started = time.monotonic()
        self._label_shown = False
        self._streaming = False
        self._last_block: str | None = None
        self._turn_started = 0.0

    # -- generic output --------------------------------------------------

    @property
    def interactive(self) -> bool:
        return self.console.is_terminal

    def blank(self) -> None:
        if self._last_block is not None:
            self.console.print()

    def info(self, message: str) -> None:
        self._print(Text(message))

    def dim(self, message: str) -> None:
        self._print(Text(message, style="manhattan.detail"))

    def notice(self, message: str) -> None:
        self._print(Text(message, style="manhattan.notice"))

    def error(self, message: str, detail: str | None = None) -> None:
        self._print(Text(f"{FAILURE} {message}", style="manhattan.fail"))

        if detail and self.config.debug:
            self._print(Text(f"  {detail}", style="manhattan.detail"))

    def markdown(self, text: str) -> None:
        self._print(self._render_markdown(text))

    def print_section(self, title: str, rows: Sequence[tuple[str, str]]) -> None:
        """A compact two-column block used by /status, /context and friends."""
        table = Table.grid(padding=(0, 2))
        table.add_column(style="manhattan.key", no_wrap=True)
        table.add_column(overflow="fold")

        for key, value in rows:
            table.add_row(key, value)

        self.blank()
        self._print(Text(title, style="manhattan.label"))
        self._print(table)

    def print_lines(self, lines: Iterable[str], style: str | None = None) -> None:
        for line in lines:
            self._print(Text(line, style=style or ""))

    def rule(self) -> None:
        self.console.rule(style="manhattan.detail")

    def banner(self, subtitle: str, hints: Sequence[str] = ()) -> None:
        self.console.print()
        self.console.print(Text("Manhattan", style="manhattan.label"))
        self.console.print(Text(subtitle, style="manhattan.detail"))

        for hint in hints:
            self.console.print(Text(hint, style="manhattan.detail"))

        self.console.print()
        self._last_block = "banner"

    # -- event handling ---------------------------------------------------

    def handle(self, event: ev.AgentEvent) -> None:
        handler = getattr(self, f"_on_{type(event).__name__}", None)

        if handler is not None:
            handler(event)

    # TurnStarted -------------------------------------------------------

    def _on_TurnStarted(self, event: ev.TurnStarted) -> None:
        self._turn_started = time.monotonic()
        self._stream.reset()
        self._label_shown = False
        self._streaming = False
        self._start_live("Working")

    def _on_AssistantStarted(self, event: ev.AssistantStarted) -> None:
        self._label_shown = False
        self._streaming = False
        self._stream.reset()
        self._set_status(
            "Thinking" if event.round_index == 0 else "Composing answer"
        )

    def _on_AssistantThinking(self, event: ev.AssistantThinking) -> None:
        # Reasoning text is never displayed; only the activity is.
        if not self._streaming:
            self._set_status("Reasoning")

    def _on_AssistantToken(self, event: ev.AssistantToken) -> None:
        if not self._label_shown:
            self._show_label()

        self._streaming = True
        self._commit(self._stream.feed(event.text))
        self._update_tail()

    def _on_AssistantFinished(self, event: ev.AssistantFinished) -> None:
        if not event.text.strip():
            return

        if not self._label_shown:
            # Non-streaming fallback: the whole message arrived at once.
            self._show_label()
            self._commit(self._stream.feed(event.text))

        self._commit(self._stream.flush())
        self._clear_tail()
        self._streaming = False
        self._set_status("Working")

    # Tools -------------------------------------------------------------

    def _on_ToolStarted(self, event: ev.ToolStarted) -> None:
        self._blank_live()
        self.blank()
        self._print(
            Text.assemble(
                (f"{RUNNING} ", "manhattan.tool"),
                (event.title, "manhattan.tool"),
            )
        )

        if self.config.ui.tool_details:
            self._details(event.details)

        if self.config.debug and event.arguments:
            self._print(
                Text(f"  args: {event.arguments}", style="manhattan.detail")
            )

        self._set_status(f"Running {event.name}")

    def _on_ToolFinished(self, event: ev.ToolFinished) -> None:
        suffix = ""

        if self.config.debug:
            suffix = f"  ({event.duration_ms:.0f} ms, {event.result_chars} chars)"

        self._print(
            Text.assemble(
                (f"{SUCCESS} ", "manhattan.ok"),
                (event.summary, "manhattan.ok"),
                (suffix, "manhattan.detail"),
            )
        )

        if self.config.ui.tool_details:
            self._details(event.details)

        if self.config.debug and event.raw:
            self._print(
                Text(f"  raw: {event.raw[:600]}", style="manhattan.detail")
            )

        self._set_status("Working")

    def _on_ToolFailed(self, event: ev.ToolFailed) -> None:
        self._print(
            Text.assemble(
                (f"{FAILURE} ", "manhattan.fail"),
                (event.error, "manhattan.fail"),
            )
        )

        if event.detail and self.config.debug:
            self._print(Text(f"  {event.detail}", style="manhattan.detail"))

        self._set_status("Recovering")

    # Turn outcome ------------------------------------------------------

    def _on_AgentNotice(self, event: ev.AgentNotice) -> None:
        self._blank_live()
        self.blank()
        self._print(Text(event.message, style="manhattan.notice"))

    def _on_AgentError(self, event: ev.AgentError) -> None:
        self._finish_live()
        self.blank()
        self.error(event.message, event.detail)

        hint = ERROR_HINTS.get(event.kind)

        if hint and not self.config.debug:
            self._print(Text(f"  {hint}", style="manhattan.detail"))

    def _on_TurnCancelled(self, event: ev.TurnCancelled) -> None:
        self._commit(self._stream.flush())
        self._finish_live()
        self._print(Text("⏸ Interrupted", style="manhattan.notice"))

    def _on_TurnFinished(self, event: ev.TurnFinished) -> None:
        self._finish_live()

        if not self.config.debug:
            return

        parts = [
            f"{event.elapsed:.1f}s",
            f"{event.rounds} round" + ("" if event.rounds == 1 else "s"),
            f"{event.tool_calls} tool call" + ("" if event.tool_calls == 1 else "s"),
        ]

        if event.prompt_tokens is not None:
            parts.append(f"prompt {event.prompt_tokens} tok")

        if event.completion_tokens is not None:
            parts.append(f"output {event.completion_tokens} tok")

        self._print(Text("  " + " · ".join(parts), style="manhattan.detail"))

    # -- live region ------------------------------------------------------

    def _start_live(self, status: str) -> None:
        self._status = status
        self._status_started = time.monotonic()

        if not self.interactive or self._live is not None:
            return

        self._live = Live(
            self._indicator(),
            console=self.console,
            refresh_per_second=10,
            transient=True,
            auto_refresh=True,
        )
        self._live.start()

    def _set_status(self, status: str) -> None:
        if status != self._status:
            self._status = status
            self._status_started = time.monotonic()

        if self._live is not None and not self._streaming:
            self._live.update(self._indicator())

    def _indicator(self) -> WorkingIndicator:
        return WorkingIndicator(
            label=self._status,
            started=self._status_started,
            animate=self.config.ui.spinner and self.interactive,
        )

    def _commit(self, blocks: Sequence[str]) -> None:
        """
        Print finished Markdown blocks permanently.

        The live region is emptied first. Rich redraws it after every print,
        so leaving the old tail in place would briefly show the same text
        twice: once committed above, once as the pending tail below.
        """
        if not blocks:
            return

        self._blank_live()

        for block in blocks:
            self._emit_block(block)

    def _blank_live(self) -> None:
        if self._live is not None:
            self._live.update(Text(""))

    def _update_tail(self) -> None:
        if self._live is None:
            return

        tail = self._stream.tail(self.config.ui.stream_tail_lines)
        self._live.update(Text(tail) if tail else Text(""))

    def _clear_tail(self) -> None:
        if self._live is not None:
            self._live.update(self._indicator())

    def _finish_live(self) -> None:
        if self._live is not None:
            live, self._live = self._live, None

            try:
                live.stop()
            except Exception:  # noqa: BLE001 - teardown must not raise
                pass

        self._streaming = False

    def abort(self) -> None:
        """Tear the live region down after an interruption."""
        self._finish_live()
        self._stream.reset()

    # -- internals ---------------------------------------------------------

    def _details(self, details: Sequence[str]) -> None:
        """
        Print tool detail lines.

        Details are one-liners by contract: a long document path is elided
        rather than wrapped, so a tool block stays two or three lines tall
        regardless of terminal width.
        """
        for detail in details:
            self._print(
                Text(
                    f"  {detail}",
                    style="manhattan.detail",
                    no_wrap=True,
                    overflow="ellipsis",
                )
            )

    def _show_label(self) -> None:
        self._blank_live()
        self.blank()
        self._print(Text("Manhattan", style="manhattan.label"))
        self._label_shown = True

    def _emit_block(self, block: str) -> None:
        self._print(self._render_markdown(block))

    def _render_markdown(self, text: str) -> Any:
        if not self.config.ui.markdown:
            return Text(text)

        try:
            return ManhattanMarkdown(text, code_theme="ansi_dark", hyperlinks=False)
        except Exception:  # noqa: BLE001 - never lose output to a parser bug
            return Text(text)

    def _print(self, renderable: Any) -> None:
        # Printing through the Live console keeps committed output above the
        # live region instead of fighting with it.
        target = self._live.console if self._live is not None else self.console
        target.print(renderable)
        self._last_block = "content"

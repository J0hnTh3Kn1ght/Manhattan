"""Terminal rendering, a pure consumer of :mod:`manhattan.agent.events`.

Completed Markdown blocks are printed once and scroll away; only the
unfinished tail sits in a small live region.
"""

from __future__ import annotations

from time import monotonic
from dataclasses import dataclass
from typing import Any, Sequence

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.live import Live
from rich.errors import StyleSyntaxError
from rich.markdown import Heading, Markdown
from rich.style import Style
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from ..agent.events import AgentError, AgentEvent, AgentNotice, AssistantFinished, AssistantStarted, AssistantThinking, AssistantToken, AssistantWriting, ToolFailed, ToolFinished, ToolStarted, TurnCancelled, TurnFinished, TurnStarted
from ..config import Config, ConfigError, HardwareConfig
from .hardware import HardwareMonitor, status_segments
from .markdown import MarkdownStream

MANHATTAN_THEME = Theme(
    {
        "manhattan.label": "bold color(39)",
        "manhattan.user": "bold",
        "manhattan.tool": "color(75)",
        "manhattan.ok": "green",
        "manhattan.fail": "red",
        "manhattan.detail": "dim",
        "manhattan.notice": "yellow",
        # The write-approval keys, kept apart from the tool-result styles.
        "manhattan.approve": "bold green",
        "manhattan.decline": "bold red",
        "manhattan.inspect": "bold yellow",
        "manhattan.status": "dim",
        "manhattan.key": "color(75)",
        "manhattan.hw.label": "color(39)",
        "manhattan.hw.bar": "color(75)",
        "manhattan.hw.value": "dim",
        "manhattan.hw.warn": "yellow",
        "manhattan.hw.hot": "bold red",
        "markdown.h1": "bold",
        "markdown.h2": "bold",
        "markdown.h3": "bold",
        "markdown.h4": "bold",
        "markdown.code": "bold",
        "markdown.link": "underline",
    }
)

def build_theme(overrides: dict[str, str]) -> Theme:
    styles = dict(MANHATTAN_THEME.styles)

    for name, value in overrides.items():
        try:
            styles[name] = Style.parse(value)
        except StyleSyntaxError as exc:
            raise ConfigError(f"ui.theme.{name}: {exc}") from exc

    return Theme(styles)



ERROR_HINTS: dict[str, str] = {
    "transport": "Start the backend with `ai-start`, then try again.",
    "protocol": "llama-server returned something unexpected; /debug shows the payload.",
    "rejected": "The backend is running but refused this request; /debug shows why.",
    "context": "Use /clear to start a fresh conversation, or lower agent.read_chars so retrieved documents take less room.",
}





class _LeftHeading(Heading):
    LEVEL_ALIGN: dict[str, str] = {}

class ManhattanMarkdown(Markdown):
    elements = {**Markdown.elements, "heading_open": _LeftHeading}





@dataclass
class WorkingIndicator:
    label: str
    started: float
    animate: bool = True

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        elapsed = monotonic() - self.started
        spinner_frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

        if self.animate:
            frame = spinner_frames[int(elapsed * 10) % len(spinner_frames)]
        else:
            frame = "·"

        suffix = f"  {elapsed:.0f}s" if elapsed >= 1.0 else ""
        yield Text(f"{frame} {self.label}{suffix}", style="manhattan.status")



@dataclass
class HardwareLine:
    """Re-read on every refresh of the live region; the monitor caches between samples."""

    monitor: HardwareMonitor
    settings: HardwareConfig

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        segments = status_segments(self.monitor.snapshot(), options.max_width, self.settings)

        if segments:
            yield Text("\n\n", style="manhattan.hw.label")
            yield Text.assemble(*((text, f"manhattan.hw.{level}") for level, text in segments), no_wrap=True, overflow="crop")





class ConsoleRenderer:
    def __init__(self, config: Config, console: Console | None = None, hardware: HardwareMonitor | None = None) -> None:
        self.config = config
        self.console = console or Console(theme=build_theme(config.ui.theme), no_color=not config.ui.color, highlight=False, soft_wrap=False)
        self.hardware = hardware

        self._live: Live | None = None
        self._stream = MarkdownStream()
        self._status: str = "Working"
        self._status_started = monotonic()
        self._label_shown = False
        self._streaming = False
        self._last_block: str | None = None

    # generic output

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
        self._print(Text(f"✗ {message}", style="manhattan.fail"))

        if detail and self.config.debug:
            self._print(Text(f"  {detail}", style="manhattan.detail"))

    def markdown(self, text: str) -> None:
        self._print(self._render_markdown(text))

    def print_section(self, title: str, rows: Sequence[tuple[str, str]]) -> None:
        """Two-column block used by /status, /context and others."""
        table = Table.grid(padding=(0, 2))
        table.add_column(style="manhattan.key", no_wrap=True)
        table.add_column(overflow="fold")

        for key, value in rows:
            table.add_row(key, value)

        self.blank()
        self._print(Text(title, style="manhattan.label"))
        self._print(table)

    def banner(self, subtitle: str, hints: Sequence[str] = ()) -> None:
        self.console.print()
        self.console.print(Text("Manhattan", style="manhattan.label"))
        self.console.print(Text(subtitle, style="manhattan.detail"))

        for hint in hints:
            self.console.print(Text(hint, style="manhattan.detail"))

        self.console.print()
        self._last_block = "banner"

    # event handling

    def handle(self, event: AgentEvent) -> None:
        handler = getattr(self, f"_on_{type(event).__name__}", None)

        if handler is not None:
            handler(event)

    # TurnStarted -------------------------------------------------------

    def _on_TurnStarted(self, event: TurnStarted) -> None:
        self._stream.reset()
        self._label_shown = False
        self._streaming = False
        self._start_live("Working")

    def _on_AssistantStarted(self, event: AssistantStarted) -> None:
        self._label_shown = False
        self._streaming = False
        self._stream.reset()
        self._set_status("Thinking" if event.round_index == 0 else "Composing answer")

    def _on_AssistantThinking(self, event: AssistantThinking) -> None:
        if not self._streaming:
            self._set_status("Reasoning")

    def _on_AssistantWriting(self, event: AssistantWriting) -> None:
        if self._streaming:
            return

        if event.tool not in {"workspace_write", "workspace_edit"}:
            self._set_status("Preparing tool call")
            return

        chars = event.chars
        size = f"{chars} chars" if chars < 1024 else f"{chars / 1024:.1f} KB"
        self._set_status(f"Writing {size}")

    def _on_AssistantToken(self, event: AssistantToken) -> None:
        if not self._label_shown:
            self._show_label()

        self._streaming = True
        self._commit(self._stream.feed(event.text))
        self._update_tail()

    def _on_AssistantFinished(self, event: AssistantFinished) -> None:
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

    def _on_ToolStarted(self, event: ToolStarted) -> None:
        self._blank_live()
        self.blank()
        self._print(Text.assemble(("● ", "manhattan.tool"), (event.title, "manhattan.tool")))

        if self.config.ui.tool_details:
            self._details(event.details)

        if self.config.debug and event.arguments:
            self._print(Text(f"  args: {event.arguments}", style="manhattan.detail"))

        self._set_status(f"Running {event.name}")

    def _on_ToolFinished(self, event: ToolFinished) -> None:
        suffix = ""

        if self.config.debug:
            suffix = f"  ({event.duration_ms:.0f} ms, {event.result_chars} chars)"

        self._print(Text.assemble(("✓ ", "manhattan.ok"), (event.summary, "manhattan.ok"), (suffix, "manhattan.detail")))

        if self.config.ui.tool_details:
            self._details(event.details)

        if self.config.debug and event.raw:
            self._print(Text(f"  raw: {event.raw[:600]}", style="manhattan.detail"))

        self._set_status("Working")

    def _on_ToolFailed(self, event: ToolFailed) -> None:
        self._print(Text.assemble(("✗ ", "manhattan.fail"), (event.error, "manhattan.fail")))

        if event.detail and self.config.debug:
            self._print(Text(f"  {event.detail}", style="manhattan.detail"))

        self._set_status("Recovering")

    # Turn outcome ------------------------------------------------------

    def _on_AgentNotice(self, event: AgentNotice) -> None:
        self._blank_live()
        self.blank()
        self._print(Text(event.message, style="manhattan.notice"))

    def _on_AgentError(self, event: AgentError) -> None:
        self._finish_live()
        self.blank()
        self.error(event.message, event.detail)

        hint = ERROR_HINTS.get(event.kind)

        if hint and not self.config.debug:
            self._print(Text(f"  {hint}", style="manhattan.detail"))

    def _on_TurnCancelled(self, event: TurnCancelled) -> None:
        self._commit(self._stream.flush())
        self._finish_live()
        self._print(Text("⏸ Interrupted", style="manhattan.notice"))

    def _on_TurnFinished(self, event: TurnFinished) -> None:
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

    # live region

    def _start_live(self, status: str) -> None:
        self._status = status
        self._status_started = monotonic()

        if not self.interactive or self._live is not None:
            return

        self._live = Live(self._body(self._indicator()), console=self.console, refresh_per_second=10, transient=True, auto_refresh=True)
        self._live.start()

    def _set_status(self, status: str) -> None:
        if status != self._status:
            self._status = status
            self._status_started = monotonic()

        if self._live is not None and not self._streaming:
            self._live.update(self._body(self._indicator()))

    def _body(self, renderable: RenderableType) -> RenderableType:
        if self.hardware is None or not self.config.hardware_monitoring.enabled:
            return renderable

        return Group(renderable, HardwareLine(self.hardware, self.config.hardware_monitoring))

    def _indicator(self) -> WorkingIndicator:
        return WorkingIndicator(label=self._status, started=self._status_started, animate=self.config.ui.spinner and self.interactive)

    def _commit(self, blocks: Sequence[str]) -> None:
        """Print finished blocks, emptying the live region first so the tail is not shown twice."""
        if not blocks:
            return

        self._blank_live()

        for block in blocks:
            self._emit_block(block)

    def _blank_live(self) -> None:
        if self._live is not None:
            self._live.update(self._body(Text("")))

    def _update_tail(self) -> None:
        if self._live is None:
            return

        tail = self._stream.tail(self.config.ui.stream_tail_lines)
        self._live.update(self._body(Text(tail) if tail else Text("")))

    def _clear_tail(self) -> None:
        if self._live is not None:
            self._live.update(self._body(self._indicator()))

    def _finish_live(self) -> None:
        if self._live is not None:
            live, self._live = self._live, None

            try:
                live.stop()
            except Exception:
                pass

        self._streaming = False

    def abort(self) -> None:
        self._finish_live()
        self._stream.reset()

    # internals

    def _details(self, details: Sequence[str]) -> None:
        """One line per detail: long paths are elided, never wrapped."""
        for detail in details:
            self._print(Text(f"  {detail}", style="manhattan.detail", no_wrap=True, overflow="ellipsis"))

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
        except Exception:  # noqa: BLE001
            return Text(text)

    def _print(self, renderable: Any) -> None:
        # Through the Live console, so output stays above the live region.
        target = self._live.console if self._live is not None else self.console
        target.print(renderable)
        self._last_block = "content"

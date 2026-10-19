"""Prompt policy on top of prompt_toolkit.

Enter sends; Alt+Enter or Ctrl+J inserts a newline; a trailing backslash
continues the line; an open code fence keeps the prompt open.
"""

from __future__ import annotations

from re import fullmatch
from dataclasses import dataclass
from typing import Callable, Iterable

from prompt_toolkit import PromptSession
from prompt_toolkit.application import get_app
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.styles import Style

from ..config import Config, ConfigError
from .commands import CommandRegistry
from .hardware import HardwareMonitor, status_segments

def build_prompt_style(overrides: dict[str, str]) -> Style:
    defaults = {
        "prompt": "bold #00afff",
        "continuation": "ansibrightblack",
        "rprompt": "ansibrightblack",
        "completion-menu.completion": "bg:ansiblack ansiwhite",
        "completion-menu.completion.current": "bg:#00afff ansiblack",
        "completion-menu.meta.completion": "bg:ansiblack ansibrightblack",
        "completion-menu.meta.completion.current": "bg:#5fafff ansiblack",
        "bottom-toolbar": "noreverse ansibrightblack",
        "hw.label": "#00afff",
        "hw.bar": "#5fafff",
        "hw.value": "ansibrightblack",
        "hw.warn": "ansiyellow",
        "hw.hot": "ansired bold",
    }

    for name in overrides:
        # prompt_toolkit checks class names with an assert, which python -O strips.
        if not fullmatch(r"[a-z0-9._-]+", name):
            raise ConfigError(f"ui.prompt_style: invalid style name {name!r}; use lowercase letters, digits, '.', '_' and '-'.")

    try:
        return Style.from_dict({**defaults, **overrides})
    except ValueError as exc:
        raise ConfigError(f"ui.prompt_style: {exc}") from exc



def _open_fence(text: str) -> bool:
    fence: str | None = None

    for line in text.splitlines():
        stripped = line.strip()

        if not stripped.startswith(("```", "~~~")):
            continue

        delimiter = stripped[0] * 3

        if fence is None:
            fence = delimiter
        elif stripped.startswith(fence):
            fence = None

    return fence is not None



def wants_more_input(text: str) -> bool:
    """Whether Enter should insert a newline instead of sending."""
    if not text.strip():
        return False

    if text.rstrip("\n").endswith("\\"):
        return True

    return _open_fence(text)





class CommandCompleter(Completer):
    def __init__(self, registry: CommandRegistry) -> None:
        self.registry = registry

    def get_completions(self, document: Document, complete_event: object) -> Iterable[Completion]:
        text = document.text_before_cursor

        # Only the first line can start a command.
        if "\n" in text:
            return

        if not text.lstrip().startswith("/"):
            return

        candidates = self.registry.complete(text)

        if not candidates:
            return

        word = text.rstrip()
        current = word.split(" ")[-1] if " " in word else word

        if text.endswith(" "):
            current = ""

        for candidate, description in candidates:
            yield Completion(candidate, start_position=-len(current), display=candidate, display_meta=description or None)





@dataclass
class InputResult:
    text: str = ""
    eof: bool = False
    interrupted: bool = False





class InputSession:
    def __init__(self, config: Config, registry: CommandRegistry, history: History, style: Style, *, context_hint: Callable[[], str] | None = None, hardware: HardwareMonitor | None = None) -> None:
        self.config = config
        self.registry = registry
        #: Short right-hand status string, or "" for none.
        self.context_hint = context_hint
        self.hardware = hardware

        self.session: PromptSession[str] = PromptSession(
            history=history,
            completer=CommandCompleter(registry),
            complete_while_typing=True,
            auto_suggest=AutoSuggestFromHistory(),
            key_bindings=self._key_bindings(),
            style=style,
            multiline=True,
            prompt_continuation=self._continuation,
            wrap_lines=True,
            enable_history_search=False,
            reserve_space_for_menu=4,
            mouse_support=False,
        )

    # -- key bindings ------------------------------------------------------

    def _key_bindings(self) -> KeyBindings:
        bindings = KeyBindings()

        @bindings.add("enter")
        def _(event) -> None:
            buffer = event.current_buffer

            # Enter accepts a completion rather than sending the line.
            if buffer.complete_state and buffer.complete_state.current_completion:
                buffer.apply_completion(buffer.complete_state.current_completion)
                return

            if wants_more_input(buffer.text):
                buffer.insert_text("\n")
                return

            buffer.validate_and_handle()

        @bindings.add("escape", "enter")
        @bindings.add(Keys.ControlJ)
        def _(event) -> None:
            event.current_buffer.insert_text("\n")

        @bindings.add(Keys.ControlD)
        def _(event) -> None:
            buffer = event.current_buffer

            if buffer.text:
                buffer.delete()
                return

            event.app.exit(exception=EOFError, style="class:exiting")

        return bindings

    # -- prompt rendering ---------------------------------------------------

    @staticmethod
    def _continuation(width: int, line_number: int, wrap_count: int) -> FormattedText:
        if wrap_count:
            return FormattedText([("", " " * width)])

        return FormattedText([("class:continuation", "… ".rjust(width))])

    def _rprompt(self) -> FormattedText:
        if not self.config.ui.context_meter or self.context_hint is None:
            return FormattedText([])

        try:
            hint = self.context_hint()
        except Exception:  # noqa: BLE001
            return FormattedText([])

        if not hint:
            return FormattedText([])

        return FormattedText([("class:rprompt", f" {hint} ")])

    def _toolbar(self) -> FormattedText:
        if self.hardware is None:
            return FormattedText([])

        try:
            columns = get_app().output.get_size().columns
            segments = status_segments(self.hardware.snapshot(), columns - 1, self.config.hardware_monitoring)
        except Exception:  # noqa: BLE001
            return FormattedText([])

        return FormattedText([(f"class:hw.{level}", text) for level, text in segments])

    def _apply_toolbar(self) -> float:
        """Show or hide the toolbar for this prompt; returns the refresh interval, 0 for none."""
        if not self.config.hardware_monitoring.enabled or self.hardware is None:
            # prompt() treats None as "unchanged", so the attribute is set directly.
            self.session.bottom_toolbar = None
            return 0

        self.session.bottom_toolbar = self._toolbar
        return self.hardware.interval()

    # -- reading -------------------------------------------------------------

    def read(self) -> InputResult:
        """Read one prompt. Ctrl+C and Ctrl+D come back as flags, never as exceptions."""
        refresh = self._apply_toolbar()

        try:
            text = self.session.prompt(FormattedText([("class:prompt", "\nYou"), ("", "> ")]), rprompt=self._rprompt, refresh_interval=refresh)
        except KeyboardInterrupt:
            return InputResult(interrupted=True)
        except EOFError:
            return InputResult(eof=True)

        return InputResult(text=self._normalize(text))

    @staticmethod
    def _normalize(text: str) -> str:
        lines = text.split("\n")
        joined: list[str] = []

        for line in lines:
            if joined and joined[-1].endswith("\\"):
                joined[-1] = joined[-1][:-1].rstrip() + " " + line.lstrip()
            else:
                joined.append(line)

        return "\n".join(joined).strip()

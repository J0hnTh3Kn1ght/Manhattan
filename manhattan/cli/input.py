"""
Input layer.

prompt_toolkit owns line editing, history recall, completion and paste
handling -- none of that is reimplemented here. This module supplies the
Manhattan-specific policy on top of it:

* Enter sends; Alt+Enter (or Ctrl+J) inserts a newline;
* a line ending in ``\\`` continues onto the next line;
* an unterminated fenced code block keeps the prompt open, so pasting code
  does not fire off half a message;
* Tab completes slash commands and their arguments.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.styles import Style

from ..config import Config
from .commands import CommandRegistry

# Mirrors manhattan.cli.render.MANHATTAN_THEME: DeepSkyBlue1 for identity,
# SteelBlue1 for selection. prompt_toolkit degrades these to the nearest ANSI
# colour on terminals with a smaller palette.
PROMPT_STYLE = Style.from_dict(
    {
        "prompt": "bold #00afff",
        "continuation": "ansibrightblack",
        "rprompt": "ansibrightblack",
        "completion-menu.completion": "bg:ansiblack ansiwhite",
        "completion-menu.completion.current": "bg:#00afff ansiblack",
        "completion-menu.meta.completion": "bg:ansiblack ansibrightblack",
        "completion-menu.meta.completion.current": "bg:#5fafff ansiblack",
        "bottom-toolbar": "noreverse ansibrightblack",
    }
)


def _open_fence(text: str) -> bool:
    """True when ``text`` contains an unterminated fenced code block."""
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
    """Decide whether Enter should insert a newline instead of sending."""
    if not text.strip():
        return False

    if text.rstrip("\n").endswith("\\"):
        return True

    return _open_fence(text)


class CommandCompleter(Completer):
    """Completes slash commands and their arguments."""

    def __init__(self, registry: CommandRegistry) -> None:
        self.registry = registry

    def get_completions(
        self,
        document: Document,
        complete_event: object,
    ) -> Iterable[Completion]:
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
            yield Completion(
                candidate,
                start_position=-len(current),
                display=candidate,
                display_meta=description or None,
            )


@dataclass
class InputResult:
    """One submitted line, or a control outcome."""

    text: str = ""
    eof: bool = False
    interrupted: bool = False

    @property
    def submitted(self) -> bool:
        return bool(self.text.strip()) and not (self.eof or self.interrupted)


class InputSession:
    """The Manhattan prompt."""

    def __init__(
        self,
        config: Config,
        registry: CommandRegistry,
        history: History,
        *,
        context_hint: Callable[[], str] | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        #: Returns a short right-hand status string, or "" to show nothing.
        self.context_hint = context_hint

        self.session: PromptSession[str] = PromptSession(
            history=history,
            completer=CommandCompleter(registry),
            complete_while_typing=True,
            auto_suggest=AutoSuggestFromHistory(),
            key_bindings=self._key_bindings(),
            style=PROMPT_STYLE,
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

            # Let Enter accept a completion rather than send the line.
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
        except Exception:  # noqa: BLE001 - a status hint must never break input
            return FormattedText([])

        if not hint:
            return FormattedText([])

        return FormattedText([("class:rprompt", f" {hint} ")])

    # -- reading -------------------------------------------------------------

    def read(self) -> InputResult:
        """
        Read one prompt.

        Never raises for the ordinary control keys: Ctrl+C and Ctrl+D are
        returned as flags so the app can apply its own policy.
        """
        try:
            text = self.session.prompt(
                FormattedText([("class:prompt", "\nYou"), ("", "> ")]),
                rprompt=self._rprompt,
            )
        except KeyboardInterrupt:
            return InputResult(interrupted=True)
        except EOFError:
            return InputResult(eof=True)

        return InputResult(text=self._normalize(text))

    @staticmethod
    def _normalize(text: str) -> str:
        """Join backslash continuations and trim trailing whitespace."""
        lines = text.split("\n")
        joined: list[str] = []

        for line in lines:
            if joined and joined[-1].endswith("\\"):
                joined[-1] = joined[-1][:-1].rstrip() + " " + line.lstrip()
            else:
                joined.append(line)

        return "\n".join(joined).strip()

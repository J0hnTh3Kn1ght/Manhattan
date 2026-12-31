"""Terminal approval for workspace writes.

The agent reads untrusted documents. A human reading the exact diff before
it lands is what stops an injected instruction from becoming a file.
"""

from __future__ import annotations

from signal import default_int_handler, SIGINT, signal

from rich.console import Console
from rich.syntax import Syntax
from rich.text import Text

from workspace.approval import WriteDecision, WriteRequest

from ..config import UIConfig
from .render import ConsoleRenderer





class ConsoleApproval:
    def __init__(self, console: Console, ui: UIConfig, renderer: ConsoleRenderer) -> None:
        self.console = console
        self.ui = ui
        # Its live region is cleared before the prompt.
        self.renderer = renderer

    def review(self, request: WriteRequest) -> WriteDecision:
        self.renderer.abort()
        self._show(request)

        try:
            answer = self._ask()

            if answer == "full":
                self._show(request, full=True)
                # The diff is on screen now, so the menu drops its third key.
                answer = self._ask(allow_full=False)
        except (EOFError, KeyboardInterrupt):
            self.console.print()
            return WriteDecision.deny("Interrupted; nothing was written.")

        if answer == "approve":
            self.console.print(Text(f"  writing {request.project}/{request.path}", style="manhattan.detail"))
            return WriteDecision.allow()

        return WriteDecision.deny("The operator declined this write.")

    def _show(self, request: WriteRequest, full: bool = False) -> None:
        self.console.print()
        self.console.print(Text.assemble(("Write ", "manhattan.label"), (f"{request.project}/{request.path}", "manhattan.key")))
        self.console.print(Text(f"  {request.summary()}", style="manhattan.detail"))
        self.console.print()

        lines = request.diff()

        if not lines:
            self.console.print(Text("  (no change)", style="manhattan.detail"))
            return

        body = lines if full else lines[: self.ui.diff_preview_lines]
        # Control and invisible characters are spelled out.
        text = "".join(char if char.isprintable() or char in "\n\t" else ascii(char)[1:-1] for char in "\n".join(body))

        self.console.print(Syntax(text, "diff", theme="ansi_dark", background_color="default", word_wrap=True))

        hidden = len(lines) - len(body)

        if hidden > 0:
            self.console.print(Text(f"  … {hidden} more lines", style="manhattan.detail"))

        self.console.print()

    def _ask(self, allow_full: bool = True) -> str:
        """Read a decision. Enter, unreadable stdin and Ctrl+C all mean no.

        Default SIGINT handling is restored while waiting, so Ctrl+C ends the read.
        """
        try:
            previous = signal(SIGINT, default_int_handler)
            restore = True
        except ValueError:  # not on the main thread
            previous, restore = None, False

        try:
            return self._read_answer(allow_full)
        finally:
            if restore:
                try:
                    signal(SIGINT, previous)
                except (ValueError, TypeError):
                    pass

    def _read_answer(self, allow_full: bool) -> str:
        """Print the decision keys, one per line. The third shows only while the full diff is unseen."""
        self._key("y", "manhattan.approve", "apply this write")
        self._key("n", "manhattan.decline", "discard it")

        if allow_full:
            self._key("d", "manhattan.inspect", "show the full diff")

        self.console.print(Text("  ▌", style="manhattan.key"))
        self.console.print(Text.assemble(("  ▌ ", "manhattan.key"), ("› ", "manhattan.label")), end="")

        answer = input().strip().lower()

        if answer in {"y", "yes"}:
            return "approve"

        if allow_full and answer in {"d", "diff", "full"}:
            return "full"

        return "decline"

    def _key(self, key: str, style: str, label: str) -> None:
        self.console.print(Text.assemble(("  ▌ ", "manhattan.key"), (key, style), (f"   {label}", "")))





class AutoDeny:
    """Refuse every write. Used when the session cannot ask, such as ``--prompt``."""

    def review(self, request: WriteRequest) -> WriteDecision:
        return WriteDecision.deny("This session cannot ask for approval, so writes are refused. Run manhattan-agent interactively to approve changes.")

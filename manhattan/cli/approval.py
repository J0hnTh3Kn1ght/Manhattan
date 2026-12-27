"""Terminal approval for workspace writes.

The agent reads untrusted documents; a human reading the exact diff before
it lands is what stops an injected instruction from becoming a file.
"""

from __future__ import annotations

from signal import default_int_handler, SIGINT, signal

from rich.console import Console
from rich.syntax import Syntax
from rich.text import Text

from workspace.approval import WriteDecision, WriteRequest

from ..config import UIConfig





class ConsoleApproval:
    def __init__(self, console: Console, ui: UIConfig, renderer=None) -> None:
        self.console = console
        self.ui = ui
        #: Its live region is dropped so the prompt is not drawn under a spinner.
        self.renderer = renderer

    def review(self, request: WriteRequest) -> WriteDecision:
        if self.renderer is not None:
            self.renderer.abort()

        self._show(request)

        try:
            answer = self._ask()

            if answer == "full":
                self._show(request, full=True)
                # The diff is on screen now, so the menu drops its third key.
                answer = self._ask(allow_full=False)
        except (EOFError, KeyboardInterrupt):
            # No answer is not a yes.
            self.console.print()
            return WriteDecision.deny("Interrupted; nothing was written.")

        if answer == "approve":
            self.console.print(Text(f"  writing {request.project}/{request.path}", style="manhattan.detail"))
            return WriteDecision.allow()

        return WriteDecision.deny("The operator declined this write.")

    # presentation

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

        self.console.print(Syntax("\n".join(body), "diff", theme="ansi_dark", background_color="default", word_wrap=True))

        hidden = len(lines) - len(body)

        if hidden > 0:
            self.console.print(Text(f"  … {hidden} more lines", style="manhattan.detail"))

        self.console.print()

    def _ask(self, allow_full: bool = True) -> str:
        """Read a decision. Enter, unreadable stdin and Ctrl+C all mean no.

        The turn's SIGINT handler cancels instead of raising, which would leave this
        read blocked; default handling is restored while waiting.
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
        """Print the decision keys, one per line; the third only while the full diff is unseen."""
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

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

MAX_PREVIEW_LINES = 40





class ConsoleApproval:
    def __init__(self, console: Console, renderer=None) -> None:
        self.console = console
        #: Its live region is dropped so the prompt is not drawn under a spinner.
        self.renderer = renderer

    def review(self, request: WriteRequest) -> WriteDecision:
        if self.renderer is not None:
            self.renderer.abort()

        self._show(request)

        try:
            answer = self._ask()
        except (EOFError, KeyboardInterrupt):
            # No answer is not a yes.
            self.console.print()
            return WriteDecision.deny("Interrupted; nothing was written.")

        if answer == "full":
            self._show(request, full=True)

            try:
                answer = self._ask()
            except (EOFError, KeyboardInterrupt):
                self.console.print()
                return WriteDecision.deny("Interrupted; nothing was written.")

        if answer == "approve":
            self.console.print(Text(f"  writing {request.project}/{request.path}", style="dim"))
            return WriteDecision.allow()

        return WriteDecision.deny("The operator declined this write.")

    # -- presentation ---------------------------------------------------

    def _show(self, request: WriteRequest, full: bool = False) -> None:
        self.console.print()
        self.console.print(Text.assemble(("Write ", "bold color(39)"), (f"{request.project}/{request.path}", "color(75)")))
        self.console.print(Text(f"  {request.summary()}", style="dim"))
        self.console.print()

        lines = request.diff()

        if not lines:
            self.console.print(Text("  (no change)", style="dim"))
            return

        body = lines if full else lines[:MAX_PREVIEW_LINES]

        self.console.print(Syntax("\n".join(body), "diff", theme="ansi_dark", background_color="default", word_wrap=True))

        hidden = len(lines) - len(body)

        if hidden > 0:
            self.console.print(Text(f"  … {hidden} more lines", style="dim"))

        self.console.print()

    def _ask(self) -> str:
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
            return self._read_answer()
        finally:
            if restore:
                try:
                    signal(SIGINT, previous)
                except (ValueError, TypeError):
                    pass

    def _read_answer(self) -> str:
        prompt = Text.assemble(("  [", "dim"), ("y", "bold"), ("]es  [", "dim"), ("n", "bold"), ("]o  [", "dim"), ("d", "bold"), ("]iff in full  ", "dim"))
        self.console.print(prompt, end="")

        answer = input().strip().lower()

        if answer in {"y", "yes"}:
            return "approve"

        if answer in {"d", "diff", "full"}:
            return "full"

        return "decline"





class AutoDeny:
    """Refuse every write. Used when the session cannot ask, such as ``--prompt``."""

    def review(self, request: WriteRequest) -> WriteDecision:
        return WriteDecision.deny("This session cannot ask for approval, so writes are refused. Run manhattan-agent interactively to approve changes.")

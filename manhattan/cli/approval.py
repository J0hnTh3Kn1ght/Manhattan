"""
Terminal approval for workspace writes.

Shows the proposed change as a diff and waits for a decision. This is the
step that makes writing safe to enable: the agent reads untrusted documents,
and a human looking at the exact content before it lands is what stops a
prompt-injected instruction from becoming a file.

The agent core knows only the :class:`ApprovalPolicy` protocol, so this
terminal implementation stays here in the CLI layer.
"""

from __future__ import annotations

import signal

from rich.console import Console
from rich.syntax import Syntax
from rich.text import Text

from workspace.approval import WriteDecision, WriteRequest

#: Diff lines shown before the body is collapsed behind "view full".
MAX_PREVIEW_LINES = 40


class ConsoleApproval:
    """Asks the operator to approve each write, showing the diff."""

    def __init__(self, console: Console, renderer=None) -> None:
        self.console = console
        #: The renderer, when present, is asked to drop its live region so
        #: the prompt is not drawn underneath a spinner.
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
            self.console.print(
                Text(f"  writing {request.project}/{request.path}", style="dim")
            )
            return WriteDecision.allow()

        return WriteDecision.deny("The operator declined this write.")

    # -- presentation ---------------------------------------------------

    def _show(self, request: WriteRequest, full: bool = False) -> None:
        self.console.print()
        self.console.print(
            Text.assemble(
                ("Write ", "bold color(39)"),
                (f"{request.project}/{request.path}", "color(75)"),
            )
        )
        self.console.print(Text(f"  {request.summary()}", style="dim"))
        self.console.print()

        lines = request.diff()

        if not lines:
            self.console.print(Text("  (no change)", style="dim"))
            return

        body = lines if full else lines[:MAX_PREVIEW_LINES]

        self.console.print(
            Syntax(
                "\n".join(body),
                "diff",
                theme="ansi_dark",
                background_color="default",
                word_wrap=True,
            )
        )

        hidden = len(lines) - len(body)

        if hidden > 0:
            self.console.print(
                Text(f"  … {hidden} more lines", style="dim")
            )

        self.console.print()

    def _ask(self) -> str:
        """
        Read a decision.

        Defaults to refusing: a bare Enter, an unreadable stdin or an
        interrupt must never be taken as consent.

        The app installs a SIGINT handler for the duration of a turn that
        cancels rather than raises. Left in place here it would swallow
        Ctrl+C: PEP 475 resumes the blocking read, the prompt sits there
        with no feedback, and a later "y" would write for a turn the
        operator had already cancelled. Default handling is restored while
        waiting so Ctrl+C means what it looks like it means.
        """
        try:
            previous = signal.signal(signal.SIGINT, signal.default_int_handler)
            restore = True
        except ValueError:  # not on the main thread
            previous, restore = None, False

        try:
            return self._read_answer()
        finally:
            if restore:
                try:
                    signal.signal(signal.SIGINT, previous)
                except (ValueError, TypeError):
                    pass

    def _read_answer(self) -> str:
        prompt = Text.assemble(
            ("  [", "dim"),
            ("y", "bold"),
            ("]es  [", "dim"),
            ("n", "bold"),
            ("]o  [", "dim"),
            ("d", "bold"),
            ("]iff in full  ", "dim"),
        )
        self.console.print(prompt, end="")

        answer = input().strip().lower()

        if answer in {"y", "yes"}:
            return "approve"

        if answer in {"d", "diff", "full"}:
            return "full"

        return "decline"


class AutoDeny:
    """
    Refuse every write, explaining why.

    Used when writing is enabled but the session cannot ask -- a piped
    ``--prompt`` run, for instance. Silently writing without review would be
    exactly the wrong default.
    """

    def review(self, request: WriteRequest) -> WriteDecision:
        return WriteDecision.deny(
            "This session cannot ask for approval, so writes are refused. "
            "Run manhattan-agent interactively to approve changes."
        )

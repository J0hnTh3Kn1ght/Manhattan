"""
Write approval.

Every write is proposed, never performed directly. The agent builds a
:class:`WriteRequest`, an :class:`ApprovalPolicy` decides, and only then
does anything reach the disk.

This exists because the agent reads *untrusted* documents: a Grimoire
corpus is third-party material, and prompt injection inside one of those
documents is a real input. Without writes there is no consequence to that.
With writes there is a chain -- malicious document, model, file on disk --
and a human looking at the diff is what breaks it.

The policy is an interface, so the agent core stays free of terminal code
and tests can approve without a keyboard.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class WriteRequest:
    """A proposed write, with everything needed to judge it."""

    project: str
    path: str
    content: str
    #: Existing content, or None when the file would be created.
    previous: str | None = None
    _diffs: dict[int, tuple[str, ...]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    @property
    def is_new(self) -> bool:
        return self.previous is None

    @property
    def line_count(self) -> int:
        return len(self.content.splitlines())

    @property
    def byte_count(self) -> int:
        return len(self.content.encode("utf-8"))

    def diff(self, context: int = 3) -> tuple[str, ...]:
        """
        Unified diff of the change.

        Cached per request: the approval prompt asks for the diff, the
        summary and possibly the full view, each over up to 256KB.
        """
        cached = self._diffs.get(context)

        if cached is None:
            before = (self.previous or "").splitlines()
            after = self.content.splitlines()
            label = f"{self.project}/{self.path}"
            cached = tuple(
                difflib.unified_diff(
                    before,
                    after,
                    fromfile=f"a/{label}" if not self.is_new else "/dev/null",
                    tofile=f"b/{label}",
                    lineterm="",
                    n=context,
                )
            )
            self._diffs[context] = cached

        return cached

    def summary(self) -> str:
        added = removed = 0

        # Skip the ---/+++ file header: a changed line can itself start
        # with "--" (an SQL comment, a Markdown rule) and must still count.
        for line in self.diff(context=0)[2:]:
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1

        state = "new file" if self.is_new else "modified"
        return f"{state}, +{added} -{removed}"


@dataclass(frozen=True)
class WriteDecision:
    """The answer to a :class:`WriteRequest`."""

    approved: bool
    reason: str = ""

    @classmethod
    def allow(cls) -> "WriteDecision":
        return cls(approved=True)

    @classmethod
    def deny(cls, reason: str = "Declined by the operator.") -> "WriteDecision":
        return cls(approved=False, reason=reason)


class ApprovalPolicy(Protocol):
    """Decides whether a proposed write happens."""

    def review(self, request: WriteRequest) -> WriteDecision:
        ...


class DenyAll:
    """
    Refuse every write.

    The default everywhere in the core. A front-end that has not built a way
    to show the operator a diff must not be able to write by omission.
    """

    def review(self, request: WriteRequest) -> WriteDecision:
        return WriteDecision.deny("No approval policy is configured.")


class AllowAll:
    """Approve every write. For tests and non-interactive runs only."""

    def __init__(self) -> None:
        self.reviewed: list[WriteRequest] = []

    def review(self, request: WriteRequest) -> WriteDecision:
        self.reviewed.append(request)
        return WriteDecision.allow()

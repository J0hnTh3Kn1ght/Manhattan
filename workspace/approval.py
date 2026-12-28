"""Write approval.

Every write is proposed as a :class:`WriteRequest` and reaches disk only if
an :class:`ApprovalPolicy` allows it. The agent reads untrusted documents, and
a human reading the diff is what breaks the chain from injected text to file.
"""

from __future__ import annotations

from difflib import unified_diff
from dataclasses import dataclass, field
from typing import Protocol





@dataclass(frozen=True)
class WriteRequest:
    project: str
    path: str
    content: str
    # None when the file would be created.
    previous: str | None = None
    # True when approving also creates the project folder.
    new_project: bool = False
    _diffs: dict[int, tuple[str, ...]] = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def is_new(self) -> bool:
        return self.previous is None

    @property
    def byte_count(self) -> int:
        return len(self.content.encode("utf-8"))

    def diff(self, context: int = 3) -> tuple[str, ...]:
        """Unified diff of the change, cached per request."""
        cached = self._diffs.get(context)

        if cached is None:
            before = (self.previous or "").splitlines()
            after = self.content.splitlines()
            label = f"{self.project}/{self.path}"
            cached = tuple(
                unified_diff(before, after, fromfile=f"a/{label}" if not self.is_new else "/dev/null", tofile=f"b/{label}", lineterm="", n=context)
            )
            self._diffs[context] = cached

        return cached

    def summary(self) -> str:
        added = removed = 0

        # Skip the ---/+++ header: a changed line may itself start with "--".
        for line in self.diff(context=0)[2:]:
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1

        state = "new file" if self.is_new else "modified"

        if self.new_project:
            state = f"new project, {state}"

        return f"{state}, +{added} -{removed}"





@dataclass(frozen=True)
class WriteDecision:
    approved: bool
    reason: str = ""

    @classmethod
    def allow(cls) -> "WriteDecision":
        return cls(approved=True)

    @classmethod
    def deny(cls, reason: str = "Declined by the operator.") -> "WriteDecision":
        return cls(approved=False, reason=reason)





class ApprovalPolicy(Protocol):
    def review(self, request: WriteRequest) -> WriteDecision: ...





class DenyAll:
    """Refuse every write. The core default, so no front-end can write by omission."""

    def review(self, request: WriteRequest) -> WriteDecision:
        return WriteDecision.deny("No approval policy is configured.")





class AllowAll:
    """Approve every write. For tests only."""

    def __init__(self) -> None:
        self.reviewed: list[WriteRequest] = []

    def review(self, request: WriteRequest) -> WriteDecision:
        self.reviewed.append(request)
        return WriteDecision.allow()

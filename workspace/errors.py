"""Workspace exceptions."""

from __future__ import annotations





class WorkspaceError(RuntimeError):
    """Base class for workspace failures."""

class WorkspaceRefused(WorkspaceError):
    """The boundary refused the operation. Retrying the same call is refused again."""

class WriteDenied(WorkspaceError):
    """The operator declined the write."""

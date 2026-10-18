"""Workspace exceptions."""

from __future__ import annotations


class WorkspaceError(RuntimeError):
    """Base class for workspace failures."""


class WorkspaceRefused(WorkspaceError):
    """
    The operation is outside what the workspace permits.

    Distinct from a plain failure: this means the boundary said no, and
    retrying the same call will always say no again.
    """


class WriteDenied(WorkspaceError):
    """The operator declined the write."""

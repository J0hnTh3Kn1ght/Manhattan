"""
Manhattan's writable workspace.

The agent's only route to modifying disk, scoped to ``projects/`` and gated
by operator approval. Writing is not executing: nothing here runs anything,
and the agent still has no shell.
"""

from .approval import (
    AllowAll,
    ApprovalPolicy,
    DenyAll,
    WriteDecision,
    WriteRequest,
)
from .errors import WorkspaceError, WorkspaceRefused, WriteDenied
from .tools import WORKSPACE_TOOLS, WorkspaceToolDispatcher
from .workspace import Workspace, WriteResult

__all__ = [
    "AllowAll",
    "ApprovalPolicy",
    "DenyAll",
    "WORKSPACE_TOOLS",
    "Workspace",
    "WorkspaceError",
    "WorkspaceRefused",
    "WorkspaceToolDispatcher",
    "WriteDecision",
    "WriteDenied",
    "WriteRequest",
    "WriteResult",
]

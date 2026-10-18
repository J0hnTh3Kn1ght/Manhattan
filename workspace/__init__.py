"""The writable workspace: the agent's only route to disk, scoped to ``projects/`` and approved per write."""

from .approval import AllowAll, ApprovalPolicy, DenyAll, WriteDecision, WriteRequest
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

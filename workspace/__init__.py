"""The writable workspace: the agent's only route to disk, scoped to ``projects/`` and approved per write."""

from .tools import WORKSPACE_TOOLS, WorkspaceToolDispatcher
from .workspace import Workspace

__all__ = ["WORKSPACE_TOOLS", "Workspace", "WorkspaceToolDispatcher"]

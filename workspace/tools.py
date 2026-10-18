"""
Workspace tool definitions and dispatch.

Three capabilities, all scoped to ``projects/``:

    workspace_list(project?)
    workspace_read(project, path)
    workspace_write(project, path, content)

There is no delete and no execute. Writing a file is the whole of what the
agent gained; it still cannot run anything.
"""

from __future__ import annotations

import json
from typing import Any

from .errors import WorkspaceError, WorkspaceRefused, WriteDenied
from .workspace import Workspace

WORKSPACE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "workspace_list",
            "description": (
                "List the operator's writable projects, or the files inside "
                "one project. Use this before reading or writing so you work "
                "from the real layout instead of a guess."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": (
                            "Project name. Omit to list the available "
                            "projects."
                        ),
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "workspace_read",
            "description": (
                "Read a file from one of the operator's projects. Always "
                "read a file before rewriting it, so your version keeps what "
                "is already there."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name."},
                    "path": {
                        "type": "string",
                        "description": "File path relative to the project root.",
                    },
                },
                "required": ["project", "path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "workspace_write",
            "description": (
                "Write a file in one of the operator's projects, replacing "
                "its entire contents. The operator is shown the change and "
                "must approve it before anything is saved, so send complete "
                "file content and never a fragment or a placeholder."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name."},
                    "path": {
                        "type": "string",
                        "description": "File path relative to the project root.",
                    },
                    "content": {
                        "type": "string",
                        "description": "The complete new contents of the file.",
                    },
                },
                "required": ["project", "path", "content"],
                "additionalProperties": False,
            },
        },
    },
]


class WorkspaceToolDispatcher:
    """
    Dispatches the workspace tools.

    Mirrors :class:`knowledge.tools.KnowledgeToolDispatcher`: it answers in
    JSON, never raises for ordinary failures, and holds no capability beyond
    the three tools above.
    """

    def __init__(self, workspace: Workspace | None = None) -> None:
        self.workspace = workspace if workspace is not None else Workspace()

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        try:
            if name == "workspace_list":
                return self._list(arguments)

            if name == "workspace_read":
                return self._read(arguments)

            if name == "workspace_write":
                return self._write(arguments)

            return self._error(f"Unknown tool: {name}")

        except WriteDenied as exc:
            # Tell the model plainly: retrying the identical write is not
            # going to be approved either.
            return self._error(
                f"Write declined ({str(exc).rstrip('.')}). Do not retry the "
                "same change; ask what they would prefer instead."
            )
        except (WorkspaceError, WorkspaceRefused, ValueError, TypeError) as exc:
            return self._error(str(exc))

    # -- handlers -------------------------------------------------------

    def _list(self, arguments: dict[str, Any]) -> str:
        project = arguments.get("project")

        if project in (None, ""):
            return json.dumps(
                {"projects": list(self.workspace.projects())},
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "project": project,
                "files": self.workspace.list_files(project),
            },
            ensure_ascii=False,
        )

    def _read(self, arguments: dict[str, Any]) -> str:
        project = arguments.get("project")
        path = arguments.get("path")

        content = self.workspace.read(project, path)

        return json.dumps(
            {
                "project": project,
                "path": path,
                "content": content,
                "content_chars": len(content),
            },
            ensure_ascii=False,
        )

    def _write(self, arguments: dict[str, Any]) -> str:
        project = arguments.get("project")
        path = arguments.get("path")
        content = arguments.get("content")

        if not isinstance(content, str):
            return self._error("content must be a string.")

        result = self.workspace.write(project, path, content)

        return json.dumps(
            {
                "project": result.project,
                "path": result.path,
                "created": result.created,
                "bytes_written": result.bytes_written,
                "saved": True,
                "previous_kept": result.backup is not None,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _error(message: str) -> str:
        return json.dumps({"error": message}, ensure_ascii=False)

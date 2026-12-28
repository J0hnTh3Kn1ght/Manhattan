"""Workspace tools, scoped to ``projects/``: list, search, read and write. No delete, no execute."""

from __future__ import annotations

from typing import Any

from .config import MAX_EDITS_PER_CALL, MIN_SEARCH_CHARS
from .errors import WorkspaceError, WriteDenied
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
                "properties": {"project": {"type": "string", "description": "Project name. Omit to list the available projects."}},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "workspace_search",
            "description": (
                "Find which files contain a piece of text, in one project or "
                "across all of them. Use this to locate a function, a setting "
                "or a message instead of reading files one by one. The query "
                "is literal text, not a regular expression or a glob. Returns "
                "the file, the line number and the line itself; read the file "
                "when you need the surrounding context."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": f"Literal text to find, at least {MIN_SEARCH_CHARS} characters.", "minLength": MIN_SEARCH_CHARS},
                    "project": {"type": "string", "description": "Project to search. Omit to search every project."},
                    "case_sensitive": {"type": "boolean", "description": "Match case exactly. Defaults to false."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "workspace_read",
            "description": "Read a file from one of the operator's projects. Always read a file before rewriting it, so your version keeps what is already there.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name."},
                    "path": {"type": "string", "description": "File path relative to the project root."},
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
                "file content and never a fragment or a placeholder. "
                "Folders are created as needed, including the project itself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name. A name that does not exist yet starts a new project."},
                    "path": {"type": "string", "description": "File path relative to the project root."},
                    "content": {"type": "string", "description": "The complete new contents of the file."},
                },
                "required": ["project", "path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "workspace_edit",
            "description": (
                "Make targeted edits to an existing file in one of the "
                "operator's projects, replacing exact snippets instead of "
                "rewriting the whole file. Prefer this over workspace_write "
                "for small changes: it is far cheaper. Read the file first, "
                "then give each edit as the exact existing text (old_text) "
                "and its replacement (new_text). Each old_text must appear "
                "exactly once; add surrounding lines to make it unique. The "
                "operator reviews the resulting diff and must approve it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name."},
                    "path": {"type": "string", "description": "File path relative to the project root. The file must already exist."},
                    "edits": {
                        "type": "array",
                        "description": "Edits applied in order; each replaces the first exact match of old_text with new_text.",
                        "minItems": 1,
                        "maxItems": MAX_EDITS_PER_CALL,
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string", "description": "Exact text to replace, copied from the file. Must occur exactly once."},
                                "new_text": {"type": "string", "description": "Replacement text. An empty string deletes old_text."},
                            },
                            "required": ["old_text", "new_text"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["project", "path", "edits"],
                "additionalProperties": False,
            },
        },
    },
]





class WorkspaceToolDispatcher:
    """Answers with a payload, ``{"error": ...}`` for ordinary failures. Never raises them."""

    def __init__(self, workspace: Workspace | None = None) -> None:
        self.workspace = workspace if workspace is not None else Workspace()

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "workspace_list":
                return self._list(arguments)

            if name == "workspace_search":
                return self._search(arguments)

            if name == "workspace_read":
                return self._read(arguments)

            if name == "workspace_write":
                return self._write(arguments)

            if name == "workspace_edit":
                return self._edit(arguments)

            return {"error": f"Unknown tool: {name}"}

        except WriteDenied as exc:
            # Retrying the identical write would be declined again.
            return {"error": f"Write declined ({str(exc).rstrip('.')}). Do not retry the same change; ask what they would prefer instead."}
        except (WorkspaceError, ValueError, TypeError) as exc:
            return {"error": str(exc)}

    # handlers

    def _list(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project = arguments.get("project")

        if project in (None, ""):
            return {"projects": list(self.workspace.projects())}

        return {"project": project, "files": self.workspace.list_files(project)}

    def _search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.workspace.search(
            arguments.get("query"),
            project=arguments.get("project"),
            case_sensitive=bool(arguments.get("case_sensitive")),
        )

    def _read(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project = arguments.get("project")
        path = arguments.get("path")
        content = self.workspace.read(project, path)

        return {"project": project, "path": path, "content": content, "content_chars": len(content)}

    def _write(self, arguments: dict[str, Any]) -> dict[str, Any]:
        content = arguments.get("content")

        if not isinstance(content, str):
            return {"error": "content must be a string."}

        result = self.workspace.write(arguments.get("project"), arguments.get("path"), content)

        return self._result_payload(result)

    def _edit(self, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.workspace.edit(arguments.get("project"), arguments.get("path"), arguments.get("edits"))

        return self._result_payload(result)

    @staticmethod
    def _result_payload(result: Any) -> dict[str, Any]:
        return {
            "project": result.project,
            "path": result.path,
            "created": result.created,
            "bytes_written": result.bytes_written,
            "saved": True,
            "previous_kept": result.backup is not None,
        }

"""Authorized tool dispatch.

The knowledge tools are always offered, the workspace tools only when writing
is enabled. Adds an authorization check, renderer-ready descriptions of each
call and result, and uniform failures the model can recover from.
"""

from __future__ import annotations

from json import dumps
from time import perf_counter
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from knowledge.gateway import KnowledgeBase
from knowledge.gateway.config import MIN_TOOL_READ_CHARS
from knowledge.gateway.local import LocalKnowledge
from knowledge.tools import KNOWLEDGE_TOOLS, KnowledgeToolDispatcher
from workspace import WORKSPACE_TOOLS, Workspace, WorkspaceToolDispatcher

from ..config import AgentConfig
from ..security import WORKSPACE_TOOL_NAMES, SecurityViolation, require_authorized_tool
from .conversation import ToolCall





@dataclass(frozen=True)
class ToolPresentation:
    title: str
    details: tuple[str, ...] = ()





@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    content: str
    presentation: ToolPresentation
    duration_ms: float = 0.0
    error: str | None = None
    detail: str | None = None

    @property
    def result_chars(self) -> int:
        return len(self.content)





def _is_int(value: Any) -> bool:
    """An ``int`` that is not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)



def _human_size(chars: int) -> str:
    if chars < 1024:
        return f"{chars} chars"

    return f"{chars / 1024:.1f} KB"



def _shorten(text: str) -> str:
    text = " ".join(text.split())

    if len(text) <= 88:
        return text

    return text[:87] + "…"



def _shorten_path(source: str, path: str) -> str:
    """Render ``source / path`` compactly, eliding the middle of the path."""
    prefix = f"{source} / "
    budget = max(16, 88 - len(prefix))
    path = " ".join(path.split())

    if len(path) <= budget:
        return prefix + path

    tail = path.rsplit("/", 1)[-1]

    if len(tail) + 2 >= budget:
        return prefix + "…" + tail[-(budget - 1) :]

    head = path[: budget - len(tail) - 2]
    return f"{prefix}{head}…/{tail}"





class ToolRegistry:
    """The only tool surface the model is given.

    Adding a capability requires editing this class and
    :data:`manhattan.security.AUTHORIZED_TOOLS`.
    """

    def __init__(self, config: AgentConfig, workspace: Workspace | None = None) -> None:
        self.config = config
        self._dispatcher: KnowledgeToolDispatcher | None = None
        # None when writing is off.
        self.workspace = workspace
        self._workspace_dispatcher = WorkspaceToolDispatcher(workspace) if workspace is not None else None
        self._specs = self._build_specs()

    @property
    def dispatcher(self) -> KnowledgeToolDispatcher:
        """Built on first use, so a broken Grimoire is a tool failure, not a startup crash."""
        if self._dispatcher is None:
            self._dispatcher = KnowledgeToolDispatcher()

        return self._dispatcher

    @property
    def knowledge_gateway(self) -> KnowledgeBase:
        """The same read-only gateway the model uses, for ``/knowledge`` browsing."""
        return self.dispatcher.gateway

    def knowledge_sources(self) -> dict[str, int]:
        """The operator's own knowledge folders and their document counts. Empty with no index."""
        return LocalKnowledge().index_summary()

    def _build_specs(self) -> list[dict[str, Any]]:
        offered = [*KNOWLEDGE_TOOLS, *(WORKSPACE_TOOLS if self.workspace is not None else ())]

        for spec in offered:
            require_authorized_tool(spec.get("function", {}).get("name", ""))

        return deepcopy(offered)

    def specs(self) -> list[dict[str, Any]]:
        """A copy, so no caller can change the tool list."""
        return deepcopy(self._specs)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(spec["function"]["name"] for spec in self._specs)

    def describe_tool(self, name: str) -> str:
        return next((str(spec["function"].get("description", "")) for spec in self._specs if spec["function"]["name"] == name), "")

    def describe_call(self, name: str, arguments: dict[str, Any]) -> ToolPresentation:
        if name == "knowledge_search":
            details: tuple[str, ...] = ()
            query = arguments.get("query")

            if isinstance(query, str) and query.strip():
                details += (_shorten(query),)

            category = arguments.get("category")

            if isinstance(category, str) and category.strip():
                details += (f"category: {category.strip()}",)

            limit = arguments.get("limit")

            if isinstance(limit, int):
                details += (f"limit: {limit}",)

            return ToolPresentation("knowledge_search", details)

        if name in {"knowledge_read", "workspace_read", "workspace_write"}:
            root = arguments.get("source" if name == "knowledge_read" else "project")
            details = (_shorten_path(str(root or "?"), str(arguments.get("path") or "?")),)
            start, end = arguments.get("start_line"), arguments.get("end_line")

            if name == "workspace_read" and (_is_int(start) or _is_int(end)):
                details += (f"lines {start if _is_int(start) else 1}-{end if _is_int(end) else 'end'}",)

            return ToolPresentation(name, details)

        if name == "workspace_edit":
            location = _shorten_path(str(arguments.get("project") or "?"), str(arguments.get("path") or "?"))
            edits = arguments.get("edits")
            count = len(edits) if isinstance(edits, list) else 0
            return ToolPresentation(name, (location, f"{count} edit" + ("" if count == 1 else "s")))

        if name == "workspace_list":
            project = arguments.get("project")
            path = arguments.get("path")
            location = _shorten_path(str(project), str(path)) if path else str(project)
            return ToolPresentation("workspace_list", (location if project else "all projects",))

        if name == "workspace_search":
            query = arguments.get("query")
            details = (_shorten(str(query)),) if isinstance(query, str) and query.strip() else ()
            project = arguments.get("project")
            details += (str(project),) if project else ("all projects",)
            return ToolPresentation("workspace_search", details)

        return ToolPresentation(name)

    def _describe_result(self, name: str, payload: dict[str, Any]) -> ToolPresentation:
        if name == "knowledge_search":
            results = payload.get("results")
            results = results if isinstance(results, list) else []
            count = len(results)
            title = "no results" if count == 0 else f"{count} result" + ("" if count == 1 else "s")

            details: list[str] = []

            for item in results[:4]:
                if not isinstance(item, dict):
                    continue

                source = str(item.get("source", "?"))
                path = str(item.get("path", "?"))
                details.append(_shorten_path(source, path))

            if count > len(details):
                details.append(f"… {count - len(details)} more")

            return ToolPresentation(title, tuple(details))

        if name in {"knowledge_read", "workspace_read"}:
            chars = payload.get("content_chars")
            chars = chars if isinstance(chars, int) else len(str(payload.get("content", "")))
            title = f"read {_human_size(chars)}"
            total = payload.get("total_lines", 0)

            if payload.get("end_line", 0) - payload.get("start_line", 1) + 1 < total:
                title += f", lines {payload['start_line']}-{payload['end_line']} of {total}"

            if payload.get("truncated"):
                title += " (truncated)"

            return ToolPresentation(title)

        if name in {"workspace_write", "workspace_edit"}:
            state = "created" if payload.get("created") else "updated"
            size = payload.get("bytes_written")
            size = size if isinstance(size, int) else 0
            return ToolPresentation(f"{'edited' if name == 'workspace_edit' else state}, {_human_size(size)}")

        if name == "workspace_search":
            found = payload.get("matches")
            found = found if isinstance(found, list) else []
            count = len(found)
            title = "no matches" if count == 0 else f"{count} match" + ("" if count == 1 else "es")

            if payload.get("truncated"):
                title += " (truncated)"

            details = [
                f"{_shorten_path(str(item.get('project', '?')), str(item.get('path', '?')))}:{item.get('line', '?')}"
                for item in found[:4]
                if isinstance(item, dict)
            ]

            if count > len(details):
                details.append(f"… {count - len(details)} more")

            return ToolPresentation(title, tuple(details))

        if name == "workspace_list":
            if "projects" in payload:
                projects = payload.get("projects") or []
                count = len(projects)
                title = f"{count} project" + ("" if count == 1 else "s")
                return ToolPresentation(title, tuple(str(p) for p in projects[:6]))

            files = payload.get("files") or []
            count = payload.get("total_files", len(files))
            title = f"{count} file" + ("" if count == 1 else "s")

            if "total_files" in payload:
                title += ", one level shown"

            details: list[str] = [str(item.get("path", "")) for item in files[:4] if isinstance(item, dict)]
            return ToolPresentation(title, tuple(details))

        return ToolPresentation("done")

    def normalize_arguments(self, name: str, arguments: dict[str, Any], budget_chars: int | None = None) -> dict[str, Any]:
        """Apply configured defaults and cap reads to the room left in the context."""
        normalized = dict(arguments)

        if name == "knowledge_search":
            if not _is_int(normalized.get("limit")):
                normalized["limit"] = self.config.search_limit

        elif name == "knowledge_read":
            requested = normalized.get("max_chars")

            if not _is_int(requested):
                requested = self.config.read_chars

            if budget_chars is not None:
                requested = min(requested, budget_chars)

            normalized["max_chars"] = max(MIN_TOOL_READ_CHARS, requested)

        return normalized

    def invoke(self, call: ToolCall, arguments: dict[str, Any], budget_chars: int | None = None) -> ToolOutcome:
        """Execute an authorized tool, bounded by ``budget_chars`` and the configured maximum.

        Never raises for ordinary failures: the model needs a tool message either way.
        """
        started = perf_counter()

        try:
            name = require_authorized_tool(call.name)
        except SecurityViolation as exc:
            return self._failure(str(exc))

        normalized = self.normalize_arguments(name, arguments, budget_chars)
        backend = self._workspace_dispatcher if name in WORKSPACE_TOOL_NAMES else self.dispatcher

        if backend is None:
            return self._failure(f"{name} is not enabled in this session.")

        result_limit = self.config.tool_result_max_chars

        if budget_chars is not None:
            result_limit = max(MIN_TOOL_READ_CHARS, min(result_limit, budget_chars))

        if name in {"workspace_list", "workspace_read"}:
            normalized["max_chars"] = result_limit
        elif name == "workspace_search":
            # Matches only point at a place, so they get less room than the text itself.
            normalized["max_chars"] = max(MIN_TOOL_READ_CHARS, result_limit * 2 // 5)

        # Ordinary failures come back as {"error": ...}. This covers the unexpected ones.
        try:
            payload = backend.call(name, normalized)
        except Exception as exc:
            return self._failure("The tool failed unexpectedly.", detail=f"{type(exc).__name__}: {exc}")

        if not isinstance(payload, dict):
            return self._failure("The tool returned an unexpected payload.", detail=repr(payload)[:400])

        try:
            content = dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            return self._failure("The tool returned a result that cannot be sent to the model.", detail=str(exc))

        error = payload.get("error")

        if isinstance(error, str) and error:
            return self._failure(error, raw=content)

        if len(content) > result_limit:
            truncated = self._truncate_payload(payload, result_limit)

            # Not even one result fits, or there is nothing to trim.
            if truncated is None:
                hint = "Narrow the request: a lower limit or a more specific query."
                return self._failure("The result was too large to hand to the model.", raw=dumps({"error": "Result too large to include.", "hint": hint}))

            payload = truncated
            content = dumps(payload, ensure_ascii=False)

        return ToolOutcome(ok=True, content=content, presentation=self._describe_result(name, payload), duration_ms=(perf_counter() - started) * 1000.0)

    def _truncate_payload(self, payload: dict[str, Any], limit: int) -> dict[str, Any] | None:
        """Drop the last results or trim the free-text field so the payload fits ``limit`` as JSON. ``None`` if impossible."""
        results = payload.get("results")

        if isinstance(results, list):
            # Results come ranked, so the last ones go first.
            while results and len(dumps({**payload, "truncated": True}, ensure_ascii=False)) > limit:
                results.pop()

            return {**payload, "truncated": True} if results else None

        content = payload.get("content")

        if not isinstance(content, str):
            return None

        trimmed = {**payload, "truncated": True, "content": "", "content_chars": 0}
        keep = min(len(content), limit - len(dumps(trimmed, ensure_ascii=False)) - 16)

        # JSON escaping can inflate the slice, so shrink until it fits.
        while keep > 0:
            kept = content[:keep]

            if "end_line" in payload:
                # Whole lines, so the model can go on from the next one.
                kept = kept[: kept.rfind("\n") + 1] or kept
                trimmed["end_line"] = payload["start_line"] + len(kept.splitlines()) - 1

                if not kept.endswith("\n"):
                    trimmed["hint"] = "This line is too long to show whole, so its end is missing."

            trimmed["content"] = kept
            trimmed["content_chars"] = len(kept)
            excess = len(dumps(trimmed, ensure_ascii=False)) - limit

            if excess <= 0:
                return trimmed

            keep = max(len(kept) - excess, len(kept) // 2)

        return None

    @staticmethod
    def _failure(message: str, *, detail: str | None = None, raw: str | None = None) -> ToolOutcome:
        content = raw or dumps({"error": message}, ensure_ascii=False)
        return ToolOutcome(ok=False, content=content, presentation=ToolPresentation(message), error=message, detail=detail)





def unauthorized_tool_result(name: str, available: tuple[str, ...]) -> str:
    """Tool message for a call Manhattan will not make. ``available`` lists what this session offers."""
    return dumps(
        {"error": f"Tool {name!r} does not exist and will never be available.", "authorized_tools": sorted(available)}, ensure_ascii=False
    )

"""Authorized tool dispatch.

The knowledge tools are always offered; the workspace tools only when writing
is enabled. Adds an authorization check, renderer-ready descriptions of each
call and result, and uniform failures the model can recover from.
"""

from __future__ import annotations

from json import dumps, JSONDecodeError, loads
from time import perf_counter
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Protocol

from knowledge.gateway import GatewayError, KnowledgeBase
from knowledge.tools import KNOWLEDGE_TOOLS, KnowledgeToolDispatcher
from workspace import WORKSPACE_TOOLS, Workspace, WorkspaceToolDispatcher

from ..config import AgentConfig
from ..security import AUTHORIZED_TOOLS, SecurityViolation, require_authorized_tool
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
    duration_ms: float
    error: str | None = None
    detail: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def result_chars(self) -> int:
        return len(self.content)





class ToolDispatcher(Protocol):
    def specs(self) -> list[dict[str, Any]]: ...
    def describe_call(self, name: str, arguments: dict[str, Any]) -> ToolPresentation: ...
    def invoke(self, call: ToolCall, arguments: dict[str, Any], budget_chars: int | None = None) -> ToolOutcome: ...





#: Smallest bounded read; the tool schema declares the same minimum.
MIN_READ_CHARS = 1_000

TOO_LARGE_RESULT = dumps(
    {"error": "Result too large to include.", "hint": "Narrow the request: a smaller max_chars, a more specific query, or a single subdirectory."}
)



def _is_int(value: Any) -> bool:
    """``bool`` subclasses ``int`` and must not qualify."""
    return isinstance(value, int) and not isinstance(value, bool)



def _human_size(chars: int) -> str:
    if chars < 1024:
        return f"{chars} chars"

    return f"{chars / 1024:.1f} KB"



def _shorten(text: str, limit: int = 72) -> str:
    text = " ".join(text.split())

    if len(text) <= limit:
        return text

    return text[: limit - 1] + "…"



def _shorten_path(source: str, path: str, limit: int = 88) -> str:
    """Render ``source / path`` compactly, eliding the middle of the path."""
    prefix = f"{source} / "
    budget = max(16, limit - len(prefix))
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

    def __init__(self, config: AgentConfig, gateway: KnowledgeBase | None = None, dispatcher: KnowledgeToolDispatcher | None = None, workspace: Workspace | None = None) -> None:
        self.config = config
        self.gateway = gateway
        self._dispatcher = dispatcher
        #: None when writing is off, so the workspace tools are never offered.
        self.workspace = workspace
        self._workspace_dispatcher = WorkspaceToolDispatcher(workspace) if workspace is not None else None
        self._specs = self._build_specs()

    # -- lazy gateway ---------------------------------------------------

    @property
    def dispatcher(self) -> KnowledgeToolDispatcher:
        """Built on first use, so a broken Grimoire is a tool failure, not a startup crash."""
        if self._dispatcher is None:
            self._dispatcher = KnowledgeToolDispatcher(self.gateway)

        return self._dispatcher

    @property
    def knowledge_gateway(self) -> KnowledgeBase:
        """The same read-only gateway the model uses, for ``/knowledge`` browsing."""
        return self.dispatcher.gateway

    # -- schema ---------------------------------------------------------

    def _build_specs(self) -> list[dict[str, Any]]:
        specs: list[dict[str, Any]] = []
        offered = list(KNOWLEDGE_TOOLS)

        if self.workspace is not None:
            offered += WORKSPACE_TOOLS

        for spec in offered:
            function = spec.get("function", {})
            name = function.get("name", "")

            require_authorized_tool(name)
            specs.append(loads(dumps(spec)))

        return specs

    def specs(self) -> list[dict[str, Any]]:
        """A copy, so no caller can rewrite the boundary's own tool list."""
        return deepcopy(self._specs)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(spec["function"]["name"] for spec in self._specs)

    def describe_tool(self, name: str) -> str:
        for spec in self._specs:
            function = spec.get("function", {})
            if function.get("name") == name:
                description = function.get("description", "")
                return str(description)

        return ""

    # -- presentation ---------------------------------------------------

    def describe_call(self, name: str, arguments: dict[str, Any]) -> ToolPresentation:
        if name == "knowledge_search":
            details: list[str] = []
            query = arguments.get("query")

            if isinstance(query, str) and query.strip():
                details.append(_shorten(query, 88))

            category = arguments.get("category")

            if isinstance(category, str) and category.strip():
                details.append(f"category: {category.strip()}")

            limit = arguments.get("limit")

            if isinstance(limit, int):
                details.append(f"limit: {limit}")

            return ToolPresentation("knowledge_search", tuple(details))

        if name == "knowledge_read":
            source = str(arguments.get("source", "") or "?")
            path = str(arguments.get("path", "") or "?")
            return ToolPresentation("knowledge_read", (_shorten_path(source, path),))

        if name in {"workspace_read", "workspace_write"}:
            project = str(arguments.get("project", "") or "?")
            path = str(arguments.get("path", "") or "?")
            return ToolPresentation(name, (_shorten_path(project, path),))

        if name == "workspace_list":
            project = arguments.get("project")
            details = (str(project),) if project else ("all projects",)
            return ToolPresentation("workspace_list", details)

        return ToolPresentation(name, ())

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

        if name == "knowledge_read":
            chars = payload.get("content_chars")
            chars = chars if isinstance(chars, int) else len(str(payload.get("content", "")))
            title = f"read {_human_size(chars)}"

            if payload.get("truncated"):
                title += " (truncated)"

            return ToolPresentation(title, ())

        if name == "workspace_write":
            state = "created" if payload.get("created") else "updated"
            size = payload.get("bytes_written")
            size = size if isinstance(size, int) else 0
            return ToolPresentation(f"{state}, {_human_size(size)}", ())

        if name == "workspace_read":
            chars = payload.get("content_chars")
            chars = chars if isinstance(chars, int) else 0
            return ToolPresentation(f"read {_human_size(chars)}", ())

        if name == "workspace_list":
            if "projects" in payload:
                projects = payload.get("projects") or []
                count = len(projects)
                title = f"{count} project" + ("" if count == 1 else "s")
                return ToolPresentation(title, tuple(str(p) for p in projects[:6]))

            files = payload.get("files") or []
            count = len(files)
            title = f"{count} file" + ("" if count == 1 else "s")
            details: list[str] = [str(item.get("path", "")) for item in files[:4] if isinstance(item, dict)]
            return ToolPresentation(title, tuple(details))

        return ToolPresentation("done", ())

    # -- normalization ---------------------------------------------------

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

            normalized["max_chars"] = max(MIN_READ_CHARS, requested)

        return normalized

    # -- execution -------------------------------------------------------

    def invoke(self, call: ToolCall, arguments: dict[str, Any], budget_chars: int | None = None) -> ToolOutcome:
        """Execute an authorized tool, bounded by ``budget_chars`` and the configured maximum.

        Never raises for ordinary failures: the model needs a tool message either way.
        """
        started = perf_counter()

        def elapsed() -> float:
            return (perf_counter() - started) * 1000.0

        try:
            name = require_authorized_tool(call.name)
        except SecurityViolation as exc:
            return self._failure(str(exc), elapsed(), kind="refused")

        normalized = self.normalize_arguments(name, arguments, budget_chars)
        backend = self._workspace_dispatcher if name.startswith("workspace_") else self.dispatcher

        if backend is None:
            return self._failure(f"{name} is not enabled in this session.", elapsed(), kind="refused")

        result_limit = self.config.tool_result_max_chars

        if budget_chars is not None:
            result_limit = max(MIN_READ_CHARS, min(result_limit, budget_chars))

        try:
            raw = backend.call(name, normalized)
        except GatewayError as exc:
            return self._failure("The knowledge base is unavailable.", elapsed(), detail=str(exc))
        except (ValueError, TypeError) as exc:
            return self._failure("The tool call was rejected.", elapsed(), detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            return self._failure("The tool failed unexpectedly.", elapsed(), detail=f"{type(exc).__name__}: {exc}")

        if not isinstance(raw, str):
            return self._failure("The tool returned an unexpected result.", elapsed(), detail=repr(raw)[:400])

        try:
            payload = loads(raw)
        except JSONDecodeError as exc:
            return self._failure("The tool returned malformed data.", elapsed(), detail=str(exc))

        if not isinstance(payload, dict):
            return self._failure("The tool returned an unexpected payload.", elapsed(), detail=repr(payload)[:400])

        # The dispatcher reports gateway problems in-band.
        error = payload.get("error")

        if isinstance(error, str) and error:
            return self._failure(error, elapsed(), raw=raw)

        content = raw

        if len(content) > result_limit:
            truncated = self._truncate_payload(payload, result_limit)

            # A payload with no free-text field (a long listing) cannot be trimmed.
            if truncated is None:
                return self._failure("The result was too large to hand to the model.", elapsed(), raw=TOO_LARGE_RESULT)

            content = truncated

        return ToolOutcome(ok=True, content=content, presentation=self._describe_result(name, payload), duration_ms=elapsed(), payload=payload)

    def _truncate_payload(self, payload: dict[str, Any], limit: int) -> str | None:
        """Trim the free-text field to fit ``limit``, keeping valid JSON; ``None`` if impossible."""
        trimmed = dict(payload)
        content = trimmed.get("content")

        if isinstance(content, str):
            trimmed["truncated"] = True

            trimmed["content"] = ""
            trimmed["content_chars"] = 0
            overhead = len(dumps(trimmed, ensure_ascii=False)) + 16
            keep = limit - overhead

            # JSON escaping can inflate the slice, so converge over a few passes.
            for _ in range(4):
                if keep <= 0:
                    break

                trimmed["content"] = content[:keep]
                trimmed["content_chars"] = keep
                encoded = dumps(trimmed, ensure_ascii=False)

                if len(encoded) <= limit:
                    return encoded

                keep -= (len(encoded) - limit) + 16
        else:
            encoded = dumps(trimmed, ensure_ascii=False)

            if len(encoded) <= limit:
                return encoded

        return None

    @staticmethod
    def _failure(message: str, duration_ms: float, *, detail: str | None = None, raw: str | None = None, kind: str = "error") -> ToolOutcome:
        content = raw or dumps({"error": message}, ensure_ascii=False)

        return ToolOutcome(
            ok=False,
            content=content,
            presentation=ToolPresentation(message, ()),
            duration_ms=duration_ms,
            error=message,
            detail=detail,
            payload={"error": message, "kind": kind},
        )





def unauthorized_tool_result(name: str, available: tuple[str, ...] | None = None) -> str:
    """Tool message for a call Manhattan will not make.

    ``available`` lists only what this session offers, so the model is not
    invited to retry a tool that is switched off.
    """
    return dumps(
        {"error": f"Tool {name!r} does not exist and will never be available.", "authorized_tools": sorted(available or AUTHORIZED_TOOLS)}, ensure_ascii=False
    )

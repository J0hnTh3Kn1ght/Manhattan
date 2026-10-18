"""
Authorized tool dispatch.

Two read-only knowledge tools are always offered, mediated by the Knowledge
Gateway; the three workspace tools only when the operator enabled writing:

    knowledge_search(query, category?, limit?)
    knowledge_read(source, path, max_chars?)
    workspace_list(project?)
    workspace_read(project, path)
    workspace_write(project, path, content)

This module adds three things on top of the backend dispatchers:

* an authorization check against :mod:`manhattan.security`;
* deterministic, renderer-independent *descriptions* of each call and result
  so the UI never has to understand tool payloads;
* uniform failure handling -- a failed tool returns a structured error to the
  model so the turn can recover instead of collapsing.
"""

from __future__ import annotations

import json
import time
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
    """Human-readable description of a call or its result."""

    title: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolOutcome:
    """The result of a tool invocation."""

    ok: bool
    #: JSON text handed back to the model as the tool message content.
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
    """What the agent loop needs from a tool backend."""

    def specs(self) -> list[dict[str, Any]]:
        ...

    def describe_call(self, name: str, arguments: dict[str, Any]) -> ToolPresentation:
        ...

    def invoke(
        self,
        call: ToolCall,
        arguments: dict[str, Any],
        budget_chars: int | None = None,
    ) -> ToolOutcome:
        ...


#: Floor for a bounded read. Below this a document is too fragmentary to be
#: worth the round trip, and the tool schema declares 1000 as its minimum.
MIN_READ_CHARS = 1_000

#: Tool message for a result that could not be trimmed to fit.
TOO_LARGE_RESULT = json.dumps(
    {
        "error": "Result too large to include.",
        "hint": (
            "Narrow the request: a smaller max_chars, a more specific query, "
            "or a single subdirectory."
        ),
    }
)


def _is_int(value: Any) -> bool:
    """True for a real integer. bool subclasses int and must not qualify."""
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
    """
    Render ``source / path`` compactly.

    Document paths are long and their two informative ends are the source
    and the filename, so the middle is elided rather than the tail.
    """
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
    """
    The only tool surface the model is given.

    There is no registration API by design: adding a capability requires
    editing this class *and* :data:`manhattan.security.AUTHORIZED_TOOLS`.
    """

    def __init__(
        self,
        config: AgentConfig,
        gateway: KnowledgeBase | None = None,
        dispatcher: KnowledgeToolDispatcher | None = None,
        workspace: Workspace | None = None,
    ) -> None:
        self.config = config
        self.gateway = gateway
        self._dispatcher = dispatcher
        #: Present only when the operator enabled writing. Absent means the
        #: workspace tools are not offered to the model at all, rather than
        #: offered and then refused.
        self.workspace = workspace
        self._workspace_dispatcher = (
            WorkspaceToolDispatcher(workspace) if workspace is not None else None
        )
        self._specs = self._build_specs()

    # -- lazy gateway ---------------------------------------------------

    @property
    def dispatcher(self) -> KnowledgeToolDispatcher:
        """
        The underlying dispatcher, constructed on first use.

        Deferring construction means a missing or misconfigured Grimoire
        surfaces as a tool failure the agent can report, not as a crash
        during CLI startup.
        """
        if self._dispatcher is None:
            self._dispatcher = KnowledgeToolDispatcher(self.gateway)

        return self._dispatcher

    @property
    def knowledge_gateway(self) -> KnowledgeBase:
        """
        The gateway itself, for operator-driven browsing (``/knowledge``).

        This is the same read-only boundary the model goes through; the CLI
        does not get a privileged path to Grimoire.
        """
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

            # Defence in depth: the shared schema list must never smuggle in
            # a capability the boundary does not authorize.
            require_authorized_tool(name)
            specs.append(json.loads(json.dumps(spec)))

        return specs

    def specs(self) -> list[dict[str, Any]]:
        """
        The tool schemas, as a copy.

        The copy is deliberate: this is the boundary's own description of
        what the model may call, and handing out the private list would let
        any caller rewrite a tool name in place.
        """
        return deepcopy(self._specs)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(
            spec["function"]["name"] for spec in self._specs
        )

    def describe_tool(self, name: str) -> str:
        for spec in self._specs:
            function = spec.get("function", {})
            if function.get("name") == name:
                description = function.get("description", "")
                return str(description)

        return ""

    # -- presentation ---------------------------------------------------

    def describe_call(self, name: str, arguments: dict[str, Any]) -> ToolPresentation:
        """Describe an *outgoing* call without executing anything."""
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

    def _describe_result(
        self,
        name: str,
        payload: dict[str, Any],
    ) -> ToolPresentation:
        if name == "knowledge_search":
            results = payload.get("results")
            results = results if isinstance(results, list) else []
            count = len(results)
            title = "no results" if count == 0 else f"{count} result" + (
                "" if count == 1 else "s"
            )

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
            chars = chars if isinstance(chars, int) else len(
                str(payload.get("content", ""))
            )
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
            details: list[str] = [
                str(item.get("path", "")) for item in files[:4] if isinstance(item, dict)
            ]
            return ToolPresentation(title, tuple(details))

        return ToolPresentation("done", ())

    # -- normalization ---------------------------------------------------

    def normalize_arguments(
        self,
        name: str,
        arguments: dict[str, Any],
        budget_chars: int | None = None,
    ) -> dict[str, Any]:
        """
        Apply configured defaults and the caller's context budget.

        Defaults are filled in, and a read is additionally capped to what is
        left of the context window. Without that cap a couple of full-size
        documents overflow an 8k window and the whole turn fails; the gateway
        validates bounds, but it has no idea how much room the conversation
        has left.
        """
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

    def invoke(
        self,
        call: ToolCall,
        arguments: dict[str, Any],
        budget_chars: int | None = None,
    ) -> ToolOutcome:
        """
        Execute an authorized tool.

        ``budget_chars`` is how much room the conversation has left; the
        result is bounded by it as well as by the configured maximum.

        Never raises for ordinary failures: the caller needs a tool message to
        hand back to the model in every case.
        """
        started = time.perf_counter()

        def elapsed() -> float:
            return (time.perf_counter() - started) * 1000.0

        try:
            name = require_authorized_tool(call.name)
        except SecurityViolation as exc:
            return self._failure(str(exc), elapsed(), kind="refused")

        normalized = self.normalize_arguments(name, arguments, budget_chars)
        backend = (
            self._workspace_dispatcher
            if name.startswith("workspace_")
            else self.dispatcher
        )

        if backend is None:
            return self._failure(
                f"{name} is not enabled in this session.", elapsed(), kind="refused"
            )

        result_limit = self.config.tool_result_max_chars

        if budget_chars is not None:
            result_limit = max(MIN_READ_CHARS, min(result_limit, budget_chars))

        try:
            raw = backend.call(name, normalized)
        except GatewayError as exc:
            return self._failure(
                "The knowledge base is unavailable.",
                elapsed(),
                detail=str(exc),
            )
        except (ValueError, TypeError) as exc:
            return self._failure(
                "The tool call was rejected.",
                elapsed(),
                detail=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - a tool must not kill the turn
            return self._failure(
                "The tool failed unexpectedly.",
                elapsed(),
                detail=f"{type(exc).__name__}: {exc}",
            )

        if not isinstance(raw, str):
            return self._failure(
                "The tool returned an unexpected result.",
                elapsed(),
                detail=repr(raw)[:400],
            )

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            return self._failure(
                "The tool returned malformed data.",
                elapsed(),
                detail=str(exc),
            )

        if not isinstance(payload, dict):
            return self._failure(
                "The tool returned an unexpected payload.",
                elapsed(),
                detail=repr(payload)[:400],
            )

        # The dispatcher reports gateway-level problems in-band.
        error = payload.get("error")

        if isinstance(error, str) and error:
            return self._failure(error, elapsed(), raw=raw)

        content = raw

        if len(content) > result_limit:
            truncated = self._truncate_payload(payload, result_limit)

            # A payload with no free-text field to trim (a long file listing,
            # say) cannot be shortened. That is a failure for the operator
            # too, not a success the model never actually received.
            if truncated is None:
                return self._failure(
                    "The result was too large to hand to the model.",
                    elapsed(),
                    raw=TOO_LARGE_RESULT,
                )

            content = truncated

        return ToolOutcome(
            ok=True,
            content=content,
            presentation=self._describe_result(name, payload),
            duration_ms=elapsed(),
            payload=payload,
        )

    def _truncate_payload(self, payload: dict[str, Any], limit: int) -> str | None:
        """
        Bound an oversized tool result without corrupting its JSON shape.

        The gateway already bounds document reads; this is the agent's own
        context budget and only trims the free-text field. Returns ``None``
        when the payload cannot be brought under ``limit``.
        """
        trimmed = dict(payload)
        content = trimmed.get("content")

        if isinstance(content, str):
            trimmed["truncated"] = True

            # Measure the envelope instead of guessing at it, so the result
            # never exceeds the limit it was trimmed to meet.
            trimmed["content"] = ""
            trimmed["content_chars"] = 0
            overhead = len(json.dumps(trimmed, ensure_ascii=False)) + 16
            keep = limit - overhead

            # JSON escaping can still inflate the slice, so converge rather
            # than assume one pass is enough.
            for _ in range(4):
                if keep <= 0:
                    break

                trimmed["content"] = content[:keep]
                trimmed["content_chars"] = keep
                encoded = json.dumps(trimmed, ensure_ascii=False)

                if len(encoded) <= limit:
                    return encoded

                keep -= (len(encoded) - limit) + 16
        else:
            encoded = json.dumps(trimmed, ensure_ascii=False)

            if len(encoded) <= limit:
                return encoded

        return None

    @staticmethod
    def _failure(
        message: str,
        duration_ms: float,
        *,
        detail: str | None = None,
        raw: str | None = None,
        kind: str = "error",
    ) -> ToolOutcome:
        content = raw or json.dumps({"error": message}, ensure_ascii=False)

        return ToolOutcome(
            ok=False,
            content=content,
            presentation=ToolPresentation(message, ()),
            duration_ms=duration_ms,
            error=message,
            detail=detail,
            payload={"error": message, "kind": kind},
        )


def unauthorized_tool_result(
    name: str,
    available: tuple[str, ...] | None = None,
) -> str:
    """
    The tool message returned for a call Manhattan will not make.

    Phrased for the model: it needs to understand that retrying is pointless
    and that it should answer from the tools it actually has.

    ``available`` is what this session offers, which can be narrower than
    :data:`AUTHORIZED_TOOLS` -- naming a tool that is switched off would
    invite the model to keep trying it.
    """
    return json.dumps(
        {
            "error": f"Tool {name!r} does not exist and will never be available.",
            "authorized_tools": sorted(available or AUTHORIZED_TOOLS),
        },
        ensure_ascii=False,
    )

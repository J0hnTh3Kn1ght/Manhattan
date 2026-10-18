"""The knowledge boundary.

:class:`KnowledgeBase` routes each request to the operator's documents
(:class:`~knowledge.gateway.local.LocalKnowledge`) or to Grimoire
(:class:`~knowledge.gateway.gateway.KnowledgeGateway`). Both enforce their
own containment; this class adds no filesystem access.
"""

from __future__ import annotations

from typing import Any

from pathguard import validate_relative_path

from .config import DEFAULT_LIMIT, MAX_CONTEXT_CHARS, MAX_DOCUMENT_CHARS
from .errors import GatewayError, InvalidDocument
from .gateway import DEFAULT_TOOL_READ_CHARS, KnowledgeGateway
from .local import LocalKnowledge





class KnowledgeBase:
    def __init__(self, grimoire: KnowledgeGateway | None = None, local: LocalKnowledge | None = None) -> None:
        self.grimoire = grimoire if grimoire is not None else KnowledgeGateway()
        self.local = local if local is not None else LocalKnowledge()

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def _is_local(self, source: str) -> bool:
        """Local folders win a name clash, so a Grimoire source never shadows your notes."""
        return self.local.has_source(source)

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        """Search every source, local first. One provider failing never hides the other."""
        # The same ceiling as the Grimoire path; the schema's maximum is advisory.
        limit = KnowledgeGateway._validate_limit(limit)

        # Invalid input must surface; a provider being down is tolerated below.
        query = KnowledgeGateway._validate_query(query)
        category = KnowledgeGateway._validate_category(category)

        results: list[dict[str, Any]] = list(self.local.search(query, category=category, limit=limit))

        grimoire_error: GatewayError | None = None
        remaining = limit - len(results)

        if remaining > 0:
            try:
                for item in self.grimoire.search(query, category=category, limit=remaining):
                    item.setdefault("origin", "grimoire")
                    results.append(item)
            except GatewayError as exc:
                grimoire_error = exc

        if not results and grimoire_error is not None:
            # An empty list would read as "no such knowledge".
            raise grimoire_error

        return results[:limit]

    def search_for_tool(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        results = self.search(query, category=category, limit=limit)

        return {"query": KnowledgeGateway._validate_query(query), "category": KnowledgeGateway._validate_category(category), "results": results}

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def read(self, source: str, path: str) -> str:
        if not isinstance(source, str):
            raise ValueError("source must be a string.")

        if self._is_local(source):
            return self.local.read(source, path)

        return self.grimoire.read(source, path)

    def read_for_tool(self, source: str, path: str, max_chars: int = DEFAULT_TOOL_READ_CHARS) -> dict[str, Any]:
        if self._is_local(source):
            max_chars = KnowledgeGateway._validate_max_chars(max_chars)

            # Echo the validated forms: the model cites and re-sends them.
            source = source.strip()
            path = str(validate_relative_path(path))
            content = self.local.read(source, path)
            truncated = len(content) > max_chars

            return {
                "source": source,
                "path": path,
                "content": content[:max_chars] if truncated else content,
                "truncated": truncated,
                "content_chars": min(len(content), max_chars),
                "origin": "local",
            }

        return self.grimoire.read_for_tool(source=source, path=path, max_chars=max_chars)

    # ------------------------------------------------------------------
    # Retrieval convenience (operator-facing)
    # ------------------------------------------------------------------

    def retrieve(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        documents: list[dict[str, Any]] = []
        total_chars = 0

        for result in self.search(query, category=category, limit=limit):
            remaining = MAX_CONTEXT_CHARS - total_chars

            if remaining <= 0:
                break

            try:
                content = self.read(result["source"], result["path"])
            except (GatewayError, ValueError):
                continue

            content = content[: min(MAX_DOCUMENT_CHARS, remaining)]
            documents.append({**result, "content": content})
            total_chars += len(content)

        return documents

    def retrieve_text(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> str:
        documents = self.retrieve(query, category=category, limit=limit)

        if not documents:
            return ""

        blocks: list[str] = []
        used = 0

        for index, document in enumerate(documents, start=1):
            block = (
                f"===== KNOWLEDGE DOCUMENT {index} =====\n"
                f"Source: {document.get('source', '')}\n"
                f"Title: {document.get('title', '')}\n"
                f"Category: {document.get('category', '')}\n"
                f"Path: {document.get('path', '')}\n"
                f"\n"
                f"{document.get('content', '')}\n"
                f"===== END DOCUMENT {index} ====="
            )

            cost = len(block) + (2 if blocks else 0)

            if used + cost > MAX_CONTEXT_CHARS:
                break

            blocks.append(block)
            used += cost

        return "\n\n".join(blocks)

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        """Status snapshot for /status and the CLI. Never raises."""
        local_sources = self.local.index_summary()

        try:
            self.grimoire.search("manhattan", limit=1)
            grimoire_ok, grimoire_detail = True, "available"
        except Exception as exc:  # noqa: BLE001
            grimoire_ok, grimoire_detail = False, str(exc)

        return {
            "local": {
                "root": str(self.local.root),
                "indexed": self.local.indexed,
                "sources": local_sources,
                "documents": sum(local_sources.values()),
                "available_sources": list(self.local.sources()),
            },
            "grimoire": {"endpoint": self.grimoire.base_url, "available": grimoire_ok, "detail": grimoire_detail},
        }





__all__ = ["KnowledgeBase", "InvalidDocument"]

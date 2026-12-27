"""The knowledge boundary.

:class:`KnowledgeBase` routes each request to the operator's documents
(:class:`~knowledge.gateway.local.LocalKnowledge`) or to Grimoire
(:class:`~knowledge.gateway.gateway.KnowledgeGateway`). Both enforce their
own containment; this class adds no filesystem access.
"""

from __future__ import annotations

from collections import Counter
from itertools import zip_longest
from typing import Any

from pathguard import validate_relative_path

from .config import DEFAULT_LIMIT, DEFAULT_TOOL_READ_CHARS
from .errors import GatewayError, InvalidDocument
from .gateway import KnowledgeGateway
from .local import LocalKnowledge
from .paths import bounded_read
from .query import plan



def _key_of(item: dict[str, Any]) -> tuple[str, str]:
    return (str(item.get("source", "")), str(item.get("path", "")))



def _by_agreement(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per document, ordered by how many of a stage's queries found it.

    The broadest stage runs one query per term, so a document that answered
    three of them is a better match than one that answered only the first.
    The sort is stable, so documents that agree equally keep the backend's own
    ranking, which already put the most discriminating term first.

    Collapsing the repeats here and not in the caller is what keeps the
    interleave fair: a document left in three times would take three of one
    source's slots and give two of them away when the duplicates were dropped.
    """
    agreement = Counter(_key_of(item) for item in items)
    unique: dict[tuple[str, str], dict[str, Any]] = {}

    for item in items:
        unique.setdefault(_key_of(item), item)

    return sorted(unique.values(), key=lambda item: -agreement[_key_of(item)])



def _interleave(local: list[dict[str, Any]], grimoire: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Alternate between the sources, local taking the first slot, dropping repeats.

    Asking Grimoire only for what local left over meant a corpus of thousands
    of documents went unread whenever the operator's own notes filled the page.
    """
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for pair in zip_longest(local, grimoire):
        for item in pair:
            if item is None:
                continue

            key = _key_of(item)

            if key in seen:
                continue

            seen.add(key)
            found.append(item)

            if len(found) >= limit:
                return found

    return found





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
        """Search every source, local first, widening the query only when nothing matched.

        One provider failing never hides the other, and neither provider can
        crowd the other out: both are asked for the whole limit and the answers
        are interleaved.
        """
        # The same ceiling as the Grimoire path; the schema's maximum is advisory.
        limit = KnowledgeGateway._validate_limit(limit)

        # Invalid input must surface; a provider being down is tolerated below.
        query = KnowledgeGateway._validate_query(query)
        category = KnowledgeGateway._validate_category(category)

        grimoire_error: GatewayError | None = None

        for stage in plan(query):
            local_hits: list[dict[str, Any]] = []
            grimoire_hits: list[dict[str, Any]] = []

            for attempt in stage:
                local_hits.extend(self.local.search(attempt, category=category, limit=limit))

                # Once it has failed it stays failed for this call; retrying every
                # widening stage would just pay the timeout again.
                if grimoire_error is not None:
                    continue

                try:
                    for item in self.grimoire.search(attempt, category=category, limit=limit):
                        item.setdefault("origin", "grimoire")
                        grimoire_hits.append(item)
                except GatewayError as exc:
                    grimoire_error = exc

            found = _interleave(_by_agreement(local_hits), _by_agreement(grimoire_hits), limit)

            if found:
                return found

        if grimoire_error is not None:
            # An empty list would read as "no such knowledge".
            raise grimoire_error

        return []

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

            return {**bounded_read(source, path, self.local.read(source, path), max_chars), "origin": "local"}

        return self.grimoire.read_for_tool(source=source, path=path, max_chars=max_chars)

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

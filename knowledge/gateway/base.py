"""The knowledge boundary.

:class:`KnowledgeBase` routes each request to the operator's documents
(:class:`~knowledge.gateway.local.LocalKnowledge`) or to Grimoire
(:class:`~knowledge.gateway.gateway.KnowledgeGateway`). Both enforce their
own containment. This class adds no filesystem access.
"""

from __future__ import annotations

from collections import Counter
from itertools import zip_longest
from typing import Any

from pathguard import validate_relative_path

from .config import DEFAULT_LIMIT, DEFAULT_TOOL_READ_CHARS, bounded_limit, bounded_max_chars
from .errors import GatewayError
from .gateway import KnowledgeGateway
from .local import LocalKnowledge
from .paths import bounded_read
from .query import plan



def _key_of(item: dict[str, Any]) -> tuple[str, str]:
    return (str(item.get("source", "")), str(item.get("path", "")))



def _by_agreement(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per document, ordered by how many of a stage's queries found it.

    Ties keep the backend's own ranking.
    """
    agreement = Counter(_key_of(item) for item in items)
    unique: dict[tuple[str, str], dict[str, Any]] = {}

    for item in items:
        unique.setdefault(_key_of(item), item)

    return sorted(unique.values(), key=lambda item: -agreement[_key_of(item)])



def _interleave(local: list[dict[str, Any]], grimoire: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Alternate between the sources, local taking the first slot, dropping repeats."""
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
    def __init__(self) -> None:
        self.grimoire = KnowledgeGateway()
        self.local = LocalKnowledge()

    def _is_local(self, source: str) -> bool:
        """Local folders win a name clash with a Grimoire source."""
        return self.local.has_source(source)

    def search(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        """Search every source, local first, widening the query only when nothing matched.

        Both are asked for the whole limit, and one failing never hides the other.
        """
        limit = bounded_limit(limit)

        # Invalid input raises. A provider being down does not.
        query = KnowledgeGateway._validate_query(query)
        category = KnowledgeGateway._validate_category(category)

        grimoire_error: GatewayError | None = None

        for stage in plan(query):
            local_hits: list[dict[str, Any]] = []
            grimoire_hits: list[dict[str, Any]] = []

            for attempt in stage:
                local_hits.extend(self.local.search(attempt, category=category, limit=limit))

                # One failure skips Grimoire for the rest of the call.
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
            raise grimoire_error

        return []

    def search_for_tool(self, query: str, category: str | None = None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        results = self.search(query, category=category, limit=limit)

        return {"query": KnowledgeGateway._validate_query(query), "category": KnowledgeGateway._validate_category(category), "results": results}

    def read_for_tool(self, source: str, path: str, max_chars: int = DEFAULT_TOOL_READ_CHARS) -> dict[str, Any]:
        if self._is_local(source):
            max_chars = bounded_max_chars(max_chars)

            # Echo the validated forms: the model cites and re-sends them.
            source = source.strip()
            path = str(validate_relative_path(path))

            return {**bounded_read(source, path, self.local.read(source, path), max_chars), "origin": "local"}

        return self.grimoire.read_for_tool(source=source, path=path, max_chars=max_chars)

    def describe(self) -> dict[str, Any]:
        """Status snapshot for /status and the CLI. Never raises."""
        documents = sum(self.local.index_summary().values())

        try:
            self.grimoire.search("manhattan", limit=1)
            grimoire = {"available": True}
        except Exception as exc:
            grimoire = {"available": False, "detail": str(exc)}

        return {
            "local": {
                "indexed": self.local.indexed,
                "documents": documents,
                "available_sources": list(self.local.sources()),
            },
            "grimoire": grimoire,
        }

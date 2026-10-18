from __future__ import annotations

import json
from typing import Any

from .gateway import GatewayError, KnowledgeBase


KNOWLEDGE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "knowledge_search",
            "description": (
                "Search the local Grimoire security knowledge base. "
                "Use this when local documentation may help answer "
                "the user's question. Returns ranked documents; it "
                "does not return full document contents."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Concise search query using the concepts "
                            "you need to investigate."
                        ),
                    },
                    "category": {
                        "type": "string",
                        "description": (
                            "Optional Grimoire category, such as "
                            "wikis, dfir, wireless, re-tools."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": ("Maximum number of results. Use 3-5 normally."),
                        "minimum": 1,
                        "maximum": 8,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "knowledge_read",
            "description": (
                "Read a specific document from the local Grimoire "
                "knowledge base. Use the source and path returned by "
                "knowledge_search. Returns the original local "
                "Markdown/source when available."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "Grimoire source identifier.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Document path returned by search.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": (
                            "Maximum amount of document text to return. "
                            "Use 8000-12000 normally."
                        ),
                        "minimum": 1000,
                        "maximum": 16000,
                    },
                },
                "required": ["source", "path"],
                "additionalProperties": False,
            },
        },
    },
]


class KnowledgeToolDispatcher:
    """
    Dispatches only Manhattan's explicitly authorized knowledge tools.

    No shell, filesystem, network, subprocess, or arbitrary HTTP tool
    exists in this dispatcher.
    """

    def __init__(self, gateway: KnowledgeBase | None = None) -> None:
        self.gateway = gateway if gateway is not None else KnowledgeBase()

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        try:
            if name == "knowledge_search":
                return self._search(arguments)

            if name == "knowledge_read":
                return self._read(arguments)

            return self._error(f"Unknown tool: {name}")

        except (GatewayError, ValueError, TypeError) as exc:
            return self._error(str(exc))

    def _search(self, arguments: dict[str, Any]) -> str:
        query = arguments.get("query")
        category = arguments.get("category")
        limit = arguments.get("limit", 5)

        result = self.gateway.search_for_tool(
            query=query, category=category, limit=limit
        )

        return json.dumps(result, ensure_ascii=False)

    def _read(self, arguments: dict[str, Any]) -> str:
        source = arguments.get("source")
        path = arguments.get("path")
        max_chars = arguments.get("max_chars", 12000)

        result = self.gateway.read_for_tool(
            source=source, path=path, max_chars=max_chars
        )

        return json.dumps(result, ensure_ascii=False)

    @staticmethod
    def _error(message: str) -> str:
        return json.dumps({"error": message}, ensure_ascii=False)

"""The knowledge tool schemas the model is offered, and their dispatcher."""

from __future__ import annotations

from typing import Any

from .gateway import GatewayError, KnowledgeBase
from .gateway.config import DEFAULT_LIMIT, DEFAULT_TOOL_READ_CHARS, MAX_LIMIT, MAX_TOOL_READ_CHARS, MIN_TOOL_READ_CHARS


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
                    "query": {"type": "string", "description": "Concise search query using the concepts you need to investigate."},
                    "category": {"type": "string", "description": "Optional Grimoire category, such as wikis, dfir, wireless, re-tools."},
                    "limit": {"type": "integer", "description": "Maximum number of results. Use 3-5 normally.", "minimum": 1, "maximum": MAX_LIMIT},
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
                    "source": {"type": "string", "description": "Grimoire source identifier."},
                    "path": {"type": "string", "description": "Document path returned by search."},
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum amount of document text to return. Use 8000-12000 normally.",
                        "minimum": MIN_TOOL_READ_CHARS,
                        "maximum": MAX_TOOL_READ_CHARS,
                    },
                },
                "required": ["source", "path"],
                "additionalProperties": False,
            },
        },
    },
]





class KnowledgeToolDispatcher:
    """Answers with a payload, ``{"error": ...}`` for ordinary failures; never raises them."""

    def __init__(self, gateway: KnowledgeBase | None = None) -> None:
        self.gateway = gateway if gateway is not None else KnowledgeBase()

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "knowledge_search":
                return self.gateway.search_for_tool(query=arguments.get("query"), category=arguments.get("category"), limit=arguments.get("limit", DEFAULT_LIMIT))

            if name == "knowledge_read":
                return self.gateway.read_for_tool(source=arguments.get("source"), path=arguments.get("path"), max_chars=arguments.get("max_chars", DEFAULT_TOOL_READ_CHARS))

            return {"error": f"Unknown tool: {name}"}

        except (GatewayError, ValueError, TypeError) as exc:
            return {"error": str(exc)}

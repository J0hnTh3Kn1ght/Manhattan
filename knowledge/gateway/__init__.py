"""Manhattan's knowledge boundary. :class:`KnowledgeBase` composes local notes and Grimoire."""

from .base import KnowledgeBase
from .errors import GatewayError, GrimoireUnavailable, InvalidDocument, InvalidResponse, KnowledgeUnavailable
from .gateway import KnowledgeGateway
from .local import IndexStats, LocalKnowledge

__all__ = [
    "GatewayError",
    "GrimoireUnavailable",
    "IndexStats",
    "InvalidDocument",
    "InvalidResponse",
    "KnowledgeBase",
    "KnowledgeGateway",
    "KnowledgeUnavailable",
    "LocalKnowledge",
]

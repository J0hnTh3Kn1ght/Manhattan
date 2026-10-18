"""
Manhattan's knowledge boundary.

:class:`KnowledgeBase` is the entry point: it composes the operator's own
documents under ``knowledge/`` with the Grimoire corpus, so Grimoire is one
source among several rather than the owner of all knowledge.
"""

from .base import KnowledgeBase
from .errors import (
    GatewayError,
    GrimoireUnavailable,
    InvalidDocument,
    InvalidResponse,
    KnowledgeUnavailable,
)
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

"""Manhattan's knowledge boundary. :class:`KnowledgeBase` composes local notes and Grimoire."""

from .base import KnowledgeBase
from .errors import GatewayError

__all__ = ["GatewayError", "KnowledgeBase"]

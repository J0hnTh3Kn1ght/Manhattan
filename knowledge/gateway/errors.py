"""
Knowledge Gateway exceptions.

Kept in their own module so both knowledge providers (Grimoire and the
operator's local documents) can raise the same types without importing each
other.
"""

from __future__ import annotations


class GatewayError(RuntimeError):
    """Base exception for Knowledge Gateway errors."""


class GrimoireUnavailable(GatewayError):
    """Raised when Grimoire cannot be reached."""


class KnowledgeUnavailable(GatewayError):
    """Raised when a knowledge source exists but cannot be queried yet."""


class InvalidResponse(GatewayError):
    """Raised when a backend returns invalid or unexpected data."""


class InvalidDocument(GatewayError):
    """Raised when a document cannot be safely read."""

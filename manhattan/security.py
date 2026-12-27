"""Manhattan security boundary.

Invariants that are not configurable at runtime: the model transport only
reaches loopback, and the model only calls the authorized tools.

``write_file`` stays forbidden because a general write primitive is refused;
``workspace_write`` is scoped to ``projects/`` and approved diff by diff.
"""

from __future__ import annotations

from urllib.parse import urlsplit

ALLOWED_MODEL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})

ALLOWED_MODEL_SCHEMES: frozenset[str] = frozenset({"http"})

KNOWLEDGE_TOOL_NAMES: frozenset[str] = frozenset({"knowledge_search", "knowledge_read"})

# Offered only when AgentConfig.workspace_enabled is set.
WORKSPACE_TOOL_NAMES: frozenset[str] = frozenset({"workspace_list", "workspace_search", "workspace_read", "workspace_write", "workspace_edit"})

# Adding a name here is a security decision. A session may offer fewer.
AUTHORIZED_TOOLS: frozenset[str] = KNOWLEDGE_TOOL_NAMES | WORKSPACE_TOOL_NAMES

# Kept explicit so a future registration of one of these fails loudly.
FORBIDDEN_TOOLS: frozenset[str] = frozenset(
    {"bash", "browser", "exec", "fetch", "filesystem", "git", "http_get", "http_post", "python", "shell", "ssh", "subprocess", "sudo", "write_file"}
)

# A name in both sets would be authorized or refused by check order.
if AUTHORIZED_TOOLS & FORBIDDEN_TOOLS:  # pragma: no cover - structural
    raise AssertionError(f"A tool cannot be both authorized and forbidden: {sorted(AUTHORIZED_TOOLS & FORBIDDEN_TOOLS)}")





class SecurityViolation(RuntimeError):
    """Raised when an operation would cross the Manhattan boundary."""





def require_local_endpoint(url: str) -> str:
    """Return ``url`` without a trailing slash if it is a loopback HTTP endpoint."""
    if not isinstance(url, str) or not url.strip():
        raise SecurityViolation("Model endpoint must be a non-empty URL.")

    parts = urlsplit(url.strip())

    if parts.scheme not in ALLOWED_MODEL_SCHEMES:
        raise SecurityViolation(f"Model endpoint scheme {parts.scheme!r} is not allowed; Manhattan is local-only.")

    host = (parts.hostname or "").lower()

    if host not in ALLOWED_MODEL_HOSTS:
        raise SecurityViolation(f"Model endpoint host {host!r} is not a loopback address; Manhattan is local-only.")

    if parts.query or parts.fragment:
        raise SecurityViolation("Model endpoint must not carry a query or fragment.")

    return url.strip().rstrip("/")



def require_authorized_tool(name: str) -> str:
    """Return ``name`` if it is an authorized tool.

    Forbidden names raise their own message, so an attempt to reach outside the
    boundary is an explicit, auditable failure.
    """
    if not isinstance(name, str):
        raise SecurityViolation("Tool name must be a string.")

    normalized = name.strip()

    if normalized in FORBIDDEN_TOOLS:
        raise SecurityViolation(
            f"Tool {normalized!r} is forbidden: Manhattan grants no shell, "
            "network, or general filesystem capability. Files are reached "
            "only through the knowledge and workspace tools."
        )

    if normalized not in AUTHORIZED_TOOLS:
        raise SecurityViolation(f"Tool {normalized!r} is not an authorized tool.")

    return normalized

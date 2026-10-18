"""
Manhattan security boundary.

Everything in this module is deliberately **not** user-configurable at
runtime. It encodes the invariants the agent is not allowed to grow out of:

* the model transport may only talk to a loopback address;
* the model may only invoke the explicitly authorized tools;
* no shell, subprocess, browser or generic HTTP tool exists;
* filesystem access is not general. Reads go through the Knowledge Gateway;
  writes go through the workspace, which is confined to ``projects/``,
  refuses symlinks and secrets, and performs nothing without the operator
  approving the exact diff. Writing is still not executing: the agent
  cannot run what it writes.

The distinction that matters is *scoped* versus *arbitrary*. ``write_file``
stays in :data:`FORBIDDEN_TOOLS` because a general write primitive is what
the boundary refuses; ``workspace_write`` is a different thing wearing a
similar name.

The Knowledge Gateway (``knowledge.gateway``) remains the actual enforcement
point for knowledge access. This module is the second, cheaper line of
defence that keeps the *agent* honest: if a model hallucinates a ``shell``
tool call, dispatch fails here before anything else runs.
"""

from __future__ import annotations

from urllib.parse import urlsplit

# Hosts the model transport is allowed to reach. Local-only by design.
ALLOWED_MODEL_HOSTS: frozenset[str] = frozenset(
    {
        "127.0.0.1",
        "::1",
        "localhost",
    }
)

ALLOWED_MODEL_SCHEMES: frozenset[str] = frozenset({"http"})

# Read-only access to the knowledge sources.
KNOWLEDGE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "knowledge_search",
        "knowledge_read",
    }
)

# The writable workspace, confined to projects/ and gated by operator
# approval. Enabled per session: see AgentConfig.workspace_enabled. Writing
# a file is the whole of the capability -- nothing here executes anything,
# and the agent still has no shell.
WORKSPACE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "workspace_list",
        "workspace_read",
        "workspace_write",
    }
)

# The complete set of tools the model may ever call. Adding a name here is a
# security decision, not a feature decision. Which of them are actually
# offered in a given session is narrower still.
AUTHORIZED_TOOLS: frozenset[str] = KNOWLEDGE_TOOL_NAMES | WORKSPACE_TOOL_NAMES

# Names that must never exist. Kept explicit so a reviewer can grep for the
# capabilities Manhattan refuses to grant, and so an accidental future
# registration fails loudly instead of silently widening the boundary.
FORBIDDEN_TOOLS: frozenset[str] = frozenset(
    {
        "bash",
        "browser",
        "exec",
        "fetch",
        "filesystem",
        "git",
        "http_get",
        "http_post",
        "python",
        "shell",
        "ssh",
        "subprocess",
        "sudo",
        "write_file",
    }
)

# A name in both sets would be authorized or refused depending on which
# check ran first. Fail at import rather than leave that to luck.
if AUTHORIZED_TOOLS & FORBIDDEN_TOOLS:  # pragma: no cover - structural
    raise AssertionError(
        "A tool cannot be both authorized and forbidden: "
        f"{sorted(AUTHORIZED_TOOLS & FORBIDDEN_TOOLS)}"
    )


class SecurityViolation(RuntimeError):
    """Raised when an operation would cross the Manhattan boundary."""


def require_local_endpoint(url: str) -> str:
    """
    Validate that ``url`` points at a loopback HTTP endpoint.

    Returns the normalized URL (trailing slash removed) or raises
    :class:`SecurityViolation`.
    """
    if not isinstance(url, str) or not url.strip():
        raise SecurityViolation("Model endpoint must be a non-empty URL.")

    parts = urlsplit(url.strip())

    if parts.scheme not in ALLOWED_MODEL_SCHEMES:
        raise SecurityViolation(
            f"Model endpoint scheme {parts.scheme!r} is not allowed; "
            "Manhattan is local-only."
        )

    host = (parts.hostname or "").lower()

    if host not in ALLOWED_MODEL_HOSTS:
        raise SecurityViolation(
            f"Model endpoint host {host!r} is not a loopback address; "
            "Manhattan is local-only."
        )

    if parts.query or parts.fragment:
        raise SecurityViolation("Model endpoint must not carry a query or fragment.")

    return url.strip().rstrip("/")


def require_authorized_tool(name: str) -> str:
    """
    Validate that ``name`` is an authorized tool.

    Raises :class:`SecurityViolation` for forbidden names so that a model
    attempting to reach outside the boundary produces an explicit, auditable
    failure rather than an "unknown tool" shrug.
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

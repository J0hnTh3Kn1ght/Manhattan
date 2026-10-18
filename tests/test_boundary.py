"""
The security boundary, as one executable statement of it.

Every property here is covered in detail by the module-level suites. This
file exists so the boundary can be read in one place and so a change that
widens it fails a test named after what it widened, rather than only a test
about the module that happened to change.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from manhattan.security import (
    AUTHORIZED_TOOLS,
    FORBIDDEN_TOOLS,
    KNOWLEDGE_TOOL_NAMES,
    WORKSPACE_TOOL_NAMES,
    SecurityViolation,
    require_authorized_tool,
    require_local_endpoint,
)

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent

#: The layers reachable from a model tool call.
AGENT_LAYERS = ["manhattan", "knowledge/gateway", "workspace"]


# -- the tool surface ----------------------------------------------------


def test_the_agent_has_exactly_five_capabilities():
    assert AUTHORIZED_TOOLS == {
        "knowledge_search",
        "knowledge_read",
        "workspace_list",
        "workspace_read",
        "workspace_write",
    }
    assert AUTHORIZED_TOOLS == KNOWLEDGE_TOOL_NAMES | WORKSPACE_TOOL_NAMES


def test_authorized_and_forbidden_cannot_overlap():
    """A name in both would be allowed or refused by ordering luck."""
    assert not (AUTHORIZED_TOOLS & FORBIDDEN_TOOLS)


@pytest.mark.parametrize(
    "name",
    ["shell", "bash", "exec", "python", "subprocess", "sudo", "ssh", "git",
     "http_get", "http_post", "fetch", "browser", "filesystem", "write_file"],
)
def test_the_capabilities_manhattan_refuses(name):
    with pytest.raises(SecurityViolation):
        require_authorized_tool(name)


def test_an_invented_tool_is_refused():
    with pytest.raises(SecurityViolation):
        require_authorized_tool("workspace_delete")


# -- the network ---------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["http://10.0.0.5:8080", "https://api.openai.com", "http://evil.example",
     "http://169.254.169.254", "ftp://127.0.0.1"],
)
def test_the_model_transport_is_loopback_only(url):
    with pytest.raises(SecurityViolation):
        require_local_endpoint(url)


def test_loopback_is_allowed():
    assert require_local_endpoint("http://127.0.0.1:8080")


# -- no execution --------------------------------------------------------


def test_no_agent_layer_can_run_anything():
    """
    The agent writes files but never executes. Nothing reachable from a tool
    call may import subprocess or call eval/exec.
    """
    offenders: list[str] = []

    for layer in AGENT_LAYERS:
        for path in (PROJECT_ROOT / layer).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in {"subprocess", "pty", "ctypes"}:
                            offenders.append(f"{path}: imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    if (node.module or "").split(".")[0] in {"subprocess", "pty", "ctypes"}:
                        offenders.append(f"{path}: imports from {node.module}")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in {"eval", "exec", "compile"}:
                        offenders.append(f"{path}:{node.lineno} calls {node.func.id}")
                elif isinstance(node, ast.Attribute) and node.attr in {
                    "system", "popen", "spawnv", "execv", "fork",
                }:
                    offenders.append(f"{path}:{node.lineno} os.{node.attr}")

    assert not offenders, "execution reachable from a tool call: " + "; ".join(offenders)


# -- one place for containment -------------------------------------------


def test_path_containment_has_a_single_implementation():
    """
    Both filesystem boundaries resolve through pathguard.

    They used to contain paths separately and shared the same bug twice: the
    extension allowlist was checked against the requested name while the file
    was opened after symlink resolution.
    """
    import knowledge.gateway.paths as knowledge_paths
    import workspace.workspace as workspace_module
    import pathguard

    assert knowledge_paths.resolve_within is pathguard.resolve_within
    assert workspace_module.resolve_within is pathguard.resolve_within


def test_name_validation_has_a_single_implementation():
    import knowledge.gateway.local as local
    import workspace.workspace as workspace_module
    import pathguard

    assert local.validate_segment_name is pathguard.validate_segment_name
    assert workspace_module.validate_segment_name is pathguard.validate_segment_name


@pytest.mark.parametrize("name", [".", "..", "", "a/b", "a\\b", "x\x00y", " ", "-" * 200])
def test_the_shared_name_rule_refuses_what_matters(name):
    from pathguard import validate_segment_name

    with pytest.raises(ValueError):
        validate_segment_name(name)


@pytest.mark.parametrize(
    "path",
    [
        "../escape",
        "a/../../escape",
        "/etc/passwd",
        "a\nb",
        "a\x1b[31mb",
        "a\x7fb",
        "",
        "x\x9b2Ksafe.md",  # 8-bit CSI
        "a‮dm.exe",  # right-to-left override
        "a b",  # line separator
    ],
)
def test_the_shared_path_rule_refuses_what_matters(path):
    from pathguard import validate_relative_path

    with pytest.raises(ValueError):
        validate_relative_path(path)


@pytest.mark.parametrize("path", ["../escape", "x" * 300 + "/b.md"])
def test_every_refusal_uses_the_callers_error_type(tmp_path, path):
    """Traversal and filesystem errors alike, never a bare ValueError/OSError."""
    from pathguard import resolve_within

    class Refused(Exception):
        pass

    with pytest.raises(Refused):
        resolve_within(tmp_path, path, error=Refused)


# -- defaults ------------------------------------------------------------


def test_nothing_dangerous_is_on_by_default():
    from manhattan.config import Config

    config = Config()

    assert config.agent.workspace_enabled is False
    assert config.history.persist_session is False
    assert config.history.persist_input is False
    assert config.model.endpoint.startswith("http://127.0.0.1")


def test_writing_refuses_itself_when_no_policy_is_configured():
    """A front-end that forgets to ask must get no writes, not silent ones."""
    from workspace import DenyAll, WriteRequest

    decision = DenyAll().review(
        WriteRequest(project="p", path="a.md", content="x")
    )

    assert decision.approved is False

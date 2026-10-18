"""Tool dispatch, presentation and failure handling."""

from __future__ import annotations

import json

import pytest
from conftest import FakeGateway

from knowledge.gateway import GrimoireUnavailable
from knowledge.tools import KnowledgeToolDispatcher
from manhattan.agent.conversation import ToolCall
from manhattan.agent.tools import ToolRegistry, unauthorized_tool_result
from manhattan.config import AgentConfig
from manhattan.security import SecurityViolation, require_authorized_tool


def build_registry(gateway=None, config=None):
    return ToolRegistry(
        config or AgentConfig(),
        dispatcher=KnowledgeToolDispatcher(gateway or FakeGateway()),
    )


def call(name, arguments):
    return ToolCall(id="c1", name=name, arguments=json.dumps(arguments))


def test_only_knowledge_tools_are_exposed():
    registry = build_registry()

    assert registry.names == ("knowledge_search", "knowledge_read")
    assert "shell" not in registry.names


def test_specs_are_isolated_copies():
    registry = build_registry()
    specs = registry.specs()
    specs[0]["function"]["name"] = "shell"

    assert registry.specs()[0]["function"]["name"] == "knowledge_search"


def test_search_is_summarized_for_the_renderer():
    gateway = FakeGateway(
        results=[
            {"source": "a", "path": "one.md", "title": "One", "snippet": "x"},
            {"source": "b", "path": "two.md", "title": "Two", "snippet": "y"},
        ]
    )
    registry = build_registry(gateway)

    outcome = registry.invoke(
        call("knowledge_search", {"query": "ssrf"}),
        {"query": "ssrf"},
    )

    assert outcome.ok
    assert outcome.presentation.title == "2 results"
    assert outcome.presentation.details[0] == "a / one.md"
    assert json.loads(outcome.content)["results"][0]["source"] == "a"


def test_single_result_is_singular():
    registry = build_registry(FakeGateway())
    outcome = registry.invoke(call("knowledge_search", {"query": "x"}), {"query": "x"})

    assert outcome.presentation.title == "1 result"


def test_empty_search_is_reported_as_success():
    registry = build_registry(FakeGateway(results=[]))
    outcome = registry.invoke(call("knowledge_search", {"query": "x"}), {"query": "x"})

    assert outcome.ok
    assert outcome.presentation.title == "no results"


def test_read_reports_size_and_truncation():
    gateway = FakeGateway(document="x" * 5000)
    config = AgentConfig(read_chars=2000)
    registry = build_registry(gateway, config)

    outcome = registry.invoke(
        call("knowledge_read", {"source": "s", "path": "p.md"}),
        {"source": "s", "path": "p.md"},
    )

    assert outcome.ok
    assert "truncated" in outcome.presentation.title
    assert "2.0 KB" in outcome.presentation.title


def test_defaults_come_from_configuration():
    gateway = FakeGateway()
    config = AgentConfig(search_limit=3, read_chars=4000)
    registry = build_registry(gateway, config)

    registry.invoke(call("knowledge_search", {"query": "q"}), {"query": "q"})
    assert gateway.searches[0]["limit"] == 3

    # A model-supplied value wins over the default.
    registry.invoke(
        call("knowledge_search", {"query": "q", "limit": 7}),
        {"query": "q", "limit": 7},
    )
    assert gateway.searches[1]["limit"] == 7


def test_gateway_failure_becomes_a_structured_tool_error():
    gateway = FakeGateway(error=GrimoireUnavailable("Unable to reach Grimoire"))
    registry = build_registry(gateway)

    outcome = registry.invoke(call("knowledge_search", {"query": "q"}), {"query": "q"})

    assert not outcome.ok
    assert "Grimoire" in (outcome.error or "")
    assert "error" in json.loads(outcome.content)


def test_unexpected_exceptions_do_not_escape():
    class Exploding(FakeGateway):
        def search_for_tool(self, *args, **kwargs):
            raise RuntimeError("kaboom")

    registry = build_registry(Exploding())
    outcome = registry.invoke(call("knowledge_search", {"query": "q"}), {"query": "q"})

    assert not outcome.ok
    assert outcome.detail and "kaboom" in outcome.detail


def test_unauthorized_tool_is_refused_by_the_registry():
    registry = build_registry()
    outcome = registry.invoke(call("shell", {"cmd": "id"}), {"cmd": "id"})

    assert not outcome.ok
    assert outcome.payload["kind"] == "refused"


def test_oversized_results_are_trimmed_without_breaking_json():
    gateway = FakeGateway(document="y" * 40_000)
    config = AgentConfig(tool_result_max_chars=5_000, read_chars=16_000)
    registry = build_registry(gateway, config)

    outcome = registry.invoke(
        call("knowledge_read", {"source": "s", "path": "p"}),
        {"source": "s", "path": "p"},
    )

    assert outcome.ok
    assert len(outcome.content) <= 5_000
    payload = json.loads(outcome.content)
    assert payload["truncated"] is True


def test_a_value_spelled_error_does_not_fail_a_trimmed_result():
    gateway = FakeGateway(document="y" * 40_000)
    config = AgentConfig(tool_result_max_chars=5_000, read_chars=16_000)
    registry = build_registry(gateway, config)

    outcome = registry.invoke(
        call("knowledge_read", {"source": "error", "path": "p"}),
        {"source": "error", "path": "p"},
    )

    assert outcome.ok
    assert json.loads(outcome.content)["truncated"] is True


def test_call_descriptions_are_renderer_ready():
    registry = build_registry()

    search = registry.describe_call(
        "knowledge_search", {"query": "SSRF bypass", "category": "wikis", "limit": 5}
    )
    assert search.title == "knowledge_search"
    assert search.details == ("SSRF bypass", "category: wikis", "limit: 5")

    read = registry.describe_call(
        "knowledge_read", {"source": "patts", "path": "SSRF/README.md"}
    )
    assert read.details == ("patts / SSRF/README.md",)


def test_authorization_helper_distinguishes_forbidden_from_unknown():
    assert require_authorized_tool("knowledge_search") == "knowledge_search"

    with pytest.raises(SecurityViolation) as forbidden:
        require_authorized_tool("shell")

    assert "forbidden" in str(forbidden.value)

    with pytest.raises(SecurityViolation):
        require_authorized_tool("something_else")


def test_refusal_payload_lists_the_tools_this_session_has():
    """
    Naming a tool that is switched off would invite the model to keep
    trying it, so the refusal reflects the session, not the whole set.
    """
    payload = json.loads(
        unauthorized_tool_result("http_get", ("knowledge_read", "knowledge_search"))
    )

    assert payload["authorized_tools"] == ["knowledge_read", "knowledge_search"]
    assert "never be available" in payload["error"]


def test_long_document_paths_are_elided_in_the_middle():
    registry = build_registry()
    long_path = (
        "document/4-Web_Application_Security_Testing/07-Injection/"
        "19-Server-Side_Request_Forgery.md"
    )

    detail = registry.describe_call(
        "knowledge_read", {"source": "owasp-wstg", "path": long_path}
    ).details[0]

    assert len(detail) <= 88
    assert detail.startswith("owasp-wstg / ")
    # Both informative ends survive.
    assert detail.endswith("19-Server-Side_Request_Forgery.md")
    assert "…" in detail


def test_short_paths_are_left_alone():
    registry = build_registry()
    detail = registry.describe_call(
        "knowledge_read", {"source": "patts", "path": "SSRF/README.md"}
    ).details[0]

    assert detail == "patts / SSRF/README.md"


def test_a_single_enormous_filename_still_fits():
    registry = build_registry()
    detail = registry.describe_call(
        "knowledge_read", {"source": "src", "path": "x" * 200}
    ).details[0]

    assert len(detail) <= 88


def test_reads_are_capped_by_the_remaining_context():
    registry = build_registry(FakeGateway(document="z" * 50_000))

    arguments = registry.normalize_arguments(
        "knowledge_read", {"source": "s", "path": "p.md"}, budget_chars=3_000
    )

    assert arguments["max_chars"] == 3_000


def test_a_model_supplied_size_cannot_exceed_the_budget():
    registry = build_registry()

    arguments = registry.normalize_arguments(
        "knowledge_read", {"source": "s", "path": "p.md", "max_chars": 16_000},
        budget_chars=2_500,
    )

    assert arguments["max_chars"] == 2_500


def test_a_tiny_budget_still_leaves_a_usable_read():
    registry = build_registry()

    arguments = registry.normalize_arguments(
        "knowledge_read", {"source": "s", "path": "p.md"}, budget_chars=5
    )

    # Below the floor a read is pointless; the schema's own minimum is 1000.
    assert arguments["max_chars"] == 1_000


def test_without_a_budget_the_configured_default_applies():
    registry = build_registry(config=AgentConfig(read_chars=6_000))

    arguments = registry.normalize_arguments(
        "knowledge_read", {"source": "s", "path": "p.md"}
    )

    assert arguments["max_chars"] == 6_000


def test_boolean_max_chars_does_not_survive_normalization():
    registry = build_registry(config=AgentConfig(read_chars=6_000))

    arguments = registry.normalize_arguments(
        "knowledge_read", {"source": "s", "path": "p.md", "max_chars": True}
    )

    assert arguments["max_chars"] == 6_000


def test_truncation_respects_the_limit_it_was_given():
    """
    A fixed overhead allowance with a floor produced results larger than the
    limit, which then failed the very check truncation exists to satisfy.
    """
    registry = build_registry(FakeGateway(document="z" * 50_000))

    for limit in (1_000, 1_200, 2_000, 8_000):
        config = AgentConfig(tool_result_max_chars=limit, read_chars=16_000)
        registry = build_registry(FakeGateway(document="z" * 50_000), config)

        outcome = registry.invoke(
            call("knowledge_read", {"source": "s", "path": "p.md"}),
            {"source": "s", "path": "p.md"},
        )

        assert outcome.ok, f"limit {limit} should still produce content"
        assert len(outcome.content) <= limit
        assert json.loads(outcome.content)["truncated"] is True


def test_a_result_that_cannot_be_trimmed_is_reported_as_a_failure():
    """
    A listing has no free-text field to trim. Reporting that as success
    showed the operator a result while the model received an error.
    """
    class HugeListing(FakeGateway):
        def search_for_tool(self, query, category=None, limit=5):
            return {"query": query, "results": [{"source": "s", "path": f"{i}" * 50}
                                                for i in range(200)]}

    config = AgentConfig(tool_result_max_chars=500)
    registry = build_registry(HugeListing(), config)

    outcome = registry.invoke(
        call("knowledge_search", {"query": "q"}), {"query": "q"}
    )

    assert outcome.ok is False
    assert "too large" in (outcome.error or "")

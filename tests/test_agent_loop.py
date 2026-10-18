"""Agent loop behaviour, verified without a terminal or a model."""

from __future__ import annotations

import json

import pytest
from conftest import FakeGateway, FakeTransport, text_deltas, tool_call_deltas

from knowledge.gateway import GrimoireUnavailable
from knowledge.tools import KnowledgeToolDispatcher
from manhattan.agent import events as ev
from manhattan.agent.errors import TransportError
from manhattan.agent.loop import Agent
from manhattan.agent.model import StreamDelta
from manhattan.agent.tools import ToolRegistry


def build_agent(config, transport, gateway=None):
    tools = ToolRegistry(
        config.agent,
        dispatcher=KnowledgeToolDispatcher(gateway or FakeGateway()),
    )
    return Agent(config, transport, tools)


def kinds(events):
    return [type(event).__name__ for event in events]


def test_plain_text_turn(config):
    transport = FakeTransport([text_deltas("SSRF is a server-side request forgery.")])
    agent = build_agent(config, transport)

    events = list(agent.run_turn("What is SSRF?"))

    assert kinds(events)[0] == "TurnStarted"
    assert kinds(events)[-1] == "TurnFinished"

    tokens = "".join(e.text for e in events if isinstance(e, ev.AssistantToken))
    assert tokens == "SSRF is a server-side request forgery."

    finished = events[-1]
    assert finished.rounds == 1
    assert finished.tool_calls == 0

    roles = [message.role for message in agent.conversation.messages]
    assert roles == ["system", "user", "assistant"]


def test_empty_prompt_produces_no_events(config):
    agent = build_agent(config, FakeTransport([]))
    assert list(agent.run_turn("   ")) == []


def test_tool_round_then_answer(config):
    gateway = FakeGateway()
    transport = FakeTransport(
        [
            tool_call_deltas("knowledge_search", {"query": "SSRF"}),
            text_deltas("Here is what the corpus says."),
        ]
    )
    agent = build_agent(config, transport, gateway)

    events = list(agent.run_turn("Search for SSRF"))
    names = kinds(events)

    assert "ToolStarted" in names
    assert "ToolFinished" in names

    started = next(e for e in events if isinstance(e, ev.ToolStarted))
    assert started.name == "knowledge_search"
    assert "SSRF" in started.details[0]

    finished = next(e for e in events if isinstance(e, ev.ToolFinished))
    assert finished.summary == "1 result"

    roles = [message.role for message in agent.conversation.messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]

    # The tool result reached the model as JSON, not as prose.
    tool_message = agent.conversation.messages[3]
    assert json.loads(tool_message.content)["results"][0]["source"]

    assert gateway.searches == [{"query": "SSRF", "category": None, "limit": 5}]
    assert events[-1].tool_calls == 1


def test_fragmented_tool_call_is_reassembled(config):
    transport = FakeTransport(
        [
            tool_call_deltas(
                "knowledge_read",
                {"source": "payloadsallthethings", "path": "SSRF/README.md"},
                split=True,
            ),
            text_deltas("Done."),
        ]
    )
    agent = build_agent(config, transport)

    events = list(agent.run_turn("Read it"))
    started = next(e for e in events if isinstance(e, ev.ToolStarted))

    assert started.name == "knowledge_read"
    assert started.arguments["path"] == "SSRF/README.md"


def test_tool_budget_forces_a_final_answer(config):
    config.agent.max_tool_rounds = 1
    transport = FakeTransport(
        [
            tool_call_deltas("knowledge_search", {"query": "ssrf"}),
            text_deltas("Answering with what I have."),
        ]
    )
    agent = build_agent(config, transport)

    events = list(agent.run_turn("go"))

    assert any(isinstance(e, ev.AgentNotice) for e in events)
    assert isinstance(events[-1], ev.TurnFinished)

    # The final round must be made with tools switched off.
    assert transport.calls[0]["allow_tools"] is True
    assert transport.calls[1]["allow_tools"] is False
    assert transport.calls[1]["tools"] is None


def test_final_round_tells_the_model_tools_are_off(config):
    config.agent.max_tool_rounds = 1
    transport = FakeTransport(
        [
            tool_call_deltas("knowledge_search", {"query": "ssrf"}),
            text_deltas("Answering with what I have."),
        ]
    )
    agent = build_agent(config, transport)

    list(agent.run_turn("go"))

    assert transport.calls[0]["messages"][-1]["role"] == "user"
    assert transport.calls[1]["messages"][-1]["role"] == "system"

    # The instruction is for that one request, not part of the transcript.
    roles = [message.role for message in agent.conversation.messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]


def test_tool_call_written_as_text_on_the_final_round_is_withheld(config):
    config.agent.max_tool_rounds = 1
    leaked = (
        "Still need lib.rs.<tool_call>workspace_read<arg_key>path</arg_key>"
        "<arg_value>src/lib.rs</arg_value></tool_call>"
    )
    transport = FakeTransport(
        [
            tool_call_deltas("knowledge_search", {"query": "ssrf"}),
            text_deltas(leaked, chunk=5),
        ]
    )
    agent = build_agent(config, transport)

    events = list(agent.run_turn("go"))

    tokens = "".join(e.text for e in events if isinstance(e, ev.AssistantToken))
    assert tokens == "Still need lib.rs."
    assert events[-1].text == "Still need lib.rs."
    assert any(
        isinstance(e, ev.AgentNotice) and "not run" in e.message for e in events
    )


def test_text_resembling_the_marker_still_streams(config):
    config.agent.max_tool_rounds = 0
    transport = FakeTransport([text_deltas("a < b and <tool is fine <tool_c")])
    agent = build_agent(config, transport)

    events = list(agent.run_turn("hello"))

    tokens = "".join(e.text for e in events if isinstance(e, ev.AssistantToken))
    assert tokens == "a < b and <tool is fine <tool_c"


def test_a_failed_turn_keeps_a_record_of_files_already_written(config, tmp_path):
    from workspace import AllowAll, Workspace

    root = tmp_path / "projects"
    (root / "demo").mkdir(parents=True)
    tools = ToolRegistry(
        config.agent,
        dispatcher=KnowledgeToolDispatcher(FakeGateway()),
        workspace=Workspace(root=root, approval=AllowAll()),
    )
    transport = FakeTransport(
        [
            tool_call_deltas(
                "workspace_write",
                {"project": "demo", "path": "a.md", "content": "x\n"},
            ),
            TransportError("llama-server went away."),
        ]
    )
    agent = Agent(config, transport, tools)

    events = list(agent.run_turn("write it"))

    assert isinstance(events[-1], ev.AgentError)
    assert (root / "demo" / "a.md").exists()

    messages = agent.conversation.visible_messages()
    assert [m.role for m in messages] == ["user", "assistant"]
    assert "demo/a.md" in messages[-1].content


def test_a_failed_turn_without_writes_is_rolled_back_cleanly(config):
    transport = FakeTransport([TransportError("down")])
    agent = build_agent(config, transport)

    list(agent.run_turn("hello"))

    assert agent.conversation.visible_messages() == ()


def test_zero_tool_rounds_disables_tools(config):
    config.agent.max_tool_rounds = 0
    transport = FakeTransport([text_deltas("No tools for me.")])
    agent = build_agent(config, transport)

    list(agent.run_turn("hello"))

    assert transport.calls[0]["allow_tools"] is False


def test_malformed_tool_arguments_are_reported_and_recovered(config):
    transport = FakeTransport(
        [
            [
                StreamDelta(
                    tool_call_deltas=(
                        {
                            "index": 0,
                            "id": "call_bad",
                            "function": {
                                "name": "knowledge_search",
                                "arguments": "{not json",
                            },
                        },
                    )
                ),
                StreamDelta(finish_reason="tool_calls"),
            ],
            text_deltas("Recovered."),
        ]
    )
    agent = build_agent(config, transport)

    events = list(agent.run_turn("go"))
    failed = next(e for e in events if isinstance(e, ev.ToolFailed))

    assert failed.error == "Malformed tool arguments."
    assert isinstance(events[-1], ev.TurnFinished)

    # The model still receives a tool message, so the turn can continue.
    tool_message = agent.conversation.messages[3]
    assert tool_message.role == "tool"
    assert "error" in json.loads(tool_message.content)


def test_unauthorized_tool_is_refused_without_execution(config):
    gateway = FakeGateway()
    transport = FakeTransport(
        [
            tool_call_deltas("shell", {"command": "id"}),
            text_deltas("I cannot run commands."),
        ]
    )
    agent = build_agent(config, transport, gateway)

    events = list(agent.run_turn("run id"))
    failed = next(e for e in events if isinstance(e, ev.ToolFailed))

    assert "not an available tool" in failed.error
    assert gateway.searches == []
    assert gateway.reads == []

    payload = json.loads(agent.conversation.messages[3].content)
    assert payload["authorized_tools"] == ["knowledge_read", "knowledge_search"]


def test_knowledge_gateway_failure_is_survivable(config):
    gateway = FakeGateway(error=GrimoireUnavailable("Unable to reach Grimoire"))
    transport = FakeTransport(
        [
            tool_call_deltas("knowledge_search", {"query": "ssrf"}),
            text_deltas("The knowledge base is down; answering from memory."),
        ]
    )
    agent = build_agent(config, transport, gateway)

    events = list(agent.run_turn("search"))
    failed = next(e for e in events if isinstance(e, ev.ToolFailed))

    assert "Unable to reach Grimoire" in failed.error
    assert isinstance(events[-1], ev.TurnFinished)


def test_transport_failure_rolls_the_turn_back(config):
    transport = FakeTransport([TransportError("Unable to reach llama-server.", "boom")])
    agent = build_agent(config, transport)

    events = list(agent.run_turn("hello"))
    error = events[-1]

    assert isinstance(error, ev.AgentError)
    assert error.kind == "transport"
    assert error.detail == "boom"

    # The user message is rolled back so a retry starts clean.
    assert [m.role for m in agent.conversation.messages] == ["system"]


def test_reasoning_content_is_never_emitted_as_text(config):
    transport = FakeTransport(
        [
            [
                StreamDelta(reasoning="the user wants X, I should..."),
                StreamDelta(content="Answer."),
                StreamDelta(finish_reason="stop"),
            ]
        ]
    )
    agent = build_agent(config, transport)

    events = list(agent.run_turn("hi"))
    tokens = "".join(e.text for e in events if isinstance(e, ev.AssistantToken))

    assert tokens == "Answer."
    assert any(isinstance(e, ev.AssistantThinking) for e in events)
    assert all("the user wants" not in str(event) for event in events)
    assert "the user wants" not in (agent.conversation.messages[-1].content or "")


def test_cancellation_keeps_partial_text(config):
    def cancel_at_third(index, cancellation):
        if index == 2 and cancellation is not None:
            cancellation.cancel()

    transport = FakeTransport([text_deltas("0123456789" * 4, chunk=10)])
    transport.on_delta = cancel_at_third
    agent = build_agent(config, transport)

    events = list(agent.run_turn("write a lot"))
    cancelled = events[-1]

    assert isinstance(cancelled, ev.TurnCancelled)
    assert cancelled.partial_text

    last = agent.conversation.messages[-1]
    assert last.role == "assistant"
    assert last.interrupted is True


def test_abandoned_turn_leaves_no_dangling_tool_call(config):
    transport = FakeTransport(
        [tool_call_deltas("knowledge_search", {"query": "ssrf"})]
    )
    agent = build_agent(config, transport)

    turn = agent.run_turn("go")

    for event in turn:
        if isinstance(event, ev.ToolStarted):
            break

    turn.close()

    for message in agent.conversation.messages:
        if message.role == "assistant":
            assert message.tool_calls == ()


def test_usage_is_recorded_for_the_context_meter(config):
    transport = FakeTransport(
        [
            [
                StreamDelta(content="Hi."),
                StreamDelta(
                    finish_reason="stop",
                    usage={"prompt_tokens": 1234, "completion_tokens": 56},
                ),
            ]
        ]
    )
    agent = build_agent(config, transport)

    events = list(agent.run_turn("hello"))

    assert events[-1].prompt_tokens == 1234
    assert agent.conversation.last_prompt_tokens == 1234
    assert agent.context_stats().last_prompt_tokens == 1234


def test_clear_and_reset_restore_the_system_prompt(config):
    transport = FakeTransport([text_deltas("hello")])
    agent = build_agent(config, transport)

    list(agent.run_turn("hi"))
    assert len(agent.conversation) == 3

    agent.clear()
    assert [m.role for m in agent.conversation.messages] == ["system"]
    assert agent.conversation.messages[0].content == agent.system_prompt

    agent.reset()
    assert agent.turns == 0


@pytest.mark.parametrize("rounds", [2, 3])
def test_multiple_tool_rounds(config, rounds):
    config.agent.max_tool_rounds = 4
    script = [
        tool_call_deltas("knowledge_search", {"query": f"q{index}"}, f"call_{index}")
        for index in range(rounds)
    ]
    script.append(text_deltas("Final answer."))

    agent = build_agent(config, FakeTransport(script))
    events = list(agent.run_turn("dig deep"))

    assert events[-1].tool_calls == rounds
    assert events[-1].rounds == rounds + 1


def test_tool_results_shrink_as_the_context_fills(config):
    """
    Each read is bounded by the room actually left in the window.

    The window is deliberately small here: with a roomy context the
    configured read_chars ceiling binds first and the budget never shows.
    """
    config.model.context_tokens = 4096
    config.model.max_output_tokens = 1024
    config.agent.read_chars = 6000

    gateway = FakeGateway(document="z" * 60_000)
    transport = FakeTransport(
        [
            tool_call_deltas("knowledge_read", {"source": "s", "path": "a.md"}, "c1"),
            tool_call_deltas("knowledge_read", {"source": "s", "path": "b.md"}, "c2"),
            text_deltas("Done."),
        ]
    )
    agent = build_agent(config, transport, gateway)

    events = list(agent.run_turn("read both"))
    sizes = [e.result_chars for e in events if isinstance(e, ev.ToolFinished)]

    assert len(sizes) == 2
    # The second read has less room than the first, and neither is unbounded.
    assert sizes[1] < sizes[0]
    assert isinstance(events[-1], ev.TurnFinished)


def test_the_budget_never_goes_negative(config):
    config.model.context_tokens = 512
    config.model.max_output_tokens = 256

    agent = build_agent(config, FakeTransport([]))
    for _ in range(20):
        agent.conversation.add_user("x" * 4000)

    assert agent._context_budget_chars() == 0

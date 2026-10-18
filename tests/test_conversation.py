"""Conversation state, wire format and context accounting."""

from __future__ import annotations

from manhattan.agent.conversation import Conversation, Message, ToolCall

import pytest


def test_system_prompt_is_pinned():
    conversation = Conversation("system rules")

    conversation.add_user("hello")
    conversation.add_assistant("hi")
    conversation.clear()

    assert [m.role for m in conversation.messages] == ["system"]
    assert conversation.messages[0].content == "system rules"
    assert conversation.visible_messages() == ()


def test_reset_can_replace_the_system_prompt():
    conversation = Conversation("old")
    conversation.add_user("hello")

    conversation.reset("new")

    assert conversation.system_prompt == "new"
    assert conversation.messages[0].content == "new"


def test_wire_format_matches_the_openai_shape():
    conversation = Conversation("sys")
    conversation.add_user("find ssrf")

    call = ToolCall(id="c1", name="knowledge_search", arguments='{"query": "ssrf"}')
    conversation.add_assistant(None, tool_calls=[call])
    conversation.add_tool_result(call, '{"results": []}')

    wire = conversation.wire()

    assert wire[0] == {"role": "system", "content": "sys"}
    assert wire[2]["tool_calls"][0]["function"]["name"] == "knowledge_search"
    assert wire[2]["tool_calls"][0]["type"] == "function"
    assert wire[2]["content"] == ""
    assert wire[3]["tool_call_id"] == "c1"
    assert wire[3]["role"] == "tool"


def test_parsed_arguments_rejects_non_objects():
    assert ToolCall("c", "n", '{"a": 1}').parsed_arguments() == {"a": 1}
    assert ToolCall("c", "n", "").parsed_arguments() == {}

    with pytest.raises(ValueError):
        ToolCall("c", "n", "[1, 2]").parsed_arguments()

    with pytest.raises(ValueError):
        ToolCall("c", "n", "{oops").parsed_arguments()


def test_rollback_discards_everything_after_the_mark():
    conversation = Conversation("sys")
    mark = conversation.checkpoint()

    conversation.add_user("one")
    conversation.add_assistant("two")
    conversation.rollback(mark)

    assert [m.role for m in conversation.messages] == ["system"]


def test_dangling_tool_calls_are_dropped():
    conversation = Conversation("sys")
    conversation.add_user("go")

    call = ToolCall(id="c1", name="knowledge_search", arguments="{}")
    conversation.add_assistant("Searching now.", tool_calls=[call])

    removed = conversation.drop_dangling_tool_calls()

    assert removed == 1
    assert [m.role for m in conversation.messages] == ["system", "user", "assistant"]

    # Text the operator already saw is kept; the unanswered call is not.
    survivor = conversation.messages[-1]
    assert survivor.content == "Searching now."
    assert survivor.tool_calls == ()
    assert survivor.interrupted is True


def test_partially_answered_tool_calls_keep_the_answered_half():
    conversation = Conversation("sys")
    first = ToolCall(id="c1", name="knowledge_search", arguments="{}")
    second = ToolCall(id="c2", name="knowledge_read", arguments="{}")

    conversation.add_assistant(None, tool_calls=[first, second])
    conversation.add_tool_result(first, "{}")

    conversation.drop_dangling_tool_calls()
    assistant = conversation.messages[1]

    assert [call.id for call in assistant.tool_calls] == ["c1"]


def test_answered_tool_calls_are_untouched():
    conversation = Conversation("sys")
    call = ToolCall(id="c1", name="knowledge_search", arguments="{}")
    conversation.add_assistant(None, tool_calls=[call])
    conversation.add_tool_result(call, "{}")

    assert conversation.drop_dangling_tool_calls() == 0
    assert len(conversation.messages) == 3


def test_context_stats_breaks_usage_down_by_role():
    conversation = Conversation("s" * 380)
    conversation.add_user("u" * 380)
    call = ToolCall(id="c1", name="knowledge_search", arguments="{}")
    conversation.add_assistant(None, tool_calls=[call])
    conversation.add_tool_result(call, "t" * 3800)

    stats = conversation.stats(limit=8192, reserved_output=2048)

    assert stats.messages == 4
    assert stats.user_messages == 1
    assert stats.tool_messages == 1
    assert stats.system_tokens >= 100
    assert stats.tool_tokens >= 1000
    assert stats.largest_tool_result == 3800
    assert stats.usable == 8192 - 2048
    assert 0 < stats.percent < 100


def test_server_usage_overrides_the_estimate():
    conversation = Conversation("sys")
    conversation.add_user("hi")

    stats = conversation.stats(limit=1000, reserved_output=0)
    estimated = stats.ratio

    conversation.last_prompt_tokens = 500
    measured = conversation.stats(limit=1000, reserved_output=0)

    assert measured.ratio == 0.5
    assert measured.ratio != estimated


def test_ratio_is_clamped_to_one():
    conversation = Conversation("sys")
    conversation.last_prompt_tokens = 99_999

    assert conversation.stats(limit=1000, reserved_output=0).ratio == 1.0


def test_transcript_is_json_safe():
    conversation = Conversation("sys")
    conversation.add_user("hello")
    call = ToolCall(id="c1", name="knowledge_read", arguments='{"source": "x"}')
    conversation.add_assistant("reading", tool_calls=[call])
    conversation.add_tool_result(call, "{}")

    entries = conversation.transcript()

    assert entries[0]["role"] == "system"
    assert entries[2]["tool_calls"][0]["name"] == "knowledge_read"
    assert entries[3]["tool_call_id"] == "c1"


def test_message_token_estimate_includes_overhead():
    empty = Message(role="user", content="")
    assert empty.estimated_tokens > 0

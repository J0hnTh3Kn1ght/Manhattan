"""Renderer behaviour: feed events, inspect the captured console output."""

from __future__ import annotations

from io import StringIO

from pytest import fixture
from rich.console import Console

from manhattan.agent.events import AgentError, AgentNotice, AssistantFinished, AssistantStarted, AssistantThinking, AssistantToken, ToolFailed, ToolFinished, ToolStarted, TurnCancelled, TurnFinished, TurnStarted
from manhattan.cli.render import MANHATTAN_THEME, ConsoleRenderer



@fixture
def renderer(config):
    console = Console(file=StringIO(), width=88, theme=MANHATTAN_THEME, no_color=True, highlight=False)
    return ConsoleRenderer(config, console=console)



def output(renderer) -> str:
    return renderer.console.file.getvalue()



def drive(renderer, events) -> str:
    for event in events:
        renderer.handle(event)

    return output(renderer)



def test_streamed_text_is_rendered_once(renderer):
    text = drive(
        renderer,
        [
            TurnStarted(prompt="hi"),
            AssistantStarted(round_index=0),
            AssistantToken(text="Hello "),
            AssistantToken(text="world.\n\n"),
            AssistantFinished(text="Hello world."),
            TurnFinished(text="Hello world.", rounds=1, tool_calls=0, elapsed=0.1),
        ],
    )

    assert "Manhattan" in text
    assert text.count("Hello world.") == 1



def test_markdown_structure_survives_streaming(renderer):
    chunks = ["## Heading\n\nSome **bold** text.\n\n", "```python\nx = 1\n```\n\n", "- one\n- two\n"]

    events = [TurnStarted(prompt="x"), AssistantStarted(round_index=0)]
    events += [AssistantToken(text=chunk) for chunk in chunks]
    events += [AssistantFinished(text="".join(chunks))]

    text = drive(renderer, events)

    assert "Heading" in text
    assert "x = 1" in text
    assert "one" in text and "two" in text



def test_code_block_whitespace_is_preserved(renderer):
    body = "```python\ndef f():\n    return 1\n```\n\n"

    drive(renderer, [TurnStarted(prompt="x"), AssistantStarted(round_index=0), AssistantToken(text=body), AssistantFinished(text=body)])

    assert "    return 1" in output(renderer)



def test_non_streaming_response_still_renders(renderer):
    text = drive(renderer, [TurnStarted(prompt="x"), AssistantStarted(round_index=0), AssistantFinished(text="Whole answer at once.")])

    assert "Whole answer at once." in text
    assert "Manhattan" in text



def test_non_streaming_response_keeps_every_paragraph(renderer):
    text = drive(renderer, [TurnStarted(prompt="x"), AssistantStarted(round_index=0), AssistantFinished(text="First.\n\nSecond.\n\nThird.")])

    assert "First." in text
    assert "Second." in text
    assert "Third." in text



def test_tool_calls_are_shown_readably(renderer):
    text = drive(
        renderer,
        [
            TurnStarted(prompt="x"),
            AssistantStarted(round_index=0),
            ToolStarted(
                call_id="c1",
                name="knowledge_search",
                title="knowledge_search",
                details=("SSRF localhost bypass",),
                arguments={"query": "SSRF localhost bypass"},
            ),
            ToolFinished(
                call_id="c1",
                name="knowledge_search",
                summary="5 results",
                details=("patts / SSRF/README.md",),
                duration_ms=12.0,
                result_chars=900,
                raw='{"results": []}',
            ),
        ],
    )

    assert "knowledge_search" in text
    assert "SSRF localhost bypass" in text
    assert "5 results" in text
    assert '{"results": []}' not in text



def test_debug_mode_reveals_raw_tool_data(config, renderer):
    config.debug = True

    text = drive(
        renderer,
        [
            ToolStarted(call_id="c1", name="knowledge_search", title="knowledge_search", arguments={"query": "x"}),
            ToolFinished(call_id="c1", name="knowledge_search", summary="1 result", duration_ms=8.0, result_chars=42, raw='{"results": [1]}'),
        ],
    )

    assert "args:" in text
    assert "raw:" in text
    assert "ms" in text



def test_tool_details_can_be_switched_off(config, renderer):
    config.ui.tool_details = False

    text = drive(renderer, [ToolStarted(call_id="c1", name="knowledge_search", title="knowledge_search", details=("secret query",))])

    assert "knowledge_search" in text
    assert "secret query" not in text



def test_tool_failure_is_visible(renderer):
    text = drive(renderer, [ToolFailed(call_id="c1", name="knowledge_search", error="The knowledge base is unavailable.")])

    assert "unavailable" in text



def test_transport_errors_include_a_hint(renderer):
    text = drive(renderer, [AgentError(message="Unable to reach llama-server.", kind="transport", detail="Connection refused")])

    assert "Unable to reach llama-server." in text
    assert "ai-start" in text
    assert "Connection refused" not in text



def test_debug_mode_shows_error_detail(config, renderer):
    config.debug = True

    text = drive(renderer, [AgentError(message="Unable to reach llama-server.", kind="transport", detail="Connection refused")])

    assert "Connection refused" in text



def test_reasoning_activity_never_prints_reasoning(renderer):
    text = drive(
        renderer,
        [
            TurnStarted(prompt="x"),
            AssistantStarted(round_index=0),
            AssistantThinking(chars=420),
            AssistantToken(text="Answer.\n\n"),
            AssistantFinished(text="Answer."),
        ],
    )

    assert "Answer." in text
    assert "420" not in text



def test_interruption_keeps_partial_text(renderer):
    text = drive(
        renderer,
        [
            TurnStarted(prompt="x"),
            AssistantStarted(round_index=0),
            AssistantToken(text="Partial answer"),
            TurnCancelled(partial_text="Partial answer"),
        ],
    )

    assert "Partial answer" in text
    assert "Interrupted" in text



def test_turn_summary_is_debug_only(config, renderer):
    events = [TurnFinished(text="done", rounds=2, tool_calls=1, elapsed=3.25, prompt_tokens=100, completion_tokens=20)]

    assert "3.2s" not in drive(renderer, events)

    config.debug = True
    assert "3.2s" in drive(renderer, events)



def test_plain_text_mode_skips_markdown(config, renderer):
    config.ui.markdown = False
    body = "# Not a heading\n\n"

    text = drive(renderer, [AssistantStarted(round_index=0), AssistantToken(text=body), AssistantFinished(text=body)])

    assert "# Not a heading" in text



def test_notices_are_shown(renderer):
    text = drive(renderer, [AgentNotice(message="Tool budget reached")])

    assert "Tool budget reached" in text



def test_unknown_events_are_ignored(renderer):
    class Mystery:
        pass

    renderer.handle(Mystery())  # must not raise

    assert output(renderer) == ""



def test_live_region_is_emptied_before_committed_text_is_printed(config):
    """Rich redraws the live region after every print; a stale tail would show twice."""
    console = Console(file=StringIO(), width=88, theme=MANHATTAN_THEME, no_color=True, highlight=False)
    renderer = ConsoleRenderer(config, console=console)

    calls: list[str] = []
    renderer._blank_live = lambda: calls.append("blank")  # type: ignore[method-assign]
    renderer._emit_block = lambda block: calls.append(f"emit:{block}")  # type: ignore[method-assign]
    renderer._update_tail = lambda: calls.append("tail")  # type: ignore[method-assign]

    renderer.handle(AssistantStarted(round_index=0))
    renderer.handle(AssistantToken(text="First block.\n\nsecond"))

    assert calls.index("blank") < calls.index("emit:First block.")
    assert calls[-1] == "tail"



def test_nothing_is_blanked_when_no_block_is_ready(config):
    console = Console(file=StringIO(), width=88, no_color=True)
    renderer = ConsoleRenderer(config, console=console)

    calls: list[str] = []
    renderer._blank_live = lambda: calls.append("blank")  # type: ignore[method-assign]

    renderer.handle(AssistantStarted(round_index=0))
    renderer.handle(AssistantToken(text="still going"))

    assert calls.count("blank") == 1

"""Incremental Markdown block splitting."""

from __future__ import annotations

from manhattan.cli.markdown import MarkdownStream


def feed_all(text: str, chunk: int = 3) -> tuple[list[str], MarkdownStream]:
    stream = MarkdownStream()
    blocks: list[str] = []

    for index in range(0, len(text), chunk):
        blocks.extend(stream.feed(text[index : index + chunk]))

    return blocks, stream


def test_nothing_commits_before_a_boundary():
    stream = MarkdownStream()

    assert stream.feed("A partial sentence") == []
    assert stream.tail() == "A partial sentence"


def test_paragraphs_commit_at_blank_lines():
    blocks, stream = feed_all("First para.\n\nSecond para.\n\nThird")

    assert blocks == ["First para.", "Second para."]
    assert stream.tail() == "Third"

    assert stream.flush() == ["Third"]


def test_code_fence_commits_only_when_closed():
    text = "Intro.\n\n```python\nx = 1\n\ny = 2\n```\nAfter.\n"
    blocks, stream = feed_all(text)

    assert blocks[0] == "Intro."
    # The blank line inside the fence must not split the block.
    assert blocks[1] == "```python\nx = 1\n\ny = 2\n```"
    assert stream.flush() == ["After."]


def test_unterminated_fence_is_held_until_flush():
    stream = MarkdownStream()
    blocks = stream.feed("```sh\nid\n")

    assert blocks == []
    assert stream.flush() == ["```sh\nid"]


def test_tilde_fences_are_supported():
    blocks, _ = feed_all("~~~\ncode\n~~~\ntrailing\n\n")

    assert blocks[0] == "~~~\ncode\n~~~"


def test_list_items_stay_in_one_block():
    blocks, stream = feed_all("- one\n- two\n- three\n\nnext")

    assert blocks == ["- one\n- two\n- three"]


def test_leading_blank_lines_are_discarded():
    blocks, stream = feed_all("\n\n\nHeading\n\nbody")

    assert blocks == ["Heading"]


def test_tail_is_truncated_for_display_only():
    stream = MarkdownStream()
    stream.feed("\n".join(f"line {index}" for index in range(20)))

    assert stream.tail(3).count("\n") == 2
    assert stream.tail(3).endswith("line 19")
    # The full text survives into the committed block.
    assert stream.flush()[0].startswith("line 0")


def test_flush_is_idempotent_and_resets():
    stream = MarkdownStream()
    stream.feed("text")

    assert stream.flush() == ["text"]
    assert stream.flush() == []
    assert stream.empty


def test_whitespace_only_input_produces_no_blocks():
    stream = MarkdownStream()
    stream.feed("   \n\n  \n")

    assert stream.flush() == []


def test_reset_clears_pending_text():
    stream = MarkdownStream()
    stream.feed("partial")
    stream.reset()

    assert stream.empty
    assert stream.flush() == []

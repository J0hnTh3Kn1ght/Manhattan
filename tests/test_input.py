"""Input policy: multiline continuation, normalization and completion."""

from __future__ import annotations

import pytest
from prompt_toolkit.document import Document

from manhattan.cli.commands import build_registry
from manhattan.cli.input import CommandCompleter, InputSession, wants_more_input


@pytest.mark.parametrize(
    "text",
    [
        "explain ssrf",
        "/help",
        "line one\nline two",
        "",
        "   ",
    ],
)
def test_enter_sends_ordinary_input(text):
    assert wants_more_input(text) is False


def test_trailing_backslash_continues_the_line():
    assert wants_more_input("first line \\") is True
    assert wants_more_input("first line \\\n") is True


def test_open_code_fence_keeps_the_prompt_open():
    assert wants_more_input("```python\nx = 1") is True
    assert wants_more_input("```python\nx = 1\n```") is False
    assert wants_more_input("~~~\ncode") is True


def test_pasted_code_block_is_not_sent_early():
    pasted = "review this:\n\n```sh\ncurl http://127.0.0.1\n"
    assert wants_more_input(pasted) is True


def test_backslash_continuations_are_joined():
    assert InputSession._normalize("first \\\nsecond") == "first second"
    assert InputSession._normalize("a \\\nb \\\nc") == "a b c"


def test_normalize_preserves_intentional_newlines():
    assert InputSession._normalize("line one\nline two") == "line one\nline two"


def test_normalize_trims_surrounding_whitespace():
    assert InputSession._normalize("  hello  \n") == "hello"


# -- completion ---------------------------------------------------------


def completions(text: str) -> list[str]:
    completer = CommandCompleter(build_registry())
    document = Document(text, len(text))

    return [c.text for c in completer.get_completions(document, None)]


def test_command_names_complete():
    assert completions("/hel") == ["/help"]
    assert "/knowledge" in completions("/k")


def test_arguments_complete_after_the_command():
    assert completions("/config ") == ["set", "get", "save"]
    assert completions("/config s") == ["set", "save"]


def test_completion_replaces_only_the_current_word():
    completer = CommandCompleter(build_registry())
    text = "/config se"
    document = Document(text, len(text))

    first = next(completer.get_completions(document, None))

    assert first.text == "set"
    assert first.start_position == -2


def test_plain_prose_is_not_completed():
    assert completions("how does ssrf work") == []


def test_only_the_first_line_can_be_a_command():
    assert completions("some text\n/hel") == []

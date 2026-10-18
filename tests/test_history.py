"""Input history and opt-in session persistence."""

from __future__ import annotations

import json
import stat

from prompt_toolkit.history import FileHistory, InMemoryHistory

from manhattan.agent.conversation import Conversation, ToolCall
from manhattan.cli.history import SessionStore, create_input_history


def test_input_history_is_memory_only_by_default(config):
    history = create_input_history(config.history)

    assert isinstance(history, InMemoryHistory)


def test_input_history_is_persisted_only_when_enabled(config, tmp_path):
    config.history.state_dir = tmp_path
    config.history.persist_input = True

    history = create_input_history(config.history)

    assert isinstance(history, FileHistory)
    assert config.history.input_history_file.exists()

    mode = stat.S_IMODE(config.history.input_history_file.stat().st_mode)
    assert mode == 0o600


def test_unwritable_state_directory_falls_back_to_memory(config, tmp_path):
    blocker = tmp_path / "state"
    blocker.write_text("not a directory", encoding="utf-8")

    config.history.state_dir = blocker
    config.history.persist_input = True

    assert isinstance(create_input_history(config.history), InMemoryHistory)


def test_sessions_are_not_written_when_disabled(config, tmp_path):
    config.history.state_dir = tmp_path
    conversation = Conversation("sys")
    conversation.add_user("secret question")

    store = SessionStore(config.history)

    assert store.save(conversation) is None
    assert not config.history.session_dir.exists()


def test_enabled_sessions_are_written_locally_and_privately(config, tmp_path):
    config.history.state_dir = tmp_path
    config.history.persist_session = True

    conversation = Conversation("sys")
    conversation.add_user("question")
    call = ToolCall(id="c1", name="knowledge_search", arguments='{"query": "q"}')
    conversation.add_assistant("answer", tool_calls=[call])
    conversation.add_tool_result(call, "{}")

    record = SessionStore(config.history).save(conversation)

    assert record is not None
    assert record.messages == 3
    assert stat.S_IMODE(record.path.stat().st_mode) == 0o600

    payload = json.loads(record.path.read_text(encoding="utf-8"))
    assert payload["messages"][1]["content"] == "question"
    assert payload["messages"][2]["tool_calls"][0]["name"] == "knowledge_search"


def test_empty_conversations_are_not_written(config, tmp_path):
    config.history.state_dir = tmp_path
    config.history.persist_session = True

    assert SessionStore(config.history).save(Conversation("sys")) is None


def test_transcripts_are_never_briefly_world_readable(config, tmp_path, monkeypatch):
    """
    The file must be created 0600, not chmod'd afterwards.

    Writing first left the conversation readable by other local users for
    the duration of the write, and permanently if the chmod failed.
    """
    config.history.state_dir = tmp_path
    config.history.persist_session = True

    conversation = Conversation("sys")
    conversation.add_user("sensitive question")

    modes: list[int] = []
    real_write = __import__("pathlib").Path.write_text

    def spy(self, *args, **kwargs):
        # Capture the mode the file already has at the moment of writing.
        modes.append(stat.S_IMODE(self.stat().st_mode))
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(__import__("pathlib").Path, "write_text", spy)

    SessionStore(config.history).save(conversation)

    assert modes == [0o600]

"""
Two unrelated kinds of history, kept apart on purpose.

* **Input history** -- the lines the operator typed at the prompt, used for
  arrow-key recall. Terminal state.
* **Session history** -- the structured model conversation. Agent state,
  owned by :class:`manhattan.agent.Conversation`; this module only persists a
  snapshot of it.

Both are off by default. Prompts and transcripts are conversation content,
and Manhattan does not write them to disk unless explicitly configured. When
enabled, files are local, created with owner-only permissions, and never
leave the machine.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit.history import FileHistory, History, InMemoryHistory

from ..agent.conversation import Conversation
from ..config import HistoryConfig

DIR_MODE = 0o700
FILE_MODE = 0o600


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)

    try:
        path.chmod(DIR_MODE)
    except OSError:
        pass


def _ensure_private_file(path: Path) -> None:
    _ensure_private_dir(path.parent)

    if not path.exists():
        # Create with the right mode from the start rather than fixing it up
        # after prompt_toolkit has already written a line.
        descriptor = os.open(path, os.O_CREAT | os.O_WRONLY, FILE_MODE)
        os.close(descriptor)

    try:
        path.chmod(FILE_MODE)
    except OSError:
        pass


def create_input_history(config: HistoryConfig) -> History:
    """Build the prompt history backend implied by the configuration."""
    if not config.persist_input:
        return InMemoryHistory()

    try:
        _ensure_private_file(config.input_history_file)
        return FileHistory(str(config.input_history_file))
    except OSError:
        # A read-only or missing state directory must not stop the CLI.
        return InMemoryHistory()


@dataclass
class SessionRecord:
    """A saved conversation snapshot."""

    path: Path
    messages: int
    created: float


class SessionStore:
    """Opt-in local transcript persistence."""

    def __init__(self, config: HistoryConfig) -> None:
        self.config = config
        self.session_id = time.strftime("%Y%m%d-%H%M%S")

    @property
    def enabled(self) -> bool:
        return self.config.persist_session

    @property
    def path(self) -> Path:
        return self.config.session_dir / f"{self.session_id}.json"

    def save(self, conversation: Conversation) -> SessionRecord | None:
        """
        Write the conversation snapshot. Returns ``None`` when disabled.

        Raises ``OSError`` only for genuinely unexpected filesystem failures;
        the caller reports those as a normal CLI error.
        """
        if not self.enabled:
            return None

        messages = conversation.visible_messages()

        if not messages:
            return None

        _ensure_private_dir(self.config.session_dir)

        payload = {
            "session": self.session_id,
            "created": time.time(),
            "messages": conversation.transcript(),
        }

        target = self.path

        # Create with the right mode *before* writing. Writing first and
        # fixing the mode afterwards leaves the transcript world-readable
        # for the duration of the write, and permanently so if the chmod
        # fails.
        _ensure_private_file(target)
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        return SessionRecord(
            path=target,
            messages=len(messages),
            created=payload["created"],
        )

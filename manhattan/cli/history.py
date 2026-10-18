"""Input history (prompt recall) and session transcripts.

Both are off by default. When enabled, files are local and owner-only.
"""

from __future__ import annotations

from json import dumps
from os import close, O_CREAT, O_WRONLY, open as os_open
from time import strftime, time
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
        # Created with the right mode before prompt_toolkit writes a line.
        descriptor = os_open(path, O_CREAT | O_WRONLY, FILE_MODE)
        close(descriptor)

    try:
        path.chmod(FILE_MODE)
    except OSError:
        pass



def create_input_history(config: HistoryConfig) -> History:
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
    path: Path
    messages: int
    created: float





class SessionStore:
    def __init__(self, config: HistoryConfig) -> None:
        self.config = config
        self.session_id = strftime("%Y%m%d-%H%M%S")

    @property
    def enabled(self) -> bool:
        return self.config.persist_session

    @property
    def path(self) -> Path:
        return self.config.session_dir / f"{self.session_id}.json"

    def save(self, conversation: Conversation) -> SessionRecord | None:
        """Write the conversation snapshot; ``None`` when disabled or empty."""
        if not self.enabled:
            return None

        messages = conversation.visible_messages()

        if not messages:
            return None

        _ensure_private_dir(self.config.session_dir)

        payload = {"session": self.session_id, "created": time(), "messages": conversation.transcript()}

        target = self.path

        # Owner-only from creation, so the transcript is never world-readable.
        _ensure_private_file(target)
        target.write_text(dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        return SessionRecord(path=target, messages=len(messages), created=payload["created"])

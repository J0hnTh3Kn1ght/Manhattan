"""Input history (prompt recall) and session transcripts.

Both are off by default. When enabled, files are local and owner-only.
"""

from __future__ import annotations

from json import dumps, loads
from os import close, O_CREAT, O_WRONLY, open as os_open
from time import strftime, time
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit.history import FileHistory, History, InMemoryHistory

from ..agent.conversation import Conversation
from ..config import HistoryConfig



def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)

    try:
        path.chmod(0o700)
    except OSError:
        pass



def _ensure_private_file(path: Path) -> None:
    _ensure_private_dir(path.parent)

    if not path.exists():
        # Created with the right mode before prompt_toolkit writes a line.
        descriptor = os_open(path, O_CREAT | O_WRONLY, 0o600)
        close(descriptor)

    try:
        path.chmod(0o600)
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





class SessionStore:
    def __init__(self, config: HistoryConfig) -> None:
        self.config = config
        self.session_id = strftime("%Y%m%d-%H%M%S")

    @property
    def path(self) -> Path:
        return self.config.session_dir / f"{self.session_id}.json"

    def saved_sessions(self) -> list[Path]:
        """Session files already on disk, oldest first. Names are timestamped."""
        directory = self.config.session_dir

        if not directory.exists():
            return []

        return sorted(directory.glob("*.json"))

    @staticmethod
    def read_messages(path: Path) -> list:
        """Transcript entries stored in a session file. Raises OSError/ValueError when it cannot be read or parsed."""
        data = loads(path.read_text(encoding="utf-8"))

        return data.get("messages", []) if isinstance(data, dict) else []

    def save(self, conversation: Conversation) -> SessionRecord | None:
        """Write the conversation snapshot. ``None`` when disabled or empty."""
        if not self.config.persist_session:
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

        return SessionRecord(path=target, messages=len(messages))

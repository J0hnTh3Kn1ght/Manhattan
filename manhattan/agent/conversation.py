"""
Conversation state and context accounting.

This is the *model* conversation: an ordered list of structured messages that
serialize to the OpenAI-compatible wire format llama-server expects. It has
nothing to do with the terminal's input history -- see
``manhattan.cli.history`` for that.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Literal

Role = Literal["system", "user", "assistant", "tool"]

# Rough token estimate. GLM-class tokenizers land near 3.6-4.0 characters per
# token for mixed English/code. The estimate is only used for the context
# meter; llama-server's reported usage replaces it whenever available.
CHARS_PER_TOKEN = 3.8

# Per-message framing overhead (role markers, delimiters).
MESSAGE_TOKEN_OVERHEAD = 4


def estimate_tokens(text: str | None) -> int:
    if not text:
        return 0

    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


@dataclass(frozen=True)
class ToolCall:
    """A tool call requested by the model."""

    id: str
    name: str
    arguments: str  # raw JSON text as emitted by the model

    def parsed_arguments(self) -> dict[str, Any]:
        """
        Parse the argument JSON.

        Raises ``ValueError`` for malformed or non-object arguments so the
        caller can report a tool failure instead of crashing the turn.
        """
        raw = self.arguments.strip() or "{}"

        try:
            data = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Tool arguments are not valid JSON.") from exc

        if not isinstance(data, dict):
            raise ValueError("Tool arguments must be a JSON object.")

        return data

    def to_wire(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class Message:
    """A single conversation message."""

    role: Role
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None
    created: float = field(default_factory=time.time)
    #: Set when a turn was interrupted mid-generation.
    interrupted: bool = False

    @property
    def estimated_tokens(self) -> int:
        total = MESSAGE_TOKEN_OVERHEAD + estimate_tokens(self.content)

        for call in self.tool_calls:
            total += estimate_tokens(call.name) + estimate_tokens(call.arguments)

        return total

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role}

        # llama-server accepts a null content on assistant tool-call turns,
        # but an empty string is the safer interoperable choice.
        payload["content"] = self.content if self.content is not None else ""

        if self.tool_calls:
            payload["tool_calls"] = [call.to_wire() for call in self.tool_calls]

        if self.tool_call_id is not None:
            payload["tool_call_id"] = self.tool_call_id

        if self.name is not None:
            payload["name"] = self.name

        return payload


@dataclass(frozen=True)
class ContextStats:
    """A snapshot of context usage, surfaced by ``/context``."""

    messages: int
    user_messages: int
    assistant_messages: int
    tool_messages: int
    system_tokens: int
    conversation_tokens: int
    tool_tokens: int
    estimated_tokens: int
    limit: int
    reserved_output: int
    last_prompt_tokens: int | None
    largest_tool_result: int

    @property
    def usable(self) -> int:
        return max(1, self.limit - self.reserved_output)

    @property
    def ratio(self) -> float:
        """Fraction of the usable window consumed (server usage preferred)."""
        tokens = (
            self.last_prompt_tokens
            if self.last_prompt_tokens is not None
            else self.estimated_tokens
        )
        return min(1.0, tokens / self.usable)

    @property
    def percent(self) -> int:
        return int(round(self.ratio * 100))


class Conversation:
    """
    Ordered model conversation with a pinned system message.

    ``checkpoint``/``rollback`` exist so a failed or cancelled turn cannot
    leave the conversation in a state the server would reject -- most
    importantly an assistant tool-call message with no matching tool result.
    """

    def __init__(self, system_prompt: str) -> None:
        self._system_prompt = system_prompt
        self._messages: list[Message] = [Message(role="system", content=system_prompt)]
        self.last_prompt_tokens: int | None = None
        self.last_completion_tokens: int | None = None

    # -- access --------------------------------------------------------

    def __len__(self) -> int:
        return len(self._messages)

    def __iter__(self) -> Iterator[Message]:
        return iter(self._messages)

    @property
    def messages(self) -> tuple[Message, ...]:
        return tuple(self._messages)

    @property
    def system_prompt(self) -> str:
        return self._system_prompt

    def visible_messages(self) -> tuple[Message, ...]:
        """Messages excluding the pinned system prompt."""
        return tuple(m for m in self._messages if m.role != "system")

    def wire(self) -> list[dict[str, Any]]:
        return [message.to_wire() for message in self._messages]

    # -- mutation ------------------------------------------------------

    def add_user(self, content: str) -> Message:
        message = Message(role="user", content=content)
        self._messages.append(message)
        return message

    def add_assistant(
        self,
        content: str | None,
        *,
        tool_calls: Iterable[ToolCall] = (),
        interrupted: bool = False,
    ) -> Message:
        message = Message(
            role="assistant",
            content=content,
            tool_calls=tuple(tool_calls),
            interrupted=interrupted,
        )
        self._messages.append(message)
        return message

    def add_tool_result(self, call: ToolCall, content: str) -> Message:
        message = Message(
            role="tool",
            content=content,
            tool_call_id=call.id,
            name=call.name,
        )
        self._messages.append(message)
        return message

    def clear(self) -> None:
        """Drop the conversation, keeping the current system prompt."""
        self._messages = [Message(role="system", content=self._system_prompt)]
        self.last_prompt_tokens = None
        self.last_completion_tokens = None

    def reset(self, system_prompt: str | None = None) -> None:
        """Restore the initial state, optionally replacing the system prompt."""
        if system_prompt is not None:
            self._system_prompt = system_prompt

        self.clear()

    # -- transactional turn support ------------------------------------

    def checkpoint(self) -> int:
        return len(self._messages)

    def rollback(self, mark: int) -> None:
        """Discard every message added after ``mark``."""
        if 0 <= mark < len(self._messages):
            del self._messages[mark:]

    def drop_dangling_tool_calls(self) -> int:
        """
        Remove assistant tool-call messages whose results are missing.

        An interrupted turn can leave a tool call unanswered; sending that
        back to the model produces a protocol error. Returns the number of
        messages removed.
        """
        answered = {
            message.tool_call_id
            for message in self._messages
            if message.role == "tool" and message.tool_call_id
        }

        keep: list[Message] = []
        removed = 0

        for message in self._messages:
            if message.role == "assistant" and message.tool_calls:
                unanswered = [
                    call for call in message.tool_calls if call.id not in answered
                ]

                if unanswered:
                    if len(unanswered) == len(message.tool_calls):
                        # Nothing in this message was answered: drop it, but
                        # keep any text the model had already produced.
                        if message.content and message.content.strip():
                            keep.append(
                                Message(
                                    role="assistant",
                                    content=message.content,
                                    created=message.created,
                                    interrupted=True,
                                )
                            )
                        removed += 1
                        continue

                    message = Message(
                        role="assistant",
                        content=message.content,
                        tool_calls=tuple(
                            call
                            for call in message.tool_calls
                            if call.id in answered
                        ),
                        created=message.created,
                        interrupted=True,
                    )
                    removed += 1

            keep.append(message)

        self._messages = keep
        return removed

    # -- accounting ----------------------------------------------------

    def stats(self, *, limit: int, reserved_output: int = 0) -> ContextStats:
        system_tokens = 0
        conversation_tokens = 0
        tool_tokens = 0
        counts = {"user": 0, "assistant": 0, "tool": 0}
        largest_tool_result = 0

        for message in self._messages:
            tokens = message.estimated_tokens

            if message.role == "system":
                system_tokens += tokens
                continue

            counts[message.role] = counts.get(message.role, 0) + 1

            if message.role == "tool":
                tool_tokens += tokens
                largest_tool_result = max(
                    largest_tool_result, len(message.content or "")
                )
            else:
                conversation_tokens += tokens

        return ContextStats(
            messages=len(self._messages),
            user_messages=counts["user"],
            assistant_messages=counts["assistant"],
            tool_messages=counts["tool"],
            system_tokens=system_tokens,
            conversation_tokens=conversation_tokens,
            tool_tokens=tool_tokens,
            estimated_tokens=system_tokens + conversation_tokens + tool_tokens,
            limit=limit,
            reserved_output=reserved_output,
            last_prompt_tokens=self.last_prompt_tokens,
            largest_tool_result=largest_tool_result,
        )

    def transcript(self) -> list[dict[str, Any]]:
        """A JSON-safe transcript, used by opt-in session persistence."""
        entries: list[dict[str, Any]] = []

        for message in self._messages:
            entry: dict[str, Any] = {
                "role": message.role,
                "content": message.content,
                "created": message.created,
            }

            if message.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                    for call in message.tool_calls
                ]

            if message.tool_call_id:
                entry["tool_call_id"] = message.tool_call_id

            if message.interrupted:
                entry["interrupted"] = True

            entries.append(entry)

        return entries

"""The model conversation and context accounting.

Messages serialize to the OpenAI-compatible wire format llama-server expects.
The terminal's input history lives in ``manhattan.cli.history``.
"""

from __future__ import annotations

from json import JSONDecodeError, loads
from math import ceil
from time import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Literal

Role = Literal["system", "user", "assistant", "tool"]



def estimate_tokens(text: str | None, chars_per_token: float) -> int:
    """Rough count for the context meter; server-reported usage replaces it once known."""
    if not text:
        return 0

    return max(1, ceil(len(text) / chars_per_token))





@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text as emitted by the model

    def parsed_arguments(self) -> dict[str, Any]:
        """Parse the argument JSON, raising ``ValueError`` unless it is an object."""
        raw = self.arguments.strip() or "{}"

        try:
            data = loads(raw)
        except (TypeError, JSONDecodeError) as exc:
            raise ValueError("Tool arguments are not valid JSON.") from exc

        if not isinstance(data, dict):
            raise ValueError("Tool arguments must be a JSON object.")

        return data

    def to_wire(self) -> dict[str, Any]:
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.arguments}}





@dataclass
class Message:
    role: Role
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None
    created: float = field(default_factory=time)
    interrupted: bool = False
    #: A tool result trimmed to free context: the model is sent a stub, the transcript keeps the text.
    elided: bool = False
    #: Thinking that led to a tool call. Sent back so the model keeps its plan
    #: across rounds, as its chat template expects; never shown or saved.
    reasoning: str | None = None

    @property
    def sent_content(self) -> str | None:
        if self.elided:
            return '{"elided": "Removed to free context. Call the tool again if you still need it."}'

        return self.content

    def estimated_tokens(self, chars_per_token: float) -> int:
        # The chat template wraps every message in role and separator tokens.
        total = 4 + estimate_tokens(self.sent_content, chars_per_token) + estimate_tokens(self.reasoning, chars_per_token)

        for call in self.tool_calls:
            total += estimate_tokens(call.name, chars_per_token) + estimate_tokens(call.arguments, chars_per_token)

        return total

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role}

        # An empty string interoperates better than null on tool-call turns.
        payload["content"] = self.sent_content if self.sent_content is not None else ""

        if self.tool_calls:
            payload["tool_calls"] = [call.to_wire() for call in self.tool_calls]

        if self.reasoning:
            payload["reasoning_content"] = self.reasoning

        if self.tool_call_id is not None:
            payload["tool_call_id"] = self.tool_call_id

        if self.name is not None:
            payload["name"] = self.name

        return payload





@dataclass(frozen=True)
class ContextStats:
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
    #: Estimated size of the messages added since the server last counted.
    unmeasured_tokens: int = 0

    @property
    def usable(self) -> int:
        return max(1, self.limit - self.reserved_output)

    @property
    def used_tokens(self) -> int:
        """The server's last count plus what was added since, else the estimate."""
        if self.last_prompt_tokens is None:
            return self.estimated_tokens

        return self.last_prompt_tokens + self.unmeasured_tokens

    @property
    def ratio(self) -> float:
        """Fraction of the usable window consumed, preferring server-reported usage."""
        return min(1.0, self.used_tokens / self.usable)

    @property
    def percent(self) -> int:
        return int(round(self.ratio * 100))





class Conversation:
    """Ordered model conversation with a pinned system message.

    ``checkpoint``/``rollback`` keep a failed or cancelled turn from leaving a
    state the server rejects, such as a tool call with no result.
    """

    def __init__(self, system_prompt: str) -> None:
        self._system_prompt = system_prompt
        self._messages: list[Message] = [Message(role="system", content=system_prompt)]
        self.last_prompt_tokens: int | None = None
        # How many messages that count covered; None when it was set directly.
        self._measured: int | None = None

    # access

    def __len__(self) -> int:
        return len(self._messages)

    def __iter__(self) -> Iterator[Message]:
        return iter(self._messages)

    @property
    def messages(self) -> tuple[Message, ...]:
        return tuple(self._messages)

    def visible_messages(self) -> tuple[Message, ...]:
        return tuple(m for m in self._messages if m.role != "system")

    def wire(self) -> list[dict[str, Any]]:
        return [message.to_wire() for message in self._messages]

    # mutation

    def add_user(self, content: str) -> Message:
        message = Message(role="user", content=content)
        self._messages.append(message)
        return message

    def add_assistant(self, content: str | None, *, tool_calls: Iterable[ToolCall] = (), interrupted: bool = False, reasoning: str | None = None) -> Message:
        message = Message(role="assistant", content=content, tool_calls=tuple(tool_calls), interrupted=interrupted, reasoning=reasoning)
        self._messages.append(message)
        return message

    def add_tool_result(self, call: ToolCall, content: str) -> Message:
        message = Message(role="tool", content=content, tool_call_id=call.id, name=call.name)
        self._messages.append(message)
        return message

    def clear(self, system_prompt: str | None = None) -> None:
        """Keep only the system message, replaced by ``system_prompt`` when given."""
        if system_prompt is not None:
            self._system_prompt = system_prompt

        self._messages = [Message(role="system", content=self._system_prompt)]
        self.last_prompt_tokens = None
        self._measured = None

    def restore(self, messages: Iterable[Message]) -> int:
        """Replace the conversation with loaded messages, keeping the pinned system prompt; returns the restored count."""
        restored = list(messages)
        self._messages = [Message(role="system", content=self._system_prompt), *restored]
        self.last_prompt_tokens = None
        self._measured = None
        return len(restored)

    def elide_oldest_tool_result(self, before: int) -> bool:
        """Trim the oldest tool result among the first ``before`` messages; False when none is left.

        The server's last count no longer describes what will be sent, so the
        estimate stands in until the next request is measured.
        """
        for message in self._messages[:before]:
            if message.role == "tool" and not message.elided:
                message.elided = True
                self.last_prompt_tokens = None
                self._measured = None
                return True

        return False

    def drop_reasoning(self, before: int) -> int:
        """Forget the thinking kept among the first ``before`` messages; returns how many lost it.

        Only the turn that produced it needs the plan. Like eliding, this changes
        what will be sent, so the estimate stands in until the next measurement.
        """
        dropped = 0

        for message in self._messages[:before]:
            if message.reasoning:
                message.reasoning = None
                dropped += 1

        if dropped:
            self.last_prompt_tokens = None
            self._measured = None

        return dropped

    def record_prompt_tokens(self, tokens: int) -> None:
        """The server's count for the conversation as it stands now, before the reply."""
        self.last_prompt_tokens = tokens
        self._measured = len(self._messages)

    # transactional turn support

    def checkpoint(self) -> int:
        return len(self._messages)

    def rollback(self, mark: int) -> None:
        if 0 <= mark < len(self._messages):
            del self._messages[mark:]

    def last_user_content(self) -> str | None:
        """The text of the most recent user message, for /retry."""
        for message in reversed(self._messages):
            if message.role == "user":
                return message.content

        return None

    def drop_last_exchange(self) -> bool:
        """Remove the most recent user message and everything after it; False when there is none."""
        for index in range(len(self._messages) - 1, -1, -1):
            if self._messages[index].role == "user":
                del self._messages[index:]
                self.last_prompt_tokens = None
                self._measured = None
                return True

        return False

    def drop_dangling_tool_calls(self) -> int:
        """Remove assistant tool calls whose results are missing; returns how many."""
        answered = {message.tool_call_id for message in self._messages if message.role == "tool" and message.tool_call_id}

        keep: list[Message] = []
        removed = 0

        for message in self._messages:
            if message.role == "assistant" and message.tool_calls:
                unanswered = [call for call in message.tool_calls if call.id not in answered]

                if unanswered:
                    if len(unanswered) == len(message.tool_calls):
                        # Nothing was answered: drop the calls, keep any text already produced.
                        if message.content and message.content.strip():
                            keep.append(Message(role="assistant", content=message.content, created=message.created, interrupted=True))
                        removed += 1
                        continue

                    message = Message(
                        role="assistant",
                        content=message.content,
                        tool_calls=tuple(call for call in message.tool_calls if call.id in answered),
                        created=message.created,
                        interrupted=True,
                    )
                    removed += 1

            keep.append(message)

        self._messages = keep
        return removed

    # accounting

    def stats(self, *, limit: int, chars_per_token: float, reserved_output: int = 0) -> ContextStats:
        system_tokens = 0
        conversation_tokens = 0
        tool_tokens = 0
        counts = {"user": 0, "assistant": 0, "tool": 0}
        largest_tool_result = 0
        unmeasured_tokens = 0

        for index, message in enumerate(self._messages):
            tokens = message.estimated_tokens(chars_per_token)

            if self._measured is not None and index >= self._measured:
                unmeasured_tokens += tokens

            if message.role == "system":
                system_tokens += tokens
                continue

            counts[message.role] = counts.get(message.role, 0) + 1

            if message.role == "tool":
                tool_tokens += tokens
                largest_tool_result = max(largest_tool_result, len(message.sent_content or ""))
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
            unmeasured_tokens=unmeasured_tokens,
        )

    def transcript(self) -> list[dict[str, Any]]:
        """A JSON-safe transcript for opt-in session persistence."""
        entries: list[dict[str, Any]] = []

        for message in self._messages:
            entry: dict[str, Any] = {"role": message.role, "content": message.content, "created": message.created}

            if message.tool_calls:
                entry["tool_calls"] = [{"id": call.id, "name": call.name, "arguments": call.arguments} for call in message.tool_calls]

            if message.tool_call_id:
                entry["tool_call_id"] = message.tool_call_id

            if message.interrupted:
                entry["interrupted"] = True

            entries.append(entry)

        return entries




def messages_from_transcript(entries: Iterable[dict[str, Any]]) -> list[Message]:
    """Rebuild messages from a saved transcript; entries that are malformed or carry an unknown role are skipped.

    The inverse of ``Conversation.transcript``. Reasoning and tool names are not
    persisted, so they come back empty; a loaded turn keeps its text and call ids.
    """
    messages: list[Message] = []

    for entry in entries:
        if not isinstance(entry, dict) or entry.get("role") not in ("user", "assistant", "tool"):
            continue

        calls = [
            ToolCall(id=call["id"], name=call["name"], arguments=call.get("arguments", ""))
            for call in entry.get("tool_calls") or ()
            if isinstance(call, dict) and "id" in call and "name" in call
        ]

        created = entry.get("created")

        messages.append(
            Message(
                role=entry["role"],
                content=entry.get("content"),
                tool_calls=tuple(calls),
                tool_call_id=entry.get("tool_call_id"),
                created=created if isinstance(created, (int, float)) else time(),
                interrupted=bool(entry.get("interrupted", False)),
            )
        )

    return messages

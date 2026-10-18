"""The Manhattan agent loop.

    user input -> model -> tool calls? -> execute, append, repeat -> answer

A generator of :mod:`manhattan.agent.events`. A turn is transactional: if it
fails or is cancelled, the conversation stays in a state the server accepts.
"""

from __future__ import annotations

from json import dumps
from time import perf_counter
from dataclasses import dataclass
from typing import Any, Generator, Iterator

from ..config import Config
from .cancellation import Cancellation
from .conversation import CHARS_PER_TOKEN, ContextStats, Conversation, ToolCall
from .errors import ManhattanError, TransportError, TurnCancelled
from .events import (
    AgentError,
    AgentEvent,
    AgentNotice,
    AssistantFinished,
    AssistantStarted,
    AssistantThinking,
    AssistantToken,
    ToolFailed,
    ToolFinished,
    ToolStarted,
)
from .events import TurnCancelled as TurnCancelledEvent
from .events import TurnFinished, TurnStarted
from .model import ChatTransport, ServerInfo, ToolCallAssembler
from .prompts import FINAL_ROUND_INSTRUCTION, SYSTEM_PROMPT
from .tools import ToolDispatcher, unauthorized_tool_result


#: Room kept for the JSON framing, the tool-call message and estimate error.
TOOL_RESULT_HEADROOM_TOKENS = 512

#: How GLM opens a tool call. Without tools in the request, llama-server
#: does not parse it and it would arrive as answer text.
TOOL_CALL_MARKER = "<tool_call>"





class ToolCallTextGuard:
    """Withholds tool-call markup the model writes as plain text.

    Text streams out except a tail that could still start the marker; from the
    marker on, everything is dropped.
    """

    def __init__(self, marker: str = TOOL_CALL_MARKER) -> None:
        self.marker = marker
        self.tripped = False
        self._held = ""

    def feed(self, text: str) -> str:
        if self.tripped:
            return ""

        buffer = self._held + text
        index = buffer.find(self.marker)

        if index >= 0:
            self.tripped = True
            self._held = ""
            return buffer[:index]

        keep = 0

        for size in range(min(len(buffer), len(self.marker) - 1), 0, -1):
            if self.marker.startswith(buffer[-size:]):
                keep = size
                break

        self._held = buffer[len(buffer) - keep :]
        return buffer[: len(buffer) - keep]

    def flush(self) -> str:
        held, self._held = self._held, ""
        return "" if self.tripped else held





@dataclass
class RoundResult:
    text: str
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None





class Agent:
    def __init__(self, config: Config, transport: ChatTransport, tools: ToolDispatcher, *, system_prompt: str = SYSTEM_PROMPT, conversation: Conversation | None = None) -> None:
        self.config = config
        self.transport = transport
        self.tools = tools
        self.system_prompt = system_prompt
        self.conversation = conversation or Conversation(system_prompt)
        self.cancellation = Cancellation()
        self.turns = 0

        # Kept outside the round so an interrupted generation can be recorded.
        self._partial: list[str] = []

    # -- session control -------------------------------------------------

    def clear(self) -> None:
        self.conversation.clear()
        self.turns = 0

    def reset(self) -> None:
        self.conversation.reset(self.system_prompt)
        self.turns = 0

    def cancel(self) -> None:
        self.cancellation.cancel()

    def _context_budget_chars(self) -> int:
        """Characters a tool result may add before the context window overflows.

        llama-server rejects the whole request once the prompt is too long, so each
        result is bounded by the room actually left.
        """
        stats = self.context_stats()

        used = stats.last_prompt_tokens if stats.last_prompt_tokens is not None else stats.estimated_tokens

        remaining_tokens = stats.usable - used - TOOL_RESULT_HEADROOM_TOKENS

        return max(0, int(remaining_tokens * CHARS_PER_TOKEN))

    def context_stats(self) -> ContextStats:
        return self.conversation.stats(limit=self.config.model.context_tokens, reserved_output=self.config.model.max_output_tokens)

    def server_info(self) -> ServerInfo:
        return self.transport.server_info()

    # -- the turn --------------------------------------------------------

    def run_turn(self, prompt: str) -> Iterator[AgentEvent]:
        """Run one user turn, yielding events.

        The caller may stop consuming at any point; ``finally`` keeps the
        conversation consistent either way.
        """
        prompt = prompt.strip()

        if not prompt:
            return

        self.cancellation.reset()
        self._partial = []

        workspace = getattr(self.tools, "workspace", None)

        if workspace is not None:
            workspace.begin_turn()

        checkpoint = self.conversation.checkpoint()
        started = perf_counter()
        settled = False

        self.conversation.add_user(prompt)
        yield TurnStarted(prompt=prompt)

        try:
            yield from self._drive(started)
            settled = True
        except TurnCancelled:
            partial = "".join(self._partial).strip()

            if partial:
                self.conversation.add_assistant(partial, interrupted=True)

            settled = True
            yield TurnCancelledEvent(partial_text=partial)
        except ManhattanError as exc:
            # The user message is rolled back too, so a retry starts clean.
            self.conversation.rollback(checkpoint)
            written = workspace.turn_writes if workspace is not None else []

            if written:
                # Files already written outlive the rollback; keep a record of them.
                self.conversation.add_user(prompt)
                self.conversation.add_assistant(
                    f"(This turn failed before finishing: {exc.message} These files were already saved: {', '.join(written)}.)", interrupted=True
                )

            settled = True
            yield AgentError(message=exc.message, kind=exc.kind, detail=exc.detail)
        finally:
            if not settled:
                self.cancellation.cancel()

            self.conversation.drop_dangling_tool_calls()
            self.cancellation.reset()

    def _drive(self, started: float) -> Iterator[AgentEvent]:
        specs = self.tools.specs()
        max_rounds = max(0, self.config.agent.max_tool_rounds)
        tool_calls_made = 0
        prompt_tokens: int | None = None
        completion_tokens: int | None = None

        # The final round never offers tools, which bounds the loop.
        for round_index in range(max_rounds + 1):
            allow_tools = bool(specs) and round_index < max_rounds

            yield AssistantStarted(round_index=round_index)

            result = yield from self._stream_round(specs, allow_tools=allow_tools)

            prompt_tokens = result.prompt_tokens or prompt_tokens
            completion_tokens = result.completion_tokens or completion_tokens

            if result.prompt_tokens:
                self.conversation.last_prompt_tokens = result.prompt_tokens

            if result.completion_tokens:
                self.conversation.last_completion_tokens = result.completion_tokens

            if not result.tool_calls:
                self.conversation.add_assistant(result.text)
                yield AssistantFinished(text=result.text, finish_reason=result.finish_reason, round_index=round_index)
                self.turns += 1

                yield TurnFinished(
                    text=result.text,
                    rounds=round_index + 1,
                    tool_calls=tool_calls_made,
                    elapsed=perf_counter() - started,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
                return

            if result.text:
                # Preamble before a tool call has already been rendered.
                yield AssistantFinished(text=result.text, finish_reason=result.finish_reason, round_index=round_index)

            self.conversation.add_assistant(result.text or None, tool_calls=result.tool_calls)

            for call in result.tool_calls:
                self.cancellation.raise_if_cancelled()
                tool_calls_made += 1
                yield from self._run_tool(call)

            if round_index + 1 == max_rounds:
                yield AgentNotice("Tool budget reached; answering with what has been gathered.")

        # Unreachable: the final round has no tools and always returns above.
        raise TransportError("The model kept requesting tools after they were disabled.")

    def _stream_round(self, specs: list[dict[str, Any]], *, allow_tools: bool) -> Generator[AgentEvent, None, RoundResult]:
        assembler = ToolCallAssembler()
        self._partial = []
        reasoning_chars = 0
        finish_reason: str | None = None
        prompt_tokens: int | None = None
        completion_tokens: int | None = None

        messages = self.conversation.wire()
        # Tools exist but this round runs without them.
        tools_withheld = bool(specs) and not allow_tools
        guard = ToolCallTextGuard() if tools_withheld else None

        if tools_withheld:
            messages.append({"role": "system", "content": FINAL_ROUND_INSTRUCTION})

        stream = self.transport.stream_chat(messages, specs if allow_tools else None, cancellation=self.cancellation, allow_tools=allow_tools)

        for delta in stream:
            self.cancellation.raise_if_cancelled()

            if delta.reasoning:
                reasoning_chars += len(delta.reasoning)
                yield AssistantThinking(chars=reasoning_chars)

            content = guard.feed(delta.content) if guard else delta.content

            if content:
                self._partial.append(content)
                yield AssistantToken(text=content)

            if delta.tool_call_deltas:
                assembler.feed(delta.tool_call_deltas)

            if delta.finish_reason:
                finish_reason = delta.finish_reason

            if delta.usage:
                value = delta.usage.get("prompt_tokens")
                prompt_tokens = value if isinstance(value, int) else prompt_tokens

                value = delta.usage.get("completion_tokens")
                completion_tokens = value if isinstance(value, int) else completion_tokens

        if guard is not None:
            tail = guard.flush()

            if tail:
                self._partial.append(tail)
                yield AssistantToken(text=tail)

            if guard.tripped:
                yield AgentNotice("The model tried to call a tool after tools were switched off; that call was not run.")

        return RoundResult(
            text="".join(self._partial).strip(),
            tool_calls=assembler.build() if allow_tools else (),
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    def _run_tool(self, call: ToolCall) -> Iterator[AgentEvent]:
        # Checked against this session's tools: a disabled tool is refused too.
        if call.name not in self.tools.names:
            # An invented capability is reported to the model; the turn continues.
            yield ToolStarted(call_id=call.id, name=call.name, title=call.name)
            self.conversation.add_tool_result(call, unauthorized_tool_result(call.name, self.tools.names))
            yield ToolFailed(call_id=call.id, name=call.name, error=f"{call.name} is not an available tool.")
            return

        try:
            arguments = call.parsed_arguments()
        except ValueError as exc:
            presentation = self.tools.describe_call(call.name, {})
            yield ToolStarted(call_id=call.id, name=call.name, title=presentation.title, details=presentation.details)
            self.conversation.add_tool_result(call, dumps({"error": str(exc)}, ensure_ascii=False))
            yield ToolFailed(call_id=call.id, name=call.name, error="Malformed tool arguments.", detail=call.arguments[:400])
            return

        presentation = self.tools.describe_call(call.name, arguments)
        yield ToolStarted(call_id=call.id, name=call.name, title=presentation.title, details=presentation.details, arguments=arguments)

        outcome = self.tools.invoke(call, arguments, self._context_budget_chars())
        self.conversation.add_tool_result(call, outcome.content)

        if outcome.ok:
            yield ToolFinished(
                call_id=call.id,
                name=call.name,
                summary=outcome.presentation.title,
                details=outcome.presentation.details,
                duration_ms=outcome.duration_ms,
                result_chars=outcome.result_chars,
                raw=outcome.content,
            )
        else:
            yield ToolFailed(call_id=call.id, name=call.name, error=outcome.error or "Tool failed.", duration_ms=outcome.duration_ms, detail=outcome.detail)

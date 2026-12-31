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
from .conversation import ContextStats, Conversation, ToolCall
from .errors import ContextOverflow, ManhattanError, TurnCancelled
from .events import (
    AgentError,
    AgentEvent,
    AgentNotice,
    AssistantFinished,
    AssistantReading,
    AssistantStarted,
    AssistantThinking,
    AssistantToken,
    AssistantWriting,
    ToolFailed,
    ToolFinished,
    ToolStarted,
)
from .events import TurnCancelled as TurnCancelledEvent
from .events import TurnFinished, TurnStarted
from .model import LlamaServerClient, ServerInfo, ToolCallAssembler
from .prompts import FINAL_ROUND_INSTRUCTION, build_system_prompt
from .tools import ToolRegistry, unauthorized_tool_result





class ToolCallTextGuard:
    """Withholds tool-call markup the model writes as plain text.

    With ``tool_choice`` set to none, llama-server does not parse the marker
    (``<tool_call>`` for GLM and Qwen) and it would arrive as answer text.
    Text streams out except a tail that could still start the marker. From the
    marker on, everything is dropped.
    """

    def __init__(self, marker: str) -> None:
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
    reasoning: str | None = None





class Agent:
    def __init__(self, config: Config, transport: LlamaServerClient, tools: ToolRegistry) -> None:
        self.config = config
        self.transport = transport
        self.tools = tools
        self.conversation = Conversation(build_system_prompt(tools.names, tools.knowledge_sources()))
        self.cancellation = Cancellation()
        self.turns = 0
        # The window llama-server reports; model.context_tokens stands in until it does.
        self.server_context: int | None = None
        # Prompt tokens the server has already read, so reading them again can be told from reading new text.
        self.read_tokens = 0
        # Where the running turn's messages begin. Earlier ones may be trimmed for room.
        self._turn_start = 0

        # Text of the running generation, recorded when it is interrupted.
        self._partial: list[str] = []

    def clear(self) -> None:
        # /reset may change the tools offered, and knowledge-index the folders.
        self.conversation.clear(build_system_prompt(self.tools.names, self.tools.knowledge_sources()))
        self.turns = 0
        self.read_tokens = 0

    def cancel(self) -> None:
        self.cancellation.cancel()

    def _context_budget_chars(self) -> int:
        """Characters a tool result may add: an eighth of the window, or the room left when that is less."""
        stats = self.context_stats()

        # Room for the JSON framing, the tool-call message and estimate error.
        remaining_tokens = stats.usable - stats.used_tokens - 512

        return max(0, int(min(remaining_tokens, stats.limit / 8) * self.config.model.chars_per_token))

    def _make_room(self) -> int:
        """Past agent.context_warn_ratio, free earlier turns' room: their reasoning, then their tool results, oldest first.

        The questions, the answers and everything in this turn stay.
        """
        stats = self.context_stats()

        if stats.ratio < self.config.agent.context_warn_ratio:
            return 0

        scale = max(1.0, stats.used_tokens / stats.estimated_tokens)
        self.conversation.drop_reasoning(before=self._turn_start)
        target = self.config.agent.context_warn_ratio * 0.7 / scale
        trimmed = 0

        while self.context_stats().ratio >= target and self.conversation.elide_oldest_tool_result(before=self._turn_start):
            trimmed += 1

        return trimmed

    def context_stats(self) -> ContextStats:
        model = self.config.model
        window = self.server_context or model.context_tokens
        return self.conversation.stats(limit=window, chars_per_token=model.chars_per_token, reserved_output=min(model.max_output_tokens, window // 4))

    def server_info(self) -> ServerInfo:
        """Probe llama-server, remembering the context window it reports."""
        info = self.transport.server_info()

        if info.context_tokens:
            self.server_context = info.context_tokens

        return info

    def run_turn(self, prompt: str) -> Iterator[AgentEvent]:
        """Run one user turn, yielding events.

        The caller may stop consuming at any point: ``finally`` keeps the
        conversation consistent.
        """
        prompt = prompt.strip()

        if not prompt:
            return

        self.cancellation.reset()
        self._partial = []

        workspace = self.tools.workspace

        if workspace is not None:
            workspace.begin_turn()

        checkpoint = self._turn_start = self.conversation.checkpoint()
        started = perf_counter()
        settled = False

        self.conversation.add_user(prompt)
        yield TurnStarted()

        try:
            # Asked once per session. A ContextOverflow clears it.
            if self.server_context is None:
                self.server_info()

            yield from self._drive(started)
            settled = True
        except TurnCancelled:
            partial = "".join(self._partial).strip()

            if partial:
                self.conversation.add_assistant(partial, interrupted=True)

            settled = True
            yield TurnCancelledEvent()
        except ManhattanError as exc:
            # The next turn asks the server for its window again.
            if isinstance(exc, ContextOverflow):
                self.server_context = None

            # The user message goes too, so a retry starts clean.
            self.conversation.rollback(checkpoint)
            written = workspace.turn_writes if workspace is not None else []

            if written:
                # Files already saved outlive the rollback, so the conversation keeps a record of them.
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
        answers: dict[tuple[str, str], str] = {}
        repeats = 0

        # The final round never offers tools, which bounds the loop.
        for round_index in range(max_rounds + 1):
            allow_tools = bool(specs) and round_index < max_rounds and repeats < 2

            yield AssistantStarted(round_index=round_index)

            result = yield from self._stream_round(specs, allow_tools=allow_tools)

            prompt_tokens = result.prompt_tokens or prompt_tokens
            completion_tokens = result.completion_tokens or completion_tokens

            if result.prompt_tokens:
                self.read_tokens = result.prompt_tokens
                self.conversation.record_prompt_tokens(result.prompt_tokens)

            if not result.tool_calls:
                self.conversation.add_assistant(result.text)
                yield AssistantFinished(text=result.text)
                self.turns += 1

                if result.finish_reason == "length":
                    yield AgentNotice('The output limit was reached, so the answer is incomplete. Send "continue" to go on.')

                yield TurnFinished(
                    rounds=round_index + 1,
                    tool_calls=tool_calls_made,
                    elapsed=perf_counter() - started,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
                return

            if result.text:
                yield AssistantFinished(text=result.text)

            calls = [(call.name, call.arguments) for call in result.tool_calls]
            repeats = repeats + 1 if all(key in answers for key in calls) else 0

            # One round with nothing new gets the answers it already had. A second in a row means the model is stuck.
            if repeats == 2:
                if result.text:
                    self.conversation.add_assistant(result.text)

                continue

            self.conversation.add_assistant(result.text or None, tool_calls=result.tool_calls, reasoning=result.reasoning)
            self._partial = []

            for key, call in zip(calls, result.tool_calls):
                self.cancellation.raise_if_cancelled()

                if key in answers and len(answers[key]) <= max(1000, self._context_budget_chars()):
                    self.conversation.add_tool_result(call, answers[key])
                    continue

                if call.name in ("workspace_write", "workspace_edit"):
                    answers.clear()

                tool_calls_made += 1
                yield from self._run_tool(call, cut_off=result.finish_reason == "length")
                answer = self.conversation.messages[-1].content or ""

                if '"saved": true' not in answer and "changed while the diff was under review" not in answer:
                    answers[key] = answer

            if round_index + 1 == max_rounds:
                yield AgentNotice("Tool budget reached; answering with what has been gathered.")

    def _stream_round(self, specs: list[dict[str, Any]], *, allow_tools: bool) -> Generator[AgentEvent, None, RoundResult]:
        assembler = ToolCallAssembler()
        self._partial = []
        reasoning: list[str] = []
        finish_reason: str | None = None
        prompt_tokens: int | None = None
        completion_tokens: int | None = None

        trimmed = self._make_room()

        if trimmed:
            yield AgentNotice(f"Trimmed {trimmed} older tool result{'' if trimmed == 1 else 's'} to free context; /history keeps the full text.")

        if allow_tools and self._context_budget_chars() == 0:
            allow_tools = False
            yield AgentNotice("The context is full; answering with what has been gathered.")

        messages = self.conversation.wire()
        tools_withheld = bool(specs) and not allow_tools
        guard = ToolCallTextGuard(self.config.model.tool_call_marker) if tools_withheld else None

        if tools_withheld:
            messages.append({"role": "system", "content": FINAL_ROUND_INSTRUCTION})

        max_tokens = self.context_stats().reserved_output
        # Withheld tools are still described: they sit at the top of the prompt, and removing them discards its cache.
        stream = self.transport.stream_chat(messages, specs, cancellation=self.cancellation, allow_tools=allow_tools, max_tokens=max_tokens)

        for delta in stream:
            self.cancellation.raise_if_cancelled()

            if delta.prompt_percent is not None and min(self.read_tokens, delta.prompt_total) - delta.prompt_cached > 1000:
                yield AssistantReading(percent=delta.prompt_percent)

            if delta.reasoning:
                reasoning.append(delta.reasoning)
                yield AssistantThinking()

            content = guard.feed(delta.content) if guard else delta.content

            if content:
                self._partial.append(content)
                yield AssistantToken(text=content)

            if delta.tool_call_deltas:
                assembler.feed(delta.tool_call_deltas)
                chars, active = assembler.progress()

                if chars:
                    yield AssistantWriting(chars=chars, tool=active)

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

        text = "".join(self._partial).strip()

        if guard is not None and guard.tripped:
            if text:
                yield AgentNotice("The model tried to call a tool after tools were switched off; that call was not run.")
            else:
                yield AgentNotice('The model tried to call a tool instead of answering. Send "continue" for more tool rounds; what it gathered stays in the conversation.')

        return RoundResult(
            text=text,
            tool_calls=assembler.build() if allow_tools else (),
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning="".join(reasoning).strip() or None,
        )

    def _run_tool(self, call: ToolCall, *, cut_off: bool = False) -> Iterator[AgentEvent]:
        # Covers invented tools and the ones this session has off.
        if call.name not in self.tools.names:
            yield ToolStarted(name=call.name, title=call.name)
            self.conversation.add_tool_result(call, unauthorized_tool_result(call.name, self.tools.names))
            yield ToolFailed(error=f"{call.name} is not an available tool.")
            return

        try:
            arguments = call.parsed_arguments()
        except ValueError as exc:
            presentation = self.tools.describe_call(call.name, {})
            yield ToolStarted(name=call.name, title=presentation.title, details=presentation.details)
            error = "The call reached the output limit and was cut off. Write a smaller file first, then extend it with workspace_edit." if cut_off else str(exc)
            self.conversation.add_tool_result(call, dumps({"error": error}, ensure_ascii=False))
            yield ToolFailed(error="The call reached the output limit." if cut_off else "Malformed tool arguments.", detail=call.arguments[:400])
            return

        presentation = self.tools.describe_call(call.name, arguments)
        yield ToolStarted(name=call.name, title=presentation.title, details=presentation.details, arguments=arguments)

        outcome = self.tools.invoke(call, arguments, self._context_budget_chars())
        self.conversation.add_tool_result(call, outcome.content)

        if outcome.ok:
            yield ToolFinished(
                summary=outcome.presentation.title,
                details=outcome.presentation.details,
                duration_ms=outcome.duration_ms,
                result_chars=outcome.result_chars,
                raw=outcome.content,
            )
        else:
            yield ToolFailed(error=outcome.error or "Tool failed.", detail=outcome.detail)

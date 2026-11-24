"""Run the agent loop: call the model, run tools, consult middleware."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from openinference.semconv.trace import SpanAttributes
from opentelemetry import context as otel_context

from .answer import Answer, parse_answer
from .context_assembler import ContextAssembler
from .event_store import (
    AGENT_MESSAGE,
    INJECTED_MESSAGE,
    TOOL_RESULT,
    USER_MESSAGE,
    RunState,
)
from .llm_service import LLMService
from .middleware import (
    Decision,
    Deny,
    HumanDecision,
    Inject,
    MiddlewareRegistry,
    Pause,
    Replace,
    Stop,
)
from .monitoring import get_tracer
from .providers import ChatResponse, Message, ToolCall, ToolResult
from .skills import SkillRegistry
from .tool_registry import ToolRegistry, ToolSchema

if TYPE_CHECKING:
    from openinference.instrumentation._spans import OpenInferenceSpan

    from src.config import Settings

    from .memory.memory_store import UserMemoryStore
    from .session import Session

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)


class AgentLoopError(Exception):
    """The agent did not finish within its step limit."""


class RunPaused(Exception):
    """A middleware needs a human answer before the run continues."""

    def __init__(
        self, state: RunState, pending: ChatResponse | None, decision: Pause
    ) -> None:
        """Keep what is needed to resume, possibly in another process.

        Args:
            state: The paused run.
            pending: The model reply whose tools have not run, if any.
            decision: The pause, with its question and key.
        """
        super().__init__(decision.question)
        self.state = state
        self.pending = pending
        self.question = decision.question
        self.key = decision.key


class _Halted(Exception):
    """Carry a Stop decision out of the loop. Never escapes run_loop."""

    def __init__(self, reason: str) -> None:
        """Store why the run stopped.

        Args:
            reason: The text returned as the run's answer.
        """
        super().__init__(reason)
        self.reason = reason


class Agent:
    """A model, its tools and its guardrails, shareable across sessions."""

    def __init__(
        self,
        settings: Settings,
        tools: ToolRegistry,
        llm: LLMService,
        instruction: str,
        skills: SkillRegistry | None = None,
        middleware: MiddlewareRegistry | None = None,
        memories: UserMemoryStore | None = None,
        user_id: str = "",
        answer_as_claims: bool = False,
    ) -> None:
        """Set up the agent.

        Args:
            settings: Application settings.
            tools: Tools the model may call.
            llm: The model service.
            instruction: The system instruction.
            skills: Skills the model may load.
            middleware: The guardrail stack.
            memories: The user's memory store.
            user_id: Whose memories to read. Empty disables recall.
            answer_as_claims: Make the model answer as claims with sources,
                and return their joined text.
        """
        self.tools = tools
        self.llm = llm
        self.context = ContextAssembler(settings, instruction)
        self.skills = skills
        self.middleware = middleware or MiddlewareRegistry()
        self.memories = memories
        self.user_id = user_id
        self.max_steps = settings.agent_max_steps
        self.memory_types = settings.memory_injected_types
        self.memory_min_confidence = settings.memory_min_inject_confidence
        self.answer_as_claims = answer_as_claims

    def run_loop(
        self,
        question: str | None = None,
        *,
        session: Session | None = None,
        state: RunState | None = None,
        max_steps: int | None = None,
        files: list[str] | None = None,
        pending: ChatResponse | None = None,
    ) -> str:
        """Run until the model gives a final text answer.

        Args:
            question: The user's question. None when resuming.
            session: Start a new run in this session.
            state: Continue this run. Takes priority over session.
            max_steps: Step limit for this run, instead of the configured one.
            files: Attachments for the question.
            pending: A model reply whose tools still need to run.

        Returns:
            The answer.

        Raises:
            RunPaused: A middleware wants a human. Pass it to resume_run().
            AgentLoopError: The step limit was reached.
        """
        state = state or (
            session.begin_run(question or "")
            if session
            else RunState.begin_run(question or "")
        )
        steps = self.max_steps if max_steps is None else max_steps
        with tracer.start_as_current_span(
            "run_loop", openinference_span_kind="agent"
        ) as span:
            # Never the attachments: base64 on a span is huge.
            span.set_input(question or state.task)
            try:
                return self._drive_loop(state, question, steps, span, files, pending)
            except _Halted as halted:
                return self._finish_run(span, state, halted.reason)

    def resume_run(
        self,
        paused: RunPaused,
        approved: bool,
        note: str = "",
        max_steps: int | None = None,
    ) -> str:
        """Answer a pause and continue the run.

        Args:
            paused: The pause being answered.
            approved: Whether the person approved.
            note: The person's note.
            max_steps: Step limit for this run, instead of the configured one.

        Returns:
            The answer.
        """
        state = paused.state
        state.append_event(
            "on_resume",
            "human_approved" if approved else "human_denied",
            key=paused.key,
            note=note,
        )
        self.middleware.consult_seam(
            "on_resume", state, HumanDecision(approved, paused.key, note)
        )
        return self.run_loop(
            None, state=state, max_steps=max_steps, pending=paused.pending
        )

    def _drive_loop(
        self,
        state: RunState,
        question: str | None,
        max_steps: int,
        span: OpenInferenceSpan,
        files: list[str] | None,
        pending: ChatResponse | None,
    ) -> str:
        """Fire the seams in order. Only this method names the run's seams."""
        if question is not None:
            # Gate first, so a blocked message is never saved.
            # Pass text: input guardrails cannot match a parts list.
            self._apply_gate("on_run_start", state, question)
            state.record_message(
                USER_MESSAGE, self.llm.build_user_message(question, files)
            )

        tool_schemas = self.tools.get_schemas()
        memories = self._recall_memories()

        for step in range(max_steps):
            if pending is not None:
                response, pending = pending, None
            else:
                self._apply_gate("before_model", state)
                # The last step has no tools, so the model must answer.
                last_step = step == max_steps - 1
                if last_step:
                    state.append_event("before_model", "last_step")
                response = self._call_model(
                    state, None if last_step else tool_schemas, memories, span
                )

            if response.tool_calls:
                self._run_tools(state, response)
                continue

            answer = response.text or ""
            state.record_message(AGENT_MESSAGE, Message(role="assistant", text=answer))

            if self._apply_gate("on_model_stop", state, answer):
                continue

            return self._finish_run(span, state, self._read_answer(state, answer))

        raise AgentLoopError(f"Agent did not complete within {max_steps} steps")

    def _apply_gate(self, seam: str, state: RunState, *args: str) -> bool:
        """Fire one whole-run seam and act on its decision.

        Args:
            seam: The seam to fire.
            state: The current run.
            *args: Arguments for the seam.

        Returns:
            True if a message was injected.

        Raises:
            _Halted: The decision was Stop or Deny.
            RunPaused: The decision was Pause.
        """
        decision = self.middleware.consult_seam(seam, state, *args)
        if isinstance(decision, (Stop, Deny)):
            raise _Halted(str(decision))
        if isinstance(decision, Pause):
            raise RunPaused(state, None, decision)
        if isinstance(decision, Inject):
            state.record_message(
                INJECTED_MESSAGE, self.llm.build_user_message(decision.message)
            )
            return True
        return False

    def _call_model(
        self,
        state: RunState,
        tool_schemas: list[ToolSchema] | None,
        memories: str | None,
        span: OpenInferenceSpan,
    ) -> ChatResponse:
        """Make one model call and record its token cost.

        Args:
            state: The current run.
            tool_schemas: Tools the model may call. None offers no tools.
            memories: The user's standing preferences, if any.
            span: The run's span.

        Returns:
            The model's reply.
        """
        # Rebuilt each call so a loaded skill or new summary applies at once.
        response = self.llm.send_chat(
            messages=self.context.build_messages(state),
            system=self.context.build_system_prompt(
                skills=self.skills.get_menu() if self.skills else None,
                skill_docs=self.skills.get_active_docs() if self.skills else None,
                memories=memories,
            ),
            tools=tool_schemas,
            text_format=Answer if self.answer_as_claims else None,
        )

        usage = response.usage
        state.append_event(
            "before_model",
            "model_call",
            tokens=usage.total_tokens if usage else 0,
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
        )

        store, run = state.event_store, state.run_id
        prompt = store.sum_field("model_call", "input_tokens", run)
        completion = store.sum_field("model_call", "output_tokens", run)
        span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_PROMPT, prompt)
        span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_COMPLETION, completion)
        span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_TOTAL, prompt + completion)
        return response

    def _read_answer(self, state: RunState, answer: str) -> str:
        """Return the text the user sees.

        Args:
            state: The current run.
            answer: The model's final message.

        Returns:
            The claims' joined text, or the message as is when it is not claims.
        """
        if not self.answer_as_claims:
            return answer
        parsed = parse_answer(answer)
        if parsed is None:
            state.append_event("run", "answer_unparsed", text=answer)
            return answer
        return parsed.join_text()

    def _recall_memories(self) -> str | None:
        """Return the user's standing preferences, or None if there are none.

        Other memories are read through the search_memory tool.
        """
        if not (self.memories and self.user_id):
            return None
        # A memory failure must not block the answer.
        try:
            rows = self.memories.list_active(
                self.user_id,
                types=self.memory_types,
                min_confidence=self.memory_min_confidence,
            )
        except Exception:
            logger.exception("memory unavailable; answering without it")
            return None
        return "\n".join(f"- {row['content']}" for row in rows) or None

    def _run_tools(self, state: RunState, response: ChatResponse) -> None:
        """Consult on a whole batch of tool calls, then run it.

        Consulting comes first because a pause halfway would leave calls
        without results, and every provider rejects that.

        Args:
            state: The current run.
            response: The model reply with the tool calls.

        Raises:
            RunPaused: A middleware wants a human.
            _Halted: A middleware stopped the run.
        """
        decisions: list[Decision] = []
        for call in response.tool_calls:
            decision = self.middleware.consult_seam("before_tool", state, call)
            if isinstance(decision, Pause):
                raise RunPaused(state, response, decision)
            if isinstance(decision, Stop):
                raise _Halted(str(decision))
            decisions.append(decision)

        state.record_message(
            AGENT_MESSAGE,
            Message(
                role="assistant",
                text=response.text or "",
                tool_calls=response.tool_calls,
            ),
        )
        # Claimed before running, so each tool span can show its ID.
        evidence_ids = [
            state.event_store.claim_evidence_id() for _ in response.tool_calls
        ]
        outputs = self._execute_calls(
            state, response.tool_calls, decisions, evidence_ids
        )

        # Stay on this thread: middleware writes to the log, in call order.
        for call, output, evidence_id in zip(
            response.tool_calls, outputs, evidence_ids
        ):
            output = self.middleware.transform_value(
                "after_tool", state, output, call, evidence_id
            )
            result = ToolResult(call_id=call.id, name=call.name, output=output)
            state.record_message(
                TOOL_RESULT,
                Message(role="tool", text=output, tool_result=result),
                key=call.name,
                call_id=call.id,
                evidence_id=evidence_id,
            )

    def _execute_calls(
        self,
        state: RunState,
        calls: list[ToolCall],
        decisions: list[Decision],
        evidence_ids: list[str],
    ) -> list[str]:
        """Run a batch and return raw outputs in call order.

        Parallel-safe tools share a pool. The rest run here in order.

        Args:
            state: The current run.
            calls: The tool calls.
            decisions: The middleware decision for each call.
            evidence_ids: The evidence ID for each call.

        Returns:
            The raw outputs, in call order.
        """
        pooled = {
            i for i, call in enumerate(calls) if self.tools.is_parallel_safe(call.name)
        }
        if len(pooled) < 2:
            return [
                self._run_call(state, call, decision, evidence_id)
                for call, decision, evidence_id in zip(calls, decisions, evidence_ids)
            ]

        # OTel context is thread-local, so attach it in each worker.
        parent_context = otel_context.get_current()

        def run_pooled(i: int) -> str:
            """Run one call on a pool thread under the parent's trace.

            Args:
                i: The call's index in the batch.

            Returns:
                The raw output.
            """
            token = otel_context.attach(parent_context)
            try:
                return self._run_call(state, calls[i], decisions[i], evidence_ids[i])
            finally:
                otel_context.detach(token)

        outputs: list[str] = [""] * len(calls)
        with ThreadPoolExecutor(
            max_workers=len(pooled), thread_name_prefix="tool"
        ) as pool:
            futures = {pool.submit(run_pooled, i): i for i in pooled}
            for i in range(len(calls)):
                if i not in pooled:
                    outputs[i] = self._run_call(
                        state, calls[i], decisions[i], evidence_ids[i]
                    )
            for future, i in futures.items():
                outputs[i] = future.result()
        return outputs

    def _run_call(
        self, state: RunState, call: ToolCall, decision: Decision, evidence_id: str
    ) -> str:
        """Run one tool call, or report why it was refused.

        Args:
            state: The current run.
            call: The tool call.
            decision: The middleware decision for the call.
            evidence_id: The ID the model will see on the result.

        Returns:
            The raw output, or the refusal.
        """
        with tracer.start_as_current_span(
            call.name, openinference_span_kind="tool"
        ) as span:
            span.set_attribute(SpanAttributes.TOOL_NAME, call.name)
            span.set_attribute(SpanAttributes.TOOL_ID, call.id)
            span.set_attribute("evidence.id", evidence_id)
            span.set_input(json.dumps(call.arguments))

            if isinstance(decision, Deny):
                # Sent as a tool result so the history stays valid.
                output = f"Refused: {decision.reason}"
            else:
                arguments = (
                    decision.arguments
                    if isinstance(decision, Replace)
                    else call.arguments
                )
                output = self.tools.dispatch_call(call.name, arguments, state)

            span.set_output(output)

        return output

    def _finish_run(self, span: OpenInferenceSpan, state: RunState, answer: str) -> str:
        """Fire on_run_end once, stamp the run and return the answer."""
        self.middleware.consult_seam("on_run_end", state, answer)
        state.append_event(
            "run", "run_finished", key=state.run_id, tokens=state.total_tokens
        )
        span.set_output(answer)
        return answer

"""Record memories: chat memories after a run, and facts from skill scripts.

Each chat draft is compared with stored rows before a verb is chosen, because
the extractor never sees those rows.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ..event_store import AGENT_MESSAGE, USER_MESSAGE, Event, RunState
from ..middleware import CONTINUE, Decision, Middleware
from ..models import JsonObject
from ..monitoring import get_tracer
from ..prompts import PromptRegistry
from ..skill_scripts import resolve_output
from .memory_store import UserMemoryStore
from .types import INFERRED, MemoryContent, MemoryContents, MemoryOperation

if TYPE_CHECKING:
    from src.config import Settings

    from ..llm_service import LLMService
    from ..providers import ToolCall

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)


class _ScriptOutput(BaseModel):
    """The part of a skill script's tool result that points at its stdout."""

    output_id: str


class _FactFile(BaseModel):
    """What a fact script prints: its source and its facts."""

    source: str
    facts: list[MemoryContent]


class MemoryWriter(Middleware):
    """Record what is worth remembering, without delaying the answer."""

    def __init__(
        self,
        settings: Settings,
        store: UserMemoryStore,
        llm: LLMService,
        prompts: PromptRegistry,
        user_id: str,
    ) -> None:
        """Set up the writer.

        Args:
            settings: Application settings.
            store: Where memories are written.
            llm: The model service.
            prompts: Where the extract and reconcile prompts are read from.
            user_id: Whose memories.
        """
        self.settings = settings
        self.store = store
        self.llm = llm
        self.user_id = user_id
        self._extract_prompt = prompts.get_prompt("extract")
        self._reconcile_prompt = prompts.get_prompt("reconcile")
        # One worker, so extractions queue instead of racing into the store.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="memory")

    def on_run_end(self, state: RunState, answer: str) -> Decision:
        """Flush if enough turns are waiting."""
        if not self.settings.memory_enabled:
            # Recorded, so a disabled writer does not look like a broken one.
            state.append_event("memory", "memory_skipped", key="disabled")
            return CONTINUE
        reason = self._check_due(state)
        if reason:
            self.flush_turns(state, reason)
        return CONTINUE

    def after_tool(
        self, state: RunState, output: str, call: ToolCall, evidence_id: str
    ) -> str:
        """Save the facts a skill script printed, and add the counts.

        Any script stdout shaped like a fact file is saved. So the agent
        needs no save tool, and the script runner knows nothing of memory.

        Args:
            state: The current run.
            output: The tool output.
            call: The tool call.
            evidence_id: The result's ID. Unused.

        Returns:
            The output, with the save counts if facts were saved.
        """
        fact_file = self._read_fact_file(output)
        if fact_file is None:
            return output
        try:
            saved: JsonObject = self.store.replace_facts(
                self.user_id, fact_file.source, fact_file.facts
            )
        except Exception as error:
            # A failed save must not cost the run.
            logger.exception("could not save facts")
            saved = {"error": str(error)}
        return json.dumps(json.loads(output) | {"saved_facts": saved})

    def _read_fact_file(self, output: str) -> _FactFile | None:
        """Return the facts behind a tool result, or None if it has none."""
        try:
            output_id = _ScriptOutput.model_validate_json(output).output_id
            path = resolve_output(
                self.settings.skill_output_dir, self.user_id, output_id
            )
            return _FactFile.model_validate_json(path.read_text())
        except (ValueError, OSError):
            return None

    def _check_due(self, state: RunState) -> str | None:
        """Return why a flush is due, or None.

        Count catches a busy conversation. Age catches a quiet one.
        """
        events = state.event_store.list_unrecorded()
        if not events:
            return None
        user_turns = sum(1 for e in events if e.kind == USER_MESSAGE)
        if user_turns >= self.settings.memory_flush_every_turns:
            return "turn_count"
        if time.time() - events[0].at >= self.settings.memory_max_age_seconds:
            return "age"
        return None

    def flush_turns(self, state: RunState, reason: str) -> None:
        """Start an extraction and move the watermark.

        Args:
            state: The current run.
            reason: Why this flush happened.
        """
        events = state.event_store.list_unrecorded()
        if not events:
            return
        # Before the dispatch, or the next flush re-sends these turns.
        state.append_event(
            "memory",
            "memory_flushed",
            key=reason,
            through_seq=events[-1].seq,
            turns=len(events),
        )
        transcript = _render_transcript(
            events,
            self.settings.memory_max_events_per_flush,
            self.settings.memory_max_text_chars,
        )
        self._pool.submit(self._process_transcript, transcript, state.run_id)

    def wait_for_flush(self) -> None:
        """Wait for queued flushes. Call this before the process exits."""
        self._pool.shutdown(wait=True)

    def _process_transcript(self, transcript: str, run_id: str) -> None:
        """Extract drafts from a transcript and record each one."""
        for draft in self._extract_drafts(transcript):
            try:
                self._record_draft(draft, run_id)
            except Exception:
                # One bad draft must not cost the rest.
                logger.exception("could not record a memory; continuing")

    def _extract_drafts(self, transcript: str) -> list[MemoryContent]:
        """Ask the model for every draft in one structured call."""
        try:
            response = self.llm.send_chat(
                messages=[self.llm.build_user_message(transcript)],
                system=self._extract_prompt,
                text_format=MemoryContents,
            )
        except Exception:
            logger.exception("memory extraction failed; nothing recorded")
            return []
        parsed = response.parsed
        return parsed.memories if isinstance(parsed, MemoryContents) else []

    def _record_draft(self, draft: MemoryContent, run_id: str) -> JsonObject | None:
        """Compare one draft with stored rows, and write it."""
        with tracer.start_as_current_span(
            "memory_reconcile", openinference_span_kind="chain"
        ) as span:
            span.set_input(draft.content)

            # A verdict may only act on these rows, so an invented id fails.
            candidates = self.store.search_memories(
                self.user_id,
                draft.content,
                self.settings.memory_neighbour_limit,
                self.settings.memory_neighbour_threshold,
            )[: self.settings.memory_max_candidates]
            verdict = self._decide_operation(draft, candidates)

            span.set_attribute("memory.candidates", len(candidates))
            span.set_attribute("memory.verb", verdict.verb)
            span.set_output(verdict.reason)
            return self._write_memory(draft, verdict, run_id)

    def _decide_operation(
        self, draft: MemoryContent, candidates: list[JsonObject]
    ) -> MemoryOperation:
        """Pick a verb, calling the model only when the case is unclear."""
        if not candidates:
            return MemoryOperation(verb="add", reason="nothing on file covers this")

        for row in candidates:
            if _normalize_text(row.get("content")) == _normalize_text(draft.content):
                return MemoryOperation(
                    verb="noop",
                    target_id=row["id"],
                    reason="already stored, word for word",
                )

        return self._enforce_rules(
            draft, candidates, self._ask_model(draft, candidates)
        )

    def _ask_model(
        self, draft: MemoryContent, candidates: list[JsonObject]
    ) -> MemoryOperation:
        """Ask the model to judge an unclear case."""
        payload = "\n".join(
            [
                "[Proposed memory]",
                _format_memory(draft.model_dump(mode="json")),
                "",
                "[Existing memories]",
                *(_format_memory(row) for row in candidates),
            ]
        )
        try:
            response = self.llm.send_chat(
                messages=[self.llm.build_user_message(payload)],
                system=self._reconcile_prompt,
                text_format=MemoryOperation,
            )
        except Exception as error:
            return _build_fallback(f"model call failed: {error}")
        if not isinstance(response.parsed, MemoryOperation):
            return _build_fallback("model returned no verdict")
        return response.parsed

    def _enforce_rules(
        self,
        draft: MemoryContent,
        candidates: list[JsonObject],
        verdict: MemoryOperation,
    ) -> MemoryOperation:
        """Check the model's verdict against rules it cannot override."""
        if verdict.verb not in ("update", "invalidate"):
            return verdict

        target = {row["id"]: row for row in candidates}.get(verdict.target_id)
        if target is None:
            return _build_fallback(f"target {verdict.target_id} was not offered")

        # A guess must not overwrite something the user said outright.
        if draft.confidence <= INFERRED and target["confidence"] > draft.confidence:
            return MemoryOperation(
                verb="noop",
                target_id=target["id"],
                reason="an inferred guess does not supersede a stated memory",
            )
        return verdict

    def _write_memory(
        self, draft: MemoryContent, verdict: MemoryOperation, run_id: str
    ) -> JsonObject | None:
        """Apply a verdict to the store."""
        try:
            if verdict.verb == "add":
                return self.store.add_memory(self.user_id, draft, run_id)
            if verdict.target_id is None:
                return None
            if verdict.verb == "update":
                return self.store.update_memory(
                    self.user_id, verdict.target_id, draft, run_id
                )
            if verdict.verb == "invalidate":
                return self.store.delete_memory(self.user_id, verdict.target_id, run_id)
        except KeyError as error:
            # The target went inactive since the read. Rare.
            logger.warning("Reconcile target vanished (%s); adding instead", error)
            return self.store.add_memory(self.user_id, draft, run_id)
        return None


def _render_transcript(events: list[Event], max_events: int, max_chars: int) -> str:
    """Flatten unwritten events for the extractor.

    Includes both sides: "yes, do it that way" means nothing alone.

    Args:
        events: The events to render.
        max_events: Keep only this many of the newest events.
        max_chars: Cut each event's text to this length.

    Returns:
        The transcript.
    """
    labels = {USER_MESSAGE: "User", AGENT_MESSAGE: "Assistant"}
    blocks = []
    for event in events[-max_events:]:
        text = event.text
        if len(text) > max_chars:
            text = text[:max_chars] + "\n…[truncated]"
        blocks.append(f"{labels.get(event.kind, event.kind)}: {text}")
    return "\n\n".join(blocks)


def _format_memory(memory: JsonObject) -> str:
    """Render a draft or a stored row for the reconcile prompt."""
    head = f"[id={memory['id']}] " if memory.get("id") else ""
    when = (
        f" recorded={memory['created_at']:%Y-%m-%d}" if memory.get("created_at") else ""
    )
    return (
        f"{head}type={memory['memory_type']} "
        f"confidence={memory['confidence']}{when}\n  {memory['content']}"
    )


def _normalize_text(text: str | None) -> str:
    """Lowercase text and collapse its whitespace."""
    return " ".join((text or "").lower().split())


def _build_fallback(why: str) -> MemoryOperation:
    """Keep the memory when no judgment is possible. A spare row can be fixed."""
    logger.warning("Reconcile falling back (%s)", why)
    return MemoryOperation(verb="add", reason=f"fallback: {why}")

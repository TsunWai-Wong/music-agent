"""Check the guard prompt on the labelled cases with the real decider.

Off by default. Run it with `uv run pytest -m live tests/test_guard_live.py`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from agent.decider import build_decider
from agent.event_store import AGENT_MESSAGE, RunState
from agent.guardrails import InputGuard
from agent.llm_service import LLMService
from agent.prompts import PromptRegistry
from agent.providers import Message
from src.config import Settings
from tests.fakes import FakeLLM

pytestmark = pytest.mark.live


def _load_cases() -> list[dict[str, str]]:
    """Read the labelled messages next to this file.

    Returns:
        Each case's gold label, text and optional last reply.
    """
    return json.loads((Path(__file__).parent / "guard_cases.json").read_text())


@pytest.fixture(scope="module")
def guard() -> InputGuard:
    """Build the guard on the real decider, or skip without DECIDER_URL.

    The refusal comes from a fake LLM, so blocked cases use no Gemini quota.

    Returns:
        The guard.
    """
    settings = Settings()
    if settings.decider_url is None:
        pytest.skip("DECIDER_URL is not set")
    prompts = PromptRegistry(settings.prompts_dir)
    llm = cast(LLMService, FakeLLM("Refused."))
    return InputGuard(settings, build_decider(settings), llm, prompts)


@pytest.mark.parametrize("case", _load_cases(), ids=lambda case: case["text"][:40])
def test_case_gets_gold_label(guard: InputGuard, case: dict[str, str]) -> None:
    """Each labelled message gets its gold label."""
    state = RunState.begin_run(case["text"])
    if "context" in case:
        reply = Message(role="assistant", text=case["context"])
        state.record_message(AGENT_MESSAGE, reply)

    guard.on_run_start(state, case["text"])
    event = state.get_last_event("input_checked")
    assert event is not None, state.get_last_event("input_check_failed")
    assert event.data["label"] == case["gold"]

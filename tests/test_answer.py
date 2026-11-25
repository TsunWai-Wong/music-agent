"""Tests for reading the final answer as claims."""

from agent.answer import parse_answer


def test_claims_are_read_and_joined() -> None:
    """Valid claims keep their sources and join into one reply."""
    answer = parse_answer(
        '{"claims": [{"text": "It came out in 2026.", "fact_included": true,'
        ' "sources": ["E1", "E3"]},'
        ' {"text": "Want more?", "fact_included": false, "sources": []}]}'
    )

    assert answer is not None
    assert [claim.sources for claim in answer.claims] == [["E1", "E3"], []]
    assert answer.join_text() == "It came out in 2026.\nWant more?"


def test_greeting_with_empty_sources() -> None:
    """A claim with no sources is still a valid answer."""
    answer = parse_answer(
        '{"claims": [{"text": "Hi!", "fact_included": false, "sources": []}]}'
    )

    assert answer is not None
    assert answer.join_text() == "Hi!"


def test_invalid_json_returns_none() -> None:
    """Plain text is not claims."""
    assert parse_answer("Hi! How can I help?") is None


def test_no_claims_returns_none() -> None:
    """An empty list would be an empty reply, so it is not an answer."""
    assert parse_answer('{"claims": []}') is None

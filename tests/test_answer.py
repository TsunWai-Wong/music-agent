"""Tests for reading the final answer as claims."""

from agent.answer import Claim, ClaimStart, drop_claims, join_claims, parse_answer


def _make_claim(starts: ClaimStart, text: str) -> Claim:
    """Build a claim with no sources.

    Args:
        starts: How it joins the claim before it.
        text: Its text.

    Returns:
        The claim.
    """
    return Claim(starts=starts, text=text, fact_included=False, sources=[])


def test_claims_are_read_and_joined() -> None:
    """Valid claims keep their sources and join into one reply."""
    answer = parse_answer(
        '{"claims": [{"starts": "paragraph", "text": "It came out in 2026.",'
        ' "fact_included": true, "sources": ["E1", "E3"]},'
        ' {"starts": "paragraph", "text": "Want more?", "fact_included": false,'
        ' "sources": []}]}'
    )

    assert answer is not None
    assert [claim.sources for claim in answer.claims] == [["E1", "E3"], []]
    assert answer.join_text() == "It came out in 2026.\n\nWant more?"


def test_greeting_with_empty_sources() -> None:
    """A claim with no sources is still a valid answer."""
    answer = parse_answer(
        '{"claims": [{"starts": "paragraph", "text": "Hi!",'
        ' "fact_included": false, "sources": []}]}'
    )

    assert answer is not None
    assert answer.join_text() == "Hi!"


def test_invalid_json_returns_none() -> None:
    """Plain text is not claims."""
    assert parse_answer("Hi! How can I help?") is None


def test_no_claims_returns_none() -> None:
    """An empty list would be an empty reply, so it is not an answer."""
    assert parse_answer('{"claims": []}') is None


def test_claim_without_starts_is_not_claims() -> None:
    """starts is required, so the model cannot leave it out."""
    assert (
        parse_answer(
            '{"claims": [{"text": "Hi!", "fact_included": false, "sources": []}]}'
        )
        is None
    )


def test_each_start_has_its_own_break() -> None:
    """A space, a line break or a blank line goes before each claim."""
    claims = [
        _make_claim("line", "Here are two:"),
        _make_claim("paragraph", "1. Song A"),
        _make_claim("inline", "– moody."),
        _make_claim("line", "2. Song B"),
        _make_claim("paragraph", "Want more?"),
    ]

    assert join_claims(claims) == (
        "Here are two:\n\n1. Song A – moody.\n2. Song B\n\nWant more?"
    )


def test_failed_claim_takes_its_description() -> None:
    """The inline claim after a failed one goes too, and the rest stays."""
    claims = [
        _make_claim("paragraph", "1. Song A"),
        _make_claim("inline", "– moody."),
        _make_claim("line", "2. Song B"),
        _make_claim("inline", "– bright."),
        _make_claim("paragraph", "Want more?"),
    ]

    kept = drop_claims(claims, [True, False, False, False, False])

    assert join_claims(kept) == "2. Song B – bright.\n\nWant more?"


def test_dropped_first_item_keeps_the_blank_line() -> None:
    """The next item takes the blank line of the first item it follows."""
    claims = [
        _make_claim("paragraph", "Here are two:"),
        _make_claim("paragraph", "1. Song A"),
        _make_claim("line", "2. Song B"),
    ]

    kept = drop_claims(claims, [False, True, False])

    assert join_claims(kept) == "Here are two:\n\n2. Song B"


def test_failed_description_alone_is_dropped() -> None:
    """A failed inline claim goes, and the fact before it stays."""
    claims = [
        _make_claim("paragraph", "1. Song A"),
        _make_claim("inline", "– written by X."),
        _make_claim("line", "2. Song B"),
    ]

    kept = drop_claims(claims, [False, True, False])

    assert join_claims(kept) == "1. Song A\n2. Song B"

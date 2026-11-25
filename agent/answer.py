"""The chat agent's final answer: claims, each with the evidence behind it."""

from typing import Literal, get_args

from pydantic import BaseModel, ValidationError

# How a claim joins the one before it, from the narrowest break to the widest.
ClaimStart = Literal["inline", "line", "paragraph"]


class Claim(BaseModel):
    """One statement in the answer.

    Attributes:
        starts: How the text joins the claim before it: "inline" after a
            space, "line" on the next line, "paragraph" after a blank line.
        text: The statement, as the user reads it.
        fact_included: True if it states anything a tool result could show,
            or something the agent did. Only these need sources.
        sources: Evidence IDs of the tool results behind it, such as "E3".
    """

    starts: ClaimStart
    text: str
    fact_included: bool
    sources: list[str]


class Answer(BaseModel):
    """The final answer, as the model must write it.

    Attributes:
        claims: The claims, in reading order.
    """

    claims: list[Claim]

    def join_text(self) -> str:
        """Return the reply the user sees.

        Returns:
            The claims' text, joined as each claim's starts says.
        """
        return join_claims(self.claims)


def join_claims(claims: list[Claim]) -> str:
    """Join claims into one reply. The first claim's starts is ignored.

    Args:
        claims: The claims, in reading order.

    Returns:
        The text, with a space, a line break or a blank line before each claim.
    """
    breaks = {"inline": " ", "line": "\n", "paragraph": "\n\n"}
    return "".join(
        (breaks[claim.starts] if index else "") + claim.text
        for index, claim in enumerate(claims)
    )


def drop_claims(claims: list[Claim], failed: list[bool]) -> list[Claim]:
    """Leave out failed claims, and the inline claims right after them.

    An inline claim goes on with the claim before it, such as a description
    of the song it names. Alone it would seem to describe the item before.
    The next kept claim takes the widest break among itself and the claims
    left out, so a list keeps its blank line when its first item goes.

    Args:
        claims: The claims, in reading order.
        failed: Whether each claim failed, in the same order.

    Returns:
        The kept claims.
    """
    order = get_args(ClaimStart)
    kept: list[Claim] = []
    left_out: list[ClaimStart] = []
    for claim, is_failed in zip(claims, failed, strict=True):
        if is_failed or (left_out and claim.starts == "inline"):
            left_out.append(claim.starts)
            continue
        starts = max([*left_out, claim.starts], key=order.index)
        kept.append(claim.model_copy(update={"starts": starts}))
        left_out = []
    return kept


def parse_answer(text: str) -> Answer | None:
    """Read a final answer as claims.

    Args:
        text: The model's final message.

    Returns:
        The answer, or None if the text is not claims or has none.
    """
    try:
        answer = Answer.model_validate_json(text)
    except ValidationError:
        return None
    return answer if answer.claims else None

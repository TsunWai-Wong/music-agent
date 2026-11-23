"""The chat agent's final answer: claims, each with the evidence behind it."""

from typing import Literal

from pydantic import BaseModel, ValidationError

ClaimType = Literal["chat", "opinion", "fact", "action"]


class Claim(BaseModel):
    """One statement in the answer.

    Attributes:
        text: The statement, as the user reads it.
        type: What kind of statement it is. Only facts and actions need sources.
        sources: Evidence IDs of the tool results behind it, such as "E3".
    """

    text: str
    type: ClaimType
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
            The claims' text, one per line.
        """
        return "\n".join(claim.text for claim in self.claims)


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

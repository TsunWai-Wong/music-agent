"""The chat agent's final answer: claims, each with the evidence behind it."""

from pydantic import BaseModel, ValidationError


class Claim(BaseModel):
    """One statement in the answer.

    Attributes:
        text: The statement, as the user reads it.
        fact_included: True if it states anything a tool result could show,
            or something the agent did. Only these need sources.
        sources: Evidence IDs of the tool results behind it, such as "E3".
    """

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

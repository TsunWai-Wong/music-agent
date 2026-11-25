"""Tests for reading the decider's answers."""

from agent.decider import ChoiceAnswer, DeciderResponse


def test_choice_answer_is_read() -> None:
    """The picked option and each option's probability are read."""
    response = DeciderResponse.model_validate(
        {
            "model": "clef",
            "answers": {
                "claim_0": {
                    "type": "choice",
                    "choice": "not_done",
                    "probabilities": {"supported": 0.2, "not_done": 0.8},
                    "confidence": 0.4,
                }
            },
        }
    )

    answer = response.read_answer("claim_0", ChoiceAnswer)

    assert answer.choice == "not_done"
    assert answer.probabilities == {"supported": 0.2, "not_done": 0.8}

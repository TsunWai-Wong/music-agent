"""The contract between the workflow and any model provider.

Imports only Pydantic, so using it never loads a provider SDK.
"""

from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

# JSON whose shape is set by outside APIs or by callers.
JsonObject = dict[str, Any]


class Usage(BaseModel):
    """Token counts the provider reported for one model call.

    Attributes:
        input_tokens: Tokens in the system text and the prompt.
        output_tokens: Tokens in the generated response.
        total_tokens: Tokens billed for the call.
    """

    model_config = ConfigDict(frozen=True)

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class StructuredResponse[T: BaseModel](BaseModel):
    """A validated model response and the metadata of its call.

    Attributes:
        output: The response, validated as the requested model.
        model: The model that answered.
        usage: Token counts, or ``None`` when the provider did not report them.
    """

    model_config = ConfigDict(frozen=True)

    output: T
    model: str
    usage: Usage | None


class ModelGateway(Protocol):
    """What the workflow needs from a model: one typed response per call."""

    def generate_response[T: BaseModel](
        self,
        system: str,
        prompt: str,
        response_model: type[T],
        *,
        model: str | None,
        timeout: float,
    ) -> StructuredResponse[T]:
        """Generate one response and validate it as ``response_model``.

        Args:
            system: The system text.
            prompt: The user text.
            response_model: The Pydantic model the response must match.
            model: The model to use, or ``None`` for the provider's default.
            timeout: Seconds to wait for the provider.

        Returns:
            The validated response with its model and usage.
        """
        ...

"""Provider-neutral types. Adapters translate these to and from vendor SDKs."""

from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ..models import JsonObject, Usage
from ..tool_registry import ToolSchema

if TYPE_CHECKING:
    from src.config import Settings


class UnsupportedFile(ValueError):
    """This provider cannot send an attachment. Raised before any network call."""


class ToolCall(BaseModel):
    """A model's request to run one tool."""

    model_config = ConfigDict(frozen=True)

    # Adapters synthesize an id when a provider sends none.
    id: str
    name: str
    arguments: JsonObject = Field(default_factory=dict)
    # Gemini's thought signature, base64 so the event log stays JSON-safe.
    signature: str | None = None


class ToolResult(BaseModel):
    """The outcome of one ToolCall, on its way back to the model."""

    model_config = ConfigDict(frozen=True)

    # OpenAI pairs by call_id and Gemini by name, so carry both.
    call_id: str
    name: str
    output: str


class Attachment(BaseModel):
    """A file on a user turn. The reference travels, never the bytes."""

    model_config = ConfigDict(frozen=True)

    ref: str
    kind: str = "image"


class Message(BaseModel):
    """One turn of history, in the shape every provider translates from."""

    model_config = ConfigDict(frozen=True)

    # "user", "assistant" or "tool".
    role: str
    text: str = ""
    attachments: list[Attachment] = Field(default_factory=list)
    # Assistant turns only.
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # Tool turns only.
    tool_result: ToolResult | None = None


class ChatResponse(BaseModel):
    """One model turn, normalized across providers."""

    model_config = ConfigDict(frozen=True)

    text: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # None means not reported. It does not mean zero.
    usage: Usage | None = None
    # Set only when text_format was given.
    parsed: object = None
    # Only the adapter that produced it may read this.
    raw: object = Field(default=None, exclude=True, repr=False)


class Provider(Protocol):
    """What LLMService needs from a model provider.

    Adapters only translate. Retries and fallback live in LLMService.
    """

    default_model: str

    def __init__(
        self, settings: "Settings", model: str | None, timeout: float | None
    ) -> None:
        """Build the adapter.

        Args:
            settings: Application settings.
            model: The default model. None uses the configured one.
            timeout: Seconds before a request is abandoned. None means no limit.
        """
        ...

    def send_chat(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolSchema] | None = None,
        text_format: type[BaseModel] | None = None,
        model: str | None = None,
    ) -> ChatResponse:
        """Send one turn and return the normalized response.

        Args:
            messages: The conversation.
            system: The system instruction, which providers place differently.
            tools: Tools the model may call.
            text_format: A Pydantic model for structured output.
            model: The model to use. None uses the default.

        Returns:
            The normalized response.

        Raises:
            UnsupportedFile: An attachment cannot be sent.
        """
        ...

"""Adapter for the Google Gemini API."""

from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from pydantic import BaseModel

from ..models import JsonObject, StructuredResponse
from ..tool_registry import ToolSchema
from .base import (
    ChatResponse,
    Message,
    ToolCall,
    UnsupportedFile,
    Usage,
)
from .errors import StructuredOutputError

if TYPE_CHECKING:
    from google.genai.types import (
        GenerateContentResponse,
        GenerateContentResponseUsageMetadata,
    )

    from src.config import Settings

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff"})


class GeminiProvider:
    """Translate neutral Messages to and from google-genai."""

    def __init__(
        self,
        settings: Settings,
        model: str | None = None,
        *,
        timeout: float | None,
    ) -> None:
        """Build the client.

        Args:
            settings: Application settings.
            model: The default model. None uses the configured one.
            timeout: Seconds before a request is abandoned. None means no limit.
        """
        # Imported here so the package loads without the SDK installed.
        from google import genai
        from google.genai import types

        api_key = settings.gemini_api_key
        self.client = genai.Client(
            api_key=api_key.get_secret_value() if api_key else None,
            # HttpOptions counts in milliseconds.
            http_options=types.HttpOptions(timeout=int(timeout * 1000))
            if timeout
            else None,
        )
        self.default_model = model or settings.gemini_model

    def send_chat(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolSchema] | None = None,
        text_format: type[BaseModel] | None = None,
        model: str | None = None,
    ) -> ChatResponse:
        """Send one turn. See Provider.send_chat."""
        from google.genai import types

        config: JsonObject = {}
        if system is not None:
            config["system_instruction"] = system
        if tools is not None:
            config["tools"] = [
                types.Tool(
                    function_declarations=[
                        self._build_declaration(tool) for tool in tools
                    ]
                )
            ]
        if text_format is not None:
            config["response_mime_type"] = "application/json"
            config["response_schema"] = text_format

        response = self.client.models.generate_content(
            model=model or self.default_model,
            # The SDK takes plain dicts, but types them as TypedDicts.
            contents=self._build_contents(messages),  # type: ignore[arg-type]
            config=types.GenerateContentConfig(**config) if config else None,
        )
        return self._parse_response(response)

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
            model: The model to use. None uses this provider's default.
            timeout: Seconds to wait for Gemini.

        Returns:
            The validated response with its model and usage.

        Raises:
            StructuredOutputError: The response is empty or does not match.
        """
        from google.genai import types

        selected_model = model or self.default_model
        response = self.client.models.generate_content(
            model=selected_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_schema=response_model,
                http_options=types.HttpOptions(timeout=int(timeout * 1000)),
            ),
        )
        return StructuredResponse(
            output=self._parse_output(response, response_model),
            model=selected_model,
            usage=self._parse_usage(getattr(response, "usage_metadata", None)),
        )

    def _build_contents(self, messages: list[Message]) -> list[JsonObject]:
        """Translate Messages into Gemini `contents`.

        Merges consecutive same-role turns: Gemini requires strict alternation.
        """
        contents: list[JsonObject] = []
        for message in messages:
            item = self._build_content(message)
            if contents and contents[-1]["role"] == item["role"]:
                contents[-1]["parts"].extend(item["parts"])
            else:
                contents.append(item)
        return contents

    def _build_content(self, message: Message) -> JsonObject:
        """Translate one Message into a Gemini content."""
        result = message.tool_result
        if message.role == "tool" and result:
            return {
                "role": "user",
                "parts": [
                    {
                        "function_response": {
                            # Gemini pairs results by name, not id.
                            "name": result.name,
                            "response": {"output": result.output},
                        }
                    }
                ],
            }

        if message.role == "assistant":
            parts: list[JsonObject] = []
            if message.text:
                parts.append({"text": message.text})
            for call in message.tool_calls:
                part: JsonObject = {
                    "function_call": {"name": call.name, "args": call.arguments}
                }
                # Gemini 3 rejects a call sent back without its signature.
                if call.signature:
                    part["thought_signature"] = base64.b64decode(call.signature)
                parts.append(part)
            # Gemini rejects a content with no parts.
            return {"role": "model", "parts": parts or [{"text": ""}]}

        return {
            "role": "user",
            "parts": [
                {"text": message.text},
                *(self._build_file_part(a.ref) for a in message.attachments),
            ],
        }

    @classmethod
    def _build_file_part(cls, file: str) -> JsonObject:
        """Inline a local image as bytes. URLs are refused, not fetched."""
        name = file if "://" not in file else urlparse(file).path
        suffix = Path(name).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            raise UnsupportedFile(
                f"{file!r} is not a kind this provider can send "
                f"({', '.join(sorted(IMAGE_SUFFIXES))})."
            )
        if file.startswith(("http://", "https://")):
            raise UnsupportedFile(
                f"{file!r} is a URL; Gemini takes uploaded files or local paths."
            )
        mime = mimetypes.guess_type(name)[0] or "image/png"
        return {"inline_data": {"mime_type": mime, "data": Path(file).read_bytes()}}

    @staticmethod
    def _build_declaration(schema: ToolSchema) -> JsonObject:
        """Translate a neutral tool schema into a function declaration."""
        return schema.model_dump(exclude_none=True)

    @staticmethod
    def _build_call_id(index: int, args: JsonObject) -> str:
        """Derive a call ID, because Gemini sends none.

        Args:
            index: The call's position in the response.
            args: The call's arguments.

        Returns:
            The call ID.
        """
        key = json.dumps(args, sort_keys=True, default=str)
        return f"gemini-{index}-{abs(hash(key))}"

    @staticmethod
    def _parse_response(response: GenerateContentResponse) -> ChatResponse:
        """Flatten a Gemini response into a ChatResponse."""
        content = response.candidates[0].content if response.candidates else None
        if content is None:
            raise ValueError("Gemini returned no content")
        parts = content.parts or []

        texts = [p.text for p in parts if p.text]
        tool_calls = [
            ToolCall(
                id=GeminiProvider._build_call_id(index, p.function_call.args or {}),
                name=p.function_call.name or "",
                arguments=p.function_call.args or {},
                signature=base64.b64encode(p.thought_signature).decode()
                if p.thought_signature
                else None,
            )
            for index, p in enumerate(parts)
            if p.function_call
        ]

        meta = getattr(response, "usage_metadata", None)
        return ChatResponse(
            text="".join(texts) or None,
            tool_calls=tool_calls,
            usage=GeminiProvider._parse_usage(meta),
            parsed=getattr(response, "parsed", None),
            raw=response,
        )

    @staticmethod
    def _parse_usage(meta: GenerateContentResponseUsageMetadata | None) -> Usage | None:
        """Map Gemini's usage metadata onto Usage, if present."""
        if not meta:
            return None
        return Usage(
            input_tokens=getattr(meta, "prompt_token_count", 0) or 0,
            output_tokens=getattr(meta, "candidates_token_count", 0) or 0,
            total_tokens=getattr(meta, "total_token_count", 0) or 0,
        )

    @staticmethod
    def _parse_output[T: BaseModel](
        response: GenerateContentResponse, response_model: type[T]
    ) -> T:
        """Validate the SDK's parsed object, or else the response's JSON text."""
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, response_model):
            return parsed
        text = getattr(response, "text", None)
        if not text:
            raise StructuredOutputError(
                f"Gemini returned no {response_model.__name__} output"
            )
        try:
            return response_model.model_validate_json(text)
        except ValueError as error:
            raise StructuredOutputError(
                f"Gemini output did not match {response_model.__name__}"
            ) from error

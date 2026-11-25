"""Adapter for OpenAI-compatible Chat Completions servers."""

from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from pydantic import BaseModel

from ..models import JsonObject
from ..tool_registry import ToolSchema
from .base import (
    ChatResponse,
    Message,
    ToolCall,
    UnsupportedFile,
    Usage,
)

if TYPE_CHECKING:
    from openai import OpenAI
    from openai.types.chat import ChatCompletion

    from src.config import Settings

# Servers ignore unknown keys, so filenames can travel here.
FILENAME_KEY = "x_filename"

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff"})


class OpenAIProvider:
    """Adapter for the OpenAI Chat Completions API.

    Not the Responses API: the local server serves only Chat Completions.
    """

    client: OpenAI
    default_model: str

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
        from openai import OpenAI

        # max_retries=0: LLMService runs the only retry loop.
        self.client = OpenAI(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key.get_secret_value(),
            max_retries=0,
            timeout=timeout,
        )
        # mlx_vlm.server reloads the weights if this name's case differs.
        self.default_model = model or settings.openai_model
        self._reasoning_effort = settings.openai_reasoning_effort

    def send_chat(
        self,
        messages: list[Message],
        system: str | None = None,
        tools: list[ToolSchema] | None = None,
        text_format: type[BaseModel] | None = None,
        model: str | None = None,
    ) -> ChatResponse:
        """Send one turn. See Provider.send_chat."""
        payload = self._build_messages(messages)
        if system is not None:
            payload.insert(0, {"role": "system", "content": system})

        kwargs: JsonObject = {
            "model": model or self.default_model,
            "messages": payload,
        }
        if tools is not None:
            kwargs["tools"] = [self._build_function_tool(tool) for tool in tools]
        # Sent only when set, so the local server never sees it.
        if self._reasoning_effort is not None:
            kwargs["reasoning_effort"] = self._reasoning_effort

        if text_format is None:
            response = self.client.chat.completions.create(**kwargs)
        elif tools is None:
            response = self.client.chat.completions.parse(
                response_format=text_format, **kwargs
            )
        else:
            # parse() refuses tools that are not strict, so only send the schema.
            from openai.lib._parsing import type_to_response_format_param

            response = self.client.chat.completions.create(
                response_format=type_to_response_format_param(text_format), **kwargs
            )

        return self._parse_response(response)

    def _build_messages(self, messages: list[Message]) -> list[JsonObject]:
        """Translate Messages into Chat Completions items."""
        return [self._build_message(message) for message in messages]

    def _build_message(self, message: Message) -> JsonObject:
        """Translate one Message into a Chat Completions item."""
        result = message.tool_result
        if message.role == "tool" and result:
            return {
                "role": "tool",
                "tool_call_id": result.call_id,
                "content": result.output,
            }

        if message.role == "assistant":
            item: JsonObject = {"role": "assistant", "content": message.text or None}
            if message.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments),
                        },
                    }
                    for call in message.tool_calls
                ]
            return item

        if not message.attachments:
            return {"role": "user", "content": message.text}
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": message.text},
                *(self._build_file_part(a.ref) for a in message.attachments),
            ],
        }

    @classmethod
    def _build_file_part(cls, file: str) -> JsonObject:
        """Build a content part for an attachment. Only images are supported."""
        suffix = cls._get_suffix(file)
        if suffix in IMAGE_SUFFIXES:
            return cls._build_image_part(file)

        raise UnsupportedFile(
            f"{file!r}: {suffix or 'no suffix'} is not a supported attachment. "
            f"This provider currently sends images only "
            f"({', '.join(sorted(IMAGE_SUFFIXES))})."
        )

    @staticmethod
    def _get_suffix(file: str) -> str:
        """Return the lowercase suffix of a path or URL, ignoring any query."""
        name = file if "://" not in file else urlparse(file).path
        return Path(name).suffix.lower()

    @staticmethod
    def _build_image_part(image: str) -> JsonObject:
        """Build an image part from a local path, a URL or a data URI.

        Local files are inlined, so the history works on any server.
        """
        if image.startswith(("http://", "https://", "data:")):
            return {"type": "image_url", "image_url": {"url": image}}

        path = Path(image)
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        encoded = base64.b64encode(path.read_bytes()).decode()
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{encoded}"},
            FILENAME_KEY: path.name,
        }

    @staticmethod
    def _build_function_tool(schema: ToolSchema) -> JsonObject:
        """Wrap a neutral schema in the Chat Completions function envelope."""
        # exclude_none, or the API rejects "items": null.
        return {
            "type": "function",
            "function": schema.model_dump(exclude_none=True),
        }

    @staticmethod
    def _parse_response(response: ChatCompletion) -> ChatResponse:
        """Flatten one Chat Completions choice into a ChatResponse."""
        message = response.choices[0].message

        tool_calls = [
            ToolCall(
                id=call.id,
                name=call.function.name,
                arguments=json.loads(call.function.arguments or "{}"),
            )
            for call in (message.tool_calls or [])
            if call.type == "function"
        ]

        usage = getattr(response, "usage", None)

        return ChatResponse(
            text=message.content,
            tool_calls=tool_calls,
            usage=Usage(
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
            )
            if usage
            else None,
            # Only chat.completions.parse() sets this.
            parsed=getattr(message, "parsed", None),
            raw=response,
        )

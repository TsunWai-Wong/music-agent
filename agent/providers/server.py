#!/usr/bin/env python3
"""A small OpenAI-compatible server for Gemma 4 E2B on Apple silicon via MLX.

Run with: python -m agent.providers.server

Setup, design and client examples are in docs/server_notes.md.
"""

import asyncio
import json
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable

import mlx_vlm
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from mlx_vlm.prompt_utils import apply_chat_template
from mlx_vlm.sample_utils import make_sampler
from mlx_vlm.structured import build_json_schema_logits_processor
from pydantic import BaseModel

from src.config import Settings

from ..models import JsonObject

# Semi-internal and has moved before. Check it when upgrading mlx-vlm.
try:
    from mlx_vlm.tool_parsers import gemma4 as gemma4_parser
except ImportError:
    gemma4_parser = None  # type: ignore[assignment]
    print(
        "warning: gemma4 tool parser not found; tool calls will always "
        "fall back to constrained decoding"
    )


class ChatRequest(BaseModel):
    """The body of POST /v1/chat/completions."""

    model: str | None = None
    messages: list[JsonObject]
    tools: list[JsonObject] | None = None
    response_format: JsonObject | None = None
    # None uses the configured limit.
    max_tokens: int | None = None
    temperature: float | None = None
    # Declared, or Pydantic drops it and SSE clients get one JSON body.
    stream: bool = False
    stream_options: JsonObject | None = None
    # Off by default: reasoning and a strict JSON grammar interact badly.
    thinking: bool = False


class Server:
    """One loaded model, served over an OpenAI-compatible FastAPI app.

    Construct this on the main thread: MLX streams are thread-local.
    """

    def __init__(self, settings: Settings) -> None:
        """Load the model and build the app.

        Args:
            settings: Application settings.
        """
        self.settings = settings
        self.model_id = settings.server_model_id
        self.max_kv_size = settings.server_max_kv_size
        self.host = settings.server_host
        self.port = settings.server_port

        print(f"loading {self.model_id} ...")
        self.model, self.processor = mlx_vlm.load(self.model_id)
        self.tokenizer = getattr(self.processor, "tokenizer", self.processor)

        # The template needs this to expand image placeholders.
        self.config = self.model.config

        # Register the declared EOS, or some models run on to max_tokens.
        eos_token_id = getattr(self.tokenizer, "eos_token_id", None)
        if eos_token_id is not None and hasattr(self.tokenizer, "add_eos_token_ids"):
            self.tokenizer.add_eos_token_ids(eos_token_id)

        # MLX generation is single-stream.
        self.gpu_lock = threading.Lock()

        # Not gpu_lock: a threading.Lock held across a yield would deadlock.
        self.request_lock = asyncio.Lock()

        self.app = self._build_app()

    def _build_app(self) -> FastAPI:
        """Wire the routes to this instance."""
        app = FastAPI(title="gemma4-mlx")

        @app.post("/v1/chat/completions", response_model=None)
        async def handle_chat(req: ChatRequest) -> JsonObject | StreamingResponse:
            """Serve a chat completion."""
            return await self.handle_chat(req)

        @app.get("/v1/models")
        def list_models() -> JsonObject:
            """List the loaded model."""
            return self.list_models()

        return app

    def run_server(self) -> None:
        """Serve the app. One worker, because there is one GPU stream."""
        uvicorn.run(self.app, host=self.host, port=self.port, workers=1)

    def build_prompt(
        self,
        messages: list[JsonObject],
        tools: list[JsonObject] | None = None,
        thinking: bool = False,
    ) -> str:
        """Render messages through Gemma 4's own chat template.

        The template only reserves image slots. Pixels go to the generate call.

        Args:
            messages: The conversation.
            tools: Tool schemas. Do not hand-roll these into a system prompt.
            thinking: Whether to enable reasoning.

        Returns:
            The prompt text.
        """
        kwargs: JsonObject = dict(add_generation_prompt=True)
        if tools:
            kwargs["tools"] = tools

        prepared = self._decode_tool_args(messages)

        # After upgrades, check that enable_thinking still applies.
        # It returns text unless return_messages is set.
        return apply_chat_template(  # type: ignore[return-value]
            self.processor,
            self.config,
            self._flatten_content(prepared),
            num_images=len(self.collect_images(messages)),
            enable_thinking=thinking,
            **kwargs,
        )

    @staticmethod
    def collect_images(messages: list[JsonObject]) -> list[str]:
        """Collect every image URL, oldest first.

        The Nth placeholder in the prompt binds to the Nth image, so order matters.

        Args:
            messages: The conversation.

        Returns:
            The image URLs.
        """
        images: list[str] = []
        for message in messages:
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url")
                    if url:
                        images.append(url)
        return images

    @staticmethod
    def _flatten_content(messages: list[JsonObject]) -> list[JsonObject]:
        """Reduce multimodal content to text.

        An image part reaching the template would render as literal JSON.
        """
        flattened: list[JsonObject] = []
        for message in messages:
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                flattened.append(message)
                continue

            text = " ".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ).strip()
            flattened.append({**message, "content": text})
        return flattened

    @staticmethod
    def _decode_tool_args(messages: list[JsonObject]) -> list[JsonObject]:
        """Parse tool-call arguments from JSON strings to dicts.

        The template braces arguments itself. A string renders doubled, and the
        model then returns empty text on the next turn.
        """
        out: list[JsonObject] = []
        for message in messages:
            calls = message.get("tool_calls") if isinstance(message, dict) else None
            if not calls:
                out.append(message)
                continue

            decoded = []
            for call in calls:
                fn = call.get("function", {})
                args = fn.get("arguments")
                if not isinstance(args, str):
                    decoded.append(call)
                    continue
                try:
                    parsed = json.loads(args or "{}")
                except json.JSONDecodeError:
                    # Keep it: a gap in history confuses the model more.
                    decoded.append(call)
                    continue
                decoded.append({**call, "function": {**fn, "arguments": parsed}})

            out.append({**message, "tool_calls": decoded})
        return out

    @staticmethod
    def build_union_schema(tools: list[JsonObject]) -> JsonObject:
        """Build one schema that matches a call to any supplied tool.

        Grammars constrain shape, not truth: argument values can still be wrong.

        Args:
            tools: The tool schemas.

        Returns:
            The union schema.
        """
        branches = []
        for t in tools:
            fn = t.get("function", t)
            branches.append(
                {
                    "type": "object",
                    "properties": {
                        # enum-of-one: more schema compilers support it than const.
                        "name": {"type": "string", "enum": [fn["name"]]},
                        "arguments": fn.get("parameters", {"type": "object"}),
                    },
                    "required": ["name", "arguments"],
                    "additionalProperties": False,
                }
            )
        return branches[0] if len(branches) == 1 else {"anyOf": branches}

    def build_sampler(self, temperature: float | None) -> Callable:
        """Build the chat sampler, with an optional temperature override."""
        settings = self.settings
        return make_sampler(
            temp=settings.server_chat_temp if temperature is None else temperature,
            top_p=settings.server_chat_top_p,
            top_k=settings.server_chat_top_k,
        )

    @staticmethod
    def build_usage(prompt_tokens: int, completion_tokens: int) -> dict[str, int]:
        """Build the usage block of a response."""
        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }

    def generate_reply(
        self,
        prompt: str,
        max_tokens: int,
        *,
        images: list[str] | None = None,
        schema: JsonObject | None = None,
        temperature: float | None = None,
    ) -> tuple[str, dict[str, int]]:
        """Generate a reply, optionally constrained to a schema.

        Args:
            prompt: The rendered prompt.
            max_tokens: The most tokens to generate.
            images: Image URLs for the prompt's placeholders.
            schema: A JSON schema the output must match.
            temperature: Overrides the chat temperature when unconstrained.

        Returns:
            The text and its usage block.
        """
        kwargs: JsonObject = dict(
            max_tokens=max_tokens,
            max_kv_size=self.max_kv_size,
            # Otherwise special tokens appear as text and break JSON parsing.
            skip_special_tokens=True,
        )

        if schema is None:
            kwargs["sampler"] = self.build_sampler(temperature)
        else:
            kwargs["sampler"] = make_sampler(temp=self.settings.server_structured_temp)
            # Built per request: it holds its position in the grammar.
            kwargs["logits_processors"] = [
                build_json_schema_logits_processor(self.tokenizer, schema)
            ]

        pieces: list[str] = []
        prompt_tokens = completion_tokens = 0
        with self.gpu_lock:
            for r in mlx_vlm.stream_generate(
                self.model,
                self.processor,  # type: ignore[arg-type]
                prompt,
                image=images or None,
                **kwargs,
            ):
                pieces.append(r.text)
                prompt_tokens = r.prompt_tokens
                completion_tokens = r.generation_tokens
        return "".join(pieces), self.build_usage(prompt_tokens, completion_tokens)

    def build_envelope(
        self,
        content: str | None = None,
        tool_calls: list[JsonObject] | None = None,
        usage: dict[str, int] | None = None,
    ) -> JsonObject:
        """Build a `chat.completion` response body."""
        message: JsonObject = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        body = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": self.model_id,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                }
            ],
        }
        if usage is not None:
            body["usage"] = usage
        return body

    def build_chunk(
        self,
        cid: str,
        created: int,
        *,
        delta: JsonObject | None = None,
        finish_reason: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> JsonObject:
        """Build one `chat.completion.chunk`.

        The trailing usage chunk is the one with an empty `choices` list.
        """
        body: JsonObject = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": self.model_id,
            "choices": [],
        }
        if delta is not None or finish_reason is not None:
            body["choices"] = [
                {
                    "index": 0,
                    "delta": delta or {},
                    "finish_reason": finish_reason,
                }
            ]
        if usage is not None:
            body["usage"] = usage
        return body

    @staticmethod
    def format_sse(body: JsonObject) -> str:
        """Format one body as a server-sent event."""
        return f"data: {json.dumps(body)}\n\n"

    def _get_max_tokens(self, req: ChatRequest) -> int:
        """Return the request's token limit, or the configured one."""
        if req.max_tokens is None:
            return self.settings.server_max_tokens
        return req.max_tokens

    async def stream_chat(
        self, prompt: str, req: ChatRequest, images: list[str] | None = None
    ) -> AsyncIterator[str]:
        """Stream a plain chat reply as server-sent events.

        Async on purpose. Starlette drains a sync generator on a worker thread,
        where MLX crashes because its streams are thread-local.

        Args:
            prompt: The rendered prompt.
            req: The request.
            images: Image URLs for the prompt's placeholders.

        Yields:
            Server-sent events.
        """
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        include_usage = bool((req.stream_options or {}).get("include_usage"))

        async with self.request_lock:
            yield self.format_sse(
                self.build_chunk(
                    cid, created, delta={"role": "assistant", "content": ""}
                )
            )

            prompt_tokens = completion_tokens = 0
            finish_reason = "stop"
            for r in mlx_vlm.stream_generate(
                self.model,
                self.processor,  # type: ignore[arg-type]
                prompt,
                image=images or None,
                max_tokens=self._get_max_tokens(req),
                sampler=self.build_sampler(req.temperature),
                max_kv_size=self.max_kv_size,
                skip_special_tokens=True,
            ):
                prompt_tokens = r.prompt_tokens
                completion_tokens = r.generation_tokens
                if r.finish_reason:
                    finish_reason = r.finish_reason
                if r.text:
                    yield self.format_sse(
                        self.build_chunk(cid, created, delta={"content": r.text})
                    )

            yield self.format_sse(
                self.build_chunk(cid, created, delta={}, finish_reason=finish_reason)
            )
            if include_usage:
                yield self.format_sse(
                    self.build_chunk(
                        cid,
                        created,
                        usage=self.build_usage(prompt_tokens, completion_tokens),
                    )
                )

        yield "data: [DONE]\n\n"

    @staticmethod
    def format_tool_calls(parsed: JsonObject | list[JsonObject]) -> list[JsonObject]:
        """Format parsed tool calls in the OpenAI shape."""
        calls = parsed if isinstance(parsed, list) else [parsed]
        out = []
        for c in calls:
            args = c.get("arguments", {})
            out.append(
                {
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {
                        "name": c["name"],
                        "arguments": args
                        if isinstance(args, str)
                        else json.dumps(args),
                    },
                }
            )
        return out

    def is_tool_attempt(self, text: str) -> bool:
        """Guess whether the model tried to call a tool and fumbled it."""
        return any(p in text for p in self.settings.server_tool_probes)

    async def handle_chat(self, req: ChatRequest) -> JsonObject | StreamingResponse:
        """Serve one chat request.

        Must stay `async def`. FastAPI runs a plain `def` on a worker thread,
        where MLX dies with "There is no Stream(gpu, 1) in current thread".

        Args:
            req: The request.

        Returns:
            A completion body, or a streaming response.

        Raises:
            HTTPException: Streaming was requested with tools or a schema.
        """
        # A constrained decode gives one finished result, so it cannot stream.
        if req.stream:
            if req.tools or req.response_format:
                raise HTTPException(
                    status_code=400,
                    detail="stream=true is not supported with tools or "
                    "response_format on this server: constrained "
                    "decoding produces a single grammar-checked "
                    "result, not deltas.",
                )
            prompt = self.build_prompt(req.messages, thinking=req.thinking)
            # The generator takes the lock. Holding it here would deadlock.
            return StreamingResponse(
                self.stream_chat(prompt, req, self.collect_images(req.messages)),
                media_type="text/event-stream",
            )

        # One list for placeholders and pixels. They must match.
        images = self.collect_images(req.messages)
        max_tokens = self._get_max_tokens(req)

        async with self.request_lock:
            if req.response_format and req.response_format.get("type") == "json_schema":
                schema = req.response_format["json_schema"].get(
                    "schema", req.response_format["json_schema"]
                )
                prompt = self.build_prompt(req.messages, thinking=False)
                text, usage = self.generate_reply(
                    prompt, max_tokens, images=images, schema=schema
                )
                return self.build_envelope(content=text, usage=usage)

            if req.tools:
                prompt = self.build_prompt(
                    req.messages, tools=req.tools, thinking=req.thinking
                )
                raw, usage = self.generate_reply(
                    prompt, max_tokens, images=images, temperature=req.temperature
                )

                if gemma4_parser is not None:
                    try:
                        parsed = gemma4_parser.parse_tool_call(raw, req.tools)
                        if parsed:
                            return self.build_envelope(
                                tool_calls=self.format_tool_calls(parsed),
                                usage=usage,
                            )
                    except Exception:
                        pass  # fall through to the constrained retry

                # Prose or a broken call. If it looks like a call, force a clean one.
                if self.is_tool_attempt(raw):
                    union = self.build_union_schema(req.tools)
                    fixed, fixed_usage = self.generate_reply(
                        prompt, max_tokens, images=images, schema=union
                    )
                    return self.build_envelope(
                        tool_calls=self.format_tool_calls(json.loads(fixed)),
                        usage=fixed_usage,
                    )

                return self.build_envelope(content=raw, usage=usage)

            prompt = self.build_prompt(req.messages, thinking=req.thinking)
            text, usage = self.generate_reply(
                prompt, max_tokens, images=images, temperature=req.temperature
            )
            return self.build_envelope(content=text, usage=usage)

    def list_models(self) -> JsonObject:
        """Return the loaded model in the OpenAI list shape."""
        return {"object": "list", "data": [{"id": self.model_id, "object": "model"}]}


if __name__ == "__main__":
    Server(Settings()).run_server()

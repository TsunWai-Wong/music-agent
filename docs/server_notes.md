# Local model server notes

Notes for `agent/providers/server.py`, moved out of the code.

## What it serves

`POST /v1/chat/completions` and `GET /v1/models`.

- **Images:** send `image_url` parts. mlx-lm loads only the text path, so the server uses mlx-vlm.
- **Tools:** the model is prompted through its own chat template, and the reply goes through mlx-vlm's gemma4 parser. If that fails, the request retries with constrained decoding.
- **Structured output:** send `response_format` with a `json_schema`. The output cannot break the schema.

## Design

Tool calling and structured output are the same problem: only let the decoder emit tokens a grammar allows.

- Free path: `mlx_vlm.stream_generate`.
- Constrained path: the same call, plus an llguidance logits processor.

There is one copy of the weights in RAM. That matters on an 8 GB Air.

Outlines is not used. It wraps the mlx-lm model and does not take a VLM.

`Server` is a class so that importing the module does not load the weights.

## Install

Needs macOS 15+ and Apple silicon.

```
pip install "mlx-vlm>=0.6.15" fastapi uvicorn pydantic
```

Keep the version floor. mlx-vlm 0.5.0 cannot load these weights.
mlx-vlm is a community project, not Apple's. Test before upgrading.

## Run

```
python -m agent.providers.server
```

It serves `http://127.0.0.1:8080/v1` by default.

The other choice is `mlx_vlm.server`, which multimodal clients can also use:

```
python -m mlx_vlm.server --model mlx-community/gemma-4-e2b-it-4bit \
    --host 127.0.0.1 --port 8080 --max-kv-size 16384
```

Pass `--host`. Its default of `0.0.0.0` publishes an unauthenticated model to your network.
It also has no constrained fallback for tool calls.

## Check after upgrading mlx-vlm

1. The tool parser import: `mlx_vlm/tool_parsers/gemma4.py`, `parse_tool_call(text, tools=None)`. Check with `python -c "import mlx_vlm.tool_parsers as t; print(dir(t))"`.
2. `enable_thinking` still reaches the chat template.

## Settings

The model id, host, port and KV size are in `.env`. Sampling and token limits are in `config.toml`.

**Model:** the QAT 4-bit weights are better than a plain 4-bit quant of the same size.
Other options are `mlx-community/gemma-4-e2b-it-4bit` and `lmstudio-community/gemma-4-E2B-it-MLX-4bit`.

**Case matters on `mlx_vlm.server`:** it treats the name as a model to load. A different case reloads the weights, about 12s per request.

**KV cache size:** only 7 of the 35 layers grow with it, at about 14 KB per token.

| `SERVER_MAX_KV_SIZE` | Memory |
|---|---|
| 4096 | 73 MB |
| 16384 | 250 MB |
| 65536 | 954 MB |

One browser snapshot is about 2.4K to 3.2K tokens. At 4096, one snapshot pushed out the system instruction and the question. 16384 holds about 5 snapshots. Prefill time grows with size, so raise it only if recall is the problem.

**Sampling:** chat uses Google's recommended values. Constrained output uses temperature 0.

## Notes for an M1 Air

- **Memory:** weights are about 1.5 to 2 GB. The KV cache is what runs out of memory. If you see a "model that requires..." warning, run `sudo sysctl iogpu.wired_limit_mb=N`, with N below your total RAM in MB.
- **Thinking and grammars:** forcing a JSON grammar during reasoning can fail or run to `max_tokens`. Thinking stays off on the constrained path. For both, do two passes, or try mlx-vlm's `ThinkingAwareLogitsProcessor`.
- **Tool parser bugs:** the parser has raised "No function provided." on valid calls. The constrained fallback turns that into a slow request, not a 500.
- **Images:** one image is about 280 KV cache tokens and tens of seconds of prefill, on every request, because the server keeps no state.
- **Grammars constrain shape, not truth:** a small model will invent a plausible value for a required field. Prefer optional fields where "unknown" is a real answer.
- **Speed:** Gemma 4 ships a small drafter for speculative decoding (`gemma-4-e2b-it-assistant-bf16`). Get correctness first.
- **Audio:** E2B has an audio tower, and `stream_generate` takes `audio=`. Extend `collect_images()` and pass the extra argument.

## Client example

```python
from openai import OpenAI
from pydantic import BaseModel

client = OpenAI(base_url="http://127.0.0.1:8080/v1", api_key="unused")


class Invoice(BaseModel):
    vendor: str
    total: float
    currency: str


r = client.chat.completions.create(
    model="gemma-4-e2b",
    messages=[{"role": "user", "content": "Acme Ltd, 249.99 EUR"}],
    response_format={
        "type": "json_schema",
        "json_schema": {"name": "invoice", "schema": Invoice.model_json_schema()},
    },
)
invoice = Invoice.model_validate_json(r.choices[0].message.content)

r = client.chat.completions.create(
    model="gemma-4-e2b",
    messages=[{"role": "user", "content": "Weather in Frankfurt?"}],
    tools=[
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Current weather for a city.",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        }
    ],
)
print(r.choices[0].message.tool_calls)
```

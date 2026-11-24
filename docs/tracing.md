# Tracing with Phoenix

Each question to the agent becomes one trace in Phoenix.

## Start Phoenix

```sh
docker compose up -d
```

- Phoenix runs from `compose.yaml` on `http://localhost:6006`.
- `PHOENIX_COLLECTOR_ENDPOINT` in `.env` must point there.
- Auth is off, so the port only listens on `127.0.0.1`.
- Traces are kept in the `phoenix-data` volume. `docker compose down` keeps them, and `docker compose down -v` deletes them.
- `docker compose down -v` also deletes your memories. See `docs/memory.md`.
- The same command starts Postgres, so `POSTGRES_PASSWORD` must be set in `.env`.

## See the traces

1. Start the agent: `uv run python -m src.main`.
2. Ask a question, such as "Who produced Bohemian Rhapsody?".
3. Open `http://localhost:6006` and choose the `music-agent` project.

A trace looks like this:

```
run_loop        agent   the question and the answer, total tokens
├─ llm.chat     llm     messages sent, reply, tool calls, tokens, model
├─ search_music tool    arguments and result
├─ llm.chat     llm
├─ get_credits  tool
└─ llm.chat     llm
```

- `llm.chat` spans are written by `agent/llm_service.py`, so they work for every provider, including Gemini.
- They leave out attachments and Gemini thought signatures.
- A model failover or retry shows as an event on the `llm.chat` span.
- Grounding verdicts show as `grounding_checked` events on the `run_loop` span, one set per round. See `docs/tool_grounding.md`.

Each tool span also has:

- `tool.id`: the provider's call ID. Use it to find the `llm.chat` message that made the call. Gemini sends no ID, so the agent builds one, and identical calls get the same one.
- `evidence.id`: the result's ID in the session, such as `E3`. It never repeats, and sub-agents share the count. The model sees it as `<tool_result id="E3">`.

## When Phoenix is down

- At startup the agent checks Phoenix once (`tracing_probe_timeout_s` in `config.toml`).
- If Phoenix does not answer, the agent logs one warning and runs with tracing off.
- Start Phoenix, then restart the agent to trace again.
- If Phoenix stops while the agent runs, spans are dropped with exporter warnings. Answers are not slowed down.

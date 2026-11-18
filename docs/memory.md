# Memory

The agent remembers the user across chats. Memories live in Postgres with pgvector. A local embedding model turns them into vectors for search.

## Set up

1. Pick a database password and put it in `.env`. Hex needs no escaping in the URL.
   ```sh
   openssl rand -hex 16
   ```
   ```
   POSTGRES_PASSWORD=<the password>
   DATABASE_URL=postgresql://music:<the password>@127.0.0.1:5432/music
   ```
2. Start Postgres. This also starts Phoenix.
   ```sh
   docker compose up -d
   ```
3. Download the embedding model. The code expects `model.onnx`, `model.onnx_data` and `tokenizer.json` in one folder, so move the ONNX files up.
   ```sh
   D=agent/memory/models/onnx-community/embeddinggemma-300m-ONNX
   uvx --from huggingface_hub hf download onnx-community/embeddinggemma-300m-ONNX \
     onnx/model.onnx onnx/model.onnx_data tokenizer.json --local-dir $D
   mv $D/onnx/model.onnx $D/onnx/model.onnx_data $D/ && rmdir $D/onnx
   ```
   The model is about 1.2 GB. Git ignores `agent/memory/models/`.
4. Start the agent: `uv run python -m src.main`. The agent creates the schema on startup.

Notes:
- Postgres listens on `127.0.0.1` only.
- Without the model, memory still works, but vector search is off. The app logs "Memory embedder unavailable".
- Without `DATABASE_URL`, or with Postgres down, the agent runs without memory and logs one warning.

## How the CLI uses memory

- **Reading.** At the start of each question, the agent loads the standing preferences (`memory_injected_types`) into the system prompt under "About this user". For anything else, the model calls `search_memory` or `list_facts` when it needs them.
- **Writing.** `MemoryWriter` asks the model what to remember. It runs after every `memory_flush_every_turns` questions, after `memory_max_age_seconds`, and when you quit the CLI.
- **Whose memories.** One user for now: `memory_default_user_id` in `config.toml`.
- **Turning writing off.** Set `memory_enabled = false` in `config.toml`. Reading still works.

## Look at the memories

```sh
docker compose exec postgres psql -U music -d music \
  -c "SELECT id, memory_type, confidence, content FROM memory.active_memories ORDER BY id"
```

- `memory.user_memories` is an append-only log. Rows are never changed or deleted.
- `memory.active_memories` shows only the rows that still count.

## Reset

- `docker compose down` keeps the memories.
- `docker compose down -v` deletes them. It also deletes the Phoenix traces.

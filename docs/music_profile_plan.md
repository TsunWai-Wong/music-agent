# Plan: music profile from Spotify

Status: draft, 2026-11-16.

## Goal

The agent learns the user's music taste from Spotify. It saves the taste in long-term memory. Later answers use it.

```
You:   Build my music profile.
Agent: Done. I read your Spotify history and saved 24 facts.
       Long-time favourites: Radiohead, Mitski, Cocteau Twins.
       Lately into: Fishmans, Mk.gee.
       Main genres: shoegaze, indie rock, city pop.

(a new chat, days later)
You:   Recommend me an album for tonight.
Agent: (reads the profile first, then answers)
```

## Decisions

Change these before you start, if you disagree.

| Question | Decision |
|---|---|
| Skill layout | One skill, one folder: `SKILL.md` plus a `scripts/` folder. This is the standard Agent Skills layout. |
| Where scripts run | On the host for the MVP. The sandbox comes later. |
| Users | One user for the MVP. |
| Spotify token | A refresh token in `.env`. You get it once, by hand. |
| How facts reach memory | The script prints JSON. The harness saves it. Facts never pass through the model. |
| How to store the profile | Many short facts. One fact per memory row. |
| How to find Spotify rows again | A new `source` column on memory rows. |
| Who writes the facts | Code, not the LLM. The same input always gives the same facts. |
| How the agent reads the profile | Normal recall, plus a `list_facts` tool. |
| Which Spotify data | Top artists and top tracks only. Scope: `user-top-read`. |

## Rules for every step

- Follow `AGENTS.md`.
- App settings go in `src/config.py`. Each one also goes in exactly one place: `.env.example` (URLs, secrets) or `config.toml` (limits, paths).
- Skill scripts follow `AGENTS.md` too. They import nothing from `src/` or `agent/`, so they work in other harnesses.
  - They read URLs and secrets from env vars.
  - They read limits from CLI arguments.
- Script env vars go in `.env.example`, under a heading for their skill. They are not `Settings` fields, because the app never reads them. This is a small exception to `AGENTS.md`. Add a note about it there.

## The big picture

```
User: "Build my music profile."
  │
  ▼
load_skill("build-music-profile")
  │   SKILL.md goes into the instruction
  ▼
run_skill_script("build-music-profile", "spotify_facts.py", [...])   agent/skill_scripts.py
  │   runs: uv run --script skills/build-music-profile/scripts/spotify_facts.py ...
  │   env:  only the Spotify variables from .env
  │   stdout (facts as JSON) is saved to a file, named by an output_id
  ▼
MemoryWriter.after_tool (no tool call)                               agent/memory/memory_writer.py
  │   sees a fact file, diffs it with the stored Spotify facts, then writes
  ▼
Postgres + pgvector
```

The skill folder:

```
skills/build-music-profile/
  SKILL.md                 name and description at the top, then instructions
  scripts/
    spotify_login.py       you run it once, by hand. It prints a refresh token.
    spotify_facts.py       the agent runs it. It prints facts as JSON.
```

What is portable, and what is not:

- **Portable:** the whole skill folder. Claude Code, Codex and other harnesses can read `SKILL.md` and run the script.
- **Ours:** `run_skill_script`, the fact saving in `MemoryWriter`, `list_facts` and the memory store. Another harness needs its own way to save the facts.

## Step order

```
Step 1 ─► Step 2 ─► Step 3 ─► Step 4 ─┐
  │                                   ├─► Step 9 ──┐
  └─────► Step 5 ─────────────────────┤            │
                                      └─► Step 10 ─┼─► Step 11
Step 6 ─► Step 7 ─► Step 8 ────────────────────────┘
```

There are three tracks that can run at the same time:
- Harness: Steps 1 to 4.
- Memory: Step 5.
- Script: Steps 6 to 8.

---

## Step 1: Run Postgres with pgvector

**Why:** Memory needs a database. `DATABASE_URL` is empty now. The embedding model is also missing, so vector search is off.

**Do:**
- Add a `postgres` service to `compose.yaml`. Use the `pgvector/pgvector` image. Bind the port to `127.0.0.1` only.
- Read the database password from `.env`. Add a placeholder to `.env.example`.
- Set `DATABASE_URL` in `.env`.
- Download `onnx-community/embeddinggemma-300m-ONNX` into `EMBEDDING_MODEL_PATH`.
- Write the setup steps in a new `docs/memory.md`.

**Done when:**
- `docker compose up -d` starts Postgres.
- `UserMemoryStore.ensure_schema()` runs with no error.
- The app does not log "Memory embedder unavailable".

**Needs:** nothing.

---

## Step 2: Turn on memory and skills in the CLI

**Why:** The agent supports memory and skills. But `src/main.py` does not pass them in. Also, no tool lets the model load a skill.

**Do:**
- In `build_agent()`, call `build_memory()`.
  - Register the writer as middleware.
  - Pass the store and the user id to `Agent`.
- If `DATABASE_URL` is empty, run without memory. Log one warning.
- Build a `SkillRegistry` and pass it to `Agent`.
- Register `load_skill` and `unload_skill` as tools. Their docstrings already work as tool descriptions.
- Create the `skills/` folder.

**Done when:**
- Say "I prefer short answers." Start a new chat. The agent still knows it.
- Put a test skill in `skills/`. The agent shows it in its menu and can load it.

**Needs:** Step 1.

### How it works: skills

- A skill is one folder in `skills/`. The folder name is the skill name.
- `SKILL.md` starts with a short YAML block called "frontmatter":
  ```markdown
  ---
  name: build-music-profile
  description: Build or update the user's music profile from Spotify. Use when the user asks to build, update or refresh their profile.
  ---
  ```
- The agent sees only a menu: each skill's name and description.
- When a question fits, the model calls `load_skill(name)`.
- The full `SKILL.md` then goes into the system instruction. It stays there until unloaded. Compaction does not remove it.
- `SKILL.md` is cut at `skill_doc_max_chars` (4000). Keep it short.
- `SKILL.md` holds the instructions. Code lives in `scripts/`. `SKILL.md` names each script the agent should run, and with which arguments.

---

## Step 3: Use the standard skill format

**Why:** Other harnesses read `name` and `description` from the frontmatter. Our loader reads the first `# ` heading instead.

**Do:**
- In `agent/skills.py`, read `name` and `description` from the frontmatter. Add `pyyaml` as a direct dependency.
- If `name` does not match the folder name, skip the skill and log a warning.
- Remove the `schema.json` code. Nothing uses it, and scripts replace it.

**Done when:**
- A test skill with frontmatter shows in the menu with its description.
- Copy the same folder to `.claude/skills/`. Claude Code lists it too.

**Needs:** Step 2.

### How it works: running a script

`run_skill_script` is one generic tool. It can run a script from any skill.

1. The model calls `run_skill_script(skill, script, args)`.
2. The harness checks the request:
   - The skill must be loaded.
   - The file must sit directly in `skills/<skill>/scripts/`. A path with `../` is refused.
3. The harness runs `uv run --script <file> <args>`.
   - `uv` reads the script's dependency list from a comment block at its top (PEP 723). It installs them in a private environment. No setup is needed.
   - No shell is used. The arguments are passed as a list, so the model cannot add extra commands.
   - On timeout, the harness kills the script's whole process group. Killing only `uv` leaves its Python child running.
4. The script gets only the env vars listed for its skill in `config.toml`, plus `skill_script_base_env` (`PATH` and `HOME`). It never sees the LLM keys.
5. If the exit code is 0, the harness saves stdout to a file and returns an `output_id`. Otherwise `output_id` is null. It also returns the exit code, the end of stderr, and the start of stdout.
6. The model passes the `output_id` to the next tool.

Why an `output_id`? The facts never pass through the model. A small model like Gemma may drop or change lines when it copies 30 facts.

Safety: on the host, a script runs with your user rights. It can read your files. Only put trusted code in `skills/`. The model can pick a skill, a script and arguments, but it cannot write a new script.

---

## Step 4: Add the `run_skill_script` tool

**Why:** The agent needs one generic way to run a skill's script.

**Do:**
- Add `agent/skill_scripts.py` with a `SkillScriptRunner` class. Its `run_skill_script(skill, script, args)` method is the tool.
- Follow the checks in "How it works: running a script".
- Use `subprocess.Popen` with a list of arguments, no shell and `start_new_session=True`. On timeout, kill the process group with `os.killpg`. `subprocess.run` kills only `uv`, and the script keeps running.
- Read env var values from `.env` with `dotenv_values()`. `Settings` does not copy `.env` into `os.environ`.
- Add to `config.toml`:
  ```toml
  skill_script_commands = { ".py" = ["uv", "run", "--script"], ".sh" = ["bash"] }
  skill_script_timeout_seconds = 60
  skill_script_output_max_chars = 2000
  skill_output_dir = ".cache/skill_outputs"
  skill_script_base_env = ["PATH", "HOME"]

  # Env vars each skill's scripts may see, besides skill_script_base_env.
  [skill_script_env]
  build-music-profile = [
    "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN",
    "SPOTIFY_TOKEN_URL", "SPOTIFY_API_URL",
  ]
  ```
- Register the tool in `src/main.py`. It is not parallel-safe.

**Done when:**
- A test script that prints `hello` runs. The tool returns exit code 0 and an `output_id`. The output file exists.
- Unknown skills, unloaded skills and `../` paths are refused.
- A test script that prints its env shows no `OPENAI_API_KEY` or `GEMINI_API_KEY`.
- A script that runs too long is stopped by the timeout.

**Needs:** Step 3.

### How it works: memory

- All memories live in one table: `memory.user_memories`.
- Rows are never changed or deleted. The table is an append-only log.
  - Add: insert a new row.
  - Update: insert a new row that points to the old one (`supersedes_id`).
  - Delete: insert a "tombstone" row with no content.
- The view `memory.active_memories` shows only the rows that still count.
- Each row has a type:
  - `directive`: how to answer. "Keep answers short."
  - `profile`: who the user is. Never expires.
  - `current`: what is true right now. Expires after 90 days.
  - `event`: something that happened on a date.
- Each row has a confidence: 3 = the user said it, 2 = implied, 1 = a guess.
- Each row has an `embedding`. It is a list of 768 numbers that captures the meaning of the text. pgvector uses it to find rows with a similar meaning.
- Today, only `MemoryWriter` writes memories. After a chat, it asks the LLM what to remember. This plan adds a second path: it saves the facts a skill script prints.

---

## Step 5: Tag memory rows with a source

**Why:** A re-sync must replace old Spotify facts. It must never touch facts from chat. So each row must say where it came from.

**Do:**
- In `agent/memory/schema.sql`, add this line before the view:
  `ALTER TABLE memory.user_memories ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'chat';`
  It must come before the view, so the view picks up the new column.
- In `memory_store.py`, add `source` to `_COLUMNS` and `INSERT_SQL`.
- Store a `source` on every insert. `add_memory()` is for chat, so it uses `chat`.
- Add an optional `source` filter to `list_active()`.
- A tombstone keeps the source of the row it retires.

**Done when:**
- Running the schema twice gives no error.
- Old rows show `source = 'chat'`.
- `list_active(user_id, source="spotify")` returns only Spotify rows.

**Needs:** Step 1.

### How it works: Spotify login

Spotify data about a person is private. The user must agree first. This is called OAuth.

1. The login script opens a Spotify page in the browser.
2. You log in and click "Agree".
3. Spotify sends the browser back to `SPOTIFY_REDIRECT_URI` with a one-time `code`.
4. The script swaps the code for two tokens:
   - Access token: sent with each API call. It lasts 1 hour.
   - Refresh token: gets a new access token. It lasts until you revoke it.
5. The script prints the refresh token. You paste it into `.env`.

Each time `spotify_facts.py` runs, it swaps the refresh token for a fresh access token.

We use the normal Authorization Code flow, with the client secret. The secret stays on your machine, in `.env`. We don't use PKCE: with PKCE, Spotify replaces the refresh token on every use, so it can't live in `.env`.

---

## Step 6: Get a Spotify refresh token

**Why:** The script needs a token to read your top artists and tracks.

**Do:**
- Add `skills/build-music-profile/scripts/spotify_login.py`. You run it once, by hand. The agent never runs it.
  - It opens the browser and catches the redirect on a small local server.
  - It swaps the code for tokens and prints the refresh token.
  - It takes the scopes as a CLI argument: `--scopes user-top-read`.
- Run it with your `.env`:
  `uv run --env-file .env --script skills/build-music-profile/scripts/spotify_login.py --scopes user-top-read`
- Add to `.env.example`, under a "Skill: build-music-profile" heading:
  `SPOTIFY_REFRESH_TOKEN`, `SPOTIFY_AUTH_URL`, `SPOTIFY_TOKEN_URL`, `SPOTIFY_API_URL`.
  `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and `SPOTIFY_REDIRECT_URI` exist already. Move them under the same heading.
- In the Spotify dashboard:
  - Add the redirect URI. Use `127.0.0.1`, not `localhost`. Spotify rejects `localhost`.
  - Add your account under "User Management". Apps in development mode only work for listed users.

**Done when:**
- The command opens the browser and prints a refresh token.
- The token in `.env` still works the next day.

**Needs:** nothing.

---

## Step 7: Read top artists and tracks in the script

**Why:** This is the raw input for the profile.

**Do:**
- Add `skills/build-music-profile/scripts/spotify_facts.py`.
- Put a PEP 723 block at the top. It lists the Python version and `httpx`.
- Read `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`, `SPOTIFY_TOKEN_URL` and `SPOTIFY_API_URL` from the env.
  - If one is missing, print which one to stderr and exit with code 2.
- Swap the refresh token for an access token.
- Call `GET /me/top/artists` and `GET /me/top/tracks`, each for `short_term` (about 4 weeks) and `long_term` (about 1 year).
  - `--fetch-limit` sets how many items to read per call. The API maximum is 50.
- On HTTP 429 (too many requests), wait `Retry-After` seconds and try once more.
- If the token response has a new refresh token, print a warning to stderr.
- For now, print the four lists as JSON. Step 8 changes the output to facts.

**Done when:**
- `uv run --env-file .env --script skills/build-music-profile/scripts/spotify_facts.py --fetch-limit 10` prints your top artists and tracks.
- An artist with no genres does not break anything.
- With no `SPOTIFY_REFRESH_TOKEN`, it exits with code 2 and a clear message.

**Needs:** Step 6.

### How it works: from data to facts

The script turns lists into short sentences. Each sentence becomes one memory row.

| Spotify data | Fact | Type |
|---|---|---|
| `long_term` top artists | `Long-time favourite artist: Radiohead.` | profile |
| `long_term` top tracks | `Long-time favourite song: "Karma Police" by Radiohead.` | profile |
| Genres of all top artists, counted | `Often listens to: shoegaze.` | profile |
| Release years of top tracks, grouped by decade | `Often listens to music from the 1990s.` | profile |
| `short_term` artists not in `long_term` | `Lately into: Mitski.` | current |
| `short_term` top tracks | `Lately playing a lot: "Washing Machine Heart" by Mitski.` | current |

Rules:
- One fact per sentence. Short text gives better vector search.
- No rank numbers in the text. Radiohead moving from #1 to #2 is not a change.
- Confidence is 2 (implied). Listening shows taste, but the user did not say it.
- The same input always gives the same facts. The diff in Step 9 needs this.

The output looks like this. Each fact has the same fields as `MemoryContent`, so the harness can check it with pydantic.

```json
{
  "source": "spotify",
  "facts": [
    {"content": "Long-time favourite artist: Radiohead.", "memory_type": "profile", "confidence": 2},
    {"content": "Lately into: Mitski.", "memory_type": "current", "confidence": 2}
  ]
}
```

---

## Step 8: Turn the data into facts in the script

**Why:** Memory stores text, and the agent reads text.

**Do:**
- In `spotify_facts.py`, add `extract_facts()`. Make it a pure function: no API calls, no env vars. This makes it easy to test.
- Follow the table above.
- Take the limits as CLI arguments: `--artists`, `--tracks`, `--genres`, `--decades`, `--rising`.
- Print the JSON shown above to stdout. Print nothing else to stdout. Logs go to stderr.
- Add tests in `tests/skills/test_spotify_facts.py`. Load the script with `importlib`, because it is not a package. Add `pytest` as a dev dependency.

**Done when:**
- Unit tests with fixed input give the expected facts.
- The same input run twice gives the same list, in the same order.
- The real run prints valid JSON.

**Needs:** Step 7.

### How it works: the diff

Saving facts does not wipe everything and write it again. It compares.

```
New facts from the script:  A  B  D
Stored Spotify facts:       A  B  C

A, B  →  same text. Do nothing.
C     →  gone now. Insert a tombstone.
D     →  new. Add it.
```

- Facts are compared by exact text.
- Only rows with the same `source` take part. Chat memories are never touched.
- The log keeps the full history. Later, we can show how the user's taste changed.

---

## Step 9: Save facts automatically

**Why:** The facts must get from the script's output into memory, without passing through the model. The agent should not need a tool call to save them.

**Do:**
- In `memory_store.py`, add `replace_facts(user_id, source, facts)`. It runs the diff and returns how many facts were added, removed and kept.
- In `MemoryWriter`, add an `after_tool` hook:
  - If a tool result has an `output_id`, read that saved stdout.
  - If it is a valid fact file (`source` and `facts`), call `replace_facts()`.
  - Add the counts to the tool result as `saved_facts`.
  - Leave anything else alone. `SkillScriptRunner` stays generic and knows nothing of memory.
- `replace_facts()` refuses `source = "chat"`, so a script can never wipe chat memories.
- Register the writer before `ToolResultSanitizer`, so it reads the raw tool output.
- Take the user id from the agent.
- Update the note in `agent/memory/__init__.py`.

**Done when:**
- The first run of the script adds all the facts.
- A second run with the same facts adds 0 and removes 0.
- Chat memories are the same before and after.
- Output that is not a fact file is left unchanged and writes nothing.

**Needs:** Steps 4 and 5.

### How it works: recall

The agent reads memory in two ways.

1. **Automatic recall.** At the start of each question, the agent adds the directives to the prompt (`Agent._recall_memories`).
2. **Tool calls.** The model calls `list_facts("spotify")` when it needs the whole profile, and `search_memory` to find anything else.

Why not search automatically? "Recommend me something" does not look like "Long-time favourite artist: Radiohead." Vector search may miss it, and on other questions it adds facts that don't help.

---

## Step 10: Add the `list_facts` tool

**Why:** The agent needs the whole profile before it recommends music.

**Do:**
- In `agent/memory/memory_tools.py`, add `list_facts(source)`. It returns the active facts from one source, grouped by type.
- Take the user id from the agent, as in Step 9.
- Add one line to `prompts/music.md`: "Before you recommend music, call list_facts with source "spotify"."

**Done when:**
- Ask "What do you know about my taste?" The agent calls `list_facts`.

**Needs:** Steps 2 and 5.

---

## Step 11: Write the skill

**Why:** The skill tells the agent when to build the profile, how to run it, and how to talk about it.

**Do:**
- Create `skills/build-music-profile/SKILL.md`. Keep it under 4000 characters. A starting point:

  ````markdown
  ---
  name: build-music-profile
  description: Build or update the user's music profile from their Spotify listening. Use when the user asks to build, update or refresh their music profile, or wants recommendations and has no profile yet.
  ---

  # Build music profile

  ## Steps
  1. Run the script:
     run_skill_script("build-music-profile", "spotify_facts.py",
       ["--fetch-limit", "50", "--artists", "10", "--tracks", "10",
        "--genres", "5", "--decades", "2", "--rising", "5"])
  2. If the exit code is not 0, read stderr.
     If a Spotify variable is missing, tell the user to run this, then stop:
     `uv run --env-file .env --script skills/build-music-profile/scripts/spotify_login.py --scopes user-top-read`
     Never run spotify_login.py yourself.
  3. The facts are saved for you. The result's saved_facts says
     how many were added and removed.
  4. Call list_facts("spotify").
  5. Tell the user what you found in 3 to 5 short lines:
     long-time favourites, what they play lately, main genres.
     Say how many facts were added and removed.

  ## Don't
  - Don't add facts that are not in the profile.
  - Don't show Spotify ids.
  ````

**Done when** (the full test):
1. `SPOTIFY_REFRESH_TOKEN` is set in `.env`.
2. Start the agent. Say "Build my music profile."
3. The agent loads the skill, runs the script, saves the facts and reports.
4. The Phoenix trace shows `load_skill`, `run_skill_script` and `list_facts`.
5. Start a new chat. Ask "Recommend me an album." The answer fits your taste.
6. Copy the skill folder to `.claude/skills/`. Claude Code can run `spotify_facts.py` with the same command.

**Needs:** Steps 8, 9 and 10.

---

## Not in the MVP

- **The sandbox.** Later, `run_skill_script` runs scripts in `docker_sandbox`. The env list in `[skill_script_env]` says what to pass in. The network is turned on only for skills that need it.
- **More than one user.** Each user needs a refresh token stored in Postgres, a web login, and a lock around the diff. Spotify's development mode also allows only a short list of users. Last.fm may be the easier source for many users.
- Recently played songs, saved songs, followed artists and playlists.
- Genres from Last.fm when Spotify has none.
- A taste summary written by the LLM.
- An automatic refresh when the profile gets old.
- Cleaning up old files in `skill_output_dir`.
- Audio features such as energy and mood. Spotify closed this API to new apps in November 2024.

## Known limits

- Scripts run on the host with your user rights. Only put trusted code in `skills/`.
- If the user rejects a Spotify fact in chat, the next sync may add it back. Chat corrections are not linked to Spotify facts yet.
- Spotify has no genres for some artists. Those artists add no genre facts.
- If you revoke the app in Spotify, the refresh token stops working. Run the login script again.

# Personal Agent in Music

A personal assistant that finds songs and concerts, explains the story behind a song, and manages your Spotify playlists.

## Features

- **Music search:** finds songs, credits, charts, awards, concerts, live versions and covers.
- **Song stories:** a sub-agent researches one song or album in depth.
- **Spotify control:** controls playback and edits your playlists.
- **Memory:** remembers your taste from one chat to the next.
- **Grounding check:** every fact must cite a tool result. Claims that fail are fixed or removed.
- **Scheduled tasks:** checks for news (e.g. a new tour) and messages you only when something is new.
- **Model fallback:** tries the next model when one is down or rate limited.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and a [Gemini API key](https://aistudio.google.com/apikey).

1. Copy the settings file.

   ```bash
   cp .env.example .env
   ```

2. Set these values in `.env`.

   ```bash
   APP_USER_AGENT="music-agent/0.1 (https://github.com/you/music-agent)"
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=<your key>
   ```

3. Start the chat, and ask a question such as "Who produced Bohemian Rhapsody?".

   ```bash
   uv run python -m src.main
   ```

Song search, credits and awards work without more keys. The rest is in [Optional setup](#optional-setup).

## How it works

```mermaid
flowchart LR
    Q[Question] --> G[Input guard]
    G --> A[Agent]
    A <--> T[Tools]
    A <--> M[(Memory)]
    A --> C{Grounding gate}
    C -- claim failed --> A
    C -- claims pass --> R[Answer]
```

1. The input guard refuses messages that are off-topic or try to change the instructions.
2. The agent calls tools. Each result gets an evidence ID, such as `E3`.
3. The agent writes its answer as a list of claims. Each fact cites the IDs behind it.
4. The grounding gate checks the claims. Failed claims go back to the agent for up to 2 rounds, then they are removed.

## Optional setup

The agent runs without these. Each one turns on a feature.

| Feature | What it needs | Guide |
|---|---|---|
| Memory | Docker, `DATABASE_URL` and an embedding model | [docs/memory.md](docs/memory.md) |
| Scheduled tasks | Docker, `DATABASE_URL` and `scheduler_tasks.toml` | [docs/scheduler.md](docs/scheduler.md) |
| Spotify | A Spotify app and one login | [.env.example](.env.example) |
| Web, news and image search | `BRAVE_SEARCH_API_KEY` | [.env.example](.env.example) |
| Concerts | `TICKETMASTER_API_KEY` | [.env.example](.env.example) |
| Charts | `LASTFM_API_KEY` | [.env.example](.env.example) |
| Live versions and covers | `YOUTUBE_API_KEY` | [.env.example](.env.example) |
| Tempo and key of a song | `ffmpeg` | [docs/audio_accuracy.md](docs/audio_accuracy.md) |
| Input guard and full grounding check | `DECIDER_URL` | [.env.example](.env.example) |
| Skill scripts in a sandbox | Docker | [docs/sandbox.md](docs/sandbox.md) |
| Tracing with Phoenix | Docker | [docs/tracing.md](docs/tracing.md) |
| A local model on a Mac | Apple silicon | [docs/server_notes.md](docs/server_notes.md) |

## Evaluation

| What was tested | Test | Result |
|---|---|---|
| [Grounding check](docs/tool_grounding.md) | 63 claims | 59 right verdicts |
| [Tempo of a song](docs/audio_accuracy.md) | 20 songs | 14 right, or 16 if half and double tempo count |
| [Key of a song](docs/audio_accuracy.md) | 20 songs | 10 exact, and 5 more were close (a fifth away) |

The grounding verdicts were written using 45 of the 63 claims. So the score on new claims may be lower.

### Comparing models

Each model got the same question: "5 songs that have similar vibes as ironic".

| Model | Runs | Time | Ran out of steps |
|---|---|---|---|
| Gemini 3.5 Flash-Lite | 5 | 9 to 32 s | 3 times |
| Gemini 3.5 Flash | 2 | 45 to 257 s | never |
| gpt-6.1-terra | 2 | 11 to 29 s | never |
| gpt-6-luna | 2 | 9 to 21 s | once |

gpt-6.1-terra did best overall. Flash gave the best answers, but it is too slow for a chat. This is a small test with one question.

## Project structure

- `agent/`: the agent loop, models, memory, guardrails and tracing.
- `src/`: the music tools, the services behind them and the chat.
- `scheduler/`: scheduled tasks, monitor tools and the notify gate.
- `skills/`: instructions and scripts the agent loads when it needs them.
- `prompts/`: all prompts.
- `config.toml`: limits and defaults.

## Technical details

### Checking every fact

- **Problem:** A small model can make things up. It can also claim an action it never did.
- **Solution:** Code checks the evidence IDs first. Then a decider model compares each claim with the tool results. It picks one verdict, such as "supported", "not found" or "not done".
- **Result:** The decider was right for 59 of 63 test claims.

### Sending only new news

- **Problem:** A daily task can send the same news again and again.
- **Solution:** Code remembers the links and pages from earlier runs. The agent sees only what is new. Then the answer gets a novelty score from 0 to 1. It is sent at 0.5 or above.
- **Result:** In a real test, a new tour scored 0.99 and was sent. The next run found nothing new. It scored 0.03 and stayed silent.

### Remembering your taste

- **Problem:** A model forgets everything when a chat ends.
- **Solution:** The agent saves facts about you in PostgreSQL. It does this every 6 questions, and when you quit. Each fact is turned into a vector, a list of numbers that stands for its meaning. The agent can then search by meaning.
- **Good to know:** The vectors are made on your own computer.

### Running scripts safely

- **Problem:** A skill can run scripts. A bad script could harm your computer.
- **Solution:** Each script can run in its own Docker container. It has little memory and sees only its own folder. It has no network, unless the skill needs it.
- **Good to know:** This is off by default. Set `SKILL_SCRIPT_BACKEND=docker` to turn it on.

### When a model is down

- **Problem:** A model can be down or rate limited.
- **Solution:** List several models in `LLM_CHAIN`. The agent tries them in order. A model that fails rests for a while.

## Checks

```bash
uv run ruff check .
uv run mypy
uv run pytest
```

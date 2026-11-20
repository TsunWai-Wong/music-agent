# Scheduler

`scheduler/` runs agent tasks on a schedule. The scheduler stays small: it fires a task, runs a fresh agent on the task's prompt, sends the answer if the agent's notify gate allows it, and saves what the run saw.

The work happens inside the agent, with two parts that only scheduled runs get:

- **Monitor tools** (`monitor_tool`, `monitor_webpage`): like Perplexity's search and page monitors. They compare what the agent finds with what earlier runs saw, and return only what is new.
- **The notify gate** (`NotifyGate`): a middleware. It tells the agent the task's rule and earlier messages, then rates the novelty of the answer to decide if it is sent.

So a task can be generic, like ChatGPT's scheduled tasks, or specific, like a Perplexity monitor. The prompt decides which: it can ask for anything, or name the exact monitor calls to make.

## Settings

| Setting | Where | What it does |
|---|---|---|
| `scheduler_tick_seconds` | `config.toml` | How often the clock looks for due fires. |
| `scheduler_max_workers` | `config.toml` | Runs that can happen at once. |
| `scheduler_run_deadline_seconds` | `config.toml` | How long one run may take. |
| `scheduler_lease_seconds` | `config.toml` | When a stuck claim can be taken over. Must be longer than the deadline. |
| `scheduler_tasks_path` | `config.toml` | The task file that `python -m scheduler` loads. |
| `scheduler_log_level` | `config.toml` | The log level of `python -m scheduler`. |
| `scheduler_recent_messages` | `config.toml` | How many earlier messages a run reads. |
| `scheduler_recent_message_max_chars` | `config.toml` | The most of each earlier message it reads. |
| `scheduler_novelty_threshold` | `config.toml` | The lowest novelty score a `when_new` answer needs to be sent. |
| `scheduler_webpage_diff_context_lines` | `config.toml` | Unchanged lines shown around each change in a `monitor_webpage` diff. |
| `scheduler_webpage_diff_max_chars` | `config.toml` | The most of a diff the agent reads. |
| `url_tracking_params` | `config.toml` | Query params dropped from a URL before it is compared or stored. |
| `webpage_user_agent` | `config.toml` | The User-Agent sent when a page is read. |
| `webpage_text_max_chars` | `config.toml` | The most text kept from one page. `monitor_webpage` compares this much. |
| `fetch_webpage_max_chars` | `config.toml` | The most of a page's text the agent reads at once. |
| `rate_interval_web_s` | `config.toml` | The gap between page downloads. |
| `SCHEDULER_WEBHOOK_URL` | `.env` | Where `WebhookChannel` posts. Its timeout is `http_timeout_s`. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_API_URL` | `.env` | The bot and chat that `TelegramChannel` sends to. |
| `telegram_max_chars` | `config.toml` | Longer Telegram messages are cut to this. |
| `RESEND_API_KEY`, `RESEND_FROM`, `RESEND_TO`, `RESEND_API_URL` | `.env` | The account, sender and recipient that `ResendChannel` emails. |
| `DATABASE_URL` | `.env` | The Postgres that memory also uses. The store raises an error without it. |
| `DECIDER_URL` | `.env` | The decider rates novelty. Without it, the model does. |

## Start it

1. Start Postgres: `docker compose up -d postgres`. Set `DATABASE_URL` in `.env`.
2. Edit the task file, `scheduler_tasks.toml`.
3. Run `uv run python -m scheduler`.

Press Ctrl-C to stop. Runs that already started finish first, so this can take up to `scheduler_run_deadline_seconds`. Queued runs are dropped. A second Ctrl-C quits at once.

Tasks load once, at start. Restart after you change the file.

## The task file

Each `[[tasks]]` table is one task:

```toml
[[tasks]]
id = "eason-tour"
cron = "0 9 * * *"
tz = "Asia/Hong_Kong"
notify = "when_new"
channels = ["console"]
prompt = """Has Eason Chan announced a new tour? Use monitor_tool with
search_news and web_search, in English and in Chinese."""
```

| Field | What it does |
|---|---|
| `id` | A unique name. Runs and state are kept under it, so renaming a task starts its state over. |
| `cron` | When it runs. See [Cron](#cron). |
| `tz` | The time zone the cron is read in, such as `"Europe/London"`. |
| `prompt` | What the agent does. It is the run's question. |
| `notify` | `always` sends every answer. `when_new` sends only answers with something new. |
| `channels` | One or more of: `console` prints, `webhook` posts to `SCHEDULER_WEBHOOK_URL`, `telegram` sends from the bot, `resend` sends an email. |
| `user_id` | Optional. Whose Spotify and skill scripts the run uses. Without it, `memory_default_user_id`. |

A bad file stops the start. The error names the task and the field. Unknown fields and duplicate ids are errors too.

Tasks live in a file because nothing adds them at runtime yet. Adding tasks from chat needs a tasks table.

## A run

1. `run_task` claims the fire, and reads the task's newest messages.
2. `build_run` builds a fresh agent, with its own monitor tools and notify gate.
3. At the start, the gate adds the task's rule and earlier messages before the prompt.
4. The agent works. It uses the monitor tools to find what is new, and any other tool.
5. At the end, the gate decides if the answer is sent, and writes that on the run's log.
6. The runner sends the answer, then saves it and the monitor tools' state.

The answer is the message, with the task id as the subject. An empty answer is an error.

## The notify gate

`NotifyGate` (`notify_gate.py`) is a middleware on two seams:

- `on_run_start`: it adds the rule for `always` or `when_new` (`prompts/scheduled_always.md`, `prompts/scheduled_when_new.md`), with the earlier messages, newest first. So the agent knows what the user already got.
- `on_run_end`: with `always`, the answer is sent. With `when_new`, a rater gives the answer a **novelty** score from 0 to 1. The answer is sent if the score reaches `scheduler_novelty_threshold`.

The decision goes on the run's log, not on the gate, because middleware hold configuration only. `read_send_decision` reads it back. A run with no decision is an error, so a missing gate can't send or hide anything.

The rater (`novelty.py`) asks one question, from `prompts/novelty.md`: does the new message tell the user something the earlier messages did not?

- `DeciderNovelty`, when `DECIDER_URL` is set. The score is the decider's probability of yes. It is cheap, like the Decider that Perplexity's monitors use.
- `LLMNovelty` otherwise. One structured call, kept between 0 and 1. It uses `LLMService.generate_response`, which only the Gemini provider has now.

The decision never depends on the model calling a tool. `report_outcome` did, and runs failed when the model skipped it. The answer always exists, and the gate always runs.

## Monitor tools

`Monitor` (`monitor.py`) gives each run two tools. They read the task's saved state, and keep what this run saw in `seen_keys` and `snapshots`. The runner saves those after the send.

### monitor_tool

`monitor_tool(tool, arguments)` runs one read-only tool and returns only items this task has not seen before. Search tools, like `search_news`, and data tools, like `find_concerts`, work the same way. `arguments` is the tool's arguments as a JSON object.

- Each item is keyed by its URL in a standard form (`src/core/urls.py`). It lowercases the scheme and host, and drops the default port, the fragment, a trailing slash and the `url_tracking_params`. The rest of the query is sorted.
- Items with no URL are skipped.
- An item returned once counts as seen, in this run and later ones. So each item is reported once.
- Only tools registered as parallel-safe run. Those are the read-only ones, so `manage_playlist` can't be called through it.

Keys come from the data, never from the model. That is what made the old fingerprints drift.

Limit: a page whose URL was seen is not new again, even if it changes. Use `monitor_webpage` for that.

### monitor_webpage

`monitor_webpage(url)` reads a page and compares its text with the task's saved copy.

- The first read returns the text, with status `new`.
- An unchanged page returns status `same`.
- A changed page returns a unified diff, with status `changed`.
- A page that fails returns the error and keeps its saved copy.

The new text is saved even when the answer is not sent, so each change is reported once. The raw HTML is not kept. It changes on every load, and a hash of it can't show what changed.

## fetch_webpage

`fetch_webpage(url)` is a normal tool, so the chat agent has it too. It reads a page's text when a search snippet is not enough. `WebpageService` (`src/services/webpages.py`) drops scripts and styles and puts each block on its own line. The text is cut at `fetch_webpage_max_chars`, with a warning.

`WebpageAdapter` (`src/adapters/webpage.py`) downloads pages over plain HTTP and never caches them. The model picks the URLs, so `check_public_host` runs before every request, redirects included. It refuses anything that is not public http(s), such as `localhost`, the local network or cloud metadata addresses.

Limits:

- JavaScript does not run. A page built by JavaScript often has no text, and that is an error.
- Page text is untrusted. `ToolResultSanitizer` marks it as data, like every tool result.

## Send, then save

The runner sends the message first. Then `save_result` saves the message, the seen keys and the page texts in one transaction.

Each channel sends on its own. A failed one is logged and skipped, so it misses that message. If every channel fails, nothing is saved, and the run ends as `unsent`. The next run finds the same news and sends it again. This covers what the outbox (#50) was for, without a table.

A crash after the send but before the save can send a message twice. That is rare and acceptable.

## Errors

The code decides when a run failed, never the model. A run is an `error` when:

- the agent raises, or passes its deadline,
- the answer is empty,
- the run has no notify decision, or
- the rater fails.

An error sends a message only if the last finished run was not an error. So a source that is down for a week sends one message, not seven. Error messages are not kept in `messages`, so the agent and the rater never read them.

## Why each run is built fresh

`build_run` builds a new agent, monitor and gate for every fire. `Agent` itself is safe to share, but these are not:

- The monitor and the gate hold one run's state and history.
- `SkillRegistry` keeps its loaded skills in `_active`. A skill loaded by one run would show up in another run's instruction. So `build_scheduled_agent` calls `SkillRegistry.fork_registry()`. The catalog stays shared, but the loaded set does not.
- `Browser` wraps one Playwright page. Two runs cannot share it.

Each run also gets a new `Session`.

`build_scheduled_agent` in `src/main.py` builds the agent. It takes the run's tools and middleware, and the services the monitor shares, so both use the same rate limits. Its instruction is the music prompt, then `prompts/scheduled.md`. It has no input guard and no memory.

### Skill scripts

Each run builds its own script backend. That is fine with `SKILL_SCRIPT_BACKEND=host`, the default.

`DockerSandbox` should be shared instead. Its slot queue caps how many scripts run at once, but each instance has its own queue. So two runs in parallel can take the same slot, and with it the same container user and network. Pass one shared backend in before using Docker for scheduled runs (#48).

## Parts

| File | Job |
|---|---|
| `__main__.py` | `python -m scheduler`: loads the tasks, picks the rater and runs the `Scheduler`. `_build_run` builds each run. |
| `task_file.py` | `load_tasks` reads the task file into checked `TaskSpec`s. |
| `trigger.py` | When a task fires: `CronTrigger` or `OnceTrigger`. |
| `scheduler.py` | `Scheduler` finds due fires and hands them to a thread pool. |
| `runner.py` | `run_task` runs one fire: claim, run, send, save. |
| `task.py` | `ScheduledTask`, and `AgentRun`: one run's agent and monitor. |
| `monitor.py` | `Monitor`: the `monitor_tool` and `monitor_webpage` tools. |
| `notify_gate.py` | `NotifyGate`: the rule at the start, the decision at the end. |
| `novelty.py` | `DeciderNovelty` and `LLMNovelty`: the novelty score. |
| `models.py` | `Message`, `SentMessage`, `RunResult` and `RunFailed`. |
| `delivery.py` | Where a message goes: console, webhook, Telegram or Resend. |
| `store.py` | Postgres: runs, seen items, page texts and sent messages. |
| `schema.sql` | The store's tables, in the `scheduler` schema. |

## Claims and leases

`claim_run` keys a fire by its **scheduled** time, not the current time. A retry, a second clock and a restart all compute the same key. So a fire runs at most once, even if it is dispatched more than once.

The claim is one SQL statement, not a read then a write. Two workers can't both think a fire is theirs.

A worker killed mid-run leaves its row as `running` forever. The lease fixes that: a claim older than `scheduler_lease_seconds` can be taken over. Keep the lease longer than the deadline, or two workers could run the same fire.

## Missed fires

The clock keeps each task's next fire in memory. Losing it on restart is safe, because the store knows which fires already ran.

After a fire, the next one is computed from *now*, not from the fire time. A process that was down for a while does not replay every fire it missed. A digest six hours late is noise. Gap #12 in `scheduler_gaps.md` covers catching up when that matters.

## The deadline

The deadline is wall-clock time, unlike the agent's `max_turns`. Ten turns of a model that stopped responding is still forever.

It is soft. Python can't kill a thread, so a run past its deadline keeps going until its own I/O returns. The worker stops waiting, though, so one hung run can't block the schedule. The thread is a daemon, so it never holds up shutdown. Run tasks in separate processes if you need a hard limit.

A late thread can't change any state, because only the runner sends and saves, after the run returns.

## Cron

`CronTrigger` uses standard five-field cron: minute, hour, day of month, month, day of week.

- **Time zone:** each trigger has its own `tz`. "8:00" means nothing without one, and cron in UTC drifts by an hour twice a year.
- **Weekdays:** `0` and `7` are both Sunday. Anything above `7` is rejected.
- **The OR rule:** when both day of month and day of week are restricted, cron ORs them. `0 0 1 * 1` means the 1st of the month *or* any Monday.
- **DST:** the search steps a naive wall clock one minute at a time and adds the zone at the end. Adding a timedelta to an aware time would move the clock face by two hours across a DST change. A repeated hour (fall back) must move strictly forward, so it does not fire twice. A missing hour (spring forward) is skipped.
- **Never fires:** the search stops after one year, so `0 0 31 2 *` raises instead of looping forever.

## Store

`PostgresStore` uses the same Postgres as memory, through `DATABASE_URL`. One database is less to set up and back up.

Its tables are in the `scheduler` schema:

| Table | What it holds |
|---|---|
| `runs` | One row per fire, with its status: `running`, `ok`, `error` or `unsent`. |
| `seen_items` | Every item key `monitor_tool` returned to a task. |
| `page_snapshots` | The newest text `monitor_webpage` read for a task. |
| `messages` | Every answer sent. The gate and the rater read the newest ones. |

`schema.sql` creates them at start, and is safe to run again. It also drops `task_state`, the old `report_outcome` state. Times are `TIMESTAMPTZ`, so they come back as aware datetimes. Nothing is deleted yet, so `seen_items` and `messages` keep growing.

Each call opens its own connection through `Database` (`src/core/database.py`), so worker threads never share one.

The claim is still safe. If two workers insert the same fire, Postgres makes the second wait until the first commits. Then it checks the lease, so only one worker gets the fire.

Workers on more than one machine are not supported yet. The lease uses each machine's own clock.

The runner, monitor and gate tests use an in-memory fake store and need no Postgres. The store's own tests are marked `live`. Run them with `docker compose up -d postgres`, then `uv run pytest -m live tests/test_scheduler.py`.

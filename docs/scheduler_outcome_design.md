# Scheduler outcome design

How a scheduled run should turn its results into a message?

## Problems with the current design

- The model makes up the fingerprint as free text. It can change between runs, so the same item looks new.
- Music news has no natural keys, like a ticket or incident number.
- The model may never call `report_outcome`. The run then ends as an `error`.
- An `ok` run clears every stored problem. One wrong `ok` makes old items new again.
- A failed send is saved as handled, so it is never retried.

## How the new design fixes them

| Problem | Fix |
|---|---|
| The fingerprint is free text. | Keys come from the data. An item's key is its URL in a standard form. The model never writes a key. |
| Music news has no natural keys. | The URL is the key. `normalize_url` makes two spellings of one page match. The same news at a different URL is caught by the novelty score instead. |
| The model may skip `report_outcome`. | No tool decides anything. The notify gate runs at the end of every run, and the final answer always exists. |
| An `ok` run clears old problems. | There is no status to clear. The seen list and the page texts only grow. A quiet run changes nothing. |
| A failed send counts as handled. | The runner sends first, then saves. A failed send saves nothing, so the next run finds the news again. |

## The design

The scheduler stays small. All the judgment happens inside the agent run.

```
cron fires
 → run_task claims the fire and reads the task's 5 newest messages
 → build_run builds a fresh agent, Monitor and NotifyGate
 → on_run_start: the gate adds the task's rule and the earlier messages
 → the agent works: monitor_tool, monitor_webpage, fetch_webpage, other tools
 → on_run_end: the gate rates the answer's novelty and writes its decision on the log
 → the runner sends the answer if allowed
 → then it saves the message, the seen keys and the page texts in one transaction
```

Two ideas work together:

1. **The agent decides, through a gate.** A middleware knows the task's rule and what was sent before. It decides if the answer is worth sending.
2. **Monitor tools find what is new.** They compare what the agent finds with what earlier runs saw, like Perplexity's monitors.

A task can be generic, like ChatGPT's scheduled tasks, or specific, like a Perplexity monitor. Only the prompt differs. A specific task names the monitor calls to make.

## The task file

There is one kind of task. `mode` is gone.

```toml
[[tasks]]
id = "eason-tour"
cron = "0 9 * * *"
tz = "Asia/Hong_Kong"
notify = "when_new"          # or "always"
channel = "console"
prompt = """Has Eason Chan announced a new tour? Use monitor_tool with
search_news and web_search, in English and in Chinese."""
```

- `always` sends every answer. Use it for digests and for tasks that act, like making a playlist.
- `when_new` sends an answer only if its novelty score reaches the threshold.

## The notify gate

`NotifyGate` (`scheduler/notify_gate.py`) is a middleware with two hooks.

**`on_run_start`** adds the task's rule before the prompt. The rule comes from `prompts/scheduled_always.md` or `prompts/scheduled_when_new.md`. It holds the earlier messages, newest first, each cut at `scheduler_recent_message_max_chars`. So the agent knows what the user already got.

**`on_run_end`** decides if the answer is sent:

- `always`: it is sent. Nothing is rated.
- `when_new`: a rater gives the answer a **novelty** score from 0 to 1. It is sent if the score is at least `scheduler_novelty_threshold` (0.5).

The decision goes on the run's log as a `notify_decided` event, with `send` and `novelty`. It does not stay on the gate, because middleware hold configuration only. The runner reads it back with `read_send_decision`. A run with no decision is an error, so a missing gate can't send or hide anything.

The gate does nothing in a sub-agent's run.

### The novelty score

The rater (`scheduler/novelty.py`) asks one question, from `prompts/novelty.md`: does the new message tell the user something the earlier messages did not?

It reads the earlier messages, then the new one:

```
[Earlier messages, newest first]
[2026-11-19 09:00 UTC] eason-tour
Tour announced ...

[New message]
...
```

There are two raters:

- **`DeciderNovelty`**, when `DECIDER_URL` is set. It asks the decider a yes/no question named `novelty`. The score is the probability of yes. It is cheap, like the Decider that Perplexity's monitors use.
- **`LLMNovelty`**, when there is no decider. One structured call returns `NoveltyScore(novelty)`, kept between 0 and 1. It uses `LLMService.generate_response`, which only the Gemini provider has now.

The whole answer gets one score. The `when_new` rule tells the agent to report only what is new, so the answer should not mix old and new.

## Monitor tools

`Monitor` (`scheduler/monitor.py`) gives each run two tools. They read what earlier runs saved. They keep what this run saw in `seen_keys` and `snapshots`. The runner saves those after the send.

Search mode and tool mode are one tool. Our search tools already return `ToolResult` items with URLs, like every data tool.

### monitor_tool(tool, arguments)

It runs one read-only tool and returns only the items this task has not seen.

```json
{"tool": "search_news", "new_items": [...], "seen_before": 3, "warnings": [], "error": null}
```

- `arguments` is the tool's arguments as a JSON object, such as `{"query": "Eason Chan tour", "days": 7}`.
- Only tools registered as parallel-safe run. Those are the read-only ones, so `manage_playlist` can't run through it.
- Each item's key is its URL in a standard form (`src/core/urls.py`). The scheme and host are lowercased. The default port, the fragment, a trailing slash and the `url_tracking_params` are dropped. The rest of the query is sorted.
- Items with no URL are skipped. `fetched_at` is dropped from what the model reads.
- An item returned once counts as seen, in this run and later ones. So each item is reported once.
- The seen list is per task, not per query. A new query does not bring old items back.
- A failed call returns its error and marks nothing as seen.

### monitor_webpage(url)

It reads a page and compares its text with the task's saved copy.

```json
{"url": "...", "status": "changed", "text": null, "diff": "--- saved\n+++ now\n@@ ...", "error": null}
```

- First read: status `new`, with the text cut at `fetch_webpage_max_chars`.
- No change: status `same`.
- A change: status `changed`, with a unified diff. It shows `scheduler_webpage_diff_context_lines` lines around each change, and is cut at `scheduler_webpage_diff_max_chars`.
- A page read twice in one run is compared with this run's copy.
- A failed read returns its error and keeps the saved copy.
- The new text is saved even when the answer is not sent. So each change is reported once.

## fetch_webpage

`fetch_webpage(url)` is a normal tool. The chat agent has it too, to read a whole page when a search snippet is not enough.

- `WebpageService` (`src/services/webpages.py`) keeps the text a person sees. It drops scripts and styles, and puts each block on its own line. It keeps up to `webpage_text_max_chars`.
- The tool returns a `ToolResult` with one `Webpage` item. The text is cut at `fetch_webpage_max_chars`, with a warning.
- `WebpageAdapter` (`src/adapters/webpage.py`) downloads over plain HTTP and never caches.
- The model picks the URLs, so `check_public_host` runs before every request, redirects included. It refuses anything that is not public http(s), like `localhost`, the local network or cloud metadata addresses.

## What is stored

| Table | Columns | Why |
|---|---|---|
| `runs` | `task_id`, `scheduled_for`, `status`, `started_at`, `finished_at` | Claims, and "only the first error in a row" sends a message. |
| `seen_items` | `task_id`, `item_key`, `first_seen` | The items `monitor_tool` already returned. |
| `page_snapshots` | `task_id`, `url`, `text`, `saved_at` | The diff needs the old text. |
| `messages` | `id`, `task_id`, `subject`, `body`, `sent_at` | What the user already got. The gate and the rater read the newest ones. |

Not stored:

- **Titles, snippets and dates.** The tool returns them fresh each run. Perplexity also keeps only the seen URLs.
- **Raw HTML and hashes.** Raw HTML changes on every load, through scripts, tokens and ads. A hash can't show what changed.

`schema.sql` drops the old `task_state` table.

## Send, then save

- The runner sends the message first.
- Then `save_result` saves the message, the seen keys and the page texts in one transaction.
- A failed send saves nothing. The run ends as `unsent`, and the next run finds the same news.
- A crash after the send but before the save can send twice. That is rare and acceptable.

This covers what the outbox was for, without a table. An outbox can come later if sends must retry sooner than the next run.

## Errors

The code decides when a run failed, never the model. A run is an `error` when:

- the agent raises, or passes `scheduler_run_deadline_seconds`,
- the answer is empty,
- the run has no notify decision, or
- the rater fails.

An error sends a message only if the last finished run was not an error. Error messages are not kept in `messages`, so the gate and the rater never read them.

## What proven projects do

| Project | What it does | In our design |
|---|---|---|
| Perplexity Monitor API (Nov 2026) | Search monitors drop normalized URLs seen in the last 90 days. Page monitors save a copy, then diff the text. Its Decider checks each result for relevance, source, new information and freshness. A page's saved copy moves forward even when a change is rejected. | `monitor_tool`, `monitor_webpage`, and `DeciderNovelty`. Page texts are saved even when nothing is sent. |
| Firecrawl monitoring | Diffs a page's markdown against the last snapshot of the same URL. Different scrape settings make unreliable diffs. An optional judge marks a change `meaningful` against a goal. | `monitor_webpage` diffs plain text, always extracted the same way. |
| Parallel Monitor API | Remembers what earlier runs surfaced, and sends each event once. A snapshot type diffs structured output. | `seen_items`. |
| Visualping | Its AI marks 83% of detected page changes as not important. | A raw diff is not enough. The novelty score filters the noise. |
| ChatGPT monitoring tasks (2026) | The model checks again and notifies only when there is something worth reporting. Earlier tasks repeated the same news every day. | The notify gate, with the earlier messages in view. |
| LangChain ambient agents | The agent works in the background, and asks for the user only when something matters ("notify"). | Silent runs are normal. Only news reaches the user. |
| Zapier polling triggers | Each item's `id` is its key. The first poll only fills the seen list. | Keys come from the data. Our first run does send what it finds. |
| Huginn `DeDuplicationAgent` | Code keeps a list of one field's past values, like `url`. | Code keeps `seen_items`. |
| Prometheus Alertmanager | Its fingerprint is a hash of labels, computed by code. | No key is ever free text from a model. |
| Sentry | Groups by a hash first, then an AI model merges near-duplicates. | Exact URL keys first, then the novelty score for the same news at another URL. |
| Feedly Leo | Articles that overlap a lot count as duplicates. | News needs fuzzy matching. The novelty score does it. |
| Pydantic AI, OpenAI Agents SDK | The run ends with a required output, not an optional tool call. | The final answer is the message, and it always exists. |
| Transactional outbox | Saves the message with the state change. A sender retries. | Send, then save, for now. |

## Options we tried or dropped

| Option | What happened |
|---|---|
| `report_outcome` tool, fingerprints and `DeliverOnTransition` | Removed. The model skipped the tool, and fingerprints drifted. |
| A `NO_UPDATE` reply word | Replaced by the novelty score. The model often says "nothing new" in other words. |
| Fixed checks in the scheduler (`ItemsCheck`, `PageCheck`, a judge picking numbered candidates) | Built, tested, then removed. It made the scheduler heavy. Its parts live on in the monitor tools. |
| An item collector middleware (#51) | Not needed. `monitor_tool` returns and keeps the items itself. |
| An outbox table (#50) | Not needed for now. Send, then save. |
| One `monitor(mode=...)` tool | Split into `monitor_tool` and `monitor_webpage`. Each mode takes different arguments, and a model fills a clear signature more reliably. |
| Hashing raw HTML | Rejected. It changes on every load and can't show a diff. |

## Decisions

- **First run:** a tracker sends what it finds, if the novelty score passes. A page's first read gives its text.
- **One score per answer:** the whole answer is rated, not each item.
- **Rater:** the decider if `DECIDER_URL` is set, otherwise the model.
- **Threshold:** 0.5. In the first real run, scores were far apart: 0.96 to 0.99 for news, 0.01 to 0.03 for repeats.
- **Read-only monitoring:** `monitor_tool` runs only parallel-safe tools.
- **Shared services:** the agent's tools and the monitor use the same services, so they share rate limits.
- **No expiry yet:** `seen_items` and `messages` keep growing.

## Tested

On 2026-11-20, with real search, Gemini, the decider, example.com and the local Postgres:

| Task | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Tour (`when_new`, `monitor_tool`) | 0.99, sent | 0.03, silent, all 15 items seen | |
| Page (`when_new`, `monitor_webpage`) | 0.99, sent | 0.01, silent | 0.96, sent the change |
| Chart (`always`) | sent | | |

`fetch_webpage` read example.com and refused a `127.0.0.1` URL.

## Known limits

| # | Limit | Smallest fix |
|---|---|---|
| 1 | The gate checks *new*, not *true*. A made-up "tour announced" is very new, so it gets sent. | If a `when_new` run used the monitor tools and they found nothing new, don't send. |
| 2 | Skipped answers are not kept. A wrong low score drops real news silently. | Save every answer with its score and a sent flag. Tune the threshold from them. |
| 3 | Unattended runs can act. They have the Spotify write tools and skill scripts, no approval, and read untrusted pages. | Give each task only the tools it needs, or block write tools for `when_new` tasks. |
| 4 | Tasks live in a file, and load only at start. | Chat tools to create, list and delete trackers, with a tasks table (gap #8, #49). |
| 5 | Tasks run only while the process runs. A sleeping laptop skips runs. Trackers catch up next run. Digests are lost. | A `scheduler` service in `compose.yaml`. |
| 6 | JavaScript does not run, so many shop pages give no text. | Use an API when one exists. Fall back to the Playwright browser later. |

Smaller ones:

- The agent can skip the monitor tools. Then only the novelty score, against the last 5 messages, stops repeats. Naming the calls in the prompt mostly fixes it.
- Every run is a full agent loop, even on quiet days. With flash-lite and daily tasks, that should be cents a day.
- One machine, and one webhook for everyone.

## Issues

| Issue | Status in the code |
|---|---|
| #46 Tracker mode | Done another way: `when_new` tasks with the monitor tools. |
| #50 Outbox | Not needed for now: send, then save. |
| #51 Item collector | Dropped: `monitor_tool` keeps its own items. |
| #52 Judge | Replaced by the novelty rater. |
| #53 Remove `report_outcome` and monitor mode | Done. |

The GitHub issues are still open. They need updating to match.

## Next steps

1. Don't send a `when_new` answer when the monitor tools found nothing new (limit 1).
2. Keep skipped answers with their scores (limit 2).
3. Limit each task's tools (limit 3).
4. Tracker tools in chat, with a tasks table (limit 4).
5. A Compose service for the scheduler (limit 5).

## Sources

- [Perplexity: Introducing the Monitor API](https://www.perplexity.ai/hub/blog/introducing-perplexitys-monitor-api)
- [Perplexity docs: Monitors overview](https://docs.perplexity.ai/docs/monitors/overview)
- [Perplexity docs: Search monitoring](https://docs.perplexity.ai/docs/monitors/search-monitoring.md)
- [Perplexity docs: Page monitoring](https://docs.perplexity.ai/docs/monitors/page-monitoring.md)
- [Perplexity: Decider](https://www.perplexity.ai/hub/blog/perplexity-decider)
- [Firecrawl: Change tracking](https://docs.firecrawl.dev/features/change-tracking)
- [Firecrawl: Monitoring](https://docs.firecrawl.dev/features/monitoring)
- [Parallel: Monitor API](https://parallel.ai/products/monitor)
- [Parallel docs: Monitor events](https://docs.parallel.ai/monitor-api/monitor-events.md)
- [Visualping: How Visualping cuts false positives](https://visualping.io/blog/how-visualping-cuts-false-positives)
- [Visualping: How Visualping AI filters noise](https://visualping.io/blog/analyzer-explained)
- [OpenAI Help: Scheduled tasks in ChatGPT](https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt) (read through search snippets; the page blocks fetches)
- [Review: ChatGPT's most promising feature](https://tech.yahoo.com/apps/articles/chatgpts-most-promising-feature-feels-211617482.html)
- [LangChain: Introducing ambient agents](https://blog.langchain.com/introducing-ambient-agents)
- [Zapier: How deduplication works](https://docs.zapier.com/platform/build/deduplication)
- [Huginn DeDuplicationAgent source](https://codeclimate.com/github/cantino/huginn/app/models/agents/de_duplication_agent.rb/source)
- [Prometheus developers: alert fingerprint calculation](https://groups.google.com/g/prometheus-developers/c/24qpU9QfOL0)
- [Sentry: How Sentry decreased issue noise with AI](https://blog.sentry.io/how-sentry-decreased-issue-noise-with-ai)
- [Sentry docs: Issue grouping](https://docs.sentry.io/concepts/data-management/event-grouping/)
- [Feedly: How does deduplication work?](https://docs.feedly.com/article/218-how-does-deduplication-work)
- [Pydantic AI: Output](https://ai.pydantic.dev/output)
- [OpenAI Agents SDK: Running agents](https://openai.github.io/openai-agents-python/running%5Fagents/)
- [microservices.io: Transactional outbox](https://microservices.io/patterns/data/transactional-outbox)

# Scheduler

`scheduler/` runs agent tasks on a schedule. A trigger fires, a fresh session runs, the agent reports a typed outcome, and a policy decides if anyone hears about it.

Two patterns use the same parts. Only the policy differs:

- **Digest:** `DeliverAlways()`. The run's output is the message.
- **Monitor:** `DeliverOnTransition(...)`. Silent while nothing changes, loud when something does.

## Settings

| Setting | Where | What it does |
|---|---|---|
| `scheduler_tick_seconds` | `config.toml` | How often the clock looks for due fires. |
| `scheduler_max_workers` | `config.toml` | Runs that can happen at once. |
| `scheduler_run_deadline_seconds` | `config.toml` | How long one run may take. |
| `scheduler_lease_seconds` | `config.toml` | When a stuck claim can be taken over. Must be longer than the deadline. |
| `scheduler_tasks_path` | `config.toml` | The task file that `python -m scheduler` loads. |
| `scheduler_log_level` | `config.toml` | The log level of `python -m scheduler`. |
| `SCHEDULER_WEBHOOK_URL` | `.env` | Where `WebhookChannel` posts. Its timeout is `http_timeout_s`. |
| `DATABASE_URL` | `.env` | The Postgres that memory also uses. The store raises an error without it. |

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
id = "daily-chart"
cron = "0 8 * * *"
tz = "UTC"
mode = "digest"
channel = "console"
prompt = "Get today's global top 10 songs. Report them ..."
```

| Field | What it does |
|---|---|
| `id` | A unique name. Runs and alert state are kept under it, so renaming a task starts its state over. |
| `cron` | When it runs. See [Cron](#cron). |
| `tz` | The time zone the cron is read in, such as `"Europe/London"`. |
| `prompt` | What the agent does. Say what to report, since every run must end with `report_outcome`. |
| `mode` | `digest` sends every run. `monitor` sends only changes. See [The monitor policy](#the-monitor-policy). |
| `channel` | `console` prints. `webhook` posts to `SCHEDULER_WEBHOOK_URL`. |
| `user_id` | Optional. Whose Spotify and skill scripts the run uses. Without it, `memory_default_user_id`. |
| `renotify_hours` | Optional, monitors only. Hours between reminders while a problem lasts. Without it, there are no reminders. |

A monitor always sends a recovery message.

A bad file stops the start. The error names the task and the field. Unknown fields and duplicate ids are errors too.

Tasks live in a file because nothing adds them at runtime yet. Adding tasks from chat needs a tasks table.

## Parts

| File | Job |
|---|---|
| `__main__.py` | `python -m scheduler`: loads the tasks and runs the `Scheduler`. |
| `task_file.py` | `load_tasks` reads the task file into checked `TaskSpec`s. |
| `trigger.py` | When a task fires: `CronTrigger` or `OnceTrigger`. Add an interval trigger later if second-level timing is needed. |
| `scheduler.py` | `Scheduler` finds due fires and hands them to a thread pool. |
| `runner.py` | `run_task` runs one fire: claim, run, decide, deliver, record. |
| `outcome.py` | `Outcome`, and `OutcomeSink.report_outcome`, the tool the agent calls. |
| `policy.py` | Whether a run's outcome is sent. |
| `delivery.py` | Where a message goes: console or webhook. |
| `store.py` | Postgres: which fires ran, and what earlier runs said. |
| `schema.sql` | The store's tables, in the `scheduler` schema. |

## Why `build_agent` is a factory

`ScheduledTask.build_agent` builds a new agent for every fire. `Agent` itself is safe to share, but two things it is often built with are not:

- `SkillRegistry` keeps its loaded skills in `_active`. A skill loaded by one run would show up in another run's instruction. Call `SkillRegistry.fork_registry()` in the factory. The catalog stays shared, but the loaded set does not.
- `Browser` wraps one Playwright page. Two runs cannot share it.

Each run also gets a new `Session` with no history. That is all the isolation a run needs.

`build_scheduled_agent` in `src/main.py` is the factory. It forks the skills and registers `sink.report_outcome` as a tool. Its instruction is the music prompt, then the `report` prompt (`prompts/report.md`). It has no input guard and no memory.

### Skill scripts

Each run builds its own script backend. That is fine with `SKILL_SCRIPT_BACKEND=host`, the default.

`DockerSandbox` should be shared instead. Its slot queue caps how many scripts run at once, but each instance has its own queue. So two runs in parallel can take the same slot, and with it the same container user and network. Pass one shared backend in before using Docker for scheduled runs (#48).

## Outcomes and fingerprints

Free text is fine for a digest, but a monitor has to compare runs, and prose can't be compared. So the agent ends a run by calling `report_outcome`. The tool registry turns its signature into a schema, so the model knows the exact shape to send.

A **fingerprint** names *what* is wrong, not *that* it happened. `"disk:/var"` stays the same every hour the disk stays full. That is how the policy tells an old problem from a new one. Prose in a fingerprint, like a percentage or a time, makes every run look like a new problem.

The model may only report `ok` or `alert`. `error` belongs to the runner. It means the run did not finish, and a model that answered can't know that about itself. The runner gives `error` when:

- the agent raises or passes its deadline (`run-failure:<task>`), or
- the run ends without calling `report_outcome` (`no-report:<task>`). Otherwise a broken monitor would stay silent for weeks.

## The monitor policy

`DeliverOnTransition` alerts on the edge, not the level. Without it, a check every 15 minutes sends 96 copies of the same alert a day, and people mute it.

- A problem with no earlier state, or whose state is ok, is **new**.
- The same problem again is silent, unless `renotify_after` has passed since the last message. Then it is a **reminder** ("Still: …"). `None` turns reminders off. Trackers should use `None`.
- An `ok` run after a problem is a **recovery**, if `notify_recovery` is on.
- `error` is treated like `alert`. A monitor that can't run is news too.

State is kept per `(task, fingerprint)`. An ok run has no fingerprint, so it is stored under `"-"`. To still see a recovery, an ok run reads the task's latest non-ok state as its `prior` (`get_last_problem`). After the run, every non-ok row of the task is marked ok (`clear_problems`). So a problem that comes back later is new again, not muted.

A message that fails to send is not marked delivered. `last_delivered` only moves when something was sent, so the next run tries again.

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

## Cron

`CronTrigger` uses standard five-field cron: minute, hour, day of month, month, day of week.

- **Time zone:** each trigger has its own `tz`. "8:00" means nothing without one, and cron in UTC drifts by an hour twice a year.
- **Weekdays:** `0` and `7` are both Sunday. Anything above `7` is rejected.
- **The OR rule:** when both day of month and day of week are restricted, cron ORs them. `0 0 1 * 1` means the 1st of the month *or* any Monday.
- **DST:** the search steps a naive wall clock one minute at a time and adds the zone at the end. Adding a timedelta to an aware time would move the clock face by two hours across a DST change. A repeated hour (fall back) must move strictly forward, so it does not fire twice. A missing hour (spring forward) is skipped.
- **Never fires:** the search stops after one year, so `0 0 31 2 *` raises instead of looping forever.

## Store

`PostgresStore` uses the same Postgres as memory, through `DATABASE_URL`. One database is less to set up and back up.

Its tables are in the `scheduler` schema. `schema.sql` creates them at start, and is safe to run again. Times are `TIMESTAMPTZ`, so they come back as aware datetimes.

Each call opens its own connection through `Database` (`src/core/database.py`), so worker threads never share one.

The claim is still safe. If two workers insert the same fire, Postgres makes the second wait until the first commits. Then it checks the lease, so only one worker gets the fire.

Workers on more than one machine are not supported yet. The lease uses each machine's own clock.

The `run_task` tests use an in-memory fake store and need no Postgres. The store's own tests are marked `live`. Run them with `docker compose up -d postgres`, then `uv run pytest -m live tests/test_scheduler.py`.

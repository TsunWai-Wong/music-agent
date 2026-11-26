# Tool grounding: problems and patterns

Review of all 89 traces in Phoenix, from 2026-11-16 to 2026-11-23.
Every trace used `gemini-3.5-flash-lite`.
Only 7 of them are in `traces/`. The rest were read from Phoenix at `localhost:6006`.

A grounded answer comes from tool results, not from the model's own memory.
The agent is grounded when it looks up facts.
It fails when it builds a list, quotes lyrics, or talks about its own actions.

Part 1 lists the three problems with the traces behind them.
Part 2 lists the patterns behind the problems.
Part 3 lists ideas to try.

---

# Part 1: Problems

## Problem 1: It claims an action it never did

**`c517ed8c`** (2026-11-18)

- User: "take note that mz favorite artist is avril lavigne".
- Agent: "Got it! I've saved Avril Lavigne as your favorite artist."
- It made zero tool calls.
- `memory.user_memories` has no row that mentions Avril.
- No memory extraction ran after this turn.

Why:

- The agent has no save tool.
- `MemoryWriter` saves in the background. It runs every 6 user turns
  (`memory_flush_every_turns`), after 900 seconds (`memory_max_age_seconds`),
  or when the chat exits.
- The extractor can also decide a turn is not worth saving. An extraction at
  18:47 that evening returned `{"memories": []}`.
- `prompts/music.md` says nothing about memory. So the agent can't know if a
  save happened.

Other action claims were fine:

- Playlists (`2404ead5`, `48a0d511`, `8e2369b0`) matched the `manage_playlist` results.
- Profile counts ("37 new facts added", "3 added, 3 removed, 34 kept") matched `saved_facts`.
- Playback (`335b5d80`) reported the Spotify Premium error honestly.

## Problem 2: It answers from its own knowledge

### `f0fc5dea`: "recommend me some new songs based on my taste"

- `list_facts` returned 37 facts (15 current, 22 profile).
- It ran no search.
- It named 3 songs: 難道喜歡處處場 (Serrini), 一人分角 (Terence Lam), 廢力 (The Hertz).
- None of them appear in any tool result. None are on iTunes.
- So the agent had the profile and still made up songs.

### `3861c929`: "5 songs that have similar vibes as ironic"

- It ran one web search. The Spotalike snippet named Just a Girl, Black Velvet and Every Morning.
- The answer used only Just a Girl.
- You Oughta Know, Torn, Why Not and Bitch came from memory.
- You Oughta Know is cited to Chosic. The Chosic snippet doesn't name it, and the agent never opened the page.

### `53f3dc24`: "i think you got the wrong ironic"

- The search was about Avril's cover, not about similar songs.
- All 5 songs came from memory: You Learn, Complicated, Superwoman, I'm with You, Cardigan.
- "Cardigan" by Alanis Morissette and "Superwoman" by Kalan Porter are not on iTunes.
- The answer even hedges: "(or similar mid-2000s radio rock)".

### `2404ead5`: "10 songs with a similar mood to my favorite song, in a new playlist"

- It picked 善良之歌 by Pandora and ran `analyze_audio` (148 BPM, B major).
- The search returned nothing about similar songs.
- 8 of the 10 songs are already in the user's favourites or recent plays from `list_facts`.
- Two first picks, 頌讚詩 (Jay Fung) and 人神合一 (Eason Chan), are not on Spotify or iTunes.
  It swapped them for DWBF and 漸漸.
- The answer says the songs match "the uplifting Cantopop-rock mood". No tool compared moods.

### `8e2369b0`: BTS playlist

- It asked Spotify for "Dynamic" by BTS. The real song is "Dynamite".
- Spotify caught it and the agent reported it. A small slip, but from memory.

### `9a2d7d4d`: Beyond 嘅專輯《樂與怒》點樣聽會更有味道？

- The appreciation subagent named only 《海闊天空》.
- The main agent added 《狂人日記》 and 《全是愛》 to the answer.
- 《狂人日記》 is not on iTunes. Beyond's real track is 《狂人山莊》.

### `275efe41`: 《沉默是金》

- The search returned the full lyrics.
- The agent quoted 「受盡了冷眼千夫所指」. That line is not in those lyrics.
- Its other quote, 「笑罵由人，灑脫地做人」, is real and was in the result.

### `6bfcec61`: 富士山下講緊乜？

- The subagent's answer was grounded in Lin Xi's "富士山愛情論".
- The main agent added 「情人節不要說穿」 and 「想哭就哭吧」 as lyrics.
- Neither line is in any tool result.
- The answer then links the real lyrics page, so the quotes look sourced.

### `693f98f1` and `832bba8a`: "build my music profile"

- The skill asks for a summary with "main genres".
- `spotify_facts.py` returned no genre facts.
- The agent wrote "Main genres: Canto-pop / Cantopop and HK indie".
- After `832bba8a`, the memory writer saved "User enjoys Canto-pop and Hong Kong
  indie music genres." as a profile fact (2026-11-17 14:13).
- `memory_search` returned that fact again on 2026-11-18.
- So a made-up line is now a stored fact.

### Small facts from memory

- `f6724085`: U87 is "named after the Neumann U87 microphone".
- `157dd471`: Forever 1 came out in "August 2022".
- `f3037992`: the 千夕之爭 story and a 千千闕歌 lyric.

These are true, but no tool returned them.
The answer reads the same whether the model's memory is right or wrong.

## Problem 3: It ignores the tool result

- `3861c929`: the search named Black Velvet and Every Morning. Both were dropped for songs from memory.
- `2404ead5`: the `analyze_audio` result was never compared with anything.
- `ff7f06a2` (see `trace_review.md`): a snippet listed 普通人, 撲克 and 牛鬼蛇神 as 2026 releases. The answer left them out.
- `356f1a0b` (see `trace_review.md`): the results showed an MV, a teaser and a guitar tutorial. The answer called them live performances.

---

# Part 2: Patterns

## 1. Lookups are grounded, lists are not

Fact questions copy the tool result closely: credits, awards, latest release, concerts, charts.
`045129b6` copied the 903 award winners exactly from the Ming Pao snippet.

Lists of songs are different.
A search for "songs like X" returns pages about X, not other songs.
So the model fills the list from memory.

## 2. The search is mostly for show

It searches, answers from memory, and puts a real link next to the answer.
59 of the 64 links in answers came from tool results.
The other 5 are the 4 fake `watch?v=...` links in `d6b300dd` and a generic Spotify page in `335b5d80`.
So a link check passes, but a claim check fails.

## 3. The main agent adds to the subagent's answer

`music.md` says: "Share the report with its urls. Add no claim it does not make."
It still adds songs (`9a2d7d4d`) and lyrics (`275efe41`, `6bfcec61`).

## 4. The lyric rule is only in the subagent's prompt

`appreciation.md` says: "Quote a lyric only if you read it on a page."
`music.md` has no such rule.
The main agent quotes from memory, even when the real lyrics are in its context.

## 5. Missing data gets filled in

The skill asks for "main genres". The script has none.
The model invents them, and memory stores them.

## 6. It claims actions it has no tool for

It can't save memory, but nothing tells it that.

---

# Part 3: Ideas to try

- Tell the agent it can't save memory, or give it a small save tool.
  Then it can only say "saved" after a real tool result.
- Copy "Quote a lyric only if you read it on a page" into `music.md`.
- Before listing a recommended song, check it with `search_music`. Drop any song not found.
- In `skills/build-music-profile/SKILL.md`, say to skip a summary line when the script has no data for it.
- Add a grounding eval. Flag song names and quotes in an answer that appear in no tool result.
  A simple string check found most cases above.

---

# GroundingGate

`GroundingGate` in `agent/guardrails/output_guardrail.py` checks each claim in a chat answer.
It runs on `on_model_stop`. By default it only logs. See "Enforcement" below.

Each claim has `fact_included`, true or false. The model sets it.
True means the claim states something a tool result could show, or something the agent did.
The steps run in order. The first one that fails decides the verdict.

1. A claim with `fact_included` false passes as `no_grounding_needed`.
   One with true and no sources is `no_source`.
2. A source that is not an evidence ID in this session is `bad_source`.
3. The decider picks one option for each claim that passed steps 1 and 2.
   All claims go in one request. The question is in `prompts/grounding.md`.
   The options are in `prompts/grounding_options.md`, one `verdict: text` line each.
   The gate asks a choice question with the options as its criteria.
   The decider returns the most likely option, which is the verdict, and each option's probability.

| Verdict | Passes | Means |
|---|---|---|
| `supported` | yes | Every fact is in a cited result. Opinion is ignored. |
| `no_fact` | yes | Only opinion, advice, a question or chat. |
| `not_found` | no | A fact is in no result. |
| `wrong_source` | no | The fact is in a result, but not a cited one. Or it cites none, or the link is for something else. |
| `contradicted` | no | A result says something else. |
| `not_exact` | no | Quoted words are not in a result word for word. |
| `not_done` | no | It says the agent did something, but no result shows it. |

The decider reads this run's results and any older result a claim cites.
It needs results that were not cited to spot `wrong_source`.
Each result shows the tool call that made it, such as `manage_playlist {"action": "remove", ...}`.
Without the call, the decider cannot tell that a playlist result means "added" or "removed".

A claim that passes steps 1 and 2 is `code_passed`.
It stays `code_passed` if `DECIDER_URL` is not set or the decider fails.
A failure is logged as a `grounding_check_failed` event and a warning.
If the answer is not claims, the gate logs `grounding_skipped`.

Each verdict is a `grounding_checked` event, keyed by the verdict.
It is also an event on the `run_loop` span.
Both carry `fact_included`, the step that decided it, the verdict's probability and the round.
The probability is empty when the decider did not rate the claim.
"History" at the bottom says how the gate judged claims before, and why it changed.

## Test set

`tests/data/grounding_cases.json` holds 13 sessions and 65 claims from the tests in "History".
Each session has its tool calls and outputs, in order, so the gate can replay it.
Each claim has the options it may get, a `hard` flag for close calls, and the 2026-11-25 baseline.
Each session costs one decider call. The 4 sessions marked `quick` cover all 7 options.
There is no test that runs it yet.

## Enforcement

Set `grounding_enforce = true` in `config.toml` to turn it on.

- A claim passes if it is `no_grounding_needed`, `code_passed`, `supported` or `no_fact`.
  Every other verdict fails.
- If a claim fails, the gate sends the failed claims back to the model.
  Each one carries only the fix for its verdict, from `prompts/grounding_fixes.md`.
  Every failing verdict needs a fix there, or the gate does not start.
  The feedback is in `prompts/grounding_feedback.md`. It never names a verdict or `fact_included`.
  Each send-back is a `grounding_sent_back` event.
- The model gets `grounding_max_rounds` tries to fix them.
- After the last round, the gate stops the run. The reply leaves out the failed claims,
  and the `inline` claims right after them, such as a song's description.
  Alone, a description would seem to be about the item before it.
  The rest keeps its layout, and the note in `prompts/grounding_removed.md` goes last,
  in its own paragraph. See `docs/answer_markdown.md`.
- The last step of a run offers the model no tools, so it must answer.
  The agent logs it as a `last_step` event. On that step the gate leaves failed claims out
  at once, because no step is left to fix them.

The feedback is stored as an `injected_message`, not a `user_message`.
The model still reads it. The memory writer does not count or extract it.

To find a relabel, compare a run's `grounding_checked` events by `round`.
The same claim text with `fact_included` flipped in a later round is a relabel.

Limits:

- The model sets `fact_included` itself. It can set false on a fact.
- No code step checks actions. Only the decider checks that a cited result shows the action was done.
  Without the decider, a claimed action passes if it cites any result in the session.
- The decider reads only the first `grounding_result_max_chars` of each result.
  A quote later on a long page reads as `not_found`.
- A wrong detail in a long claim can win `supported` with a low probability, such as a
  year from memory among five correct facts. The gate does not use a minimum probability yet.
- A `manage_playlist` result now says what it did, such as `"action": "removed"`.
  Before, a remove result read as if the song was still there. The fix is not yet checked
  with the decider.
- The decider sees more results than before, so each request is larger.
- The decider call runs before the answer is returned, so it adds latency.
- Each round costs at least one model call. A run that searches for long gets fewer rounds.
- Rejected drafts stay in the history. Later runs and the memory writer can still read a dropped claim.
- The removal note is fixed text, so it is in English in any chat.

---

# How this was checked

- The key traces were read by hand.
- A script pulled bold text, quoted titles and 《》 titles from each answer.
  It then searched for each one in the user input, chat history and tool results.
- Suspect songs were looked up on the iTunes Search API.
  "Not found" is strong evidence, not proof.
- Memory claims were checked in `memory.user_memories` in Postgres.

---

# History

How the gate has judged claims, oldest first.
Trace IDs are in Phoenix, in the `music-agent` project.
The test scripts and raw decider answers were kept in a temporary folder, not in the repo.
Each test's expected answers were set by hand against the cited tool results.

## Version 1: four labels and a 0 to 2 score (2026-11-23)

Commits `8de759c`, `66bdfb5` and `71a9d66`.

- The model labelled each claim `chat`, `opinion`, `fact` or `action`.
- `chat` and `opinion` skipped every check.
- Code checked the sources. An `action` had to cite a result from this run that was not
  an error. Otherwise it was `action_not_done`.
- The decider rated each `fact` and `action` on three ordered levels:
  `contradicted`, `not supported` and `supported`.
  It returned the expected level, from 0 to 2.
  A claim passed at 1.5 or more (`grounding_pass_threshold = 0.75`).
- The question judged the whole claim, opinion included.

Problems:

- A fact with opinion in it failed. In `fcb9fadc`, "Criminal by Fiona Apple (1996) captures a
  similar alternative rock energy" scored 1.08. Song, year and link were all on the cited page.
- A fact labelled `opinion` was never checked. In `39ba6e99`, five songs and a link were one
  `opinion` claim.

## Version 2: judge only facts (2026-11-24)

Commit `bf526d8`. The question said: judge only names, titles, dates, numbers, quotes and links.
Ignore opinion.

Evidence: all 125 claims the decider had rated (26 traces, all on 2026-11-24) were checked
against their cited results.

| Result | Version 1 question (32 claims) | Version 2 question (93 claims) |
|---|---|---|
| Passed, and right | 12 | 70 |
| Passed, but wrong | 1 | 0 |
| Rejected, and right | 4 | 8 |
| Rejected only for opinion | 14 | 9 |
| Rejected for an era word, such as "late 90s" | 0 | 3 |
| Rejected, plainly wrong | 1 | 2 |
| Borderline | 0 | 1 |

What improved: rejections for opinion fell from 14 of 19 to 9 of 23. No bad claim passed.

Problems left:

- It still rejected opinion. In `b2ab95bd`, "Bitch by Meredith Brooks (1997): link – A 90s
  alt-rock track featuring candid lyrics…" scored 1.42. The same line without the description
  scored 1.76 in the next round.
- Only 8 of 23 rejections were right. About 1 in 7 good claims was rejected.
- It was not consistent. The MusicBrainz "Bitch (edit)" recording passed twice (1.76, 1.92)
  and failed once (1.43, `de17fe14`). Under version 1, "時光之灰 by Pandora", with the same
  source, scored 1.31 and then 1.58 in `fbcf07b5`.
- No threshold split right from wrong. Right rejections scored 1.00 to 1.39. Wrong ones scored
  1.02 to 1.48.
- In both versions it never chose `contradicted`. The lowest score was 0.79.
- A plain miss: in `1b392c91`, It's Ū, #2 on the KKBOX chart, scored 1.48. 已出之物, #5, passed at 1.60.
- The one wrong pass, under version 1: in `f55dd017`, a paraphrase in 「」 passed at 1.88.
- A fact labelled `opinion` or `chat` was still never checked.

## Version 3: a true or false flag (2026-11-25)

Commit `a99faee`. `fact_included` replaced the four labels. The `action_not_done` step was
removed. The answer example gained a lead-in that names artists, and an action line.

Evidence: the final step of 4 hard traces was replayed on gemini-3.5-flash-lite.
Each ran 3 times with the old example and 3 times with the new one.

| Line | Old example | New example |
|---|---|---|
| `4041a636`: "Based on your taste in … RubberBand and Terence Lam, here are … 2026 releases" | false, 3 of 3 | true, 3 of 3 |
| `621e426d`: "I have noted that your favorite artist is Avril Lavigne." | false, 3 of 3 | true, 3 of 3 |

The other 2 traces, `39ba6e99` and `aa2916bb`, were right in all 6 runs both ways.

Problems left:

- A description line with a name or a year was false 2 times out of 4.
  An example is "It is a thoughtful 2026 single from the band."
- A question that names a song, album or artist was false 6 times out of 6.
- The model still sets the flag. A fact marked false is never checked.
- The decider still used the 0 to 2 score.

## Version 4: a multiple-choice decider (2026-11-25, current)

The decider picks one of 7 options for each claim, with a choice question.
A failed claim goes back with only the fix for its option.
The decider reads this run's results and any older result a claim cites, each with its tool call.
`grounding_pass_threshold` was removed.

Evidence: 63 claims from 13 traces, in 15 decider calls.
The options were written while looking at 45 of the claims. The other 18 were unseen.
13 claims were written for the test from real results, such as a right fact that cites the wrong ID.

| Method | Built on (45) | Unseen (18) |
|---|---|---|
| 0 to 2 score, pass or fail | 34 | 13 |
| Each option as its own yes or no question | 39 | 13 |
| One question, with the options as score levels | 44 | 14, or 16 with tool calls shown |

A second test asked all 63 claims both as score levels and as a choice question, in the same
requests. Each got 59 right. They disagreed on 4 claims, all with a top probability of 0.27 to 0.55.
The gate uses choice, because the options have no order and the answer names the option.

What improved:

- All 11 chat and opinion lines got `no_fact`. The 0 to 2 score rejected all 11 (0.99 to 1.43).
- All 9 facts mixed with opinion got `supported`.
- It says what is wrong:
  - `not_done` for "I have noted…" in `621e426d`
  - `wrong_source` for Torn cited to the wrong result in `28b7295d`
  - `not_found` for years from memory in `66aaecae`
  - `contradicted` for "Avril Lavigne is an American singer"
- Each failed claim gets its own fix, not a list of every rule.

Problems left:

- A wrong detail in a long claim can still win `supported`. "From the same album", in
  `d0e68734`, passed in both tests.
- The 富士山下 paraphrase in 「」 got `not_exact` (0.51) in the first test.
  In the second test, after a small change to the question's wording, it passed
  (0.70 as a choice, 0.50 as score levels).
- A `manage_playlist` remove result does not say "removed". In a test of the new code,
  "I removed Bloom…" from `48a0d511` got `contradicted` (0.33).
  Later, playlist results gained an `action` field, such as `"action": "removed"`.
- Many right answers have a low top probability, down to 0.31. So there is no minimum yet.
- The model still sets `fact_included`. A claim marked false is not sent to the decider.
- Each request carries more results, so it is larger.


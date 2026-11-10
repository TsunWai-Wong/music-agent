# Tools not acceptable for the MVP

Found by live tests on 2026-11-05, with a few queries per tool and no real model.
The test questions in `evals/` may find more.

| Tool | Status | Problem found | Minimum fix |
|---|---|---|---|
| `get_awards` | Open | "Halo" as a song stalled for 48 seconds, then failed with a timeout, and "Hello" took 37 seconds. "Hello" also returned awards for 2 different entities, and each award only has a Wikidata link, not the entity's name, so the model could credit the wrong artist. | Add the entity's name to each award, and speed up or time-limit song name searches. |
| `find_live` | Fixed | Asked for 陳奕迅's `十年`, the top 2 results were other songs (`陀飛輪`, `明年今日`). Ranking never checked the song title. | Rank videos with the title match first. |
| `search_music` | Fixed | `Eason Chan` returned nothing with no warning, while `陳奕迅` worked. Other tools rely on this one for IDs. | Search MusicBrainz aliases as well, and add a note when nothing is found. |
| `get_credits` | Fixed | Four of the five "Bohemian Rhapsody" recordings have the same 3 credits, and the fifth has 1, so its producers are probably missing. The tool still claims to cover who "produced, mixed or played". | Warn that credits may be incomplete, and point the model to `web_search`. Borrow credits from the same artist's best credited recording when the chosen one has none. |
| `find_covers` | Open | SecondHandSongs returned HTTP 403 on search too, so all 8 "Hallelujah" and all 5 `十年` results came from YouTube. The cause is unknown. | Treat YouTube as the main source and SecondHandSongs as a bonus, and add the title-match warning. |

## Known limits of the fixes

- `find_live`: a title match outranks "live", so lyric videos and music videos of the right song can appear above live videos of other songs. For `十年`, only 1 of the top 4 results was live.
- `search_music`: when an alias is used for the artist of a song or release, the top artist match is assumed to be the right one.
- `get_credits`: the fallback only runs when the recording has no credits of its own. It reads at most `credits_max_recordings` recordings of the song, so a well-credited one further down can be missed. It skips any recording with a disambiguation, so a studio version labelled "album version" is skipped too. It never runs for a recording linked to more than one song, such as a medley.
- `get_credits`: MusicBrainz qualifiers such as "executive" or "additional" are kept only for instruments and vocals. An executive producer shows as `producer`.

# analyze_audio accuracy

Tested on 2026-11-18 with 20 songs, picked at random (seed `268976`) from a pool of 39 well-known songs.
Each song went through `AudioService.analyze_audio` with the real iTunes preview, at `audio_analysis_version = "1"`.

## How it was scored

The scoring follows the MIREX rules.

- **Tempo:** right if it is within 4% of the published BPM. Half or double tempo is counted on its own line.
- **Key:** an exact match scores 1. A key a fifth away scores 0.5, the relative major or minor 0.3, and the same tonic in the other mode 0.2. Anything else scores 0.
- **Published values** were given from memory. The four least certain were checked online. Tempo agreed for all of them. Key sources disagree for some songs (see the notes).

## Summary

| Measure | Result |
|---|---|
| Tempo within 4% | 14 of 20 |
| Tempo within 4%, half or double allowed | 16 of 20 |
| Key exact | 10 of 20 |
| Key a fifth off | 5 of 20 |
| Key relative major or minor | 1 of 20 |
| Key wrong | 4 of 20 |
| Key score (MIREX weighted) | 0.64 |
| Errors | 0 |
| Time per song | about 7 s, mostly the iTunes rate limit |

## Results

| Song | Published BPM | Tool BPM | Tempo | Published key | Tool key | Key |
|---|---|---|---|---|---|---|
| Wonderwall | 87 | 174.2 | double | F♯ minor | F♯ minor | exact |
| Stayin' Alive | 104 | 103.6 | right | F minor | F minor | exact |
| Every Breath You Take | 117 | 117.3 | right | A♭ major | G♯ major | exact |
| Bad Romance | 119 | 118.1 | right | A minor | A minor | exact |
| Poker Face ¹ | 119 | 124.8 | wrong | G♯ minor | G♯ minor | exact |
| Don't Stop Believin' | 119 | 117.9 | right | E major | B major | fifth |
| Halo | 80 | 79.5 | right | A major | F♯ minor | relative |
| Uptown Funk | 115 | 115.0 | right | D minor | C major | wrong |
| Believer | 125 | 125.0 | right | B♭ minor | A♯ minor | exact |
| Seven Nation Army | 124 | 120.4 | right | E minor | E minor | exact |
| Blinding Lights ¹ | 171 | 85.6 | half | F minor | F minor | exact |
| Levitating | 103 | 102.7 | right | B minor | E major | wrong |
| Yesterday | 97 | 94.4 | right | F major | A minor | wrong |
| Sweet Caroline | 127 | 128.1 | right | B major | B major | exact |
| Despacito | 89 | 118.5 | wrong | B minor | F♯ minor | fifth |
| Rolling in the Deep | 105 | 105.0 | right | C minor | G minor | fifth |
| Smells Like Teen Spirit ² | 117 | 97.1 | wrong | F minor | C♯ major | wrong |
| Firework ² | 124 | 124.0 | right | A♭ major | D♯ major | fifth |
| Superstition | 100 | 100.3 | right | E♭ minor | D♯ minor | exact |
| Shape of You | 96 | 128.0 | wrong | C♯ minor | F♯ minor | fifth |

¹ iTunes returned a remix as the first match. Poker Face matched the "Glam As You Radio Mix", and Blinding Lights the remix with ROSALÍA.

² Sources disagree on the key. Some list Smells Like Teen Spirit as C♯ major, the tool's answer, and Firework as B♭ minor.

## What went wrong

- **Wrong version.** The tool takes the first iTunes match with a preview, and for 2 of the 20 songs that was a remix. This is a search problem, not an analysis problem.
- **4:3 tempo errors.** Shape of You (96 → 128) and Despacito (89 → 118.5) have a 3+3+2 rhythm, and the beat tracker counts it as a faster beat.
- **Half or double tempo.** Wonderwall came out double and the Blinding Lights remix half. Some sites list Wonderwall at 174 too.
- **Fifth errors.** The Krumhansl-Schmuckler method often picks the key a fifth away, since the two keys share six of seven notes.
- **Modes.** Uptown Funk is in D dorian, which has the same notes as C major. The method only knows major and minor, so it can't tell them apart.
- **Key confidence does not predict accuracy.** Wrong keys averaged 0.69 and exact keys 0.66.

## Limits of this test

- 20 songs is a small sample.
- The published values come from public sites, which often disagree on key.
- A preview covers only 30 seconds, so a song that changes key may differ from its listed key.

## Possible fixes

These are outside #34.

1. Skip matches whose title has "Remix", "Mix", "Live" or "Karaoke", and prefer an exact title match.
2. Say in the warning that the key may be a closely related key, not only that the tempo may be half or double.
3. Drop the key confidence, or explain that it does not measure accuracy.

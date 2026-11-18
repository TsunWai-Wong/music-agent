---
name: build-music-profile
description: Build or update the user's music profile from their Spotify listening. Use when the user asks to build, update or refresh their music profile, or wants recommendations and has no profile yet.
---

# Build music profile

## Steps

1. Run `scripts/spotify_facts.py` with these arguments:
   `--fetch-limit 50 --artists 10 --tracks 10 --genres 5 --decades 2 --rising 5`

   With the run_skill_script tool:
   run_skill_script("build-music-profile", "spotify_facts.py",
     ["--fetch-limit", "50", "--artists", "10", "--tracks", "10",
      "--genres", "5", "--decades", "2", "--rising", "5"])

   In a shell, from the project root:
   `uv run --env-file .env --env-file .user_env/<user_id>.env --script <this skill's folder>/scripts/spotify_facts.py --fetch-limit 50 --artists 10 --tracks 10 --genres 5 --decades 2 --rising 5`

2. If the exit code is not 0, read stderr, tell the user what to do, and stop.
   - "Missing env vars" names SPOTIFY_REFRESH_TOKEN, or it says "Token request failed":
     the user must log in to Spotify. Give them this command. It asks for
     every scope the agent uses, not only this skill's:
     `uv run --env-file .env --script skills/build-music-profile/scripts/spotify_login.py --scopes user-top-read user-read-playback-state user-modify-playback-state user-read-currently-playing playlist-read-private playlist-read-collaborative playlist-modify-private playlist-modify-public`
     They paste the printed line into `.user_env/<user_id>.env`, not `.env`,
     and run `chmod 600` on that file. The default user_id is `local-user`.
   - Another variable is missing: tell the user to set it in `.env`.
     `.env.example` lists them all.
   - Anything else: show the user the last line of stderr.

   Never run spotify_login.py yourself. It needs the user's browser.

3. The script saves the facts. The result's saved_facts says how many
   were added, removed and kept. If it has an error, tell the user the
   save failed.

4. Call list_facts("spotify") to read the saved profile.
   If there is no list_facts, read the facts from the script's output.

5. Tell the user what you found in 3 to 5 short lines:
   - long-time favourite artists
   - what they play lately
   - main genres
   - how many facts were added and removed

## Don't

- Don't add facts that are not in the profile.
- Don't show Spotify ids, tokens or secrets.

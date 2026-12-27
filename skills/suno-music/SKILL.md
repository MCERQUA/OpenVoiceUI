---
name: suno-music
description: Make songs, singer voices, brand jingles, sound effects, stems, timed lyrics and music for DJ booths, games, sing-along and 3D dancers through OpenVoiceUI (/api/suno). Exact calls, credits, where files land. Needs SUNO_API_KEY in .env.
---

# Suno music

OpenVoiceUI wraps sunoapi.org, a **third-party service** (not Suno itself). Whoever publishes a song checks that
service's terms. Always go through OpenVoiceUI (the two tags or `/api/suno`). Never call the provider directly and
never use OpenClaw's built-in music tool: those files get no metadata, no player entry and no link.

```bash
suno() { curl -s -X POST http://localhost:5001/api/suno -H 'Content-Type: application/json' -H "X-Agent-Key: ${AGENT_API_KEY:-}" -d "$1"; }
```

- Define `suno` in the same command that uses it. Use your own port if you changed PORT.
- The header is needed only when the install requires login. `SUNO_API_KEY` must be in the OpenVoiceUI `.env`.
- Making things takes time. You get `job_id`; ask `suno '{"action":"status","job_id":"..."}'`.

## What do you want to make?

`gm/` = `~/.openclaw/workspace/generated_music/`, `data/` = `~/.openclaw/workspace/canvas-pages/_data/`.

| You want | Call | Lands in | Credits |
|---|---|---|---|
| A song, in conversation | `[SUNO_GENERATE:description \| style:... \| title:...]` | `gm/`, player | ~12 |
| Your lyrics / a female voice | `suno '{"action":"generate","lyrics":"[Verse]\n...","style":"...","title":"...","vocal_gender":"f"}'` | `gm/` | ~12 |
| Brand jingle 10-15 s | `[JINGLE_GENERATE:brand\|style\|m\|false\|2]` | `gm/` | ~12 |
| Sound effect or loop | `{"action":"sfx","prompt":"...","loop":true}` then `status` | `gm/sfx/` | ~2.5 |
| Change a song | `extend` `cover` `replace_section` `add_vocals` `add_instrumental` | `gm/` | 12.5 `extend` `cover`; others not measured |
| Lengthen other audio / blend two songs | `upload_extend` / `mashup` | `gm/` | not measured |
| Everything saved for one song (start here) | `{"action":"song_kit","filename":"x.mp3"}` | answer lists files | free |
| Dry voice | `remove_fx` | `gm/removefx/` | 12 |
| Note data / cover picture / lost audio | `midi` / `cover_image` / `recover_audio` | `gm/midi/` `covers/` `recovered/` | free |
| Spoken talk | `speech` | `gm/speech/` | 12, even one sentence |
| Vocals apart from music | `{"action":"stem_separate","filename":"x.mp3"}` | `data/stems/` | 10 |
| Timed words | automatic when a song finishes | `data/singalong/` | 0.5 |
| Sing in a real person's voice | 6 steps: [singers-and-voices](reference/singers-and-voices.md) | a `voiceId` | not measured |
| Lyrics only / WAV / video | `generate_lyrics` / `wav_convert` / `music_video`, then `status` | `gm/lyrics/` `wav/` `video/` | not measured |
| Balance | `{"action":"credits"}` | answer | free |

"Not measured": read `credits` before and after. Fields: [songs](reference/songs.md), [apps](reference/apps.md).

**Run for real, with credits read before and after:** `song_kit`, `recover_audio`, `cover_image`, `midi`,
`stem_separate` (vocal + instrumental), `remove_fx`, `speech`, `extend`, `cover`; earlier `generate`, `jingle` and
the voice steps. **Only run against a stub, never the real service:** `upload_extend`, `mashup`, `voice_regenerate`,
`file_upload` with `file`, and the newer `generate` fields. No real run is on record for the other actions.

**"Unknown action ..." answer?** This install is older than this guide. Say so, use an action the answer lists, and
never promise the missing one.

## Rules: the user's money and files

1. **Every order gives 2 takes.** Make another only when the user asks. After 3 misses, show the best, say what is
   off and ask.
2. Never send the same order twice. `"repeat":true` means **pay again**: only when the user asks for it.
3. **No real artist or song names** in a prompt, style or lyrics; describe the sound. "Make it like <a famous singer>"
   becomes `1980s synth-pop, 118 BPM, bright male tenor with slight rasp, punchy analog bass, gated-reverb drums,
   big singalong chorus, upbeat nostalgic mood`, then the user's own words.
4. **Section labels in English** (`[Verse] [Chorus] [Bridge]`), whatever language the lyrics are in.
5. **A cover without lyrics is music only.** For a sung cover send the full lyrics.
6. **Look at a cover picture before anybody sees it.** Both we made were full of nonsense words.
7. **A real voice:** only the living person who agreed records the check phrase, freshly. Never a clone,
   text-to-speech or old audio.
8. **Delete only through the app** (player button, or `DELETE /api/suno/song/<filename>`; the file is renamed, not
   destroyed). Never `rm` or `mv` a song. Never write into `generated_music/` yourself.
9. Never say it is done before the completion notice or `status` says `complete`.

## Download link

`https://<your-domain>/generated_music/<exact-filename>?download=1`. Get the filename from `action=list` or
`GET /api/music?action=latest`; never guess it, never use `/music/...`.
More: [troubleshooting](reference/troubleshooting.md#download-links).

## Read next

- [songs](reference/songs.md): tag, fields, lyrics, style, extend, cover, replace a section
- [singers-and-voices](reference/singers-and-voices.md): which "singer" you need; a real person's voice
- [jingles-and-sfx](reference/jingles-and-sfx.md)
- [apps](reference/apps.md): DJ booth, games, sing-along, 3D dancers, radio speech
- [api-map](reference/api-map.md): every action, limits, models, credits
- [troubleshooting](reference/troubleshooting.md): links, errors, failed songs

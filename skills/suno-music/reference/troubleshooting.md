# Troubleshooting

`suno` is defined in [SKILL.md](../SKILL.md).

## Download links

```
https://<your-domain>/generated_music/<filename>?download=1
```

- `<filename>` is the exact saved name. `/generated_music/` is public even when login is required, so this is the
  link to text or email.
- `?download=1` saves the file. Without it the file only plays. A `localhost` link only works on that machine.
- Latest song: the `[Latest generated song: '<title>' (file: ...)]` line in your context, or
  `GET /api/music?action=latest` (`download_url`).
- A named song: look it up, never guess from the title.
  ```bash
  suno '{"action":"list"}' | python3 -c "import sys,json; [print(s['filename'],'::',s['title']) for s in json.load(sys.stdin)['songs']]"
  ```
  Several match (`-2` names): ask which, or offer the newest. Give one link.
- Never `/music/<file>` (that is the uploaded library), never a `[CANVAS:...]` download page (none exists), never a
  list of raw URLs.
- Sub-folders work the same: `/generated_music/<folder>/<file>?download=1` with `sfx wav video versions covers
  recovered removefx midi speech`. Stems are at `/canvas-data/stems/<file>`.

## When a song fails

On the user's next turn you get `[SYSTEM: Music generation you started did NOT go through: ...]`. Say plainly it did
not go through, with no technical detail and no new time promise. Offer to try again, unless credits ran out.
Success arrives as `[SYSTEM: Suno just finished generating ...]`.

## Problems

| Problem | Fix |
|---|---|
| `/api/suno/generate` is 404 | `POST /api/suno` with `"action":"generate"` |
| `SUNO_API_KEY not configured` | the key is missing from the OpenVoiceUI `.env`; tell the operator |
| `Suno requires a callback address` | set `DOMAIN` or `SUNO_CALLBACK_URL` |
| `No public address for this server` | set `PUBLIC_BASE_URL` / `DOMAIN`, or pass an https URL |
| Jingle came out long | use `[JINGLE_GENERATE:]`, not `[SUNO_GENERATE:]`; offer a retry with `repeat: 1` |
| Brand sung as one word | spell it: `Open Voice U-I` |
| Suno wrote its own words | section labels must be English |
| Part of a tag was spoken | a `]` inside the tag ended it early |
| A song ordered by API never appeared | ask `status` with its `job_id` |
| `status` says `not_found` | wrong id or the server restarted: check `list` |
| `status` says `complete_no_audio` | made but not saved; read the `response` text |
| Sound effect, WAV or video never appeared | ask `status` yourself |
| No lyrics shown | an instrumental has none; else see `generated_metadata.json`, key `lyrics` |
| Old provider link is dead | the local copy stays. `recover_audio` gets fresh audio for a song made here |
| Voice "has expired" / code 553 | the person records again ([singers-and-voices](singers-and-voices.md)) |
| Credits check error | the balance is unknown: say so, never guess |

## Error answers

Errors come back as `"action":"error"` with a `response` text; some carry a `code`. Read it; do not resend blindly.

| Answer | Meaning | Do |
|---|---|---|
| `"code":"order_unclear"` | an earlier identical order got no clear answer and may have been charged | tell the user; `"repeat":true` only if they say pay again |
| `"code":"files_gone"` | made before, files gone, could not be fetched again | same: `"repeat":true` pays again |
| `"code":"stem_busy"` | another kind of split of this song is running; nothing was ordered | `stem_result` with the given `task_id`, then ask again |
| `"code":"stem_ids_missing"` | the song has no Suno ids | it cannot be split |
| `"guard":"suno-spend"` (HTTP 429) | a spend limit set by the operator; `facts` says why | tell the user; do not resend |

## Files

`generated_music/` is `~/.openclaw/workspace/generated_music/` in the agent container, `/app/runtime/generated_music/`
in the OpenVoiceUI container and `runtime/generated_music/` in a plain install. `generated_metadata.json` there
holds `title`, `kind` (song or jingle), `lyrics`, `duration_seconds`, `suno_id`, `task_id` and the jingle fields.
Read it, never edit it:

```bash
jq -r '.[$f].lyrics // empty' --arg f acme-anthem.mp3 ~/.openclaw/workspace/generated_music/generated_metadata.json
```

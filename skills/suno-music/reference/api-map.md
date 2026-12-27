# API map

`POST /api/suno` with JSON holding `action` (reads also work as `GET /api/suno?action=...`). Code: `routes/suno.py`.
Provider: `sunoapi.org` (docs: docs.sunoapi.org), a third-party service. Limits below come from its docs and may
change.

## Every action

| Group | Actions |
|---|---|
| Make | `generate`, `jingle`, `sfx`, `speech`, `generate_lyrics` |
| Change | `extend`, `cover`, `replace_section`, `add_vocals`, `add_instrumental`, `upload_extend`, `mashup` |
| Get parts | `stem_separate`, `stem_result`, `midi`, `midi_info`, `remove_fx`, `remove_fx_info`, `timestamped_lyrics` |
| Extras | `cover_image`, `cover_image_info`, `recover_audio`, `recover_audio_info`, `wav_convert`, `music_video` |
| Singers | `generate_persona`, `voice_validate`, `voice_validate_info`, `voice_regenerate`, `voice_generate`, `voice_info`, `voice_check`, `file_upload` |
| Look up | `status`, `list`, `list_jingles`, `jingle_styles`, `song_kit`, `song_details`, `active` (songs being made), `credits`, `style_boost` |

Delete is not an action: `DELETE /api/suno/song/<filename>`. Newest song: `GET /api/music?action=latest`.
The provider posts results to `/api/suno/callback`; only tasks this server submitted are accepted.

## Server settings (`.env`)

| Setting | Effect |
|---|---|
| `SUNO_API_KEY` | required for everything except `song_kit` |
| `DOMAIN` or `SUNO_CALLBACK_URL` | required by `upload_extend`, `mashup`, `speech`, `remove_fx`, `midi`, `cover_image`, `recover_audio`, `voice_regenerate` |
| `DOMAIN` or `PUBLIC_BASE_URL` | the public address the provider downloads your songs from |
| `SUNO_DEFAULT_MODEL` | default `V5_5` |
| `SUNO_GUARD_MODE=enforce` (+ `SUNO_DAILY_CAP`), `SUNO_REPEAT_RULE=enforce` | refuse orders past a daily or repeat limit; off by default |

## Models

- Current: `V6`, `V6_WILD`, `V6_MINI`, `V6_1`, `V6_1_WILD`.
- Older, still accepted: `V5_5` (the default here), `V5`, `V4_5PLUS`, `V4_5ALL`, `V4_5`, `V4`.
- `jingle` is fixed to `V5`; `speech` takes V6 names only.

## Limits

| Thing | Limit |
|---|---|
| lyrics / style / title | 5000 / 1000 / 80 (title 100 on extend and upload_extend) |
| description mode | 3000 |
| lyrics prompt, style boost | 200 |
| speech prompt / script / tone | 3000 / 5000 / 1000 |
| `file_upload` with `file` | audio only, 50 MB |
| sfx prompt | 500 |
| uploaded source audio | 8 minutes |
| replace window | 10 s minimum, half the song maximum |
| persona segment | 10-30 s |
| video `author`, `domain_name` | 50 |
| provider file host | files deleted after 3 days |
| this server | refuses a download over 50 MB |
| provider keeps results | about 14 days |

## Credits

| Thing | Credits |
|---|---|
| song or jingle (2 takes) | ~12 |
| `extend`, `cover` (with timed words) | 12.5 |
| sound effect | ~2.5 |
| timed lyrics | 0.5 |
| stems: two / all / one named | 10 / 50 (provider docs) / 20 (provider docs) |
| `remove_fx`, `speech` | 12 |
| `midi`, `cover_image`, `recover_audio`, `song_kit` | 0 |
| `max_mode` | twice the same request (provider docs) |
| `mashup`, `upload_extend` and the rest | not measured: read `credits` before and after |

What has been run for real: see [SKILL.md](../SKILL.md).

## In the provider's API, not passed by this wrapper

`model` on jingle; cover from a task id; replace-section on an uploaded file; persona on extend and cover;
separating an uploaded file.

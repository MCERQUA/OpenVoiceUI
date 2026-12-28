# Apps: recipes

`suno` is defined in [SKILL.md](../SKILL.md). Buy once, save, reuse.

## Step 1 of every app: song_kit

```bash
suno '{"action":"song_kit","filename":"acme-anthem.mp3"}'
```

Free, reads saved files only, orders nothing. It answers:

| Key | Holds |
|---|---|
| `file` | `url`, `bytes`, `duration` |
| `bpm`, `cue` | tempo and the cue sheet (`cue.url`, `cue.sheet`), or null |
| `lyrics` | `lines` with word times, `url`, or null |
| `stems` | name to URL (`vocal`, `instrumental`, `drums`, ...), or empty |
| `midi`, `cover_images`, `dry`, `recovered`, `speech` | saved files made from this song |
| `second_version` | the other take, `url` |
| `wav`, `video` | URL or empty |
| `task_id`, `audio_id` | Suno ids (empty: it cannot be split or edited) |
| `missing` | `{part, action, note}` for cue, lyrics, stems, midi, cover_image, wav, video |

| Missing | Make it with | Credits |
|---|---|---|
| cue sheet | nothing to call: the server makes it when a song is saved or uploaded | free |
| lyrics | `timestamped_lyrics` (instrumentals have none) | 0.5 |
| stems | `stem_separate` | 10 (two), 50 (all), 20 (one named) |
| midi | `midi`, after stems | free |
| dry audio | `remove_fx` | 12 |
| cover picture / WAV / video | `cover_image` / `wav_convert` / `music_video` | free / not measured / not measured |

`missing` does not list a partly split song: check that the stem you need is in `stems`.
All songs: `suno '{"action":"list"}'`.

### The cue sheet

`bpm`, `bpm_conf`, `beats` (seconds), `downbeat`, `energy` (0-100, two per second), `sections` (`t0 t1 kind`, such
as intro, verse, hook, bridge, outro; `kind` may be null), `hits` (drops, stops, accents), `leads`, `instruments`.
The quick sheet (`"made_by":"quick"`) has no leads and leaves the tempo out when unsure. A fuller sheet comes from
the analysis job in `tools/song-cues/`, if the operator runs it.

## Stems

```bash
suno '{"action":"stem_separate","filename":"acme-anthem.mp3"}'                          # vocal + instrumental, 10
suno '{"action":"stem_separate","filename":"acme-anthem.mp3","type":"split_stem"}'      # all stems, 50
suno '{"action":"stem_separate","filename":"acme-anthem.mp3","type":"split_stem_advanced","stem_name":"Kick"}'   # one, 20
suno '{"action":"stem_result","task_id":"<id>","filename":"acme-anthem.mp3"}'
```

- Answers `complete` with `stems` URLs, or `generating` with a `task_id`. The server also finishes the download.
- Files: `canvas-pages/_data/stems/<name>-<stem>.mp3`, served at `/canvas-data/stems/`.
- `stem_name` is a Suno stem name (`Lead Vocal`, `Drum Kit`, `Kick`, `Snare`, `Bass`, `Backing Vocals`, `Piano`,
  ...); a wrong one is refused with examples.
- Saved stems return free. A running split is reused (30 min); a different `type` then answers `stem_busy`.
  `"repeat":true` **pays again**.
- Only Suno-made songs with ids (`stem_ids_missing` otherwise).

## Extras made from a song

All need `DOMAIN` or `SUNO_CALLBACK_URL` on the server. Files are saved under `generated_music/`.

```bash
suno '{"action":"cover_image","filename":"acme-anthem.mp3"}'       # covers/ ; free, 2 pictures, once per music order
suno '{"action":"recover_audio","filename":"acme-anthem.mp3"}'     # recovered/ ; free, both takes
suno '{"action":"remove_fx","filename":"acme-anthem.mp3","stem":"vocal"}'   # removefx/ ; 2 takes, 12 credits
suno '{"action":"remove_fx","audio_url":"https://.../voice.mp3"}'
suno '{"action":"midi","filename":"acme-anthem.mp3","stem":"drums"}'        # midi/ ; free, needs stem_separate first
```

- **Look at a cover picture before anybody sees it.** Both we made were full of nonsense words.
- `cover_image` and `recover_audio` take `filename` or `task_id` of a song **made here**.
- `remove_fx` takes `filename` (with `stem` for one separated stem), or `task_id` + `audio_id`, or `audio_url`.
- `midi` takes `filename` (+ optional `stem`), or `task_id` of the **separation** (+ `stem_audio_id`). If `stem` is
  refused, call without it and pick the instrument in the file.
- The MIDI result is a **JSON** file, not `.mid`: `instruments[]` with `name` and `notes[]` of `pitch`, `start`,
  `end` (seconds), `velocity` (0-1).
- Answer: `"action":"generating"` with `kind`, `task_id`, `job_id`. Ask `status`, or (also free):

```bash
suno '{"action":"status","job_id":"<id>"}'
suno '{"action":"cover_image_info","filename":"acme-anthem.mp3"}'
suno '{"action":"recover_audio_info","filename":"acme-anthem.mp3"}'
suno '{"action":"remove_fx_info","task_id":"<id>"}'
suno '{"action":"midi_info","filename":"acme-anthem.mp3"}'
```

- Done: `"action":"complete"`, `files` (`name`, `url`), `url` (the first). Failed: `"action":"failed"`, `reason`.
- The same order again answers the saved files (`cached`) or the running task (`reused`), free. `"repeat":true`
  **pays again**.

## DJ booth

1. `song_kit` for each song (free). Order by `bpm` and `cue.sheet.energy`.
2. Cue points from `sections` and `hits`; mix on `downbeat`. No tempo: listen, do not invent one.
3. Acapella and instrumental: `stems.vocal`, `stems.instrumental`; missing: `stem_separate`.
4. A blend of two songs: [`mashup`](songs.md#mashup-one-new-song-from-exactly-two). A longer mix:
   [`upload_extend`](songs.md#upload_extend-lengthen-audio-that-was-not-made-here) with `continue_at` near the
   outro. Then `song_kit` on the new song.
5. DJ talk: `speech` (below). Stingers: `sfx` or `jingle`.
6. Live effects in DJ mode, only when the user turned it on: `[SOUND:air_horn]` and the like.
   `POST /api/music/transition` pre-queues the next track.
7. A ready booth for a person to play with: `[CANVAS:dj-booth]`. Only where this page is installed (`EXTRA_PAGES`); look in the page list first, and do not offer it unasked.

## Games

1. Music: an instrumental `generate` per scene, with `"custom_mode":true`, `duration` and the BPM in the style
   ([songs](songs.md#direct-call-actiongenerate)). Then `song_kit` for tempo and sections.
2. Loops and one-shots:
   ```bash
   suno '{"action":"sfx","prompt":"cave drip ambience","loop":true,"tempo":90,"key":"Am"}'
   ```
3. Notes as game events: `stem_separate` with `split_stem`, then `midi`; each note's `start` is an event time,
   `pitch` picks the lane.
4. Sync to `beats` in the cue sheet. Copy finished files into `canvas-pages/_data/`. Never make them again per play.
   Save `filename`, `task_id`, `audio_id` in the game's notes.
5. A ready rhythm game for any saved song: `[CANVAS:beat-game]`. It orders nothing by itself. Only where this page is installed (`EXTRA_PAGES`); look in the page list first, and do not offer it unasked.

## Sing-along

1. `generate` with `lyrics`. Word times are fetched **once, automatically** (0.5).
2. `song_kit`: `lyrics.lines[].words[]` has `w`, `t0`, `t1`. Missing:
   `suno '{"action":"timestamped_lyrics","filename":"acme-anthem.mp3"}'`.
3. No `stems`: `stem_separate`. Play `instrumental` for karaoke, `vocal` as the guide voice.
4. Second singer: no call layers a new voice over a finished one. Ask for a duet when generating (`style`: "male and
   female duet"; not guaranteed), or `add_vocals` on an **instrumental** song with the other `vocal_gender`, which
   makes a new song.
5. Show it: `[CANVAS:sing-along]`.

## Dances with 3D characters

1. `song_kit`. Beat clock from `bpm` / `beats` / `downbeat`, move changes on `sections`, big moves on `hits`.
2. No sheet, or no `bpm`: listen live; do not invent a tempo.
3. Mouth: drive it from the isolated vocal (`stems.vocal`, else `stem_separate`).
4. Steps: `stem_separate` with `split_stem`, then `midi` for `drums`; one step per drum note `start`.
5. Words on screen: `lyrics`. The built-in avatar already reacts to cue sheets.
6. A ready stage with dancers and words: `[CANVAS:dance-stage]`. Only where this page is installed (`EXTRA_PAGES`); look in the page list first, and do not offer it unasked.

## Talking and radio

```bash
suno '{"action":"speech","prompt":"A late-night radio host welcomes listeners to Acme FM"}'
suno '{"action":"speech","script":"You are listening to Acme FM.","tone":"warm and calm","vocal_gender":"f","background_music":true,"model":"V6_MINI","variety":1,"filename":"acme-anthem.mp3"}'
```

- Either `prompt` (3000; Suno writes the words) or `script` (5000; spoken as written). `tone`, `variety`,
  `vocal_gender`, `background_music` work only with `script`. V6 models only, default `V6_MINI`.
- Not a fixed voice: each call may sound different.
- `filename` is optional: it files the talk under that song in `song_kit` (`speech`).
- Lands in `generated_music/speech/`; ask `status` with the `job_id`. Needs `DOMAIN` or `SUNO_CALLBACK_URL`.
- Radio flow: `song_kit` for the next song, a short `speech` over its intro, then play. No call mixes the two files;
  the player or page does.

## Music videos and WAV

```bash
suno '{"action":"music_video","filename":"acme-anthem.mp3","author":"Acme","domain_name":"example.com"}'   # 50 characters each
suno '{"action":"wav_convert","filename":"acme-anthem.mp3"}'
```

Ask `status` with the `job_id` until `url` appears (`/generated_music/video/...` or `/generated_music/wav/...`).

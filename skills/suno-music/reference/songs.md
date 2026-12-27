# Songs

`suno` is defined in [SKILL.md](../SKILL.md).

## Tag (voice conversation)

```
[SUNO_GENERATE:fun country pop song about a plumber who never misses a deadline | style:country pop, upbeat]
```

- Options after the first `|`: `style:`, `title:`, `voice`.
- Never put `[` or `]` inside a tag: it ends at the first `]` and the rest is spoken aloud.
- The tag is removed from speech. Say the song is being made (about 45-90 s).
- The same tag text repeated within 60 s is dropped.
- The tag cannot set vocal gender or force an instrumental. Use the direct call (`vocal_gender` works with
  `lyrics`; without lyrics, name the voice in `style`).
- On a later turn you get `[SYSTEM: Suno just finished generating ...]` with the `[MUSIC_PLAY:...]` tag to use if the
  user wants to hear it.

## Direct call: `action=generate`

| Field | Meaning |
|---|---|
| `lyrics` | your words, sung as written (custom mode), 5000 max |
| `prompt` | a description; used as lyrics only if it contains `[Verse`, `[Chorus`, `[Hook` or `[Bridge` |
| `style` | genre and sound (custom mode: 1000 max) |
| `title` | custom mode only (80 kept); in description mode Suno picks the title |
| `instrumental` | `true` / `false` |
| `vocal_gender` | `m` (default) or `f`, custom mode only. It only raises the odds |
| `model` | `V6 V6_WILD V6_MINI V6_1 V6_1_WILD` or an older one. Default `V5_5` (server setting `SUNO_DEFAULT_MODEL`) |
| `custom_mode` | `true` with `instrumental:true` and a `style`: custom mode without lyrics |
| `duration` | 10-360 seconds; V5_5 and V6 models; custom mode |
| `negative_tags` | what to avoid, 1000 max; custom mode |
| `variety` | whole number 0-4; custom mode |
| `style_weight`, `weirdness`, `audio_weight` | 0 to 1; custom mode (`audio_weight` not with instrumental) |
| `max_mode` | V6 models only, custom mode; **costs twice as much** |
| `audio_urls`, `image_urls` (5), `video_urls` (1), `midi_urls` (1) | references, lists of http(s) URLs; only without lyrics |
| `persona_id`, `persona_model` | [singers-and-voices](singers-and-voices.md) |

- **Description mode** (no lyrics): `style` + `prompt` are joined and cut to 3000 characters. Suno writes the words.
- **Custom mode** (lyrics): the style is `Catchy, Radio-friendly, Professional` if you give none.
- A field used in the wrong mode is refused before anything is paid.
- Values of V4 are lower: lyrics 3000, style 200.

```bash
suno '{"action":"generate","title":"Acme Plumbing Anthem","style":"country pop, upbeat","vocal_gender":"f",
  "lyrics":"[Verse]\nUp before the sun with a wrench in hand\n[Chorus]\nCall Acme, we are on the way"}'
suno '{"action":"generate","custom_mode":true,"instrumental":true,"model":"V6","duration":90,"title":"Level One",
  "style":"chiptune adventure, 130 BPM, no vocals","negative_tags":"vocals, choir"}'
```

## The second take

Both takes are kept. The first is the song in the player. The second is saved as
`generated_music/versions/<name>-v2.mp3` (not in the player list) and named on the first song:

```bash
suno '{"action":"song_kit","filename":"acme-anthem.mp3"}'     # second_version.url
```

Its link is `https://<your-domain>/generated_music/versions/<name>-v2.mp3?download=1`. Older songs may have none
(`second_version` is null). It is not a `filename` for other actions; where an action takes a URL (`mashup`,
`upload_extend`, `remove_fx`), pass its full https URL.

## Lyrics and section labels

English labels only: `[Intro] [Verse 1] [Pre-Chorus] [Chorus] [Bridge] [Outro]`. The server turns Spanish labels
into English as a safety net; do not rely on it. No words yet? Write them, or:

```bash
suno '{"action":"generate_lyrics","prompt":"a plumber who never misses a deadline, verse and chorus"}'   # 200 characters max
```

Ask `status`: `lyrics` is a list of `{title, text}`. Pass the chosen text as `lyrics`.

## Instrumental

```bash
suno '{"action":"generate","prompt":"Instrumental, no vocals, no lyrics. Warm piano and soft strings, 110 BPM","instrumental":true}'
```

Say it in the words too: in description mode the flag alone does not guarantee no singing.

## Writing the style

Name genre and sub-genre, era, BPM, vocal type and gender, instruments, production feel, mood, structure. No artist
names, no song titles (the server also tries to remove them). `{"action":"style_boost","content":"pop, moody"}`
returns a richer `boosted_style` (the first 200 characters are sent).

- `upbeat professional corporate background music, no vocals, warm piano and strings, 110 BPM`
- `lo-fi hip hop beats for focus, chill instrumental, soft drums, 85 BPM`
- `epic cinematic orchestral music with heavy strings and percussion, no vocals`
- `fun energetic pop song about a small business that loves its customers`

## Changing a song

Name the source with `filename` (best: the Suno ids are looked up), or `audio_id` / `task_id`, or `song_url`.
Uploaded files and old tracks without Suno ids cannot be extended or section-edited. Each call returns a `job_id`;
the result is a new track. `cover`, `add_vocals` and `add_instrumental` need a public address:
`PUBLIC_BASE_URL` or `DOMAIN` on the server, or pass an https `song_url`. The source may be 8 minutes at most.
All of these but `replace_section` take `model`.

### extend

```bash
suno '{"action":"extend","filename":"acme-anthem.mp3","continue_at":120,"lyrics":"[Chorus]\n...the next lines..."}'
```

Fields: `lyrics` (or `prompt`, sung as written), `style`, `title`, `continue_at` (seconds), `instrumental`, `model`.
`continue_at` must be above 0 and below the song length. `instrumental` takes no lyrics. Keep the source's model.

### cover: same melody, new style

```bash
suno '{"action":"cover","filename":"acme-anthem.mp3","style":"slow gospel, choir, organ","lyrics":"[Verse]\n...full lyrics...","title":"Acme Anthem (Gospel)"}'
```

Fields: `style`, `lyrics` (or `prompt`), `title`, `instrumental`, `model`. **A cover without lyrics is music only.**
For a sung cover pass the full lyrics. (`cover_image` is a picture, not this.)

### replace_section: change a time window

```bash
suno '{"action":"replace_section","filename":"acme-anthem.mp3","start_time":30,"end_time":45,
  "prompt":"[Chorus]\nnew lines","full_lyrics":"...the whole song as it should read afterwards...","tags":"country pop"}'
```

At least 10 seconds and at most half of the song. It replaces a time window, not single words. Get the times from
the timed lyrics ([apps](apps.md#sing-along)). Always pass `full_lyrics`: the default is the old saved lyrics.

### add_vocals / add_instrumental

```bash
suno '{"action":"add_vocals","filename":"beat.mp3","prompt":"[Verse]\n...","style":"soul","vocal_gender":"f"}'
suno '{"action":"add_instrumental","filename":"acappella.mp3","tags":"acoustic folk, light percussion"}'
```

`add_vocals` needs `prompt`. `negative_tags` and `title` are optional on both.

### upload_extend: lengthen audio that was not made here

```bash
suno '{"action":"upload_extend","filename":"my-loop.mp3","continue_at":40,"style":"deep house, 122 BPM","title":"Long Mix","instrumental":true}'
```

- Source: `filename` (a file in `generated_music/`) or `song_url` (hosted audio, 8 minutes max). A file in
  `uploads/`: `file_upload` it first and pass the `downloadUrl` as `song_url`.
- Optional: `lyrics`, `style`, `title` (100), `negative_tags`, `instrumental`, `continue_at` (above 0, below the
  length, 480 max), `model`, `vocal_gender`, `style_weight`, `weirdness`, `audio_weight`, `variety`, `persona_id`,
  `persona_model`, `max_mode`.

### mashup: one new song from exactly two

```bash
suno '{"action":"mashup","filenames":["acme-anthem.mp3","night-shift.mp3"],"style":"club house mashup, 124 BPM","title":"Acme Night","duration":180}'
```

- Sources: `filenames` or `song_urls`, a list of exactly two (your songs or https URLs).
- Optional: `lyrics`, `style`, `title` (80), `negative_tags`, `duration` (whole number 10-360, V5_5/V6), `model`,
  `vocal_gender`, `style_weight`, `weirdness`, `audio_weight`, `variety`, `persona_id`, `persona_model`, `max_mode`.

`upload_extend` and `mashup` need `DOMAIN` or `SUNO_CALLBACK_URL` on the server, and a public address for your own
files. The same order sent while it is still being made answers `"reused":true` (not bought again). Sent after it
finished, or with `"repeat":true`, it is **bought again**.

## Making it sound like something that exists

Describe it (see the rules in [SKILL.md](../SKILL.md)), or `cover` / `extend` a sample the user uploads. A
`suno.com/song/...` page link cannot be downloaded: say so right away and ask for the mp3 or wav file.

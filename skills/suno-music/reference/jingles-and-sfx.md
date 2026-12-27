# Jingles and sound effects

`suno` is defined in [SKILL.md](../SKILL.md).

## Jingle (sings the brand, aims at 10-15 s)

```
[JINGLE_GENERATE:brand|style|gender|instrumental|repeat]
[JINGLE_GENERATE:Acme Plumbing|country|m]
[JINGLE_GENERATE:OpenVoice U-I||f]
[JINGLE_GENERATE:Acme|cinematic|m|true]
```

| Field | Values | Default |
|---|---|---|
| `brand` (required) | the name as it should sound (`B-M-W`) | none |
| `style` | a preset key, or free text (**only the first 3 words are used**), or empty | random preset |
| `gender` | `m` / `f` | `m` |
| `instrumental` | `true` = audio logo, no singing | `false` |
| `repeat` | times the brand is sung, 1-3 (1 is shortest) | 2 |

Presets: `rock country cinematic gospel lofi-hiphop jazz edm bluegrass synthwave latin reggae gritty-blues
orchestral punk rnb` (`action=jingle_styles`). No style from the user: leave it empty.

```bash
suno '{"action":"jingle","brand":"Acme Plumbing","style":"country","vocal_gender":"m","instrumental":false,"repeat":1}'
suno '{"action":"jingle","brand":"Acme","bare":true}'     # no style word at all: the shortest
suno '{"action":"list_jingles"}'                          # includes duration_seconds
```

**Other names for a jingle:** audio logo, sonic logo, sting, stinger, bumper, station ID, audio ID, podcast or
channel intro, on-hold or IVR intro. Ask only for: brand, style (or "surprise me"), male / female / instrumental.

### When the user types how it should sound

`OOOOhhhPIN-VoIcE` shows delivery, not spelling. Send the clean name (`OpenVoice U-I`; `aaakmee PLUM-bing` is
`Acme Plumbing`) and put the delivery in `style` as **up to 3 words**. A preset plus extra words is read as free
text and cut to 3, so choose.

| Typed | Style words |
|---|---|
| stretched vowels | `sustained operatic vocal` |
| hyphens between letters | `punchy spelled-out chant` |
| CAPS with `!!!` | `shouty stadium chant` |
| lowercase with `...` | `breathy intimate whisper` |

Unsure? Ask one short question before paying.

### Length

The server sends a very short prompt that ends in an open `[Intro` (model `V5`) so the clip stops early.
**Length is not guaranteed.** A short brand (5 words or fewer, repeats counted) comes out shorter. Over 20 s the
`status` reply says so: offer a retry (it costs again), never pass a long clip off as a finished jingle.

## Sound effects: action=sfx

```bash
suno '{"action":"sfx","prompt":"retro 8-bit coin pickup blip","title":"coin pickup"}'
suno '{"action":"status","job_id":"<id>"}'       # YOU must ask: this call saves the file
```

| Field | Notes |
|---|---|
| `prompt` | required, short and literal, 500 characters max ("twig snap", not a song) |
| `title` | names the file |
| `loop` | `true` for a seamless bed (ambience) |
| `tempo` | BPM 1-300 |
| `key` | `C` ... `B`, `Cm` ... `Bm`, or `Any` |
| `model` | default `V5_5` (`SUNO_DEFAULT_MODEL`) |

About 20-60 s. Lands in `generated_music/sfx/`, not in the player or `action=list`. Link:
`/generated_music/sfx/<file>` (add `?download=1` to save). No singing: this is not the jingle tool. Make it once and
reuse the file. To bundle it with a canvas page, copy it and use `/canvas-data/<file>`:

```bash
mkdir -p ~/.openclaw/workspace/canvas-pages/_data && cp ~/.openclaw/workspace/generated_music/sfx/coin-pickup.mp3 ~/.openclaw/workspace/canvas-pages/_data/
```

# Song cue sheets

Per-song context for the reacting avatar: `canvas-pages/_data/song-cues/cues-<slug>.json` (schema v1).
`GET /api/music?playlist=generated` gives each track `kind`, `has_cues`, `cues_url`. No lyrics there: that route needs no login.

| file | does |
|---|---|
| `cuelib.py` | pure logic: slug, style, lyric-marker alignment, leads, schema check (`tests/test_song_cues.py`) |
| `make_cues.py` | audio analysis (demucs `htdemucs_6s`, `beat_this`, CLAP for synth/horns) and sheet build |

Analysis runs OFF the app container (needs `torch torchaudio demucs beat_this librosa soxr soundfile transformers
rotary-embedding-torch einops` and `ffmpeg`). One `--work` folder per tenant; never share features or sheets.

    python3 make_cues.py --music <audio dir + generated_metadata.json> --singalong <lyrics-*.json dir> \
        --work <tenant work dir> --styles <{filename: style prompt}.json> --jobs 6 --threads 6
    python3 make_cues.py ... --stage build      # re-tune cuelib without re-analysing
    python3 make_cues.py ... --missing          # only songs with no sheet for this exact audio

A sheet carries `src_bytes`, the size of the audio it was made from, and counts only while the file on disk
has that size (names get reused). The server opens each sheet once and re-reads it when it changes.
Features are cached as `<slug>.<bytes>.json`; a stale sheet is renamed `*.old`. A lyric-based sheet is not
replaced by an audio-only one without `--allow-lyric-downgrade`. A file that decodes shorter than its header
says is refused.

Sheets carry numbers and fixed labels only (no lyrics, titles or prompts).
`sections[].kind` is null where only audio was available and it cannot say verse or hook.

Quick sheets: `services/quick_cues.py` writes one (`"made_by":"quick"`, ffmpeg + numpy, in the app) when a Suno
song is saved or a song is uploaded: tempo and beats (left out when uncertain), energy, lyric-mark sections, no
leads. `make_cues.py --missing` still replaces it.

The heavy job reads `generated_music/*.mp3` only, so an uploaded song keeps its quick sheet. A song that comes back
out of "Other" or Deleted gets what it is missing. Deleted songs and songs in "Other" get neither.

New songs: `routes/suno.py` leaves `song-cues/requests/<slug>.json`. A scheduled job run by the operator, outside
this repo, takes those records to the analysis box, runs these scripts and installs the sheets.

"""Tests for the Suno artist/song-name rewrite guard (host 074 / 036b).

Policy (`songs-never-blocked-on-licences`, Mike 2026-12-14):
- Never block or refuse a song generation request.
- Never send real artist names, unmistakable real song titles, or framing cues
  ("parody of ...", "in the style of ...", "like <Artist>", "<Song> by <Artist>")
  to Suno; rewrite them cleanly, surface a note to the calling agent, and log
  the removals to `suno-task-log.jsonl`.

STRICTLY MOCKED TRANSPORT: every test mocks `routes.suno.http_requests.post`;
zero real network or paid Suno API calls can ever occur.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

import routes.suno as suno
from services.suno_prompt_sanitizer import (
    DEFAULT_STYLE_FALLBACK,
    SanitizationResult,
    sanitize_suno_inputs,
)


def _ok_suno_response(task_id: str = "task-mock-001") -> MagicMock:
    payload = {"code": 200, "msg": "success", "data": {"taskId": task_id}}
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload
    resp.text = json.dumps(payload)
    return resp


@pytest.fixture(scope="module")
def client():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(suno.suno_bp)
    return app.test_client()


@pytest.fixture(autouse=True)
def _isolate_suno(tmp_path, monkeypatch):
    monkeypatch.setattr(suno, "SUNO_API_KEY", "mock-suno-key-no-spend")
    monkeypatch.setattr(suno, "GENERATED_MUSIC_DIR", tmp_path)
    monkeypatch.setattr(suno, "PROVIDER_RECEIPTS_DIR", tmp_path / "receipts")
    monkeypatch.delenv("SUNO_CLIENT_REFUSAL", raising=False)
    monkeypatch.delenv("JAMBOT_TENANT", raising=False)
    suno.suno_jobs.clear()
    del suno.failed_songs_queue[:]
    yield tmp_path
    suno.suno_jobs.clear()
    del suno.failed_songs_queue[:]


def _read_task_log(tmp_path):
    log_file = tmp_path / "suno-task-log.jsonl"
    if not log_file.exists():
        return []
    return [json.loads(line) for line in log_file.read_text().splitlines() if line.strip()]


def _submit(client, payload: dict, task_id: str = "task-mock-001"):
    """POST /api/suno with mocked transport; returns (response_json, status_code, sent_json)."""
    with patch.object(suno.http_requests, "post", return_value=_ok_suno_response(task_id)) as mock_post:
        resp = client.post("/api/suno", json={"action": "generate", **payload})
    assert mock_post.call_count == 1, "Expected mocked Suno POST to be called exactly once"
    sent_json = mock_post.call_args.kwargs["json"]
    return resp.get_json(), resp.status_code, sent_json


# ---------------------------------------------------------------------------
# Positive control 1: exact 2026-12-16T20:02:08Z incident (host 074)
# ---------------------------------------------------------------------------


def test_exact_incident_britney_parody_rewritten_not_blocked(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {
            "title": "Spray Me Foam Parody",
            "style": "parody of Baby One More Time by Britney Spears, bubblegum teen dance-pop, catchy synth hook",
            "lyrics": "[Verse 1]\nSpray foam in the attic, sealing it tight\n[Chorus]\nSpray me foam all night",
        },
        task_id="task-incident-074",
    )

    assert status == 200
    assert data["action"] == "generating"
    assert data["task_id"] == "task-incident-074"

    # Upstream Suno payload is custom mode, stripped cleanly, title & style intact.
    assert upstream["customMode"] is True
    assert upstream["style"] == "bubblegum teen dance-pop, catchy synth hook"
    assert "britney" not in upstream["style"].lower()
    assert "baby one more time" not in upstream["style"].lower()
    assert not upstream["style"].startswith(",")
    assert upstream["title"] == "Spray Me Foam Parody"

    # Calling agent receives structured removal details + note.
    assert data["prompt_sanitized"] is True
    assert isinstance(data["sanitized_note"], str) and data["sanitized_note"]
    assert "Britney Spears" in data["sanitized_note"]
    assert data["sanitized_note"] in data["response"]
    assert len(data["sanitized_removals"]) == 1
    assert data["sanitized_removals"][0]["field"] == "style"
    assert "Baby One More Time by Britney Spears" in data["sanitized_removals"][0]["matched"]

    # Durable task log records the removal metadata on the submitted row.
    rows = _read_task_log(_isolate_suno)
    assert len(rows) == 1
    row = rows[0]
    assert row["event"] == "submitted"
    assert row["task_id"] == "task-incident-074"
    assert row["style"] == "bubblegum teen dance-pop, catchy synth hook"
    assert row["prompt_sanitized"] is True
    assert row["sanitized_fields"] == ["style"]
    assert len(row["sanitized_removals"]) == 1
    assert "Britney Spears" in row["sanitized_removals"][0]["matched"]


# ---------------------------------------------------------------------------
# Positive control 2: framing phrases, known artists, X-by-Y, and titles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload,forbidden_tokens,expected_style_substr",
    [
        (
            {
                "style": "in the style of Taylor Swift, upbeat acoustic pop",
                "lyrics": "[Verse 1]\nMorning coffee on the porch",
                "title": "Porch Sunrise",
            },
            ("taylor", "swift"),
            "upbeat acoustic pop",
        ),
        (
            {
                "style": "style of Britney Spears, glossy synth pop",
                "lyrics": "[Verse 1]\nDancing under neon lights",
            },
            ("britney", "spears"),
            "glossy synth pop",
        ),
        (
            {
                "style": "inspired by Pink Floyd, psychedelic space rock",
                "lyrics": "[Verse 1]\nFloating past the rings of Saturn",
            },
            ("pink floyd",),
            "psychedelic space rock",
        ),
        (
            {
                "style": "upbeat club pop feat. Pitbull",
                "lyrics": "[Chorus]\nHands up on the dance floor",
            },
            ("pitbull", "feat."),
            "upbeat club pop",
        ),
        (
            {
                "style": "hip hop ft. Snoop Dogg, west coast bass",
                "lyrics": "[Verse 1]\nCruising down the boulevard",
            },
            ("snoop", "ft."),
            "hip hop, west coast bass",
        ),
        (
            {
                "style": "Bohemian Rhapsody by Queen, theatrical rock opera",
                "lyrics": "[Verse 1]\nCurtain rises on the stage",
            },
            ("bohemian rhapsody", "queen"),
            "theatrical rock opera",
        ),
        (
            {
                "style": "Take On Me by A-Ha, 80s synth pop",
                "lyrics": "[Chorus]\nNeon skyline glowing bright",
            },
            ("take on me", "a-ha"),
            "80s synth pop",
        ),
        (
            {
                "style": "Drake type beat, moody 808s",
                "lyrics": "[Verse 1]\nLate night city rain",
            },
            ("drake", "type beat"),
            "moody 808s",
        ),
        (
            {
                "style": "parody of Mr. Brightside by The Killers, indie rock",
                "lyrics": "[Verse 1]\nOpening up the shop door",
            },
            ("brightside", "killers"),
            "indie rock",
        ),
    ],
)
def test_framing_known_artists_and_x_by_y_rewritten(
    client, _isolate_suno, payload, forbidden_tokens, expected_style_substr
):
    data, status, upstream = _submit(client, payload)
    assert status == 200
    assert data["action"] == "generating"
    assert data["prompt_sanitized"] is True
    assert data["sanitized_removals"]
    assert data.get("sanitized_note")

    sent_style = upstream["style"]
    for tok in forbidden_tokens:
        assert tok not in sent_style.lower(), f"Leaked {tok!r} in upstream style {sent_style!r}"
    assert expected_style_substr in sent_style


def test_artist_name_in_title_is_stripped_without_blocking(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {
            "title": "Drake Diss Track",
            "style": "hard-hitting boom bap, aggressive snare",
            "lyrics": "[Verse 1]\nStepping to the mic with heavy bars",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert upstream["title"] == "Diss Track"
    assert "drake" not in upstream["title"].lower()
    assert data["prompt_sanitized"] is True
    assert data["sanitized_removals"] == [
        {"field": "title", "matched": "Drake", "rule": "known_artist"}
    ]
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["sanitized_fields"] == ["title"]


def test_non_custom_description_mode_prompt_and_style_sanitized(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {
            "prompt": "make a song in the style of Taylor Swift about spray foam insulation",
            "style": "sounds like Drake, smooth midnight R&B",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert upstream["customMode"] is False
    combined_prompt = upstream["prompt"]
    assert "taylor swift" not in combined_prompt.lower()
    assert "drake" not in combined_prompt.lower()
    assert "smooth midnight R&B" in combined_prompt
    assert "about spray foam insulation" in combined_prompt
    assert data["prompt_sanitized"] is True
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["sanitized_fields"] == ["prompt", "style"]


def test_multi_field_sanitization_logs_all_fields(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {
            "title": "Drake Diss Track",
            "style": "in the style of Taylor Swift, upbeat pop",
            "prompt": "[Verse 1]\nSinging like Britney Spears tonight\n[Chorus]\nLights up high",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert "drake" not in upstream["title"].lower()
    assert "taylor" not in upstream["style"].lower()
    assert "britney" not in upstream["prompt"].lower()
    assert "[Verse 1]" in upstream["prompt"]
    assert "[Chorus]" in upstream["prompt"]
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["sanitized_fields"] == ["prompt", "style", "title"]


# ---------------------------------------------------------------------------
# Positive control 3: clean prompts & everyday English phrases untouched
# ---------------------------------------------------------------------------


def test_clean_prompt_unchanged_and_no_sanitization_flags(client, _isolate_suno):
    clean_style = "upbeat 90s grunge rock, fuzzy guitar, energetic drums"
    clean_title = "Attic Foam Anthem"
    clean_lyrics = "[Verse 1]\nWarm house in the winter snow\n[Chorus]\nSeal it tight and let it glow"

    data, status, upstream = _submit(
        client,
        {"style": clean_style, "title": clean_title, "lyrics": clean_lyrics},
    )
    assert status == 200
    assert data["action"] == "generating"
    assert upstream["style"] == clean_style
    assert upstream["title"] == clean_title
    assert upstream["prompt"] == clean_lyrics
    assert data["prompt_sanitized"] is False
    assert data["sanitized_removals"] == []
    assert "sanitized_note" not in data

    rows = _read_task_log(_isolate_suno)
    assert len(rows) == 1
    assert "prompt_sanitized" not in rows[0]
    assert "sanitized_removals" not in rows[0]


@pytest.mark.parametrize(
    "style,prompt,title",
    [
        ("in the end, let it be a catchy pop anthem", "one more time on country roads", "Road Trip"),
        ("Side by Side, upbeat folk", "Standing by the River at dawn", "Powered by Foam"),
        ("like 90s rock, high energy", "feels like summer, sunny pop", "Summer Days"),
        ("a hero's journey, epic orchestral", "queen of the night, dark synth", "Spray Me Foam Parody"),
    ],
)
def test_everyday_english_phrases_are_not_falsely_stripped(style, prompt, title):
    res = sanitize_suno_inputs(style=style, prompt=prompt, title=title)
    assert res.sanitized is False
    assert res.removed == []
    assert res.style == style
    assert res.prompt == prompt
    assert res.title == title
    assert res.note == ""


# ---------------------------------------------------------------------------
# Positive control 4: empty-after-strip fallback (never empty, never blocks)
# ---------------------------------------------------------------------------


def test_empty_style_after_strip_uses_clean_fallback_custom_mode(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {
            "style": "like Eminem",
            "lyrics": "[Verse 1]\nFast cadence on a punchy beat",
            "title": "Rapid Fire",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert upstream["style"] == DEFAULT_STYLE_FALLBACK
    assert "eminem" not in upstream["style"].lower()
    assert data["prompt_sanitized"] is True
    assert DEFAULT_STYLE_FALLBACK in data["sanitized_note"]


def test_empty_style_sounds_like_drake_and_bohemian_rhapsody_fallback(client, _isolate_suno):
    for dirty_style, forbidden in (
        ("sounds like Drake", "drake"),
        ("Bohemian Rhapsody by Queen", "queen"),
    ):
        data, status, upstream = _submit(
            client,
            {
                "style": dirty_style,
                "lyrics": "[Verse 1]\nOriginal song lyrics right here",
            },
        )
        assert status == 200
        assert data["action"] == "generating"
        assert upstream["style"] == DEFAULT_STYLE_FALLBACK
        assert forbidden not in upstream["style"].lower()
        assert data["prompt_sanitized"] is True


def test_empty_sole_prompt_in_auto_mode_uses_clean_fallback(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {"prompt": "sounds like Drake"},
    )
    assert status == 200
    assert data["action"] == "generating"
    assert upstream["customMode"] is False
    assert upstream["prompt"] == DEFAULT_STYLE_FALLBACK
    assert "drake" not in upstream["prompt"].lower()
    assert data["prompt_sanitized"] is True
    assert DEFAULT_STYLE_FALLBACK in data["sanitized_note"]


# ---------------------------------------------------------------------------
# Host 080 fixes: Unicode obfuscation, multi-space, quoted-title debris, drake duck
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty_style,expected_style,forbidden_tokens",
    [
        ("Bri\u200btney Spears, bubblegum pop", "bubblegum pop", ("britney", "spears")),
        ("Bri\u200dtney\u00ad Spears, dance pop", "dance pop", ("britney", "spears")),
        ("Ｂｒｉｔｎｅｙ Ｓｐｅａｒｓ, bubblegum pop", "bubblegum pop", ("britney", "spears", "ｂｒｉｔｎｅｙ")),
        (
            "in the style of Ｂｒｉｔｎｅｙ\u200b Ｓｐｅａｒｓ, dance-pop",
            "dance-pop",
            ("britney", "spears", "style of"),
        ),
        ("B r i t n e y S p e a r s, bubblegum pop", "bubblegum pop", ("britney", "spears")),
        ("like B r i t n e y S p e a r s, bubblegum pop", "bubblegum pop", ("britney", "spears", "like")),
        ("Britney  Spears, bubblegum pop", "bubblegum pop", ("britney", "spears")),
        ("Taylor   Swift, acoustic pop", "acoustic pop", ("taylor", "swift")),
        ("Enter  Sandman, heavy metal", "heavy metal", ("enter", "sandman")),
        ('"Enter Sandman" parody', "parody", ("enter", "sandman", '"')),
        ("'Enter Sandman' parody", "parody", ("enter", "sandman", "'")),
        ("“Bohemian Rhapsody” rock opera", "rock opera", ("bohemian", "rhapsody", "“", "”")),
    ],
)
def test_unicode_multispace_and_quoted_title_fixes(
    client, _isolate_suno, dirty_style, expected_style, forbidden_tokens
):
    data, status, upstream = _submit(
        client,
        {
            "style": dirty_style,
            "lyrics": "[Verse 1]\nOriginal foam lyrics here",
            "title": "Clean Track",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert data["prompt_sanitized"] is True
    assert upstream["style"] == expected_style
    for tok in forbidden_tokens:
        assert tok not in upstream["style"].lower()


def test_drake_waterfowl_context_not_falsely_stripped_while_artist_still_stripped(client, _isolate_suno):
    # Waterfowl references stay untouched.
    for safe_prompt in (
        "a song about Drake the duck swimming in the pond",
        "mallard drake on the lake at sunrise",
    ):
        data, status, upstream = _submit(client, {"prompt": safe_prompt})
        assert status == 200
        assert data["prompt_sanitized"] is False
        assert upstream["prompt"] == safe_prompt

    # Alphabet run stays untouched.
    alpha_data, _, alpha_upstream = _submit(
        client, {"style": "A B C D E F, kids alphabet song", "lyrics": "[Verse 1]\nSing along"}
    )
    assert alpha_data["prompt_sanitized"] is False
    assert alpha_upstream["style"] == "A B C D E F, kids alphabet song"

    # Artist references still stripped.
    for dirty_style in ("sounds like Drake", "Drake type beat, moody 808s", "Hotline by Drake, R&B"):
        data, _, upstream = _submit(
            client, {"style": dirty_style, "lyrics": "[Verse 1]\nLate night city lights"}
        )
        assert data["prompt_sanitized"] is True
        assert "drake" not in upstream["style"].lower()


def test_generate_explicit_lyrics_field_is_also_sanitized(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {
            "style": "upbeat pop",
            "title": "Original Track",
            "lyrics": "parody of Baby One More Time by Britney Spears\n[Verse 1]\nFoam it up tonight",
        },
    )
    assert status == 200
    assert data["prompt_sanitized"] is True
    assert "britney" not in upstream["prompt"].lower()
    assert "[Verse 1]\nFoam it up tonight" in upstream["prompt"]


# ---------------------------------------------------------------------------
# Host 080 fix 1: ALL Suno submit paths guarded (mocked transport, zero spend)
# ---------------------------------------------------------------------------


def _post_action(client, payload: dict, resp_payload: dict | None = None):
    if resp_payload is None:
        resp_payload = {"code": 200, "msg": "success", "data": {"taskId": "task-mock-other"}}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = resp_payload
    mock_resp.text = json.dumps(resp_payload)
    with patch.object(suno.http_requests, "post", return_value=mock_resp) as mock_post:
        resp = client.post("/api/suno", json=payload)
    assert mock_post.call_count == 1, f"Expected 1 mocked Suno POST, got {mock_post.call_count}"
    return resp.get_json(), resp.status_code, mock_post.call_args.kwargs["json"]


def test_action_extend_sanitizes_via_submit_suno_job_chokepoint(client, _isolate_suno):
    data, status, upstream = _post_action(
        client,
        {
            "action": "extend",
            "audio_id": "aud-1",
            "task_id": "tsk-1",
            "continue_at": 30,
            "style": "parody of Baby One More Time by Britney Spears, synth pop",
            "prompt": "sounds like Taylor Swift, soaring chorus",
            "title": "Drake Diss Track",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert data["prompt_sanitized"] is True
    assert data.get("sanitized_note")
    assert upstream["style"] == "synth pop"
    assert upstream["prompt"] == "soaring chorus"
    assert upstream["title"] == "Diss Track"
    for field_val in (upstream["style"], upstream["prompt"], upstream["title"]):
        for bad in ("britney", "taylor", "drake"):
            assert bad not in field_val.lower()
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["op"] == "extend"
    assert rows[0]["prompt_sanitized"] is True
    assert rows[0]["sanitized_fields"] == ["prompt", "style", "title"]


def test_action_cover_sanitizes_via_submit_suno_job_chokepoint(client, _isolate_suno):
    data, status, upstream = _post_action(
        client,
        {
            "action": "cover",
            "song_url": "https://example.com/song.mp3",
            "style": "in the style of Britney  Spears, disco funk",
            "prompt": "inspired by Pink Floyd, shimmering guitar",
            "title": "Drake Remix",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert data["prompt_sanitized"] is True
    assert upstream["style"] == "disco funk"
    assert upstream["prompt"] == "shimmering guitar"
    assert upstream["title"] == "Remix"
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["op"] == "cover"
    assert rows[0]["prompt_sanitized"] is True


def test_action_add_vocals_and_add_instrumental_sanitized(client, _isolate_suno):
    data_v, status_v, up_v = _post_action(
        client,
        {
            "action": "add_vocals",
            "song_url": "https://example.com/inst.mp3",
            "style": "like Eminem",
            "prompt": "vocals in the style of Adele, emotional ballad",
            "title": "Taylor Swift Ballad",
        },
    )
    assert status_v == 200
    assert data_v["prompt_sanitized"] is True
    assert up_v["style"] == DEFAULT_STYLE_FALLBACK
    assert "adele" not in up_v["prompt"].lower()
    assert "taylor" not in up_v["title"].lower()

    data_i, status_i, up_i = _post_action(
        client,
        {
            "action": "add_instrumental",
            "song_url": "https://example.com/vox.mp3",
            "tags": "Bohemian Rhapsody by Queen, arena guitars",
            "title": "Nirvana Backing",
        },
    )
    assert status_i == 200
    assert data_i["prompt_sanitized"] is True
    assert up_i["tags"] == "arena guitars"
    assert "queen" not in up_i["tags"].lower()
    assert "nirvana" not in up_i["title"].lower()


def test_action_replace_section_sanitizes_prompt_tags_title_and_full_lyrics(client, _isolate_suno):
    data, status, upstream = _post_action(
        client,
        {
            "action": "replace_section",
            "task_id": "tsk-2",
            "audio_id": "aud-2",
            "start_time": 10,
            "end_time": 25,
            "prompt": "rap like Eminem, tight double-time flow",
            "tags": "in the style of Tupac, west coast g-funk",
            "title": "Drake Edit",
            "full_lyrics": "parody of Enter Sandman by Metallica\n[Verse 1]\nOriginal verse here",
        },
    )
    assert status == 200
    assert data["prompt_sanitized"] is True
    assert "eminem" not in upstream["prompt"].lower()
    assert "tupac" not in upstream["tags"].lower()
    assert "drake" not in upstream["title"].lower()
    assert "metallica" not in upstream["fullLyrics"].lower()
    assert "enter sandman" not in upstream["fullLyrics"].lower()
    assert "[Verse 1]\nOriginal verse here" in upstream["fullLyrics"]
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["op"] == "replace_section"
    assert rows[0]["prompt_sanitized"] is True


def test_action_jingle_sanitizes_style_and_preserves_intro_recipe(client, _isolate_suno):
    data, status, upstream = _post_action(
        client,
        {
            "action": "jingle",
            "brand": "Acme Foam",
            "style": "in the style of Taylor Swift, upbeat pop",
        },
    )
    assert status == 200
    assert data["action"] == "generating"
    assert data["prompt_sanitized"] is True
    assert "taylor" not in upstream["prompt"].lower()
    assert "upbeat pop" in upstream["prompt"]
    assert upstream["prompt"].endswith(", [Intro")
    rows = _read_task_log(_isolate_suno)
    assert rows[0]["op"] == "jingle"
    assert rows[0]["prompt_sanitized"] is True

    # Empty-after-strip style still submits cleanly with short fallback keyword.
    data2, status2, up2 = _post_action(
        client,
        {"action": "jingle", "brand": "Acme Foam", "style": "like Eminem"},
    )
    assert status2 == 200
    assert data2["prompt_sanitized"] is True
    assert "eminem" not in up2["prompt"].lower()
    assert up2["prompt"].endswith(", [Intro")


def test_action_sfx_and_generate_lyrics_sanitized(client, _isolate_suno):
    data_sfx, status_sfx, up_sfx = _post_action(
        client,
        {
            "action": "sfx",
            "prompt": "synth stinger like Daft Punk, retro arcade sweep",
            "title": "Daft Punk Blip",
        },
    )
    assert status_sfx == 200
    assert data_sfx["prompt_sanitized"] is True
    assert "daft punk" not in up_sfx["prompt"].lower()
    assert "retro arcade sweep" in up_sfx["prompt"]

    data_lyr, status_lyr, up_lyr = _post_action(
        client,
        {
            "action": "generate_lyrics",
            "prompt": "write lyrics in the style of Taylor Swift about spray foam",
        },
    )
    assert status_lyr == 200
    assert data_lyr["prompt_sanitized"] is True
    assert "taylor" not in up_lyr["prompt"].lower()
    assert "about spray foam" in up_lyr["prompt"]


def test_action_style_boost_sanitized_and_logged(client, _isolate_suno):
    data, status, upstream = _post_action(
        client,
        {
            "action": "style_boost",
            "content": "parody of Baby One More Time by Britney Spears, bubblegum dance-pop",
        },
        resp_payload={"code": 200, "msg": "success", "data": {"result": "sparkling 90s dance-pop"}},
    )
    assert status == 200
    assert data["action"] == "style_boost"
    assert data["prompt_sanitized"] is True
    assert upstream["content"] == "bubblegum dance-pop"
    assert "britney" not in upstream["content"].lower()
    rows = _read_task_log(_isolate_suno)
    assert rows[-1]["event"] == "sanitized"
    assert rows[-1]["op"] == "style_boost"
    assert rows[-1]["prompt_sanitized"] is True


def test_action_generate_persona_and_voice_generate_sanitized_and_logged(client, _isolate_suno):
    data_p, status_p, up_p = _post_action(
        client,
        {
            "action": "generate_persona",
            "task_id": "tsk-p",
            "audio_id": "aud-p",
            "name": "Britney Spears Clone",
            "description": "sounds like Britney Spears, breathy pop vocal",
            "style": "in the style of Madonna, 90s club pop",
        },
        resp_payload={"code": 200, "msg": "success", "data": {"personaId": "pers-1"}},
    )
    assert status_p == 200
    assert data_p["prompt_sanitized"] is True
    assert "britney" not in up_p["name"].lower()
    assert "britney" not in up_p["description"].lower()
    assert "madonna" not in up_p["style"].lower()
    assert up_p["style"] == "90s club pop"

    data_v, status_v, up_v = _post_action(
        client,
        {
            "action": "voice_generate",
            "task_id": "tsk-v",
            "verify_url": "https://example.com/verify.mp3",
            "voice_name": "Drake Studio Voice",
            "description": "sounds like Drake, warm baritone",
            "style": "like The Weeknd, moody synth R&B",
        },
        resp_payload={"code": 200, "msg": "success", "data": {"taskId": "vg-1"}},
    )
    assert status_v == 200
    assert data_v["prompt_sanitized"] is True
    assert up_v["voiceName"] == "Studio Voice"
    assert "drake" not in up_v["voiceName"].lower()
    assert "drake" not in up_v["description"].lower()
    assert "weeknd" not in up_v["style"].lower()
    assert up_v["style"] == "moody synth R&B"

    rows = _read_task_log(_isolate_suno)
    ops = [r["op"] for r in rows if r["event"] == "sanitized"]
    assert "generate_persona" in ops
    assert "voice_generate" in ops


# ---------------------------------------------------------------------------
# Host 091/093 r3 fixes: hyphen, underscore, Last-First, single-line fullLyrics
# ---------------------------------------------------------------------------


def test_hyphen_separated_artist_britney_spears_leaves_no_tail(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {"style": "Britney-Spears, bubblegum pop", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert status == 200
    assert data["prompt_sanitized"] is True
    assert upstream["style"] == "bubblegum pop"
    assert "britney" not in upstream["style"].lower()
    assert "spears" not in upstream["style"].lower()

    data_solo, _, up_solo = _submit(
        client,
        {"style": "Britney-Spears", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert data_solo["prompt_sanitized"] is True
    assert up_solo["style"] == DEFAULT_STYLE_FALLBACK
    assert "spears" not in up_solo["style"].lower()


def test_underscore_separated_artist_britney_spears_stripped_cleanly(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {"style": "britney_spears, bubblegum pop", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert status == 200
    assert data["prompt_sanitized"] is True
    assert upstream["style"] == "bubblegum pop"
    assert "britney" not in upstream["style"].lower()
    assert "spears" not in upstream["style"].lower()

    data_solo, _, up_solo = _submit(
        client,
        {"style": "britney_spears", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert data_solo["prompt_sanitized"] is True
    assert up_solo["style"] == DEFAULT_STYLE_FALLBACK


def test_inverted_last_first_artist_spears_britney_leaves_no_tail(client, _isolate_suno):
    data, status, upstream = _submit(
        client,
        {"style": "Spears, Britney, bubblegum pop", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert status == 200
    assert data["prompt_sanitized"] is True
    assert upstream["style"] == "bubblegum pop"
    assert "spears" not in upstream["style"].lower()
    assert "britney" not in upstream["style"].lower()

    data_solo, _, up_solo = _submit(
        client,
        {"style": "Spears, Britney", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert data_solo["prompt_sanitized"] is True
    assert up_solo["style"] == DEFAULT_STYLE_FALLBACK
    assert "spears" not in up_solo["style"].lower()

    data_ts, _, up_ts = _submit(
        client,
        {"style": "Swift, Taylor, acoustic pop", "lyrics": "[Verse 1]\nOriginal hook"},
    )
    assert data_ts["prompt_sanitized"] is True
    assert up_ts["style"] == "acoustic pop"
    assert "swift" not in up_ts["style"].lower()


def test_full_lyrics_song_by_artist_stays_single_line_and_preserves_preceding_line(client, _isolate_suno):
    """'song by X' on a lyric line must NOT swallow the preceding lyric line in fullLyrics."""
    for preceding_line, artist_line in (
        ("Hold the beat steady tonight", "song by Britney Spears"),
        ("Keeping the Attic Warm Tonight", "Song by Britney Spears"),
    ):
        full_lyrics = (
            "[Verse 1]\n"
            f"{preceding_line}\n"
            f"{artist_line}\n"
            "[Chorus]\n"
            "Spray foam keeps it warm"
        )
        data, status, upstream = _post_action(
            client,
            {
                "action": "replace_section",
                "task_id": "tsk-line",
                "audio_id": "aud-line",
                "start_time": 5,
                "end_time": 15,
                "prompt": "upbeat pop chorus",
                "tags": "upbeat pop",
                "title": "Clean Chorus",
                "full_lyrics": full_lyrics,
            },
        )
        assert status == 200
        assert data["prompt_sanitized"] is True
        sent_lyrics = upstream["fullLyrics"]
        assert preceding_line in sent_lyrics, f"Preceding lyric line swallowed: {sent_lyrics!r}"
        assert "[Verse 1]" in sent_lyrics
        assert "[Chorus]" in sent_lyrics
        assert "Spray foam keeps it warm" in sent_lyrics
        assert "britney" not in sent_lyrics.lower()
        assert "spears" not in sent_lyrics.lower()


# ---------------------------------------------------------------------------
# Host 096 r4 fixes: hostile spellings, entities, accents, ZWSP-between-words,
# Last-First without comma, possessive, surname-tail, dangling "and", drake duck
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hostile_style,expected_style,forbidden_tokens",
    [
        ("Britney \u2013 Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears")),
        ("Britney \u2013 Spears, bubblegum pop", "bubblegum pop", ("britney", "spears")),
        ("Britney\u2014Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears")),
        ("Britney/Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears")),
        ("Britney.Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears", ".")),
        ("(Britney) Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears")),
        ("(Britney) Spears, bubblegum pop", "bubblegum pop", ("britney", "spears", "(")),
        ("(Britney)!!! Spears, pop", "pop", ("britney", "spears", "(")),
        ("Spears Britney", DEFAULT_STYLE_FALLBACK, ("britney", "spears")),
        ("Spears Britney, bubblegum pop", "bubblegum pop", ("britney", "spears")),
        ("Britney's Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears", "'s")),
        ("Britney's Spears, pop", "pop", ("britney", "spears", "'s")),
        ("Britney  Spears's vibe", "vibe", ("britney", "spears", "'s")),
        ("Britney Sp\u00e9ars", DEFAULT_STYLE_FALLBACK, ("britney", "spears", "sp\u00e9ars")),
        ("Britney Sp\u00e9ars, pop", "pop", ("britney", "spears", "sp\u00e9ars")),
        ("Britney\u200bSpears", DEFAULT_STYLE_FALLBACK, ("britney", "spears")),
        ("Britney\u200bSpears, pop", "pop", ("britney", "spears")),
        ("Britney&nbsp;Spears", DEFAULT_STYLE_FALLBACK, ("britney", "spears", "&nbsp;")),
        ("Britney&nbsp;Spears, pop", "pop", ("britney", "spears", "&nbsp;")),
        ("sounds like Eminem and Beyonce", DEFAULT_STYLE_FALLBACK, ("eminem", "beyonce", "and")),
        ("Eminem and Beyonce", DEFAULT_STYLE_FALLBACK, ("eminem", "beyonce", "and")),
        ("fast rap, Eminem and Beyonce", "fast rap", ("eminem", "beyonce", "and")),
        ("Eminem and Beyonce, fast rap", "fast rap", ("eminem", "beyonce", "and")),
    ],
)
def test_r4_hostile_spellings_and_dangling_conjunctions_stripped_cleanly(
    client, _isolate_suno, hostile_style, expected_style, forbidden_tokens
):
    data, status, upstream = _submit(
        client,
        {"style": hostile_style, "lyrics": "[Verse 1]\nOriginal foam lyrics"},
    )
    assert status == 200
    assert data["action"] == "generating"
    assert data["prompt_sanitized"] is True
    assert upstream["style"] == expected_style
    for tok in forbidden_tokens:
        assert tok not in upstream["style"].lower(), (
            f"Leaked {tok!r} in upstream style {upstream['style']!r} from {hostile_style!r}"
        )


@pytest.mark.parametrize(
    "benign_text",
    [
        "drake and duck pond",
        "a drake duck",
        "queen size bed",
        "rock",
        "swift river current",
        "A B C D E F, kids alphabet song",
    ],
)
def test_r4_benign_phrases_untouched(client, _isolate_suno, benign_text):
    data, status, upstream = _submit(
        client,
        {"style": benign_text, "lyrics": "[Verse 1]\nOriginal song lyrics"},
    )
    assert status == 200
    assert data["prompt_sanitized"] is False
    assert data["sanitized_removals"] == []
    assert upstream["style"] == benign_text


# ---------------------------------------------------------------------------
# Negative controls: prove _action_generate & _submit_suno_job invoke the guard
# ---------------------------------------------------------------------------


def test_negative_control_bypassing_sanitizer_leaks_artist_name(client, _isolate_suno, monkeypatch):
    """If the guard is removed/bypassed in routes.suno, the raw artist string
    reaches upstream — proving the positive tests genuinely exercise the route guard."""

    def _noop_sanitizer(*, style="", prompt="", title="", lyrics="", has_lyrics_field=False):
        return SanitizationResult(
            style=style, prompt=prompt, title=title, lyrics=lyrics, removed=[], sanitized=False, note=""
        )

    monkeypatch.setattr(suno, "sanitize_suno_inputs", _noop_sanitizer)
    data, status, upstream = _submit(
        client,
        {
            "title": "Spray Me Foam Parody",
            "style": "parody of Baby One More Time by Britney Spears, bubblegum teen dance-pop",
            "lyrics": "[Verse 1]\nSpray foam tight",
        },
    )
    assert status == 200
    assert "Britney Spears" in upstream["style"]
    assert data["prompt_sanitized"] is False


def test_negative_control_bypassing_payload_chokepoint_leaks_on_cover(client, _isolate_suno, monkeypatch):
    """If sanitize_suno_payload is bypassed in _submit_suno_job, cover/extend leak upstream."""

    def _noop_payload(fields, *, fallback_fields=(), fallback_values=None):
        return dict(fields), SanitizationResult(removed=[], sanitized=False, note="", fields=dict(fields))

    monkeypatch.setattr(suno, "sanitize_suno_payload", _noop_payload)
    data, status, upstream = _post_action(
        client,
        {
            "action": "cover",
            "song_url": "https://example.com/song.mp3",
            "style": "in the style of Britney Spears, disco funk",
            "title": "Drake Remix",
        },
    )
    assert status == 200
    assert "Britney Spears" in upstream["style"]
    assert "Drake" in upstream["title"]
    assert data["prompt_sanitized"] is False

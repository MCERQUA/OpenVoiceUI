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
# Negative control: proves _action_generate actually invokes the guard
# ---------------------------------------------------------------------------


def test_negative_control_bypassing_sanitizer_leaks_artist_name(client, _isolate_suno, monkeypatch):
    """If the guard is removed/bypassed in routes.suno, the raw artist string
    reaches upstream — proving the positive tests genuinely exercise the route guard."""

    def _noop_sanitizer(*, style="", prompt="", title="", has_lyrics_field=False):
        return SanitizationResult(style=style, prompt=prompt, title=title, removed=[], sanitized=False, note="")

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

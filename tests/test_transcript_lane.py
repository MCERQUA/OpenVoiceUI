"""A transcript records only explicit, recognized user input sources."""
import json

import pytest

import routes.transcripts as transcripts


@pytest.mark.parametrize('fields, expected', [
    ({'lane': 'text', 'tts_provider': 'enabled'}, 'text'),
    ({'lane': 'voice', 'tts_provider': None}, 'voice'),
    ({'tts_provider': 'enabled'}, None),
    ({'lane': 'system'}, None),
    ({'lane': ['text']}, None),
])
def test_transcript_lane(tmp_path, monkeypatch, fields, expected):
    monkeypatch.setattr(transcripts, 'TRANSCRIPTS_DIR', str(tmp_path))
    rel = transcripts.save_conversation_turn('hi', 'hello', **fields)
    record = json.loads((tmp_path / rel.split('/', 1)[1]).read_text(encoding='utf-8'))
    assert record['schema'] == 'v1'
    assert record['lane'] == expected

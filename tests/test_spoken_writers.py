"""End-to-end writer checks with local fixtures and no external speech provider."""
import json
import logging
import sqlite3
from unittest.mock import Mock

import pytest
from flask import Flask

from routes import conversation as conv, transcripts
from services.spoken_privacy import MARK

VALUE = 'a3bc' * 6
WORDS = 'secret is ' + VALUE


@pytest.fixture()
def client(monkeypatch, tmp_path):
    app = Flask(__name__)
    app.register_blueprint(transcripts.transcripts_bp)
    app.register_blueprint(conv.conversation_bp)
    monkeypatch.setattr(transcripts, 'TRANSCRIPTS_DIR', str(tmp_path))
    return app.test_client()


def test_listen_transcript_masks_title_filename_and_text(client, tmp_path):
    res = client.post('/api/transcripts/save', json={'title': WORDS, 'text': WORDS})
    assert res.status_code == 200
    name = res.json['filename']
    assert VALUE not in name
    saved = (tmp_path / res.json['date'] / name).read_text()
    assert VALUE not in saved and saved.count(MARK) == 2


def test_turn_masks_both_speakers_and_tool_summary_before_truncation(client, tmp_path):
    actions = [{'type': 'tool', 'phase': 'result', 'result': ' ' * 110 + WORDS}]
    path = transcripts.save_conversation_turn(WORDS, WORDS, actions=actions)
    saved = (tmp_path / path.split('/', 1)[1]).read_text()
    data = json.loads(saved)
    assert VALUE not in saved
    assert MARK in data['user'] and MARK in data['assistant']
    assert VALUE[:2] not in data['tools'][0]['summary']


def test_conversation_row_and_brain_event(monkeypatch, tmp_path):
    db = tmp_path / 'conversation.db'
    events = tmp_path / 'events.jsonl'
    monkeypatch.setattr(conv, 'DB_PATH', db)
    monkeypatch.setattr(conv, 'BRAIN_EVENTS_PATH', events)
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE conversation_log '
                     '(session_id, role, message, tts_provider, voice, created_at)')
        for role in ('user', 'assistant'):
            conv.log_conversation(role, WORDS)
        conv._flush_db_writes()
        rows = conn.execute('SELECT message FROM conversation_log').fetchall()
    assert len(rows) == 2
    assert all(VALUE not in msg and MARK in msg for msg, in rows)
    text = events.read_text()
    assert VALUE not in text and text.count(MARK) == 2


def test_request_event_omits_sensitive_context(client, caplog):
    caplog.set_level(logging.INFO)
    # The normal input limit terminates this request before any gateway call.
    raw = 'hello ' * 84000 + WORDS
    res = client.post('/api/conversation', json={'message': raw, 'ui_context': {'text': WORDS}})
    assert res.status_code == 400
    assert 'Received conversation request:' in caplog.text
    assert VALUE not in caplog.text


def test_steer_keeps_the_turn_and_prompts_a_safe_response(client, monkeypatch):
    send = Mock(return_value=True)
    monkeypatch.setattr(conv.gateway_manager, 'send_steer', send)
    monkeypatch.setattr(conv, 'log_conversation', Mock())
    res = client.post('/api/conversation/steer', json={'message': WORDS})
    assert res.status_code == 200
    spoken = send.call_args.args[0]
    assert MARK in spoken and VALUE not in spoken
    assert 'own words' in spoken


def test_direct_speech_and_streaming_cleaner(client, monkeypatch):
    provider = Mock()
    provider.get_info.return_value = {'audio_format': 'wav'}
    provider.generate_speech.return_value = b'audio'
    monkeypatch.setattr(conv, 'get_provider', lambda _: provider)
    res = client.post('/api/tts/generate', json={'text': WORDS, 'options': {'text': WORDS}})
    assert res.status_code == 200
    spoken = provider.generate_speech.call_args.kwargs['text']
    assert VALUE not in spoken and MARK in spoken
    assert VALUE not in conv.clean_for_tts(WORDS)

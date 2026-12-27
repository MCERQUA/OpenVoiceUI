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


@pytest.mark.parametrize('terminal', [
    {'type': 'delta', 'text': 'partial'},
    {'type': 'text_done', 'response': 'aborted', 'aborted': True},
    {'type': 'text_done', 'response': 'deferred', 'deferred': True},
    {'type': 'text_done', 'response': 'failure', 'error': True},
    {'type': 'text_done', 'response': 'unfinished', 'timed_out': True},
    {'type': 'text_done', 'response': ''},
    {'type': 'text_done', 'response': WORDS},
])
def test_offline_relay_masks_only_eligible_turns(monkeypatch, terminal):
    gateway = Mock()
    monkeypatch.setattr(conv.gateway_manager, 'get', lambda _: gateway)
    monkeypatch.setattr(conv, '_STREAM_RELAY_ABORT_GRACE_S', 0)
    monkeypatch.setattr(conv, '_last_user_abort_ts', 0)
    monkeypatch.setattr(conv, 'gateway_reports_tools', lambda _: False)
    conv._stream_offline_relay(
        None, terminal, gateway_id='test', agent_id=None, session_key='speech',
        run_id='test', t_request_start=10, t_disconnect=11,
    )
    deliver = gateway.deliver_offline_completion
    if terminal.get('response') == WORDS:
        deliver.assert_called_once()
        sent = deliver.call_args.args[0]
        assert MARK in sent and VALUE not in sent
    else:
        deliver.assert_not_called()


def test_one_turn_cue_is_scoped_to_a_single_app_session(client, monkeypatch):
    # The browser uses a new timestamp plus random suffix for each session.
    first, second = 'session_1700000000000_abc123', 'session_1700000000000_def456'
    word = 'Demo!' + '472'
    monkeypatch.setattr(conv._db_write_queue, 'put', Mock())
    monkeypatch.setattr(conv, '_notify_brain', Mock())

    def prompt(sid):
        conv.log_conversation('assistant', 'Use your login.', session_id=sid)

    prompt(first)
    assert conv._mask_incoming(second, word) == word
    assert conv._mask_incoming(first, word) == MARK
    assert conv._mask_incoming(first, word) == word
    prompt(first)
    assert conv._mask_incoming(first, 'Good morning') == 'Good morning'
    assert conv._mask_incoming(first, word) == word
    prompt(first)
    conv.log_conversation('assistant', 'What is next?', session_id=first)
    assert conv._mask_incoming(first, word) == word
    prompt(first)
    client.post('/api/conversation/reset', json={'session_id': first})
    assert conv._mask_incoming(first, word) == word
    for shared in ('default', None, 'shared-room'):
        prompt(shared)
        assert conv._mask_incoming(shared, word) == word


def test_session_cue_covers_request_before_logging(client, monkeypatch, caplog):
    sid = 'session_1700000000001_ab12cd'
    word = 'Demo!' + '472'
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(conv._db_write_queue, 'put', Mock())
    monkeypatch.setattr(conv, '_notify_brain', Mock())
    conv.log_conversation('assistant', 'Check the password field.', session_id=sid)
    # Stop after the ingress log. No gateway or external calls.
    class Logged(Exception):
        pass

    monkeypatch.setattr(conv, '_gateway_in_charge', Mock(side_effect=Logged))
    with client.application.test_request_context('/api/conversation', method='POST',
                                                 json={'session_id': sid, 'message': word}):
        with pytest.raises(Logged):
            conv._conversation_inner()
    assert MARK in caplog.text
    assert word not in caplog.text


def test_uppercase_estimate_reaches_each_writer_intact(client, tmp_path, monkeypatch):
    estimate = (
        'CUSTOMER ESTIMATE 4032\n'
        'OPEN CELL FOAM 5 INCHES ON WALLS AND 8 INCHES ON ROOF\n'
        '2640 SQUARE FEET\n'
        'CALL 202-555-0168 FOR SITE VISIT\n'
        'TOTAL PRICE $6,360.00\n'
        'ID ' + '9071' * 8
    )
    assert conv._mask_incoming('session_1700000000001_qwe123', estimate) == estimate
    spoken = conv.clean_for_tts(estimate)
    assert 'redacted' not in spoken.lower() and '2640' in spoken and 'FOAM' in spoken
    result = client.post('/api/transcripts/save', json={'text': estimate})
    assert result.status_code == 200
    path = tmp_path / result.json['date'] / result.json['filename']
    assert path.read_text().endswith(estimate + '\n')
    turn = transcripts.save_conversation_turn(estimate, estimate)
    data = json.loads((tmp_path / turn.split('/', 1)[1]).read_text())
    assert data['user'] == data['assistant'] == estimate

    events = tmp_path / 'events.jsonl'
    db = tmp_path / 'conversation.db'
    monkeypatch.setattr(conv, 'DB_PATH', db)
    monkeypatch.setattr(conv, 'BRAIN_EVENTS_PATH', events)
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE conversation_log '
                     '(session_id, role, message, tts_provider, voice, created_at)')
        conv.log_conversation('user', estimate)
        conv._flush_db_writes()
        assert conn.execute('SELECT message FROM conversation_log').fetchone() == (estimate,)
    assert json.loads(events.read_text())['message'] == estimate


@pytest.mark.parametrize('stream', [False, True])
def test_app_delivers_action_tags_but_speaks_only_words(client, tmp_path, monkeypatch, stream):
    answer = ('Your page is ready. [CANVAS:name-20261227] [CANVAS:sample-project-20261227] '
              '[MUSIC_PLAY:Blue-On-My-Way-Home-27a3b4c5]')

    def respond(events, *args, **kwargs):
        events.put({'type': 'text_done', 'response': answer, 'actions': []})

    # Keep all application writers active. Only the gateway and synthesizer are fixtures.
    gateway = Mock()
    gateway.is_configured.return_value = True
    gateway.get.return_value = None
    gateway.stream_to_queue.side_effect = respond
    speak = Mock(return_value='QUJD')
    db = tmp_path / 'conversation.db'
    events = tmp_path / 'events.jsonl'
    monkeypatch.setattr(conv, 'gateway_manager', gateway)
    monkeypatch.setattr(conv, '_tts_generate_b64', speak)
    monkeypatch.setattr(conv, 'DB_PATH', db)
    monkeypatch.setattr(conv, 'BRAIN_EVENTS_PATH', events)
    monkeypatch.setattr(conv, 'log_metrics', lambda metrics: None)
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE conversation_log '
                     '(session_id, role, message, tts_provider, voice, created_at)')
        result = client.post('/api/conversation', query_string={'stream': int(stream)},
                             json={'message': 'Show my page and play the song.'})
        assert result.status_code == 200
        if stream:
            packets = [json.loads(line) for line in result.data.splitlines() if line]
            body = next(item for item in packets if item['type'] == 'text_done')
        else:
            body = result.json
        assert body['response'] == answer
        conv._flush_db_writes()
        assert conn.execute("SELECT message FROM conversation_log WHERE role='assistant'").fetchone() == (answer,)
    assert json.loads(next(tmp_path.glob('*/*.json')).read_text())['assistant'] == answer
    assert json.loads(events.read_text().splitlines()[-1])['message'] == answer
    assert [call.args[0].strip() for call in speak.call_args_list] == ['Your page is ready.']

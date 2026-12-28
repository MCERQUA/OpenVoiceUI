"""Service Health and the voice page tell the same story about a voice."""
import pytest

import routes.services as services


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(services, '_live', {})


def test_a_voice_is_healthy_only_when_the_live_look_says_so(monkeypatch):
    looks = []

    def look(include_inactive, probe):
        looks.append(probe)
        return [{'provider_id': 'here', 'status': 'active'}, {'provider_id': 'off', 'status': 'offline', 'error': 'off'},
                {'provider_id': 'keyless', 'status': 'error', 'error': 'no key'}]

    monkeypatch.setattr('tts_providers.list_providers', look)
    for _ in range(2):
        health = {d['id']: d['health'] for d in services._tts_descriptors()}
        assert {i: h['healthy'] for i, h in health.items()} == {'here': True, 'off': False, 'keyless': False}
        assert health['off']['error'] == 'off'
    assert looks == [True]          # one look serves both


@pytest.mark.parametrize('answers', [True, False])
def test_the_local_speech_service_is_asked(monkeypatch, answers):
    monkeypatch.setattr(services, '_local_stt_answers', lambda: answers)
    health = {d['id']: d['health'] for d in services._stt_descriptors()}
    assert health['whisper']['healthy'] is answers and health['whisper']['checked'] == 'live'
    assert health['webspeech']['checked'] == 'browser' and health['deepgram']['checked'] == 'key'


def test_no_answer_from_the_speech_service_is_not_healthy(monkeypatch):
    monkeypatch.setenv('PARAKEET_STT_URL', 'http://127.0.0.1:9')
    assert services._local_stt_answers() is False

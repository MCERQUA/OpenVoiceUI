"""The admin page's voice, speech, key and set-up routes tell what is so, in the same words for every screen."""
import json
import re
from pathlib import Path

import pytest
from flask import Flask

import routes.services as services
import routes.vault as vault_routes

ROOT = Path(__file__).resolve().parent.parent
ROW = {'name': 'Groq voice', 'group': 'Voice', 'has_value': True, 'env_var': 'GROQ_API_KEY', 'not_active': '',
       'stored_only': False, 'not_removed': '', 'consumers': ['openvoiceui']}


@pytest.fixture()
def looks(monkeypatch):
    """A catalog with no framework, no answer from the speech service and no key in the app."""
    for name in ('GROQ_API_KEY', 'XAI_API_KEY', 'DEEPGRAM_API_KEY', 'STT_API_URL', 'STT_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(services, '_live', {})
    monkeypatch.setattr(services, '_local_stt_answers', lambda: False)
    monkeypatch.setattr(services, '_gateway_descriptors', lambda: [])
    monkeypatch.setattr('tts_providers.list_providers', lambda **kw: [
        {'provider_id': p, 'status': 'error', 'requires_api_key': True} for p in ('groq', 'grok')])
    rows = {}
    monkeypatch.setattr(services, '_credential_status', lambda: rows)
    return rows


def _by_id(kind):
    return {s['id']: s for s in services.build_catalog()['services'] if s['service'] == kind}


def test_one_key_has_one_answer_for_the_voice_and_the_speech_service(looks):
    looks['groq_tts'] = dict(ROW)        # saved, but the running app does not have it
    tts, stt = _by_id('tts')['groq']['health']['key'], _by_id('stt')['groq']['health']['key']
    assert tts == stt and tts['words'] == 'not active yet' and tts['cred_id'] == 'groq_tts'
    looks['groq_tts']['has_value'] = False
    assert _by_id('stt')['groq']['health']['key']['words'] == 'no key'


def test_grok_is_known_by_its_own_key(looks, monkeypatch):
    monkeypatch.setenv('XAI_API_KEY', 'made-up')
    assert _by_id('tts')['grok']['health']['key']['words'] == 'key saved'


def test_the_external_speech_service_needs_its_address_only(looks, monkeypatch):
    monkeypatch.setenv('STT_API_URL', 'http://speech.invalid')
    assert _by_id('stt')['external']['health']['healthy'] is True


def test_every_speech_service_that_can_be_chosen_is_one_the_voice_app_knows(looks):
    known = set(re.findall(r"sttProvider === '([\w-]+)'", (ROOT / 'src' / 'app.js').read_text())) | {'webspeech'}
    offered = {i for i, s in _by_id('stt').items() if s['meta'].get('app_uses', True)}
    assert offered and offered <= known, offered - known


def _call(view, path='/x', **kw):
    app = Flask(__name__)
    with app.test_request_context(path, **kw):
        out = view()
        out = out[0] if isinstance(out, tuple) else out
        return out.get_json()


def test_connections_says_the_same_and_leaves_an_absent_framework_out(looks, monkeypatch):
    import services.vault as vault
    monkeypatch.setattr(vault, 'get_credentials_status', lambda u: [
        {**ROW, 'id': 'groq_tts', 'type': 'api_key', 'consumers': ['openclaw', 'openvoiceui']}])
    monkeypatch.setattr(vault, 'get_current_model_selection', lambda u: {'primary': '', 'fallback': ''})
    monkeypatch.setattr(vault, 'get_available_models', lambda u: [])
    monkeypatch.setattr(vault_routes, '_openclaw_set_up', lambda: False, raising=False)
    monkeypatch.setattr('routes.admin._active_gateway_id', lambda: 'own-brain')
    out = _call(vault_routes.list_credentials)
    cred = out['groups'][0]['credentials'][0]
    assert cred['not_active'] and cred['consumers'] == ['openvoiceui']
    assert out['model_choice'] == {'framework': 'own-brain', 'name': 'own-brain', 'supported': False}


def test_a_model_choice_that_cannot_be_read_is_not_called_empty(monkeypatch, tmp_path):
    import services.vault as vault
    monkeypatch.setattr(vault, '_safe_exists', lambda p: False)
    assert vault.get_current_model_selection('nobody').get('unreadable') is True


def test_platform_setup_counts_a_sign_in_the_running_app_has(monkeypatch, tmp_path):
    monkeypatch.setattr(vault_routes, '_read_platform_oauth_env', lambda: {})
    monkeypatch.setattr(vault_routes, '_is_operator', lambda: True)
    monkeypatch.setattr(vault_routes, '_redirect_uris_for_provider', lambda p: [])
    monkeypatch.setattr(vault_routes, '_redirect_note', lambda p: '')
    monkeypatch.setenv('GOOGLE_OAUTH_CLIENT_ID', 'made-up-id')
    monkeypatch.setenv('GOOGLE_OAUTH_CLIENT_SECRET', 'made-up-secret-value')
    google = next(p for p in _call(vault_routes.platform_setup_get)['providers'] if p['id'] == 'google')
    assert google['configured'] is True and 'made-up-secret-value' not in json.dumps(google)


@pytest.fixture()
def tts(monkeypatch, tmp_path):
    """The voice routes on a copy of the voice settings."""
    import routes.conversation as conv
    import tts_providers
    cfg = tmp_path / 'providers_config.json'
    cfg.write_text((ROOT / 'tts_providers' / 'providers_config.json').read_text())
    monkeypatch.setattr(conv, '_tts_config_path', lambda: cfg, raising=False)
    monkeypatch.setattr(conv, '__file__', str(tmp_path / 'routes' / 'conversation.py'))     # base code finds it here
    (tmp_path / 'tts_providers').mkdir()
    (tmp_path / 'tts_providers' / 'providers_config.json').symlink_to(cfg)
    monkeypatch.setattr(tts_providers, '_CONFIG_PATH', str(cfg))
    tts_providers.invalidate()
    app = Flask(__name__)
    app.register_blueprint(conv.conversation_bp)
    yield app.test_client(), conv, monkeypatch
    tts_providers.invalidate()


def test_the_saved_default_voice_is_given_back_and_used(tts):
    client, conv, monkeypatch = tts
    monkeypatch.setattr(conv, 'list_providers', lambda **kw: [{'provider_id': 'supertonic', 'status': 'active'}])
    assert client.put('/api/tts/default-voice', json={'provider': 'supertonic', 'voice': 'F2'}).status_code == 200
    assert client.put('/api/tts/default-provider', json={'provider': 'supertonic'}).status_code == 200
    assert client.get('/api/tts/providers').get_json().get('default_voices') == {'supertonic': 'F2'}
    spoke = []

    class Voice:
        def generate_speech(self, **kw):
            spoke.append(kw.get('voice'))
            return b'x'

        def get_info(self):
            return {}

    monkeypatch.setattr(conv, 'get_provider', lambda pid: Voice())
    assert client.post('/api/tts/generate', json={'text': 'hello'}).status_code == 200
    assert spoke == ['F2']


def test_a_voice_without_its_key_cannot_be_made_the_default(tts):
    client, conv, monkeypatch = tts
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    import tts_providers
    tts_providers.invalidate()
    assert client.put('/api/tts/default-provider', json={'provider': 'groq'}).status_code == 400

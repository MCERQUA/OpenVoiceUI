"""Voice, speech, Service Health, Connections and Platform Setup in a real headless Chromium: what is saved is shown,
a save sends only what was changed, a failed request says so, and one key has the same words everywhere. The catalog
is the real one (routes/services.py); the other answers are made up.

Skipped without playwright or a browser.
"""
import json
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, jsonify, request  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import routes.services as services  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WAITING = 'Saved. It is not active yet.'


class State:
    def __init__(self):
        self.puts = []
        self.fail = set()
        self.profile = {'id': 'desk', 'voice': {'tts_provider': 'old-engine', 'voice_id': 'old-voice'},
                        'stt': {'provider': 'old-speech', 'wake_words': ['hello there']}}
        self.chain = {'groq': 'supertonic'}
        self.credentials = {'groups': [{'name': 'Voice', 'credentials': [
            {'id': 'groq_tts', 'name': 'Groq voice', 'type': 'api_key', 'has_value': True, 'not_active': WAITING},
            {'id': 'cal', 'name': 'Calendar', 'type': 'oauth2', 'has_value': True, 'enabled': False,
             'platform_configured': True, 'masked_value': 'someone'}]}],
            'models': [{'id': 'a/one', 'name': 'One', 'provider': 'a'}, {'id': 'a/two', 'name': 'Two', 'provider': 'a'}],
            'model_selection': {'primary': 'gone/model', 'fallback': 'a/two'},
            'model_choice': {'supported': True}}


@pytest.fixture()
def server(monkeypatch):
    st = State()
    monkeypatch.setattr(services, '_live', {})
    monkeypatch.setattr(services, '_local_stt_answers', lambda: False)
    monkeypatch.setattr(services, '_gateway_descriptors', lambda: [])
    monkeypatch.setattr(services, '_llm_descriptors', lambda: [])
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    monkeypatch.setattr('tts_providers.list_providers', lambda **kw: [
        {'provider_id': 'groq', 'name': 'Groq Orpheus', 'status': 'error', 'error': 'GROQ_API_KEY not set',
         'requires_api_key': True}])
    monkeypatch.setattr(services, '_credential_status', lambda: {'groq_tts': {
        'name': 'Groq voice', 'group': 'Voice', 'has_value': True, 'env_var': 'GROQ_API_KEY', 'not_active': WAITING}})
    app = Flask(__name__)
    app.register_blueprint(services.services_bp)

    @app.before_request
    def answers():
        path = request.path
        if path in st.fail:
            return jsonify(error='broken'), 500
        if request.method == 'PUT':
            st.puts.append((path, request.get_json()))
            return jsonify(ok=True, id='desk')

    def add(rule, make):
        app.add_url_rule(rule, rule, lambda **kw: make(), methods=['GET', 'PUT'])

    app.add_url_rule('/admin', 'admin', lambda: (ROOT / 'src' / 'admin.html').read_text())
    add('/api/config', lambda: jsonify({}))
    add('/api/profiles', lambda: jsonify(active='desk', profiles=[{'id': 'desk', 'name': 'Front desk'}]))
    add('/api/profiles/<pid>', lambda: jsonify(st.profile))
    add('/api/tts/providers', lambda: jsonify(default_provider='old-engine', default_voices={'groq': 'troy'}, providers=[
        {'provider_id': 'groq', 'name': 'Groq Orpheus', 'voices': ['autumn', 'troy'], 'requires_api_key': True,
         'cloned_voices': [{'voice_id': 'clone_1', 'name': 'My clone'}]},
        {'provider_id': 'supertonic', 'name': 'Supertonic', 'voices': ['F1']}]))
    add('/api/tts/voices', lambda: jsonify(voices={}))
    add('/api/admin/tts-fallback', lambda: jsonify(chain=st.chain, voice_gender={}, provider_ids=['groq', 'supertonic']))
    add('/api/vault/credentials', lambda: jsonify(st.credentials))
    add('/api/vault/platform-setup', lambda: jsonify(providers=[
        {'id': 'x', 'name': 'Example Cloud', 'setup_steps': [], 'configured': False}]))
    add('/api/admin/ai-config', lambda: jsonify(primary='a/one', fallback='a/two'))
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    st.url = f'http://127.0.0.1:{srv.server_port}'
    yield st
    srv.shutdown()


@pytest.fixture()
def page(server):
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        page = b.new_page()
        page.set_default_timeout(5000)
        page.route('https://**/*', lambda r: r.abort())
        page.goto(server.url + '/admin')
        yield page
        b.close()


def _open(page, screen, mark):
    page.evaluate(f"show('{screen}')")
    page.locator(mark).first.wait_for(state='attached')


def _chosen(page, sel):
    return page.locator(sel).evaluate('e => [e.value, e.options[e.selectedIndex].textContent]')


def _sent(page, server):
    page.wait_for_timeout(400)
    return server.puts


def test_a_saved_voice_that_is_not_in_the_list_stays_shown(server, page):
    _open(page, 'tts', '#tts-prov')
    assert _chosen(page, '#tts-prov') == ['old-engine', 'old-engine (saved, not in the list)']
    assert _chosen(page, '#tts-voice') == ['old-voice', 'old-voice (saved, not in the list)']
    assert _chosen(page, '#tts-def-prov')[0] == 'old-engine'


def test_saving_a_voice_sends_only_what_was_changed(server, page):
    server.profile['voice'] = {'tts_provider': 'groq', 'voice_id': 'clone_1'}
    _open(page, 'tts', '#tts-prov')
    assert _chosen(page, '#tts-voice') == ['clone_1', 'My clone']
    page.get_by_role('button', name='Save to Active Profile').click()
    assert _sent(page, server) == []
    page.select_option('#tts-voice', 'troy')
    page.get_by_role('button', name='Save to Active Profile').click()
    assert _sent(page, server) == [('/api/profiles/desk', {'voice': {'voice_id': 'troy'}})]


def test_the_saved_default_voice_is_shown(server, page):
    server.profile['voice'] = {'tts_provider': 'groq', 'voice_id': 'troy'}
    _open(page, 'tts', '#tts-def-prov')
    page.select_option('#tts-def-prov', 'groq')
    assert _chosen(page, '#tts-def-voice')[0] == 'troy'


def test_an_unreadable_fallback_chain_cannot_be_saved_over(server, page):
    server.fail.add('/api/admin/tts-fallback')
    _open(page, 'tts', '#tts-prov')
    assert page.get_by_role('button', name='Save Chain').count() == 0
    assert 'Could not load the saved chain' in page.locator('#tts-content').inner_text()


def test_speech_shows_what_is_saved_and_saves_only_a_change(server, page):
    _open(page, 'stt', '#stt-wake')
    assert page.locator('.prov-item.sel[id^="si-"]').inner_text().startswith('old-speech (saved, not in the list)')
    page.get_by_role('button', name='Save to Active Profile').click()
    page.get_by_role('button', name='Save Wake Words').click()
    assert _sent(page, server) == []


def test_speech_without_the_agent_offers_no_save(server, page):
    server.fail.add('/api/profiles/active')
    _open(page, 'stt', '#si-webspeech')
    assert page.locator('#stt-content .prov-item.sel').count() == 0
    assert page.get_by_role('button', name='Save Wake Words').count() == 0
    assert 'HTTP 500' in page.locator('#stt-content').inner_text()


def test_one_key_has_the_same_words_on_every_screen(server, page):
    _open(page, 'health', '#health-tbody tr td:nth-child(4)')
    rows = {t.split('\t')[1]: t.lower() for t in page.locator('#health-tbody tr').all_inner_texts()}
    assert 'not active yet' in rows['groq'] and 'no key' not in rows['groq']
    _open(page, 'stt', '#si-groq')
    assert 'not active yet' in page.locator('#si-groq').inner_text().lower()
    assert 'unhealthy' in page.locator('#si-whisper').inner_text().lower()
    _open(page, 'tts', '#tts-prov')
    card = page.locator('#tts-content .box', has=page.locator('#tts-test-voice-groq')).last.inner_text().lower()
    assert 'unhealthy' in card and 'not active yet' in card and 'key set' not in card
    _open(page, 'connections', '#connections-content .box-title')
    assert 'not active yet' in page.locator('#connections-content').inner_text().lower()


def test_health_that_cannot_be_asked_says_so(server, page):
    server.fail.add('/api/services/health')
    page.evaluate("show('health')")
    page.locator('#health-tbody', has_text='HTTP 500').wait_for()


def test_connections_that_cannot_be_asked_says_so(server, page):
    server.fail.add('/api/vault/credentials')
    page.evaluate("show('connections')")
    page.locator('#connections-content', has_text='HTTP 500').wait_for()


def test_connections_keeps_the_saved_model_and_sends_only_the_changed_one(server, page):
    _open(page, 'connections', '#vault-primary')
    assert _chosen(page, '#vault-primary') == ['gone/model', 'gone/model (saved, not in the list)']
    assert 'Paused' in page.locator('#connections-content').inner_text()
    page.select_option('#vault-fallback', 'a/one')
    assert _sent(page, server) == [('/api/admin/ai-config', {'fallback': 'a/one'})]


def test_another_framework_gets_no_model_boxes(server, page):
    server.credentials['model_choice'] = {'supported': False, 'name': 'Own brain'}
    _open(page, 'connections', '#connections-content .box-title')
    assert page.locator('#vault-primary').count() == 0
    assert 'Own brain' in page.locator('#connections-content').inner_text()


def test_platform_setup_names_what_the_server_lists(server, page):
    page.evaluate("show('platform-setup')")
    page.locator('#platform-setup-sub', has_text='Example Cloud').wait_for()
    assert 'Facebook' not in page.locator('#platform-setup-sub').inner_text()

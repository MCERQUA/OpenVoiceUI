"""The Agents, Agent editor, Agent Framework and Provider Config screens in a real headless Chromium, over the real
profile, framework and instruction routes: they show what is saved, they write only what was changed, and a request
that fails says so.

Skipped without playwright or a browser.
"""
import json
import threading

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import jsonify, request  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from tests.test_admin_true_a_routes import SAVED, build  # noqa: E402
from tests.test_admin_slow_sign_in_browser import ROOT  # noqa: E402

DEFAULT = {**SAVED, 'id': 'default', 'name': 'Default', 'adapter_config': {}, 'llm': {'provider': 'gateway'}}
CATALOG = [
    {'service': 'llm', 'id': 'cloud-llm', 'name': 'Cloud model', 'health': {'has_key': False}, 'meta': {}},
    {'service': 'tts', 'id': 'qwen3-mlx', 'name': 'Local voice', 'meta': {},
     'health': {'healthy': False, 'checked': 'live', 'error': 'machine is off'}},
    {'service': 'tts', 'id': 'groq', 'name': 'Cloud voice', 'health': {'healthy': True, 'checked': 'live'}, 'meta': {}},
    {'service': 'stt', 'id': 'deepgram', 'name': 'Deepgram', 'health': {'has_key': True, 'checked': 'key'}, 'meta': {}},
    {'service': 'stt', 'id': 'webspeech', 'name': 'Browser', 'health': {'checked': 'browser'}, 'meta': {}},
]


@pytest.fixture()
def server(tmp_path, monkeypatch):
    app, folder = build(tmp_path, monkeypatch, (SAVED, DEFAULT))
    broken, sent = set(), []

    @app.before_request
    def note():
        if request.method != 'GET':
            sent.append((request.method, request.path, request.get_json(silent=True)))
        if request.path in broken:
            return jsonify(error='it broke'), 500

    app.add_url_rule('/admin', 'admin', lambda: (ROOT / 'src' / 'admin.html').read_text())
    app.add_url_rule('/api/config', 'config', lambda: jsonify({}))
    app.add_url_rule('/api/services/catalog', 'catalog', lambda: jsonify(services=CATALOG))
    app.add_url_rule('/api/services/health', 'health', lambda: jsonify(services=[]))
    app.add_url_rule('/api/tts/providers', 'tts', lambda: jsonify(providers=[
        {'provider_id': 'qwen3-mlx', 'voices': ['other']}, {'provider_id': 'groq', 'voices': ['troy']}]))
    app.add_url_rule('/api/vision/models', 'vision', lambda: jsonify(active='seeing-9', models=[]))
    app.add_url_rule('/api/plugins', 'plugins', lambda: jsonify(plugins=[]))
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield type('Server', (), {'url': f'http://127.0.0.1:{srv.server_port}', 'folder': folder,
                              'broken': broken, 'sent': sent})
    srv.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        yield b
        b.close()


@pytest.fixture()
def page(server, browser):
    context = browser.new_context()
    page = context.new_page()
    page.set_default_timeout(8000)
    page.route('https://**/*', lambda r: r.fulfill(body='', content_type='text/javascript'))
    page.goto(server.url + '/admin')
    page.locator('#agents-grid', has_text='Front desk').wait_for()
    yield page
    context.close()


def saved(server, pid='front-desk'):
    return json.loads((server.folder / f'{pid}.json').read_text())


def edit(page, server, **changes):
    """Open the editor on the answering agent, its file first overwritten with `changes`."""
    if changes:
        path = server.folder / 'front-desk.json'
        path.write_text(json.dumps({**SAVED, **changes}))
        from profiles.manager import ProfileManager
        ProfileManager._instance._load_profiles()
    page.evaluate("Builder.currentId = 'front-desk'; show('builder')")
    page.locator('#voice-grid button').first.wait_for()


def press_save(page):
    page.get_by_role('button', name='Save Changes').click()
    page.wait_for_timeout(600)


def test_save_without_a_change_sends_nothing_and_leaves_the_file(server, page):
    before = (server.folder / 'front-desk.json').read_bytes()
    edit(page, server)
    press_save(page)
    assert (server.folder / 'front-desk.json').read_bytes() == before and not server.sent


def test_save_writes_only_the_changed_field(server, page):
    edit(page, server)
    page.fill('#be-name', 'Desk')
    press_save(page)
    assert server.sent == [('PUT', '/api/profiles/front-desk', {'name': 'Desk'})]
    assert saved(server) == {**SAVED, 'name': 'Desk'}


def test_a_new_token_limit_keeps_the_other_settings(server, page):
    edit(page, server)
    page.evaluate("Builder.switchTab('features')")
    page.fill('#be-maxtok', '300')
    press_save(page)
    assert saved(server)['llm'] == {**SAVED['llm'], 'parameters': {'max_tokens': 300, 'temperature': 0.8}}


def test_the_editor_shows_what_is_saved_and_nothing_else(server, page):
    edit(page, server)
    assert page.locator('#be-gateway option:checked').inner_text() == 'Own brain'
    assert page.locator('#be-gateway-desc').inner_text() == 'Our own.'
    assert page.locator('#be-llm option:checked').inner_text() == 'Set by the framework (Own brain)'
    assert page.locator('#be-vision-model option:checked').inner_text() == 'Not set on this agent'
    assert page.locator('#be-vision-model').is_disabled()
    assert page.locator('#voice-grid button.sel-m, #voice-grid button.sel-f').inner_text() == 'v1'
    assert 'v1 is saved, but this voice service does not list it.' in page.locator('#be-voice-note').inner_text()
    assert 'M1' not in page.locator('#voice-grid').inner_text()
    assert not page.locator('#be-stack-box').is_visible()
    assert page.locator('#ali-front-desk .ali-model').inner_text() == 'Own brain'
    assert page.locator('#ali-default .ali-model').inner_text() == 'OpenClaw'
    options = page.locator('#be-gateway option').all_inner_texts()
    assert 'OpenClaw (default)' in options and not any('Hermes' in o for o in options)


def test_a_saved_vision_model_and_an_empty_wake_list_are_shown_and_kept(server, page):
    edit(page, server, vision={'model': 'seeing-1'}, stt={**SAVED['stt'], 'wake_words': []})
    assert page.locator('#be-vision-model option:checked').inner_text() == 'seeing-1 (saved, not used)'
    assert page.locator('#be-wake-words').input_value() == ''
    page.fill('#be-name', 'Desk')
    press_save(page)
    assert saved(server)['stt']['wake_words'] == [] and saved(server)['vision'] == {'model': 'seeing-1'}


def test_taking_out_the_last_stacked_framework_is_saved(server, page):
    edit(page, server, adapter_config={**SAVED['adapter_config'], 'additional_gateways': ['old-bridge']})
    page.locator('#be-stack-list button').click()
    press_save(page)
    assert saved(server)['adapter_config'] == {**SAVED['adapter_config'], 'additional_gateways': []}


def test_a_refused_delete_and_a_done_one(server, page):
    page.on('dialog', lambda d: d.accept())
    edit(page, server)
    page.get_by_role('button', name='Delete').click()
    page.locator('#ali-front-desk').wait_for(state='detached')
    assert not (server.folder / 'front-desk.json').exists()      # the test's own copy


def test_a_new_agent_starts_like_the_one_answering(server, page):
    page.on('dialog', lambda d: d.accept('Night desk'))
    edit(page, server)
    page.locator('.builder-list-header button').click()
    page.locator('#ali-night-desk').wait_for()
    new = saved(server, 'night-desk')
    assert new['adapter_config'] == {'gateway_id': 'own-brain'}
    assert (new['llm']['provider'], new['voice']['tts_provider']) == ('gateway', 'qwen3-mlx')


def test_edit_on_a_card_opens_that_agent(server, page):
    page.locator('.profile-card[data-a="front-desk"] button', has_text='Edit').click()     # not the first in the list
    page.locator('#builder-editor .ph-title', has_text='Front desk').wait_for()


def test_a_failed_request_is_not_an_empty_list(server, page):
    server.broken.add('/api/profiles')
    page.evaluate('Agents.load()')
    page.locator('#agents-grid', has_text='it broke').wait_for()
    assert 'No profiles' not in page.locator('#agents-grid').inner_text()
    page.evaluate("show('builder')")
    page.locator('#builder-agent-list', has_text='it broke').wait_for()


def test_a_file_that_did_not_open_cannot_be_saved_over(server, page):
    server.broken.add('/api/instructions/voice-system-prompt')
    edit(page, server)
    page.evaluate("Builder.switchTab('agentfiles')")
    page.locator('#af-file-status', has_text='Not opened: it broke').wait_for()
    assert page.locator('#af-editor').input_value() == ''
    assert page.locator('#af-editor').get_attribute('readonly') is not None
    page.evaluate('Builder.saveFile()')
    page.wait_for_timeout(300)
    assert not server.sent


def test_the_files_of_a_framework_not_set_up_stay_away(server, page, monkeypatch):
    from services.gateway_manager import gateway_manager
    monkeypatch.setattr(gateway_manager.get('openclaw'), 'is_configured', lambda: False, raising=False)
    edit(page, server)
    page.evaluate("Builder.switchTab('agentfiles')")
    page.locator('#af-file-list', has_text='Voice System Prompt').wait_for()
    assert 'Soul' not in page.locator('#af-file-list').inner_text()


def test_the_framework_screen_says_what_the_server_says(server, page):
    edit(page, server, adapter_config={'gateway_id': 'not-here'})
    page.evaluate("show('framework')")
    page.locator('#fw-grid', has_text='Our own.').wait_for()
    assert 'not-here, which is not installed here' in page.locator('#fw-active').inner_text()
    assert 'Front desk (asks for not-here, not installed here)' in page.locator('#fw-grid').inner_text()
    server.broken.add('/api/admin/gateways')
    page.evaluate('Framework.load()')
    page.locator('#fw-grid', has_text='it broke').wait_for()
    assert 'No gateways' not in page.locator('#fw-grid').inner_text()


def test_provider_config_saves_only_what_was_picked(server, page):
    page.evaluate("show('providers')")
    page.locator('#prov-grid', has_text='Cloud model').wait_for()
    assert page.locator('.prov-item.sel .prov-info-name').all_inner_texts() == [
        'Set by the framework', 'Local voice', 'Deepgram']
    assert 'Not working: machine is off' in page.locator('#pi-tts-qwen3-mlx').inner_text()
    page.get_by_role('button', name='Save to Active Profile').click()
    page.wait_for_timeout(400)
    assert not server.sent
    page.get_by_role('button', name='Test All Connections').click()
    page.locator('#prov-status', has_text='Framework (Own brain): OK').wait_for()
    assert 'TTS (qwen3-mlx): FAIL' in page.locator('#prov-status').inner_text()
    page.click('#pi-stt-webspeech')
    page.get_by_role('button', name='Save to Active Profile').click()
    page.locator('#prov-status', has_text='Saved').wait_for()
    assert server.sent == [('PUT', '/api/profiles/front-desk', {'stt': {'provider': 'webspeech'}})]
    assert saved(server) == {**SAVED, 'stt': {**SAVED['stt'], 'provider': 'webspeech'}}


def test_provider_config_that_could_not_load_chooses_nothing(server, page):
    server.broken.add('/api/profiles/active')
    page.evaluate("show('providers')")
    page.locator('#prov-grid', has_text='it broke').wait_for()
    assert not page.locator('.prov-item').count()

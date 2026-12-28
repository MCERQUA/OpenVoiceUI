"""Admin screens Plugins, Workspace, Music, Clients, Tests, System, Sessions, Updates, Tools, Canvas Pages, Faces
and the side menu, in a real headless Chromium: they show what the server says, a failed request says it failed,
and only what a person changed is sent.

Skipped without playwright or a browser.
"""
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, jsonify, request  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

PLUGIN = {'id': 'other-brain', 'name': 'Other brain', 'version': '1', 'status': 'active', 'has_container': True,
          'install_config': {'sections': [{'title': 'Server', 'fields': [
              {'id': 'default_provider', 'type': 'select', 'label': 'Provider',
               'options': [{'value': 'a', 'label': 'A'}]},
              {'id': 'verbose', 'type': 'toggle', 'label': 'Verbose', 'default': True},
              {'id': 'memory', 'type': 'toggle', 'label': 'Memory'},
              {'id': 'a_api_key', 'type': 'password', 'label': 'Key'}]}]}}
GATEWAYS = {'gateways': [{'id': 'openclaw', 'configured': False, 'capabilities': ['sessions']},
                         {'id': 'own-brain', 'configured': True, 'capabilities': ['sessions'],
                          'health': {'healthy': True}}],
            'active_gateway': 'own-brain', 'rpc_gateway': 'openclaw'}
DEFAULTS = {
    '/api/profiles': {'active': 'front', 'profiles': [{'id': 'front', 'name': 'Front desk'},
                                                      {'id': 'night', 'name': 'Night desk'}]},
    '/api/profiles/active': {'id': 'front', 'name': 'Front desk', 'adapter_config': {'gateway_id': 'own-brain'}},
    '/api/profiles/night': {'id': 'night', 'name': 'Night desk', 'adapter_config': {'gateway_id': 'gone-brain'}},
    '/api/admin/gateways': GATEWAYS,
    '/api/admin/gateway/status': {'connected': True, 'gateway': 'own-brain', 'rpc_gateway': 'openclaw'},
    '/api/plugins': {'plugins': []},
    '/api/plugins/available': {'plugins': []},
    '/api/admin/plugins/updates': {'plugins': []},
    '/api/vault/connectors': {'connectors': [], 'can_create': False},
    '/api/admin/clients': {'clients': [{'username': 'alpha', 'domain': None, 'port': '1', 'ovu_status': 'unknown',
                                        'agent_status': 'unknown'}]},
    '/api/canvas/manifest': {'pages': {'price-list': {'display_name': 'Price list'}}},
    '/api/custom-faces': {'faces': {'owl': {'name': 'Owl', 'filename': 'owl.html'}}},
    '/api/custom-faces/owl': {'source': '<p>owl</p>'},
    '/api/workspace/browse': {'entries': []},
    '/api/suno': {'songs': [], 'count': 0, 'status': 'no_jobs'},
    '/health/live': {'healthy': True, 'details': {'uptime_seconds': 60}},
    '/health/ready': {'healthy': True, 'details': {'gateway': {'healthy': True, 'message': 'ok'}}},
    '/api/server-stats': {'cpu_percent': 5, 'memory': {'percent': 1}, 'disk': {'percent': 1}},
    '/api/admin/update/status': {'commit': 'abc1234', 'is_git_repo': True, 'deployment_type': 'native'},
    '/api/auth/me': {'username': 'alpha'},
    '/api/transcripts': [],
    '/api/report-issues': [],
    '/api/greetings': {'greetings': {'contextual': ['Hello']}},
}


@pytest.fixture()
def server():
    app = Flask(__name__)
    said, seen = {}, []

    def answer(path, method):
        if (method, path) in said:
            status, body = said[(method, path)]
        elif path in said:
            status, body = said[path]
        else:
            status, body = 200, DEFAULTS.get(path, {})
        return jsonify(body), status

    @app.route('/api/<path:p>', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
    def api(p):
        if p != 'config':
            seen.append((request.method, '/api/' + p, request.get_json(silent=True)))
        return answer('/api/' + p, request.method)

    app.add_url_rule('/health/<p>', 'health', lambda p: answer('/health/' + p, 'GET'))
    app.add_url_rule('/admin', 'admin', lambda: (ROOT / 'src' / 'admin.html').read_text())
    app.add_url_rule('/faces/custom/<n>', 'face', lambda n: '<p>face</p>')
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def fail(*paths, status=500):
        for path in paths:
            said[path] = (status, {'error': 'broke'})

    yield type('Server', (), {'url': f'http://127.0.0.1:{srv.server_port}', 'said': said, 'seen': seen,
                              'fail': staticmethod(fail)})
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
    pg = browser.new_page()
    pg.set_default_timeout(4000)
    pg.errors = []
    pg.on('pageerror', lambda e: pg.errors.append(str(e)))
    pg.on('dialog', lambda d: d.accept())
    pg.route('https://**/*', lambda r: r.abort())
    pg.goto(server.url + '/admin')
    pg.wait_for_function("typeof show === 'function'")
    yield pg
    pg.close()


def settle(page, name):
    """Every spinner of the screen is gone: what is shown is what the screen concluded."""
    page.wait_for_function(f"!document.querySelector('#panel-{name} .spin')")


def open_screen(page, name, ready=None):
    page.evaluate(f"show('{name}')")
    page.wait_for_load_state('networkidle')
    settle(page, name)
    if ready:
        page.locator(ready).first.wait_for()


def text(page, sel):
    return page.locator(sel).inner_text()


def sent(server, method, path):
    return [b for m, p, b in server.seen if (m, p) == (method, path)]


MINE = ['plugins', 'canvas', 'faces', 'workspace', 'music', 'clients', 'system', 'sessions', 'updates', 'tools',
        'tests']


def test_every_menu_entry_opens_its_screen(server, page):
    page.wait_for_load_state('networkidle')
    ids = page.locator('#sidebar .nav-item[id^="nav-"]').evaluate_all('els => els.map(e => e.id.slice(4))')
    assert set(MINE) <= set(ids)
    for name in ids:
        if page.locator(f'#nav-{name}').is_visible():
            page.locator(f'#nav-{name}').click()
            assert page.locator(f'#panel-{name}').is_visible(), name
            if name in MINE:
                page.wait_for_load_state('networkidle')
                assert not page.errors, (name, page.errors)


FAILS = [
    ('plugins', ['/api/plugins'], '#plugins-installed', 'No plugins installed'),
    ('plugins', ['/api/plugins/available'], '#plugins-available', 'All available plugins are installed'),
    ('workspace', ['/api/workspace/browse'], '#ws-tree', 'Empty directory'),
    ('music', ['/api/suno'], '#music-songs', 'No songs yet'),
    ('canvas', ['/api/canvas/manifest'], '#canvas-pages-list', 'No canvas pages yet'),
    ('faces', ['/api/custom-faces'], '#faces-grid', 'No custom faces yet'),
    ('clients', ['/api/admin/clients'], '#clients-tbody', 'No clients found'),
    ('tools', ['/api/transcripts'], '#tools-content', 'No saved transcripts'),
    ('updates', ['/api/admin/update/status'], '#updates-content', 'Version'),
]


@pytest.mark.parametrize('name,paths,box,lie', FAILS, ids=[f'{f[0]}-{f[1][0]}' for f in FAILS])
def test_a_failed_request_is_not_shown_as_nothing_there(server, page, name, paths, box, lie):
    server.fail(*paths)
    open_screen(page, name)
    page.wait_for_timeout(200)
    shown = text(page, box)
    assert lie not in shown and ('broke' in shown or '500' in shown), shown


@pytest.mark.parametrize('tab,path,lie', [('issues', '/api/report-issues', 'No reported issues'),
                                          ('greetings', '/api/greetings', 'Contextual greetings (0)')])
def test_a_failed_tools_tab_says_so(server, page, tab, path, lie):
    server.fail(path)
    open_screen(page, 'tools')
    page.click(f'#tools-tab-{tab}')
    settle(page, 'tools')
    shown = text(page, '#tools-content')
    assert lie.lower() not in shown.lower() and 'broke' in shown, shown


def test_plugin_settings_show_what_is_saved_and_send_only_what_changed(server, page):
    server.said['/api/plugins'] = (200, {'plugins': [PLUGIN]})
    server.said[('GET', '/api/plugins/other-brain/config')] = (200, {'default_provider': 'zz', 'verbose': False})
    server.said[('PUT', '/api/plugins/other-brain/config')] = (200, {'ok': True})
    open_screen(page, 'plugins')
    page.get_by_role('button', name='Settings', exact=True).click()
    page.locator('#pcfg-other-brain-verbose').wait_for()
    page.wait_for_load_state('networkidle')
    assert page.input_value('#pcfg-other-brain-default_provider') == 'zz'
    assert not page.is_checked('#pcfg-other-brain-verbose')
    page.fill('#pcfg-other-brain-a_api_key', 'typed')
    assert page.input_value('#pcfg-other-brain-default_provider') == 'zz'
    page.fill('#pcfg-other-brain-a_api_key', '')
    page.get_by_role('button', name='Save Settings').click()
    page.wait_for_timeout(300)
    assert not sent(server, 'PUT', '/api/plugins/other-brain/config')
    page.check('#pcfg-other-brain-memory')
    page.get_by_role('button', name='Save Settings').click()
    page.wait_for_timeout(500)
    assert sent(server, 'PUT', '/api/plugins/other-brain/config') == [{'config': {'memory': True}}]


def test_plugin_settings_that_cannot_be_read_offer_no_save(server, page):
    server.said['/api/plugins'] = (200, {'plugins': [PLUGIN]})
    server.fail('/api/plugins/other-brain/config')
    open_screen(page, 'plugins')
    page.get_by_role('button', name='Settings', exact=True).click()
    page.wait_for_load_state('networkidle')
    assert not page.get_by_role('button', name='Save Settings').count()
    assert 'broke' in text(page, '#plugin-iconfig-other-brain')


def test_a_removed_plugin_offers_the_restart_and_a_refused_restart_is_not_one(server, page):
    server.said['/api/plugins'] = (200, {'plugins': [PLUGIN]})
    server.said[('POST', '/api/plugins/restart')] = (403, {'error': 'not allowed'})
    open_screen(page, 'plugins')
    assert not page.locator('#plugins-restart-btn').is_visible()
    page.get_by_role('button', name='Remove').click()
    page.locator('#plugins-restart-btn').wait_for(state='visible')
    page.click('#plugins-restart-btn')
    page.locator('#toast', has_text='not allowed').wait_for()
    assert not page.get_by_text('page will reload automatically').is_visible()


def test_an_add_on_without_keys_can_be_installed(server, page):
    plain = {'id': 'plain', 'name': 'Plain', 'install_config': {'sections': [{'title': 'S', 'fields': [
        {'id': 'on', 'type': 'toggle', 'label': 'On', 'default': True}]}]}}
    server.said['/api/plugins/available'] = (200, {'plugins': [plain]})
    server.said[('POST', '/api/plugins/plain/install')] = (201, {'ok': True, 'restarting': False})
    open_screen(page, 'plugins')
    page.get_by_role('button', name='Configure').click()
    page.get_by_role('button', name='Install & Start').click()
    page.wait_for_timeout(500)
    assert sent(server, 'POST', '/api/plugins/plain/install') == [{'config': {'on': True}}]


def test_music_without_the_key_says_new_songs_cannot_be_made(server, page):
    server.said['/api/suno'] = (200, {'action': 'error', 'response': 'SUNO_API_KEY not configured'})
    open_screen(page, 'music')
    assert 'not set up' in text(page, '#music-gen-status').lower()
    assert 'No songs yet' not in text(page, '#music-songs')


def test_clients_names_no_framework_and_invents_no_address(server, page):
    open_screen(page, 'clients', '#clients-tbody a, #clients-tbody td')
    assert 'openclaw' not in text(page, '#panel-clients').lower()
    assert 'alpha' in text(page, '#clients-tbody') and not page.locator('#clients-tbody a').count()


def test_a_failed_check_is_not_a_pass_and_a_skipped_one_is_not_counted(server, page):
    server.fail('/api/tts/voices', '/api/session', '/api/canvas/manifest', '/api/music', '/api/server-stats',
                '/api/admin/ai-config', '/health/live', '/api/profiles/active', '/api/profiles',
                '/api/admin/gateway/status', '/api/admin/gateways')
    open_screen(page, 'tests')
    page.click('#run-btn')
    page.wait_for_function("!document.getElementById('run-btn').disabled")
    rows = page.locator('#test-list .test-res').all_inner_texts()
    assert not [r for r in rows if 'PASS' in r], rows
    assert 'openclaw' not in text(page, '#panel-tests').lower()
    assert page.locator('#test-sum').inner_text().startswith('0 passed')


def test_the_chosen_profile_is_the_one_checked(server, page):
    open_screen(page, 'tests')
    page.select_option('#test-sel', 'night')
    page.click('#run-btn')
    page.wait_for_function("!document.getElementById('run-btn').disabled")
    shown = text(page, '#test-list')
    assert 'Night desk' in shown and 'gone-brain' in shown, shown
    assert sent(server, 'GET', '/api/profiles/night')


def test_system_names_the_framework_that_answers_and_a_failed_read_is_not_zero(server, page):
    server.fail('/api/server-stats', '/health/live')
    open_screen(page, 'system')
    assert 'own-brain' in text(page, '#sys-gw')
    assert '0%' not in text(page, '#sys-stats') and 'broke' in text(page, '#sys-stats')
    assert 'Running' not in text(page, '#hc-grid')
    assert text(page, '#health-txt') != 'All systems operational'


def test_sessions_of_another_framework_are_not_shown_as_this_ones(server, page):
    server.said[('POST', '/api/admin/gateway/rpc')] = (200, {'ok': True, 'result': {'sessions': [{'key': 'k'}]}})
    open_screen(page, 'sessions')
    shown = text(page, '#sessions-content')
    assert 'own-brain' in shown and not page.locator('#sessions-content table').count(), shown
    assert not sent(server, 'POST', '/api/admin/gateway/rpc')


def test_sessions_of_the_framework_that_can_list_them_are_shown(server, page):
    server.said['/api/admin/gateways'] = (200, {'gateways': [dict(GATEWAYS['gateways'][0], configured=True)],
                                                'active_gateway': 'openclaw', 'rpc_gateway': 'openclaw'})
    server.said[('POST', '/api/admin/gateway/rpc')] = (200, {'ok': True, 'result': {'sessions': [{'key': 'k-1'}]}})
    open_screen(page, 'sessions', '#sessions-content table')
    assert 'k-1' in text(page, '#sessions-content')


def test_an_update_that_changed_nothing_does_not_say_it_restarts(server, page):
    server.said['/api/admin/update/preview'] = (200, {'can_update': True, 'changed_file_count': 1})
    server.said[('POST', '/api/admin/update/apply')] = (200, {'ok': True, 'status': 'current'})
    open_screen(page, 'updates', '#upd-rollback-sha')
    assert page.input_value('#upd-rollback-sha') == ''     # the current build is not offered as the one to go back to
    page.get_by_role('button', name='Check for update (preview)').click()
    page.get_by_role('button', name='Apply update').click()
    page.locator('#upd-apply-status', has_text='up to date').wait_for()
    assert 'restarting' not in text(page, '#upd-apply-status')


def test_a_hosted_copy_offers_no_rollback_it_cannot_do(server, page):
    server.said['/api/admin/update/status'] = (200, {'is_git_repo': False, 'deployment_type': 'docker'})
    open_screen(page, 'updates', '#updates-content .box')
    assert not page.locator('#upd-rollback-sha').count()
    assert not page.get_by_role('button', name='Check for update (preview)').count()


def test_tools_say_what_they_really_hold(server, page):
    server.said['/api/usage/alpha'] = (200, {'used': 0, 'limit': 20, 'remaining': 20, 'allowed': True})
    server.said['/api/diagnostics'] = (200, {'turns': {'this_month': 7, 'last_hour': 1}})
    open_screen(page, 'tools', '#tools-content')
    assert 'conversations are not listed' in text(page, '#tools-content')
    page.click('#tools-tab-usage')
    settle(page, 'tools')
    shown = text(page, '#tools-content')
    assert '7' in shown and 'Allowed' not in shown and 'Remaining' not in shown, shown
    page.click('#tools-tab-greetings')
    settle(page, 'tools')
    shown = text(page, '#tools-content')
    assert 'next session start' not in shown and 'no longer speaks' in shown, shown


def test_a_refused_publish_gives_the_servers_reason(server, page):
    server.said[('PATCH', '/api/canvas/manifest/page/price-list')] = (429, {'error': 'Wait a moment'})
    open_screen(page, 'canvas', '#canvas-pages-list table')
    page.get_by_role('button', name='Private').click()
    page.locator('#toast', has_text='Wait a moment').wait_for()


def test_the_face_editor_opens(server, page):
    open_screen(page, 'faces', '#faces-grid .box')
    page.get_by_role('button', name='Edit Code').click()
    page.locator('#faces-editor-code').wait_for(state='visible')
    assert page.input_value('#faces-editor-code') == '<p>owl</p>'


def test_a_face_that_could_not_be_read_cannot_be_saved_over(server, page):
    server.fail('/api/custom-faces/owl')
    open_screen(page, 'faces', '#faces-grid .box')
    page.evaluate("async () => { await CustomFaces.edit('owl'); await CustomFaces.saveEditor(); }")
    assert not sent(server, 'POST', '/api/custom-faces')


@pytest.mark.parametrize('broken', ['/api/profiles/active', '/api/profiles/front'])
def test_a_face_that_was_not_saved_is_not_called_activated(server, page, broken):
    server.fail(broken)
    open_screen(page, 'faces', '#faces-grid .box')
    page.get_by_role('button', name='Activate').click()
    page.locator('#toast', has_text='broke').wait_for()
    assert not sent(server, 'PUT', '/api/profiles/default')


def test_a_new_face_with_a_taken_name_asks_first(server, page):
    open_screen(page, 'faces', '#faces-grid .box')
    asked = []
    page.evaluate("window.prompt = () => 'Owl'; window.confirm = q => { window.asked = q; return false; }")
    server.said['/api/custom-faces/template'] = (200, {})
    page.evaluate('CustomFaces.createFromTemplate()')
    page.wait_for_timeout(300)
    assert not asked and 'owl' in page.evaluate('window.asked || ""').lower()
    assert not sent(server, 'POST', '/api/custom-faces')

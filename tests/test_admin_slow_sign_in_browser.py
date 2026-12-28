"""The admin page while the sign-in service is slow, in a real headless Chromium: the screens open at once, a refused
request goes once more when the sign-in is there, and nothing asks a third time.

Skipped without playwright or a browser.
"""
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, jsonify, request  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# The sign-in service: there at once, but the account comes only when the test says so.
SIGN_IN = """window.Clerk = {user: null, session: null, load: () => new Promise(r => { window.signIn = () => {
  Clerk.user = {id: 'u'}; Clerk.session = {getToken: async () => 'fresh'}; r(); }; })};"""


@pytest.fixture()
def server():
    app = Flask(__name__)
    seen = []

    @app.before_request
    def note():
        if request.path.startswith('/api/') and request.path != '/api/config':
            signed = request.headers.get('Authorization') == 'Bearer fresh'
            seen.append((request.path, signed))
            if not signed and request.path != '/api/profiles':
                return jsonify(error='sign in'), 401

    app.add_url_rule('/admin', 'admin', lambda: (ROOT / 'src' / 'admin.html').read_text())
    app.add_url_rule('/api/config', 'config', lambda: jsonify(clerkPublishableKey='pk_test_x'))
    app.add_url_rule('/api/profiles', 'profiles', lambda: jsonify(active='a', profiles=[{'id': 'a', 'name': 'Front desk'}]))
    app.add_url_rule('/api/vault/connectors', 'cx', lambda: jsonify(connectors=[], can_create=False))
    app.add_url_rule('/api/canvas/manifest', 'manifest', lambda: jsonify(pages={'price-list': {'display_name': 'Price list'}}))
    app.add_url_rule('/pages/<name>', 'page', lambda name: f'page {name} {request.cookies.get("__session")}')
    app.add_url_rule('/api/plugins', 'plugins', lambda: jsonify(plugins=[]))
    app.add_url_rule('/api/plugins/available', 'available', lambda: jsonify(plugins=[
        {'id': 'crm', 'name': 'CRM', 'version': '1', 'connected': True}, {'id': 'maps', 'name': 'Maps', 'version': '1'},
        {'id': 'other-brain', 'name': 'Other brain', 'version': '1', 'provides': 'gateway',
         'install_config': {'sections': [{'title': 'Server', 'fields': []}]}}]))
    app.add_url_rule('/api/admin/gateways', 'gateways', lambda: jsonify(gateways=[
        {'id': 'openclaw', 'name': 'OpenClaw'}, {'id': 'own-brain', 'name': 'Own brain'}], active_gateway='own-brain',
        default_gateway='openclaw'))
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield type('Server', (), {'url': f'http://127.0.0.1:{srv.server_port}', 'seen': seen})
    srv.shutdown()


@pytest.fixture()
def page(server):
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        page = b.new_page()
        page.set_default_timeout(6000)
        page.route('https://**/*', lambda r: r.fulfill(body=SIGN_IN, content_type='text/javascript',
                                                       headers={'Access-Control-Allow-Origin': '*'}))
        page.goto(server.url + '/admin')
        yield page
        b.close()


def test_the_screens_do_not_wait_for_the_sign_in(server, page):
    page.locator('#agents-grid', has_text='Front desk').wait_for(timeout=3000)
    assert ('/api/profiles', True) not in server.seen


def test_a_refused_request_goes_once_more_when_the_sign_in_is_there(server, page):
    page.wait_for_function("typeof signIn === 'function'")
    page.evaluate("show('canvas')")
    page.wait_for_timeout(500)
    assert not page.get_by_text('No canvas pages yet').is_visible()       # refused is not "there are none"
    page.evaluate('signIn()')
    page.get_by_text('Price list').wait_for(timeout=3000)
    assert [s for p, s in server.seen if p == '/api/canvas/manifest'] == [False, True]


def test_a_page_opens_in_its_own_tab_with_a_fresh_sign_in(server, page):
    page.wait_for_function("typeof signIn === 'function'")
    page.evaluate("signIn(); show('canvas')")
    with page.context.expect_page() as opened:
        page.get_by_role('link', name='Price list').click()
    opened.value.wait_for_url('**/pages/price-list.html')
    assert 'page price-list.html fresh' in opened.value.content()
    assert page.url.split('#')[0].endswith('/admin')


def test_an_empty_connectors_screen_is_not_in_the_menu(server, page):
    page.wait_for_function("typeof signIn === 'function'")
    page.evaluate("signIn(); show('connectors')")
    page.locator('#connectors-content button', has_text='Connections').wait_for(timeout=3000)
    assert not page.locator('#nav-connectors').is_visible() and page.locator('#nav-connections').is_visible()


def test_an_add_on_the_account_already_uses_says_so(server, page):
    page.wait_for_function("typeof signIn === 'function'")
    page.evaluate("signIn(); show('plugins')")
    page.get_by_text('Already connected here').wait_for(timeout=3000)
    assert page.get_by_text('Already connected here').count() == 1


def test_a_new_framework_can_be_added_from_its_own_screen(server, page):
    page.wait_for_function("typeof signIn === 'function'")
    page.evaluate("signIn(); show('framework')")
    page.get_by_role('button', name='Add new framework').click()
    page.locator('#fw-add', has_text='Other brain').wait_for()
    assert 'Maps' not in page.locator('#fw-add').inner_text()
    page.locator('#fw-add button', has_text='Set up').click()
    page.locator('#plugin-config-other-brain').wait_for(state='visible')


def test_the_agent_editor_keeps_a_framework_it_does_not_know_by_name(server, page):
    page.wait_for_function("typeof signIn === 'function'")
    kept = page.evaluate("""async () => { signIn();
      const el = document.createElement('div'); document.body.append(el);
      el.innerHTML = '<select id="be-gateway">' + Builder._gatewayOpts('own-brain') + '</select>';
      const before = $('be-gateway').value; await Builder._loadAvailableGateways();
      return [before, $('be-gateway').value, [...$('be-gateway').options].map(o => o.textContent)]; }""")
    assert kept == ['own-brain', 'own-brain', ['OpenClaw (default)', 'Own brain']]


def test_a_saved_key_is_not_called_healthy(server, page):
    rows = [{'service': 'llm', 'id': 'a', 'name': 'Cloud', 'healthy': True, 'detail': {'checked': 'key'}},
            {'service': 'tts', 'id': 'b', 'name': 'Voice', 'healthy': True, 'detail': {'checked': 'live'}},
            {'service': 'tts', 'id': 'c', 'name': 'Other', 'healthy': False,
             'detail': {'checked': 'live', 'status': 'offline', 'error': 'machine is off'}}]
    page.route('**/api/services/health', lambda r: r.fulfill(json={'services': rows, 'summary': {}}))
    page.route('**/api/services/catalog', lambda r: r.fulfill(json={'services': []}))
    page.evaluate("show('health')")
    page.locator('#health-tbody', has_text='machine is off').wait_for()
    assert page.locator('#health-tbody tr td:nth-child(4)').all_inner_texts() == ['key saved', 'healthy', 'unhealthy']

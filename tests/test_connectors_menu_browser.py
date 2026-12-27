"""The plus menu's Connectors part in a real headless Chromium, at phone and desktop width: the app's own shell and
stylesheets (tests/canvas_frame.py), the menu's own scripts and the real vault routes on a vault in tmp_path.

Skipped without playwright or a browser. APP_ROOT=<checkout> serves another checkout's front end; SHOTS=<dir> keeps
screenshots.
"""
import json
import os
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, jsonify, send_from_directory  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import services.vault as vault  # noqa: E402
from routes.vault import vault_bp  # noqa: E402
from tests.canvas_frame import ROOT, SIZES, App, add_app_routes  # noqa: E402

WIDTHS = ('upright', 'desktop')     # 390x844 and 1280x800


def _key(cred_id, name, env):
    return {'id': cred_id, 'name': name, 'type': 'api_key', 'group': 'Services', 'env_var': env, 'consumers': {'openclaw': {}}}


CATALOG = [
    {'id': 'netlify', 'name': 'Netlify', 'type': 'api_key', 'group': 'Services', 'env_var': 'DEMO_NETLIFY_TOKEN',
     'consumers': {'openclaw': {}}},
    {'id': 'supabase_demo', 'name': 'Supabase', 'type': 'multi_field', 'group': 'Services', 'consumers': {'openclaw': {}},
     'fields': [{'id': 'url', 'name': 'Project URL', 'secret': False}, {'id': 'anon_key', 'name': 'Publishable key'}]},
    _key('cal_demo', 'Cal.com', 'DEMO_CAL_KEY'),
]


@pytest.fixture()
def server(tmp_path, monkeypatch):
    platform = tmp_path / 'platform'
    platform.mkdir()
    catalog = platform / 'platform-credentials.json'
    catalog.write_text(json.dumps({'version': 1, 'credentials': CATALOG}))
    for name, value in (('_CLIENTS_DIR', tmp_path / 'clients'), ('_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault'),
                        ('_PLATFORM_CATALOG_PATH', catalog), ('_PLUGINS_DIR', tmp_path / 'no-plugins'),
                        ('_catalog_cache', None)):
        monkeypatch.setattr(vault, name, value)
    monkeypatch.setenv('VAULT_USERNAME', 'pilot')
    for name in ('DOMAIN', 'VAULT_KEK_PATH', 'CONNECTORS_TEST_VIEW', 'DEMO_NETLIFY_TOKEN', 'DEMO_CAL_KEY'):
        monkeypatch.delenv(name, raising=False)
    for name in ('GITHUB', 'NETLIFY', 'SUPABASE'):
        monkeypatch.delenv(f'{name}_OAUTH_CLIENT_ID', raising=False)
    monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(tmp_path / 'absent'))
    monkeypatch.setattr('routes.key_page.keys_can_be_entered', lambda tenant: False)
    monkeypatch.setattr(vault, 'sync_credential', lambda *a, **k: set())        # no env files, no restarts

    app = Flask(__name__)
    app.config['CLERK_AUTH_ENABLED'] = False
    add_app_routes(app)
    app.register_blueprint(vault_bp)
    app.add_url_rule('/api/plugins', 'plugins', lambda: jsonify(plugins=[]))
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield type('Server', (), {'url': f'http://127.0.0.1:{srv.server_port}', 'catalog': catalog,
                              'vault': tmp_path / 'clients' / 'pilot' / 'vault' / 'credentials.json'})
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


class Menu(App):
    """The app with the chat panel open and the menu's own scripts running."""

    def __init__(self, browser, url, size):
        super().__init__(browser, url, size)
        self.page.evaluate("""() => {
            document.getElementById('transcript-panel').style.display = 'flex';      // as TranscriptPanel.show() does
        }""")
        for name in ('CreateConnector', 'FindApp', 'ConnectorsMenu'):
            self.page.add_script_tag(content=(ROOT / 'src' / 'ui' / 'connectors' / f'{name}.js').read_text())
        self.page.evaluate('ConnectorsMenu.init()')
        self.sent = []
        self.page.on('request', lambda r: self.sent.append((r.method, r.url, r.post_data or '')))

    def tap(self, selector):
        target = self.page.locator(selector).first
        target.click(timeout=5000) if self.size == 'desktop' else target.tap(timeout=5000)

    def open_menu(self):
        self.tap('#tp-plus-btn')
        self.page.wait_for_function("ConnectorsMenu.loaded && !ConnectorsMenu.loading")
        return self.page.locator('#cm-popover')

    def on_screen(self, selector):
        box = self.page.locator(selector).first.bounding_box()
        width, height = SIZES[self.size]['viewport'].values()
        return box and box['x'] >= 0 and box['y'] >= 0 and box['x'] + box['width'] <= width and box['y'] + box['height'] <= height

    def picture(self, name):
        self.page.wait_for_timeout(300)     # the drawer slides in
        self.shot(name)


@pytest.mark.parametrize('size', WIDTHS)
def test_an_empty_account_sees_what_it_can_add_and_saves_one_through_the_vault(browser, server, size):
    app = Menu(browser, server.url, size)
    menu = app.open_menu()
    assert menu.locator('.cm-tree-title').inner_text() == 'Connectors'
    text = menu.inner_text()
    for name in ('AgencyZoom', 'Netlify', 'Supabase', 'Cal.com'):
        assert name in text
    assert 'Not added yet' in text and '· Connected' not in text and 'Create a connector' not in text
    assert app.on_screen('.cm-tree-panel')
    app.picture('empty-menu')

    app.tap('[data-cm-detail="login:agencyzoom"]')
    form = app.page.locator('form[data-cm-login="agencyzoom"]')
    form.wait_for()
    password = form.locator('[data-cm-field="password"]')
    assert password.get_attribute('type') == 'password'
    assert password.evaluate('e => parseFloat(getComputedStyle(e).fontSize)') >= 16      # no zoom on a phone
    assert app.on_screen('form[data-cm-login] button[type="submit"]') and app.on_screen('[data-cm-field="username"]')
    assert app.page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    app.picture('empty-form')

    form.locator('[data-cm-field="username"]').fill('someone@example.org')
    password.fill('not-a-real-one')
    app.tap('form[data-cm-login] button[type="submit"]')
    app.page.wait_for_function("document.querySelector('.cm-drawer-body').innerText.includes('Saved · nothing uses it yet')")
    assert [v.input_value() for v in form.locator('input').all()] == ['', '']
    saved = json.loads(server.vault.read_text())['credentials']['agencyzoom']['fields']
    assert saved == {'username': 'someone@example.org', 'password': 'not-a-real-one'}
    carried = [(m, u.replace(server.url, '')) for m, u, body in app.sent if 'not-a-real-one' in body + u]
    assert carried == [('PUT', '/api/vault/credentials/agencyzoom')]
    assert not app.errors
    app.context.close()


@pytest.mark.parametrize('size', WIDTHS)
def test_one_saved_login_reads_saved_never_connected(browser, server, size):
    vault.ensure_vault('pilot')
    vault.set_credential('pilot', 'netlify', value='demo-value-not-real')
    app = Menu(browser, server.url, size)
    menu = app.open_menu()
    row = menu.locator('.cm-leaf', has_text='Netlify')
    assert row.locator('.cm-leaf-meta').inner_text() == 'Saved' and row.locator('button').inner_text() == 'Change'
    assert '0 connected' in menu.inner_text() and 'demo-value' not in menu.inner_html()
    app.picture('saved-menu')
    app.tap('[data-cm-detail="login:netlify"]')
    field = app.page.locator('form[data-cm-login="netlify"] input')
    field.wait_for()
    assert field.input_value() == '' and 'demo-value' not in app.page.locator('#cm-explorer-modal').inner_html()
    app.picture('saved-form')
    assert not app.errors
    app.context.close()


@pytest.mark.parametrize('size', WIDTHS)
def test_where_nothing_can_be_connected_the_part_says_so(browser, server, size, monkeypatch):
    server.catalog.write_text('{"version": 1, "credentials": []}')
    monkeypatch.setattr(vault, '_BUILTIN_CATALOG_PATH', Path(os.devnull))
    monkeypatch.setattr(vault, '_catalog_cache', None)
    app = Menu(browser, server.url, size)
    menu = app.open_menu()
    assert menu.locator('.cm-tree-title').inner_text() == 'Connectors'
    assert 'Nothing can be connected here yet.' in menu.inner_text()
    assert menu.locator('.cm-leaf, .cm-all-btn').count() == 0
    app.picture('nothing-menu')
    app.context.close()


@pytest.mark.parametrize('size', WIDTHS)
def test_a_saved_login_is_removed_after_the_menu_asked(browser, server, size, monkeypatch):
    env_file = server.vault.parent.parent / 'compose' / '.openclaw.env'
    env_file.parent.mkdir(parents=True)
    restarts = []
    monkeypatch.setattr(vault, '_schedule_container_restart', restarts.append)
    vault.ensure_vault('pilot')
    vault.set_credential('pilot', 'netlify', value='demo-value-not-real')
    env_file.write_text('DEMO_NETLIFY_TOKEN=demo-value-not-real\n')     # what the save wrote (sync is stubbed here)
    app = Menu(browser, server.url, size)
    app.open_menu()
    app.tap('[data-cm-detail="login:netlify"]')
    app.page.locator('[data-cm-remove]').wait_for()
    app.page.wait_for_function("!ConnectorsMenu.loading")
    app.page.wait_for_timeout(400)      # the drawer slides in
    assert app.on_screen('[data-cm-remove]')

    app.tap('[data-cm-remove]')
    drawer = app.page.locator('.cm-drawer-body')
    assert 'Remove the Netlify login? Your agent can no longer use it.' in drawer.inner_text()
    assert app.on_screen('[data-cm-remove-yes]') and app.on_screen('[data-cm-keep]')
    app.picture('remove-asks')
    app.tap('[data-cm-keep]')
    assert 'Remove the Netlify login?' not in drawer.inner_text()
    assert not [1 for m, _, _ in app.sent if m == 'DELETE'] and 'DEMO_NETLIFY_TOKEN' in env_file.read_text()

    app.tap('[data-cm-remove]')
    app.tap('[data-cm-remove-yes]')
    app.page.wait_for_function("document.querySelector('.cm-drawer-body').innerText.includes('Not added yet')")
    text = drawer.inner_text()
    assert 'Your agent still has the old value until it restarts' in text
    assert app.page.locator('[data-cm-remove]').count() == 0
    assert app.page.locator('#cm-explorer-modal [data-cm-detail="login:netlify"]').inner_text() == 'Add'
    app.picture('removed')
    assert [(m, u.replace(server.url, '')) for m, u, _ in app.sent if m == 'DELETE'] == \
        [('DELETE', '/api/vault/credentials/netlify')]
    assert 'netlify' not in json.loads(server.vault.read_text())['credentials']
    assert 'DEMO_NETLIFY_TOKEN' not in env_file.read_text() and restarts == ['openclaw-pilot']
    assert not app.errors
    app.context.close()


@pytest.mark.parametrize('size', WIDTHS)
def test_the_admin_row_removes_after_it_asked(browser, server, size, monkeypatch):
    env_file = server.vault.parent.parent / 'compose' / '.openclaw.env'
    env_file.parent.mkdir(parents=True)
    monkeypatch.setattr(vault, '_schedule_container_restart', lambda name: None)
    vault.ensure_vault('pilot')
    vault.set_credential('pilot', 'netlify', value='demo-value-not-real')
    env_file.write_text('DEMO_NETLIFY_TOKEN=demo-value-not-real\n')     # what the save wrote (sync is stubbed here)
    app = Menu(browser, server.url, size)
    page = app.page
    page.goto(server.url + '/src/admin.html')
    page.wait_for_function("typeof show === 'function'")
    page.evaluate("show('connections')")
    remove = page.locator('button[data-n][data-a="netlify"]')
    remove.wait_for()
    assert page.locator('button[data-n][data-a="cal_demo"]').count() == 0      # nothing saved there
    app.tap('button[data-n][data-a="netlify"]')
    asked = page.locator('[id="vault-status-netlify"]')
    assert 'Remove the Netlify login? Your agent can no longer use it.' in asked.inner_text()
    remove.scroll_into_view_if_needed()
    app.picture('admin-asks')
    asked.locator('button', has_text='Keep it').click()
    assert asked.inner_text() == '' and 'netlify' in json.loads(server.vault.read_text())['credentials']

    app.tap('button[data-n][data-a="netlify"]')
    asked.locator('button', has_text='Yes, remove').click()
    remove.wait_for(state='detached')
    assert 'netlify' not in json.loads(server.vault.read_text())['credentials']
    assert 'DEMO_NETLIFY_TOKEN' not in env_file.read_text()
    page.get_by_text('Your agent still has the old value until it restarts').wait_for()
    app.picture('admin-removed')
    app.context.close()


@pytest.mark.parametrize('size', WIDTHS)
def test_a_removal_the_server_has_still_to_finish_is_noted_on_the_row(browser, server, size, monkeypatch):
    monkeypatch.setattr(vault.host_broker, 'tenant_token', lambda tenant: 'made-up-token')
    monkeypatch.setattr(vault.host_broker, '_post', lambda *a, **k: {'ok': True})
    vault.ensure_vault('pilot')
    vault.set_credential('pilot', 'netlify', value='demo-value-not-real')       # no compose folder here
    app = Menu(browser, server.url, size)
    app.open_menu()
    app.tap('[data-cm-detail="login:netlify"]')
    app.page.locator('[data-cm-remove]').wait_for()
    app.page.wait_for_function("!ConnectorsMenu.loading")
    app.page.wait_for_timeout(400)
    app.tap('[data-cm-remove]')
    app.tap('[data-cm-remove-yes]')
    note = ('Removed from your saved logins. Your agent stops having it once the server has taken it out; '
            'we are told.')
    drawer = app.page.locator('.cm-drawer-body')
    app.page.wait_for_function("document.querySelector('.cm-drawer-body').innerText.includes('Not added yet')")
    assert drawer.inner_text().count(note) == 1
    app.picture('leaving-form')

    app.tap('[data-cm-close-modal]')
    menu = app.open_menu()
    row = menu.locator('.cm-leaf', has_text='Netlify')
    assert row.locator('button').inner_text() == '+ Add' and note in row.inner_text()
    app.picture('leaving-menu')

    left = vault.read_vault('pilot')['not_removed']['netlify']
    assert vault.mark_removed('pilot', 'netlify', {'openclaw': left['openclaw']['since']}) == []
    app.page.evaluate('ConnectorsMenu.refresh()')
    app.page.wait_for_function("!ConnectorsMenu.loading")
    assert note not in app.page.locator('#cm-popover').inner_text()
    assert not app.errors
    app.context.close()

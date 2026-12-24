"""Every complete link the app hands out carries the address people open the app on, also when the agent asked for it."""
import io
import re
from pathlib import Path

import pytest
from flask import Flask

from services.public_address import public_base_url

ROOT = Path(__file__).resolve().parents[1]
INSIDE = 'http://openvoiceui:5001'
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture(autouse=True)
def nothing_set(monkeypatch):
    for name in ('OVU_PUBLIC_BASE_URL', 'DOMAIN', 'JAMBOT_TENANT', 'TENANT_NAME'):
        monkeypatch.delenv(name, raising=False)


def asked_on(url):
    with Flask(__name__).test_request_context('/', base_url=url):
        return public_base_url()


@pytest.mark.parametrize('came_in_on', ['https://app.example.com', 'http://app.example.com', 'https://app.example.com:8443',
                                        'https://openvoiceui.example.com', 'https://local.example.com', 'https://app.xn--p1ai'])
def test_a_browser_on_the_public_address_gets_that_address(monkeypatch, came_in_on):
    monkeypatch.setenv('DOMAIN', 'other.example.com')
    assert asked_on(came_in_on) == 'https://' + came_in_on.split('//')[1]


@pytest.mark.parametrize('inside', [INSIDE, 'http://127.0.0.1:5001', 'http://localhost:5001', 'http://172.18.0.5:5001',
                                    'http://192.168.1.10:5001', 'http://openvoiceui.net-a:5001', 'http://[::1]:5001',
                                    'http://openvoiceui-shop.net-shop:5001', 'http://localhost.:5001', 'http://mybox.local:5001',
                                    'http://host.docker.internal:5001', 'http://OpenVoiceUI:5001',
                                    'http://openvoiceui.backend:5001', 'http://app.shop_default:5001'])
def test_the_agent_inside_gets_the_address_of_the_settings(monkeypatch, inside):
    monkeypatch.setenv('DOMAIN', 'shop.example.com')
    monkeypatch.setenv('JAMBOT_TENANT', 'another-name')      # the account's name is not always its address
    assert asked_on(inside) == 'https://shop.example.com'


def test_the_order_of_the_settings(monkeypatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    assert asked_on(INSIDE) == 'https://tenant-a.jam-bot.com'
    monkeypatch.setenv('DOMAIN', 'https://Shop.example.com/')
    assert asked_on(INSIDE) == 'https://shop.example.com'
    monkeypatch.setenv('OVU_PUBLIC_BASE_URL', 'https://fixed.example.com/')
    assert asked_on(INSIDE) == 'https://fixed.example.com'


@pytest.mark.parametrize('useless', ['', ' ', 'localhost', 'your-domain.com', 'a b.example.com',
                                     'x.example.com/path', '10.0.0.1', '-.com'])
def test_a_domain_that_is_no_address_is_left_out(monkeypatch, useless):
    monkeypatch.setenv('DOMAIN', useless)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    assert asked_on(INSIDE) == 'https://tenant-a.jam-bot.com'


@pytest.mark.parametrize('local', ['http://localhost:5001', 'http://192.168.1.10:5001', 'http://[::1]:5001'])
def test_a_local_install_without_settings_keeps_the_address_of_the_call(local):
    assert asked_on(local) == local


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import routes.static_files as sf
    monkeypatch.setattr(sf, 'UPLOADS_DIR', tmp_path)
    monkeypatch.setattr(sf, 'UPLOADS_INDEX', tmp_path / '.uploads-index.jsonl')
    monkeypatch.setenv('AGENT_API_KEY', 'agent-key-for-tests')
    monkeypatch.setenv('DOMAIN', 'shop.example.com')
    monkeypatch.setenv('JAMBOT_TENANT', 'another-name')
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})
    if 'static_files' not in app.blueprints:
        app.register_blueprint(sf.static_files_bp)
    client = app.test_client()
    client.index = tmp_path / '.uploads-index.jsonl'
    return client


def test_a_picture_the_agent_uploads_comes_back_with_a_link_people_can_open(client):
    r = client.post('/api/upload', data={'file': (io.BytesIO(PNG), 'shot.png')}, content_type='multipart/form-data',
                    headers={'X-Agent-Key': 'agent-key-for-tests'}, base_url=INSIDE)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()['url_full'].startswith('https://shop.example.com/uploads/shot')
    assert 'openvoiceui:5001' not in client.index.read_text()


def test_no_route_puts_an_address_together_by_itself():
    """A new link must use public_base_url(): with request.host it is wrong as soon as the agent asks for it."""
    own = re.compile(r"""f["']https?://\{\s*(?:flask\.)?request\.host""")
    found = [f'{p.relative_to(ROOT)}:{n}' for d in ('routes', 'services', 'plugins') for p in sorted((ROOT / d).rglob('*.py'))
             if p.name != 'public_address.py' for n, line in enumerate(p.read_text().splitlines(), 1) if own.search(line)]
    assert found == []

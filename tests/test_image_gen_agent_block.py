"""Agents do not build images (Mike, 2026-11-27): "i dont want agents building images all
content work should get sent to the mac to be done".

The image GENERATION routes refuse the tenant agent (the `X-Agent-Key` caller) with a 403 that
names the Mac lane, BEFORE any provider call. A person signed in to the UI still generates, and
the saved-designs manifest stays readable and writable for everyone it was before.

These tests run the real login gate (Clerk key set, so `require_auth` is registered) with the
providers replaced by a recorder: nothing reaches Google, Hugging Face or fal, nothing is billed.
They assert on behaviour (status, provider calls, files written), so they fail on the code
before this change, where an agent call reached the provider and wrote an image.
"""
import base64
import os
from unittest.mock import MagicMock, patch

import pytest

import routes.fal as fal
import routes.image_gen as image_gen

AGENT_KEY = 'agent-key-image-gen-block'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


def _make_app(clerk: bool):
    keys = ('CLERK_PUBLISHABLE_KEY', 'VITE_CLERK_PUBLISHABLE_KEY', 'AGENT_API_KEY')
    saved = {k: os.environ.get(k) for k in keys}
    os.environ.pop('VITE_CLERK_PUBLISHABLE_KEY', None)
    if clerk:
        os.environ['CLERK_PUBLISHABLE_KEY'] = 'pk_test_image_gen_block'
    else:
        os.environ.pop('CLERK_PUBLISHABLE_KEY', None)
    os.environ['AGENT_API_KEY'] = AGENT_KEY
    try:
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        # server.py registers these; create_app() does not.
        if 'image_gen' not in app.blueprints:
            app.register_blueprint(image_gen.image_gen_bp)
        if 'fal' not in app.blueprints:
            app.register_blueprint(fal.fal_bp)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return app.test_client()


@pytest.fixture(scope='module')
def gated():
    """Login gate ENFORCED (the fleet: 23 of 24 tenants run with Clerk on)."""
    return _make_app(clerk=True)


@pytest.fixture(scope='module')
def open_app():
    """No login configured (single-user self-host)."""
    return _make_app(clerk=False)


class Provider:
    """Stands in for every image provider and records each outbound call."""

    def __init__(self):
        self.calls = []

    def get(self, url, *a, **kw):     # fal downloads its result; never reach the network
        self.calls.append(url)
        raise RuntimeError('network disabled in tests')

    def post(self, url, *a, **kw):
        self.calls.append(url)
        r = MagicMock()
        r.status_code = 200
        r.raise_for_status.return_value = None
        if ':generateContent' in url and 'gemini-2.0-flash:' in url:      # /enhance (text)
            r.json.return_value = {'candidates': [{'content': {'parts': [{'text': 'a prompt'}]}}]}
        else:
            r.json.return_value = {'candidates': [{'content': {'parts': [{'inlineData': {
                'mimeType': 'image/png', 'data': base64.b64encode(PNG).decode()}}]}}],
                'images': [{'url': 'https://fal.media/x.png'}],
                'data': [{'b64_json': base64.b64encode(PNG).decode()}]}   # HF/nscale shape (the default model)
        return r


@pytest.fixture
def provider(tmp_path, monkeypatch):
    p = Provider()
    monkeypatch.delenv('IMAGE_GEN_ALLOW_AGENT', raising=False)
    monkeypatch.delenv('IMAGE_GEN_AGENT_ROUTE', raising=False)
    monkeypatch.delenv('IMAGE_GEN_AGENT_SEND_TO', raising=False)
    monkeypatch.setattr(image_gen, 'GEMINI_KEY', 'test-gemini-key')
    monkeypatch.setattr(image_gen, 'HF_TOKEN', 'test-hf-token')
    monkeypatch.setattr(image_gen, 'UPLOADS_DIR', tmp_path)
    monkeypatch.setattr(image_gen, 'AI_DESIGNS_MANIFEST', tmp_path / 'ai-designs-manifest.json')
    monkeypatch.setattr(image_gen, 'log_spend', lambda *a, **k: None)
    monkeypatch.setattr(image_gen.http, 'post', p.post)
    monkeypatch.setattr(fal, 'FAL_KEY', 'test-fal-key')
    monkeypatch.setattr(fal, 'UPLOADS_DIR', tmp_path)
    monkeypatch.setattr(fal.http, 'post', p.post)
    monkeypatch.setattr(fal.http, 'get', p.get)
    p.dir = tmp_path
    return p


def _generated(d):
    return sorted(x.name for x in d.iterdir() if x.name.startswith(('ai-gen-', 'fal-')))


@pytest.fixture
def person():
    """A signed-in person in the UI: a Clerk session the gate accepts."""
    with patch('services.auth.get_token_from_request', return_value='tok'), \
         patch('services.auth.verify_clerk_token', return_value='user_owner'):
        yield


AGENT = {'X-Agent-Key': AGENT_KEY}


# ── refused for the agent, before any spend ─────────────────────────────────────

@pytest.mark.parametrize('path,body', [
    ('/api/image-gen', {'prompt': 'a spray foam truck'}),
    ('/api/image-gen', {'prompt': 'x', 'model': 'imagen-4.0-generate-001'}),
    ('/api/image-gen', {'prompt': 'x', 'model': 'hf:black-forest-labs/FLUX.1-schnell'}),
    ('/api/image-gen/enhance', {'idea': 'a mascot'}),
    ('/api/fal/image', {'prompt': 'a spray foam truck'}),
])
def test_agent_generation_is_refused_and_names_the_mac(gated, provider, path, body, monkeypatch):
    # An operator deployment names its image lane through env (nothing deployment-specific in code).
    monkeypatch.setenv('IMAGE_GEN_AGENT_SEND_TO', 'image-lane@lanes.example')
    monkeypatch.setenv('IMAGE_GEN_AGENT_ROUTE', 'Images are made by the image lane (skill image-gen).')
    r = gated.post(path, json=body, headers=AGENT)
    assert r.status_code == 403, (r.status_code, r.get_data(as_text=True)[:300])
    j = r.get_json()
    assert j['code'] == 'agent_image_gen_refused'
    assert j['send_to'] == 'image-lane@lanes.example'
    assert 'image-gen' in j['how']
    assert provider.calls == [], f'provider was called for an agent: {provider.calls}'
    assert _generated(provider.dir) == []


def test_agent_refused_without_login_configured(open_app, provider):
    """Clerk off: the agent header is still the agent signal."""
    r = open_app.post('/api/image-gen', json={'prompt': 'x'}, headers=AGENT)
    assert r.status_code == 403
    assert provider.calls == []


def test_a_wrong_agent_key_is_still_an_agent(open_app, provider):
    r = open_app.post('/api/image-gen', json={'prompt': 'x'}, headers={'X-Agent-Key': 'not-it'})
    assert r.status_code == 403
    assert provider.calls == []


def test_custom_route_hint(gated, provider, monkeypatch):
    monkeypatch.setenv('IMAGE_GEN_AGENT_ROUTE', 'Ask the design desk.')
    j = gated.post('/api/image-gen', json={'prompt': 'x'}, headers=AGENT).get_json()
    assert j['how'] == 'Ask the design desk.' and 'send_to' not in j


# ── kept: a person, the saved manifest, the opt-in ──────────────────────────────

def test_person_in_the_ui_still_generates(gated, provider, person):
    r = gated.post('/api/image-gen', json={'prompt': 'a spray foam truck'})
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    url = r.get_json()['images'][0]['url']
    assert url.startswith('/uploads/ai-gen-')
    assert len(provider.calls) == 1
    assert (provider.dir / url.rsplit('/', 1)[1]).read_bytes() == PNG


def test_person_can_still_enhance(gated, provider, person):
    r = gated.post('/api/image-gen/enhance', json={'idea': 'a mascot'})
    assert r.status_code == 200 and r.get_json()['prompt'] == 'a prompt'


def test_open_install_without_agent_header_unchanged(open_app, provider):
    r = open_app.post('/api/image-gen', json={'prompt': 'x'})
    assert r.status_code == 200
    assert len(provider.calls) == 1


def test_saved_manifest_stays_open_to_the_agent(gated, provider):
    """Saved designs are assets, not generation: never gated."""
    r = gated.post('/api/image-gen/saved', json={'url': '/uploads/a.png', 'name': 'A'}, headers=AGENT)
    assert r.status_code == 200 and r.get_json()['count'] == 1
    r = gated.get('/api/image-gen/saved', headers=AGENT)
    assert r.status_code == 200 and r.get_json()[0]['url'] == '/uploads/a.png'
    r = gated.delete('/api/image-gen/saved', json={'url': '/uploads/a.png'}, headers=AGENT)
    assert r.status_code == 200 and r.get_json()['count'] == 0


def test_saved_manifest_stays_open_to_a_person(gated, provider, person):
    assert gated.post('/api/image-gen/saved', json={'url': '/uploads/b.png'}).status_code == 200
    assert gated.get('/api/image-gen/saved').get_json()[0]['url'] == '/uploads/b.png'


def test_opt_in_lets_agents_generate(gated, provider, monkeypatch):
    monkeypatch.setenv('IMAGE_GEN_ALLOW_AGENT', '1')
    r = gated.post('/api/image-gen', json={'prompt': 'x'}, headers=AGENT)
    assert r.status_code == 200
    assert len(provider.calls) == 1

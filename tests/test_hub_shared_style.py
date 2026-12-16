"""Guard test: Admin JamDash and Client Hub share ONE style token SSOT (host 006/007).

Verifies:
  1. hub/assets/css/tokens.css is vendored in hub/VENDORED.json with exact SHA-256,
     fixtures_dropped is True, and hub/data/ is absent.
  2. hub/assets/css/app.css does NOT redefine :root token blocks (no second copy).
  3. hub/index.html loads assets/css/tokens.css BEFORE assets/css/app.css.
  4. Flask serves /hub/assets/css/tokens.css and /hub/assets/css/app.css with
     byte-for-byte identical SHA-256 and CSS tokens to the Admin JamDash root
     (canonical SSOT hub/, overridable via JAMDASH_ADMIN_ROOT for drift checks).
  5. Brand tokens match live jam-bot.com blue (#006fd6 light, #0088ff dark,
     Epilogue / DM Sans), with zero old red draft (#e10600 / #ff2a1a) and zero
     purple/violet hues (240-290 deg HSL).
  6. Semicircle gauge in hub/assets/js/ui.js always uses SVG large-arc-flag=0.
"""
from __future__ import annotations

import colorsys
import hashlib
import json
import os
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / 'hub'


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_token_blocks(css_text: str) -> dict[str, dict[str, str]]:
    blocks: dict[str, dict[str, str]] = {'light': {}, 'dark': {}, 'media_dark': {}}
    cur = 'other'
    in_media_dark = False
    for raw in css_text.splitlines():
        s = raw.strip()
        if s.startswith('@media') and 'prefers-color-scheme' in s and 'dark' in s:
            in_media_dark = True
            continue
        if s.startswith(':root[data-theme="dark"]'):
            cur = 'dark'
            continue
        if s.startswith(':root:not([data-theme="light"])') and in_media_dark:
            cur = 'media_dark'
            continue
        if s.startswith(':root{') or s == ':root {':
            cur = 'light'
            continue
        m = re.match(r'^(--[a-zA-Z0-9_-]+)\s*:\s*([^;]+);', s)
        if m and cur in blocks:
            blocks[cur][m.group(1)] = m.group(2).strip()
        if s == '}' and cur in blocks:
            cur = 'other'
            if in_media_dark:
                in_media_dark = False
    return blocks


def _make_client(monkeypatch):
    from flask import Flask
    import routes.hub as hub
    monkeypatch.setattr(hub, 'HUB_DIR', HUB_DIR)
    monkeypatch.delenv('CLERK_PUBLISHABLE_KEY', raising=False)
    monkeypatch.delenv('VITE_CLERK_PUBLISHABLE_KEY', raising=False)
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.config['CLERK_AUTH_ENABLED'] = False
    app.register_blueprint(hub.hub_bp)
    return app.test_client()


def test_vendored_tokens_ssot_and_no_second_copy():
    pin = json.loads((HUB_DIR / 'VENDORED.json').read_text(encoding='utf-8'))
    assert pin.get('fixtures_dropped') is True
    assert not (HUB_DIR / 'data').exists()

    tokens_path = HUB_DIR / 'assets' / 'css' / 'tokens.css'
    app_css_path = HUB_DIR / 'assets' / 'css' / 'app.css'
    index_path = HUB_DIR / 'index.html'

    assert tokens_path.is_file(), 'Missing SSOT hub/assets/css/tokens.css'
    assert pin['sha256'].get('assets/css/tokens.css') == _sha256(tokens_path.read_bytes())
    assert pin['sha256'].get('assets/css/app.css') == _sha256(app_css_path.read_bytes())

    app_css = app_css_path.read_text(encoding='utf-8')
    assert not re.search(r'(^|\n)\s*:root[\s\[{]', app_css), (
        'app.css must NOT redefine :root tokens (single source of truth is tokens.css)'
    )

    index_html = index_path.read_text(encoding='utf-8')
    tok_idx = index_html.find('assets/css/tokens.css')
    app_idx = index_html.find('assets/css/app.css')
    assert tok_idx != -1 and app_idx != -1 and tok_idx < app_idx, (
        'index.html must load assets/css/tokens.css before assets/css/app.css'
    )


def test_served_tokens_match_admin_and_brand_blue(monkeypatch):
    client = _make_client(monkeypatch)
    r_tok = client.get('/hub/assets/css/tokens.css')
    r_app = client.get('/hub/assets/css/app.css')
    assert r_tok.status_code == 200
    assert r_app.status_code == 200

    admin_root = Path(os.environ.get('JAMDASH_ADMIN_ROOT') or str(HUB_DIR))
    admin_tok_path = admin_root / 'assets' / 'css' / 'tokens.css'
    admin_app_path = admin_root / 'assets' / 'css' / 'app.css'
    assert admin_tok_path.is_file(), f'Admin root missing shared tokens.css: {admin_tok_path}'
    assert admin_app_path.is_file(), f'Admin root missing app.css: {admin_app_path}'

    client_tok_bytes = r_tok.data
    admin_tok_bytes = admin_tok_path.read_bytes()
    client_blocks = _extract_token_blocks(client_tok_bytes.decode('utf-8'))
    admin_blocks = _extract_token_blocks(admin_tok_bytes.decode('utf-8'))

    if _sha256(client_tok_bytes) != _sha256(admin_tok_bytes):
        diffs = []
        for mode in ('light', 'dark', 'media_dark'):
            for k in sorted(set(client_blocks[mode]) | set(admin_blocks[mode])):
                if client_blocks[mode].get(k) != admin_blocks[mode].get(k):
                    diffs.append(f'[{mode}] {k}: client={client_blocks[mode].get(k)!r} != admin={admin_blocks[mode].get(k)!r}')
        pytest.fail(
            f'Admin/Client tokens.css DRIFT: client={_sha256(client_tok_bytes)} != '
            f'admin={_sha256(admin_tok_bytes)}; diffs={diffs}'
        )

    assert _sha256(r_app.data) == _sha256(admin_app_path.read_bytes()), 'Admin/Client app.css SHA-256 drift'

    # Brand blue (live jam-bot.com), Epilogue / DM Sans, zero old red, zero purple/violet
    assert client_blocks['light']['--accent'] == '#006fd6'
    assert client_blocks['light']['--accent-deep'] == '#0055aa'
    assert client_blocks['dark']['--accent'] == '#0088ff'
    assert client_blocks['dark']['--accent-tint'] == '#00214a'
    assert client_blocks['dark'] == client_blocks['media_dark']
    assert 'Epilogue' in client_blocks['light']['--font-display']
    assert 'DM Sans' in client_blocks['light']['--font-body']

    tok_text = client_tok_bytes.decode('utf-8').lower()
    for banned in ('#e10600', '#ff2a1a', '#930300', '#3d0100', '#fbe3e1'):
        assert banned not in tok_text, f'Banned old-red token {banned} in tokens.css'

    for hx in re.findall(r'#([0-9a-f]{6})\b', tok_text):
        r, g, b = int(hx[0:2], 16) / 255.0, int(hx[2:4], 16) / 255.0, int(hx[4:6], 16) / 255.0
        h, _l, s = colorsys.rgb_to_hls(r, g, b)
        deg = h * 360.0
        assert not (s >= 0.20 and 240.0 <= deg <= 290.0), f'Banned purple/violet hue #{hx} ({deg:.1f} deg)'


def test_gauge_semicircle_uses_zero_large_arc_flag():
    ui_js = (HUB_DIR / 'assets' / 'js' / 'ui.js').read_text(encoding='utf-8')
    assert 'f > 0.5 ? 1 : 0' not in ui_js, 'Semicircle gauge must never set large-arc-flag=1 for f > 0.5'
    assert re.search(r'A \$\{R\} \$\{R\} 0 0 1 ', ui_js), 'Expected semicircle gauge arc with large-arc-flag=0'


_STAMP_RE = re.compile(r'^/\* jamdash\.css ([0-9a-f]{12}) (\d{4}-\d{2}-\d{2}) \*/\n')


def _verify_shared_css_against_tokens(shared_text: str, tokens_bytes: bytes) -> tuple[str, str]:
    """Assert stamped jamdash.css matches tokens.css; return (sha12, date) or raise AssertionError."""
    m = _STAMP_RE.match(shared_text)
    assert m, 'Missing version stamp header "/* jamdash.css <sha12> <YYYY-MM-DD> */"'
    stamped_sha, stamped_date = m.group(1), m.group(2)
    expected_sha12 = _sha256(tokens_bytes)[:12]
    assert stamped_sha == expected_sha12, f'Stamp sha drift: {stamped_sha} != {expected_sha12}'
    body = shared_text[m.end():]
    assert body.encode('utf-8') == tokens_bytes, 'Body drift between jamdash.css and tokens.css'
    return stamped_sha, stamped_date


def test_shared_jamdash_css_served_stamped_and_in_sync(monkeypatch):
    """GET /shared/jamdash.css serves the stamped vendored stylesheet with zero drift."""
    client = _make_client(monkeypatch)
    r_shared = client.get('/shared/jamdash.css')
    r_tok = client.get('/hub/assets/css/tokens.css')
    assert r_shared.status_code == 200
    assert r_shared.mimetype == 'text/css'
    assert r_shared.headers.get('X-JamDash-CSS-Sha256') == _sha256(r_shared.data)

    pin = json.loads((HUB_DIR / 'VENDORED.json').read_text(encoding='utf-8'))
    assert pin['sha256'].get('assets/css/jamdash.css') == _sha256(r_shared.data)
    assert r_shared.headers.get('X-JamDash-Commit') == pin.get('commit')

    shared_text = r_shared.data.decode('utf-8')
    _verify_shared_css_against_tokens(shared_text, r_tok.data)

    # Admin parity check when JAMDASH_ADMIN_ROOT is set (defaults to HUB_DIR)
    admin_root = Path(os.environ.get('JAMDASH_ADMIN_ROOT') or str(HUB_DIR))
    admin_shared = admin_root / 'assets' / 'css' / 'jamdash.css'
    assert admin_shared.is_file(), f'Admin root missing jamdash.css: {admin_shared}'
    assert _sha256(r_shared.data) == _sha256(admin_shared.read_bytes()), 'Served /shared/jamdash.css drifted from JamDash build'

    # Required shared layout, card-padding, tab-bar, and dark-mode tokens
    blocks = _extract_token_blocks(shared_text)
    for key in (
        '--sand-very-light',
        '--sand-light',
        '--sand-darker',
        '--sand-dark',
        '--page-gutter-desktop',
        '--page-gutter-mobile',
        '--card-pad',
        '--card-pad-sm',
        '--tabbar-height',
        '--tabbar-label-size',
        '--tabbar-active',
        '--tabbar-inactive',
        '--tabbar-bg',
        '--tabbar-border',
    ):
        assert blocks['light'].get(key), f'Missing light token {key} in /shared/jamdash.css'
    assert blocks['light']['--sand-very-light'] == '#f6f1ea'
    assert blocks['light']['--sand-light'] == '#f1ebe1'
    assert blocks['light']['--sand-darker'] == '#e8dcc4'
    assert blocks['light']['--sand-dark'] == '#dfd0b4'
    assert blocks['light']['--ground'] == '#f1ebe1'
    assert blocks['light']['--surface'] == '#f6f1ea'
    assert blocks['light']['--surface-container'] == '#e8dcc4'
    assert blocks['light']['--outline-variant'] == '#c8b493'
    for key in ('--tabbar-active', '--tabbar-inactive', '--tabbar-bg', '--tabbar-border'):
        assert blocks['dark'].get(key), f'Missing dark token {key} in /shared/jamdash.css'
        assert blocks['dark'][key] == blocks['media_dark'].get(key), f'dark/media_dark drift on {key}'


def _css_color_lightness(val: str, token_map: dict[str, str], depth: int = 0) -> float | None:
    if not val or depth > 5:
        return None
    s = val.strip()
    vm = re.match(r'^var\(\s*(--[a-zA-Z0-9_-]+)', s)
    if vm and vm.group(1) in token_map:
        return _css_color_lightness(token_map[vm.group(1)], token_map, depth + 1)
    hm = re.match(r'^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b', s)
    if hm:
        hx = hm.group(1)
        if len(hx) == 3:
            hx = ''.join(c * 2 for c in hx)
        r, g, b = int(hx[0:2], 16) / 255.0, int(hx[2:4], 16) / 255.0, int(hx[4:6], 16) / 255.0
        return (max(r, g, b) + min(r, g, b)) / 2.0
    rm = re.match(r'^rgba?\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)', s, re.I)
    if rm:
        r, g, b = float(rm.group(1)) / 255.0, float(rm.group(2)) / 255.0, float(rm.group(3)) / 255.0
        return (max(r, g, b) + min(r, g, b)) / 2.0
    return None


def _find_light_surface_white_violations(light_tokens: dict[str, str]) -> list[str]:
    hits = []
    for k, v in light_tokens.items():
        if k == '--surface-scrim':
            continue
        if not (k in ('--ground', '--surface', '--tabbar-bg') or k.startswith(('--surface-', '--sand-')) or k.endswith('-bg')):
            continue
        lightness = _css_color_lightness(v, light_tokens)
        if lightness is not None and lightness > 0.97:
            hits.append(f'{k}={v} (L={lightness * 100:.1f}% > 97%)')
    return hits


def test_light_mode_zero_white_surfaces_and_negative_control(monkeypatch):
    """Positive control: zero light-mode surface/bg tokens exceed HSL L=97%. Negative control: #ffffff fails."""
    client = _make_client(monkeypatch)
    r = client.get('/shared/jamdash.css')
    assert r.status_code == 200
    blocks = _extract_token_blocks(r.data.decode('utf-8'))

    violations = _find_light_surface_white_violations(blocks['light'])
    assert violations == [], f'White/near-white light-mode surfaces found: {violations}'

    # Negative control: injecting #ffffff into --surface MUST be caught
    mutated = dict(blocks['light'])
    mutated['--surface'] = '#ffffff'
    neg_hits = _find_light_surface_white_violations(mutated)
    assert neg_hits, 'Negative control failed: #ffffff on --surface was not flagged as L > 97%'


def test_shared_jamdash_css_public_under_clerk_auth(monkeypatch):
    """Real create_app() with Clerk auth enabled: /shared/jamdash.css is 200 text/css anon,
    while /hub/assets/css/tokens.css stays 401 and /shared/* is NOT widened to a prefix."""
    import routes.hub as hub
    from app import create_app

    monkeypatch.setattr(hub, 'HUB_DIR', HUB_DIR)
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', 'test-agent-key-shared-css')
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')

    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    if hub.hub_bp.name not in app.blueprints:
        app.register_blueprint(hub.hub_bp)
    client = app.test_client()

    # Positive control: exact path /shared/jamdash.css serves 200 text/css anonymously through require_auth
    r = client.get('/shared/jamdash.css')
    assert r.status_code == 200, f'Expected 200, got {r.status_code} (Location={r.headers.get("Location")})'
    assert r.mimetype == 'text/css'
    ct = r.headers.get('Content-Type', '')
    assert ct.lower() == 'text/css; charset=utf-8', f'Unexpected Content-Type (duplicated charset?): {ct!r}'
    assert ct.lower().count('charset') == 1
    assert _STAMP_RE.match(r.data.decode('utf-8'))

    # Negative control 1: /hub/assets/css/tokens.css stays gated (401)
    assert client.get('/hub/assets/css/tokens.css').status_code == 401

    # Negative control 2: exact path only — other /shared/* paths are NOT bypassed by require_auth
    r_other = client.get('/shared/other.css')
    assert r_other.status_code in (302, 401, 403), f'Unexpected status for /shared/other.css: {r_other.status_code}'


def test_shared_jamdash_css_drift_and_propagation_control(monkeypatch, tmp_path):
    """Negative control: 1-byte drift fails verification; positive control: syncing updates both routes."""
    import shutil
    import routes.hub as hub

    tmp_hub = tmp_path / 'hub'
    shutil.copytree(HUB_DIR, tmp_hub)
    tok_p = tmp_hub / 'assets' / 'css' / 'tokens.css'
    shared_p = tmp_hub / 'assets' / 'css' / 'jamdash.css'

    # Negative control: mutate ONE token in tokens.css without rebuilding jamdash.css -> drift check MUST fail
    mutated = tok_p.read_text(encoding='utf-8').replace('--card-pad:20px;', '--card-pad:24px;', 1)
    assert '--card-pad:24px;' in mutated
    tok_p.write_text(mutated, encoding='utf-8')
    with pytest.raises(AssertionError, match='Stamp sha drift'):
        _verify_shared_css_against_tokens(shared_p.read_text(encoding='utf-8'), tok_p.read_bytes())

    # Positive control: rebuild jamdash.css from mutated tokens.css -> BOTH routes serve the updated token
    new_sha12 = _sha256(tok_p.read_bytes())[:12]
    shared_p.write_text(f'/* jamdash.css {new_sha12} 2026-12-15 */\n' + mutated, encoding='utf-8')
    _verify_shared_css_against_tokens(shared_p.read_text(encoding='utf-8'), tok_p.read_bytes())

    from flask import Flask
    monkeypatch.setattr(hub, 'HUB_DIR', tmp_hub)
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.config['CLERK_AUTH_ENABLED'] = False
    app.register_blueprint(hub.hub_bp)
    client = app.test_client()

    r_hub = client.get('/hub/assets/css/tokens.css')
    r_shared = client.get('/shared/jamdash.css')
    assert r_hub.status_code == 200 and r_shared.status_code == 200
    assert '--card-pad:24px;' in r_hub.data.decode('utf-8')
    assert '--card-pad:24px;' in r_shared.data.decode('utf-8')
    assert f'/* jamdash.css {new_sha12} 2026-12-15 */' in r_shared.data.decode('utf-8')

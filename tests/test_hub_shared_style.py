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

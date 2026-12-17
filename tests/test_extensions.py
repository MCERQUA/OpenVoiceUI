"""Tests for the generic OVU_EXT_DIR extension loader (services/extensions.py).

Covers:
- Unset / empty OVU_EXT_DIR: zero routes added, exact url_map unchanged, empty Hub manifest.
- Full synthetic extension (`widget-ext`): blueprints, biz_registrars with real PackContext,
  self_gated_prefixes, body_limits & chunk_limits, static_dirs (+ traversal/symlink blocks),
  hub_views + /hub/ext/manifest.json + /hub/ext/assets/<ext>/<path> (+ traversal/code blocks),
  legacy_redirects (both /pages/* with param_redirects and non-/pages/ paths), and multi-dir
  os.pathsep loading.
- Fail-closed negative controls: missing dir, invalid JSON, bad schema, path traversal &
  symlink escapes, missing import targets, open redirect, reserved prefix, and route/blueprint/
  view-id collisions.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from flask import Blueprint, Flask

from services.extensions import (
    ExtensionLoadError,
    get_loaded_extensions,
    load_extensions,
    register_biz_registrars_on_blueprint,
)


def _snapshot_url_map(app: Flask) -> set[tuple[str, tuple[str, ...], str]]:
    return {
        (r.rule, tuple(sorted(r.methods)), r.endpoint)
        for r in app.url_map.iter_rules()
    }


def _make_base_app(monkeypatch, tmp_path: Path, *, clerk: bool = False):
    monkeypatch.setenv('BIZ_DB_DIR', str(tmp_path / 'biz-db'))
    monkeypatch.setenv('JAMBOT_TENANT', 'test-tenant')
    monkeypatch.setenv('AGENT_API_KEY', 'agent-secret-test-key')
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('OVU_EXT_DIR', raising=False)
    if clerk:
        monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_demo_key_for_unit_tests')
    else:
        monkeypatch.delenv('CLERK_PUBLISHABLE_KEY', raising=False)
        monkeypatch.delenv('VITE_CLERK_PUBLISHABLE_KEY', raising=False)

    from app import create_app
    from routes.biz import biz_bp
    from routes.canvas import canvas_bp
    from routes.hub import hub_bp

    app, _ = create_app({'TESTING': True, 'RATELIMIT_ENABLED': False})
    app.register_blueprint(biz_bp)
    app.register_blueprint(canvas_bp)
    app.register_blueprint(hub_bp)

    @app.get('/api/protected-probe')
    def _protected_probe():
        return {'ok': True}

    return app


def _write_widget_extension(
    base_dir: Path,
    *,
    name: str = 'widget-ext',
    mod_prefix: str = 'widget_ext_pkg',
    manifest_overrides: dict | None = None,
) -> Path:
    ext_dir = base_dir / name
    (ext_dir / 'py' / mod_prefix).mkdir(parents=True, exist_ok=True)
    (ext_dir / 'static').mkdir(parents=True, exist_ok=True)
    (ext_dir / 'hub').mkdir(parents=True, exist_ok=True)

    (ext_dir / 'py' / mod_prefix / '__init__.py').write_text('', encoding='utf-8')
    (ext_dir / 'py' / mod_prefix / 'routes.py').write_text(
        f"""from flask import Blueprint, jsonify, request

widget_bp = Blueprint('{name}_bp', __name__)


@widget_bp.get('/{name}')
def widget_root():
    return jsonify({{'ext': '{name}', 'self_gated': True}})


@widget_bp.get('/{name}/ping')
def widget_ping():
    return jsonify({{'ok': True, 'ext': '{name}'}})


@widget_bp.post('/{name}/upload')
def widget_upload():
    data = request.get_data()
    return jsonify({{'ok': True, 'size': len(data)}})
""",
        encoding='utf-8',
    )
    (ext_dir / 'py' / mod_prefix / 'biz.py').write_text(
        f"""from flask import jsonify, request


def register(bp, api, ctx):
    @bp.get(f'{{api}}/{name}/summary')
    def summary():
        return jsonify({{
            'ok': True,
            'tenant': ctx.store().tenant,
            'by': ctx.by(),
            'is_agent': ctx.is_agent(),
        }})

    @bp.post(f'{{api}}/{name}/items')
    def create_item():
        body = ctx.body()
        return jsonify({{'ok': True, 'title': body.get('title', '')}}), 201

    @bp.put(f'{{api}}/{name}/jobs/<job_id>/files/<file_id>/part/<int:part_no>')
    def upload_part(job_id, file_id, part_no):
        raw = request.get_data()
        return jsonify({{
            'ok': True,
            'job_id': job_id,
            'file_id': file_id,
            'part_no': part_no,
            'bytes': len(raw),
        }})
""",
        encoding='utf-8',
    )
    (ext_dir / 'static' / 'hello.txt').write_text('hello from static widget\n', encoding='utf-8')
    (ext_dir / 'hub' / 'widgets.js').write_text(
        'export function mount(el) { el.textContent = "widget view"; }\n',
        encoding='utf-8',
    )
    (ext_dir / 'hub' / 'helper.js').write_text(
        'export const VERSION = 1;\n',
        encoding='utf-8',
    )
    (ext_dir / 'hub' / 'widgets.css').write_text(
        '.widget-card { border-color: #3b82f6; }\n',
        encoding='utf-8',
    )

    manifest: dict = {
        'schema': 'ovu-ext/1',
        'name': name,
        'version': '1.2.3',
        'min_public_commit': 'ef0013d1',
        'python_paths': ['py'],
        'blueprints': [f'{mod_prefix}.routes:widget_bp'],
        'biz_registrars': [f'{mod_prefix}.biz:register'],
        'self_gated_prefixes': [f'/{name}/'],
        'body_limits': [
            {
                'prefix': f'/{name}/upload',
                'methods': ['POST'],
                'max_bytes': 256,
                'label': '256 bytes',
            },
        ],
        'chunk_limits': [
            {
                'prefix': f'/api/biz/v1/{name}/jobs/',
                'path_contains': ['/files/', '/part/'],
                'methods': ['PUT'],
                'max_bytes': 2 * 1024 * 1024,
                'label': 'the extension chunk limit (2 MB)',
            },
        ],
        'static_dirs': [
            {
                'url_prefix': f'/{name}-static',
                'dir': 'static',
            },
        ],
        'hub_views': [
            {
                'id': f'{name}-view',
                'label': 'Widgets',
                'icon': 'box',
                'route': f'#/{name}',
                'module': 'hub/widgets.js',
                'css': 'hub/widgets.css',
                'section': 'operations',
                'order': 40,
                'admin_only': False,
            },
        ],
        'legacy_redirects': [
            {
                'from_path': f'/pages/legacy-{name}.html',
                'to_path': f'/hub/#/{name}',
                'status': 302,
                'param_redirects': [
                    {
                        'param': 'item',
                        'pattern': '^[a-z0-9][a-z0-9-]{2,63}$',
                        'to_path': f'/hub/#/{name}/{{item}}/detail',
                        'forward_params': [
                            {'param': 'rev', 'pattern': '^rev-[a-z0-9-]+$', 'ignore_case': True},
                        ],
                    },
                ],
            },
            {
                'from_path': f'/old-{name}-entry',
                'to_path': f'/hub/#/{name}',
                'status': 301,
            },
        ],
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    (ext_dir / 'ext.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return ext_dir


def _cleanup_sys_modules(prefixes: tuple[str, ...]) -> None:
    for key in list(sys.modules):
        if any(key == p or key.startswith(p + '.') for p in prefixes):
            sys.modules.pop(key, None)


# ---------------------------------------------------------------------------
# Positive controls
# ---------------------------------------------------------------------------

def test_unset_ovu_ext_dir_is_strict_noop(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path, clerk=False)
    before_rules = _snapshot_url_map(app)
    before_sys_path = list(sys.path)

    loaded = load_extensions(app)
    assert loaded == []
    assert get_loaded_extensions(app) == []
    assert _snapshot_url_map(app) == before_rules
    assert sys.path == before_sys_path

    client = app.test_client()
    r = client.get('/hub/ext/manifest.json')
    assert r.status_code == 200
    assert r.get_json() == {
        'schema': 'ovu-hub-ext/1',
        'admin': False,
        'extensions': [],
        'views': [],
    }
    assert 'no-store' in r.headers.get('Cache-Control', '')

    # Missing asset when no extensions are loaded returns 404
    r_missing = client.get('/hub/ext/assets/widget-ext/hub/widgets.js')
    assert r_missing.status_code == 404


def test_full_synthetic_extension_end_to_end(monkeypatch, tmp_path):
    pkg = 'widget_ext_e2e_pkg'
    ext_dir = _write_widget_extension(tmp_path, name='widget-ext', mod_prefix=pkg)
    outside_secret = tmp_path / 'secret.txt'
    outside_secret.write_text('TOP_SECRET', encoding='utf-8')
    (ext_dir / 'static' / 'escape-link.txt').symlink_to(outside_secret)
    (ext_dir / 'hub' / 'escape-link.js').symlink_to(outside_secret)

    app = _make_base_app(monkeypatch, tmp_path, clerk=False)
    monkeypatch.setenv('OVU_EXT_DIR', str(ext_dir))

    try:
        loaded = load_extensions(app)
        assert [m.name for m in loaded] == ['widget-ext']
        assert loaded[0].version == '1.2.3'
        assert loaded[0].min_public_commit == 'ef0013d1'

        client = app.test_client()

        # 1. Blueprint route works
        r = client.get('/widget-ext/ping')
        assert r.status_code == 200
        assert r.get_json() == {'ok': True, 'ext': 'widget-ext'}

        # 2. biz_registrar invoked with real PackContext + biz auth/headers
        r_sum = client.get('/api/biz/v1/widget-ext/summary')
        assert r_sum.status_code == 200
        assert r_sum.get_json() == {
            'ok': True,
            'tenant': 'test-tenant',
            'by': 'local:owner',
            'is_agent': False,
        }
        assert 'no-store' in r_sum.headers.get('Cache-Control', '')

        # Tenant param still refused by routes/biz.py gate
        r_ten = client.get('/api/biz/v1/widget-ext/summary?tenant=other')
        assert r_ten.status_code == 400
        assert r_ten.get_json()['code'] == 'tenant_param_refused'

        # ctx.body() works on POST
        r_post = client.post('/api/biz/v1/widget-ext/items', json={'title': 'Hammer'})
        assert r_post.status_code == 201
        assert r_post.get_json() == {'ok': True, 'title': 'Hammer'}

        # 3. chunk_limits override on /api/biz/v1/... (> default 1 MB cap + raw binary allowed)
        payload_1500k = b'\x89PNG' + b'x' * (1500 * 1024)
        r_chunk_ok = client.put(
            '/api/biz/v1/widget-ext/jobs/job-1/files/f-1/part/0',
            data=payload_1500k,
            content_type='application/octet-stream',
        )
        assert r_chunk_ok.status_code == 200
        assert r_chunk_ok.get_json()['bytes'] == len(payload_1500k)

        # Exceeding the 2 MB chunk limit returns 413 body_too_large
        payload_2200k = b'y' * (2200 * 1024)
        r_chunk_big = client.put(
            '/api/biz/v1/widget-ext/jobs/job-1/files/f-1/part/1',
            data=payload_2200k,
            content_type='application/octet-stream',
        )
        assert r_chunk_big.status_code == 413
        assert r_chunk_big.get_json()['code'] == 'body_too_large'
        assert '2 MB' in r_chunk_big.get_json()['error']

        # Non-matching biz route still enforces default 1 MB limit
        r_default_big = client.post(
            '/api/biz/v1/widget-ext/items',
            data=json.dumps({'title': 'z' * (1100 * 1024)}),
            content_type='application/json',
        )
        assert r_default_big.status_code == 413
        assert r_default_big.get_json()['code'] == 'body_too_large'

        # 4. Non-biz body_limits override (256 bytes cap)
        assert client.post('/widget-ext/upload', data=b'a' * 100).status_code == 200
        r_up_big = client.post('/widget-ext/upload', data=b'a' * 512)
        assert r_up_big.status_code == 413
        assert r_up_big.get_json()['code'] == 'body_too_large'

        # 5. static_dirs serves file and blocks traversal + symlink escape
        r_st = client.get('/widget-ext-static/hello.txt')
        assert r_st.status_code == 200
        assert r_st.data == b'hello from static widget\n'
        assert r_st.headers.get('X-Content-Type-Options') == 'nosniff'

        assert client.get('/widget-ext-static/missing.txt').status_code == 404
        assert client.get('/widget-ext-static/%2e%2e/secret.txt').status_code in (403, 404)
        assert client.get('/widget-ext-static/escape-link.txt').status_code == 403

        # 6. Hub manifest + hub ext assets (+ traversal / backend code blocks)
        r_man = client.get('/hub/ext/manifest.json')
        assert r_man.status_code == 200
        man = r_man.get_json()
        assert man['schema'] == 'ovu-hub-ext/1'
        assert man['admin'] is False
        assert man['extensions'] == [
            {'name': 'widget-ext', 'version': '1.2.3', 'min_public_commit': 'ef0013d1'}
        ]
        assert len(man['views']) == 1
        view = man['views'][0]
        assert view == {
            'id': 'widget-ext-view',
            'extension': 'widget-ext',
            'label': 'Widgets',
            'icon': 'box',
            'route': '#/widget-ext',
            'module_url': '/hub/ext/assets/widget-ext/hub/widgets.js',
            'css_url': '/hub/ext/assets/widget-ext/hub/widgets.css',
            'section': 'operations',
            'order': 40,
            'admin_only': False,
        }

        r_js = client.get(view['module_url'])
        assert r_js.status_code == 200
        assert 'javascript' in r_js.content_type
        assert b'export function mount' in r_js.data

        r_css = client.get(view['css_url'])
        assert r_css.status_code == 200
        assert 'text/css' in r_css.content_type
        assert b'#3b82f6' in r_css.data

        # Sibling asset under hub/ is allowed
        r_helper = client.get('/hub/ext/assets/widget-ext/hub/helper.js')
        assert r_helper.status_code == 200

        # Backend code, manifest, traversal, and symlink escape are blocked
        assert client.get('/hub/ext/assets/widget-ext/ext.json').status_code == 403
        assert client.get(f'/hub/ext/assets/widget-ext/py/{pkg}/routes.py').status_code == 403
        assert client.get('/hub/ext/assets/widget-ext/%2e%2e/secret.txt').status_code in (403, 404)
        assert client.get('/hub/ext/assets/widget-ext/hub/escape-link.js').status_code == 403

        # 7. Legacy redirects (/pages/* plain, parameterized, invalid param, and non-/pages/)
        r_red = client.get('/pages/legacy-widget-ext.html', follow_redirects=False)
        assert r_red.status_code == 302
        assert r_red.headers['Location'] == '/hub/#/widget-ext'

        r_red_param = client.get(
            '/pages/legacy-widget-ext.html?item=item-42&rev=rev-3',
            follow_redirects=False,
        )
        assert r_red_param.status_code == 302
        assert r_red_param.headers['Location'] == '/hub/#/widget-ext/item-42/detail?rev=rev-3'

        # Invalid param falls back cleanly to base to_path
        r_red_bad = client.get(
            '/pages/legacy-widget-ext.html?item=../escape',
            follow_redirects=False,
        )
        assert r_red_bad.status_code == 302
        assert r_red_bad.headers['Location'] == '/hub/#/widget-ext'

        r_red_non_page = client.get('/old-widget-ext-entry', follow_redirects=False)
        assert r_red_non_page.status_code == 301
        assert r_red_non_page.headers['Location'] == '/hub/#/widget-ext'
    finally:
        _cleanup_sys_modules((pkg,))
        sys.path[:] = [p for p in sys.path if not str(p).startswith(str(ext_dir))]


def test_self_gated_prefix_and_hub_auth_under_clerk(monkeypatch, tmp_path):
    pkg = 'widget_ext_auth_pkg'
    ext_dir = _write_widget_extension(tmp_path, name='gated-ext', mod_prefix=pkg)
    app = _make_base_app(monkeypatch, tmp_path, clerk=True)

    try:
        load_extensions(app, ext_dir=ext_dir)
        client = app.test_client()

        # Self-gated prefix bypasses app.py require_auth so the extension blueprint handles its own gate
        assert client.get('/gated-ext').status_code == 200
        assert client.get('/gated-ext/ping').status_code == 200

        # Non-self-gated protected route is still blocked by app.py require_auth
        r_prot = client.get('/api/protected-probe')
        assert r_prot.status_code == 401
        assert r_prot.get_json()['code'] == 'auth_required'

        # /hub/ext/manifest.json stays behind Hub's own _gate() (401 without session, 200 with own agent key)
        assert client.get('/hub/ext/manifest.json').status_code == 401
        r_ok = client.get('/hub/ext/manifest.json', headers={'X-Agent-Key': 'agent-secret-test-key'})
        assert r_ok.status_code == 200
        assert r_ok.get_json()['admin'] is False
        assert len(r_ok.get_json()['views']) == 1
    finally:
        _cleanup_sys_modules((pkg,))
        sys.path[:] = [p for p in sys.path if not str(p).startswith(str(ext_dir))]


def test_hub_manifest_and_assets_enforce_server_side_admin_only_filter(monkeypatch, tmp_path):
    pkg = 'widget_ext_admin_pkg'
    ext_dir = _write_widget_extension(tmp_path, name='admin-ext', mod_prefix=pkg)
    (ext_dir / 'hub' / 'admin-only.js').write_text(
        'export function mount(el) { el.textContent = "admin view"; }\n',
        encoding='utf-8',
    )
    (ext_dir / 'hub' / 'admin-only.css').write_text(
        '.admin-panel { border-color: #3b82f6; }\n',
        encoding='utf-8',
    )
    (ext_dir / 'hub_admin').mkdir(parents=True, exist_ok=True)
    (ext_dir / 'hub_admin' / 'panel.js').write_text(
        'export function mount(el) { el.textContent = "sub admin"; }\n',
        encoding='utf-8',
    )
    manifest = json.loads((ext_dir / 'ext.json').read_text(encoding='utf-8'))
    manifest['hub_views'].extend([
        {
            'id': 'admin-view',
            'label': 'Admin Panel',
            'icon': 'shield',
            'route': '#/admin-ext-ops',
            'module': 'hub/admin-only.js',
            'css': 'hub/admin-only.css',
            'section': 'admin',
            'order': 90,
            'admin_only': True,
        },
        {
            'id': 'admin-sub-view',
            'label': 'Admin Sub',
            'icon': 'lock',
            'route': '#/admin-ext-sub',
            'module': 'hub_admin/panel.js',
            'section': 'admin',
            'order': 95,
            'admin_only': True,
        },
    ])
    (ext_dir / 'ext.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')

    import services.auth as _auth

    tokens = {
        'tok-regular': 'user_regular',
        'tok-admin': 'user_admin',
    }
    monkeypatch.setattr(_auth, 'verify_clerk_token', lambda tok: tokens.get(tok))
    monkeypatch.setattr(_auth, '_ADMIN_USER_IDS', {'user_admin'})

    app = _make_base_app(monkeypatch, tmp_path, clerk=True)
    try:
        # 1. OVU_EXT_DIR unset: admin flag reflects Clerk admin status, extensions/views stay empty
        load_extensions(app)
        client = app.test_client()
        r_empty_reg = client.get('/hub/ext/manifest.json', headers={'Authorization': 'Bearer tok-regular'})
        assert r_empty_reg.status_code == 200
        assert r_empty_reg.get_json() == {
            'schema': 'ovu-hub-ext/1',
            'admin': False,
            'extensions': [],
            'views': [],
        }
        r_empty_adm = client.get('/hub/ext/manifest.json', headers={'Authorization': 'Bearer tok-admin'})
        assert r_empty_adm.status_code == 200
        assert r_empty_adm.get_json() == {
            'schema': 'ovu-hub-ext/1',
            'admin': True,
            'extensions': [],
            'views': [],
        }

        # 2. Extension loaded on a fresh app: non-admin Clerk user gets admin=False and admin_only views omitted
        app_loaded = _make_base_app(monkeypatch, tmp_path, clerk=True)
        load_extensions(app_loaded, ext_dir=ext_dir)
        client = app_loaded.test_client()

        r_reg = client.get('/hub/ext/manifest.json', headers={'Authorization': 'Bearer tok-regular'})
        assert r_reg.status_code == 200
        reg_body = r_reg.get_json()
        assert reg_body['admin'] is False
        assert [v['id'] for v in reg_body['views']] == ['admin-ext-view']

        # Non-admin can fetch normal view module, but admin_only view assets return 403
        assert client.get(
            '/hub/ext/assets/admin-ext/hub/widgets.js',
            headers={'Authorization': 'Bearer tok-regular'},
        ).status_code == 200
        assert client.get(
            '/hub/ext/assets/admin-ext/hub/admin-only.js',
            headers={'Authorization': 'Bearer tok-regular'},
        ).status_code == 403
        assert client.get(
            '/hub/ext/assets/admin-ext/hub/admin-only.css',
            headers={'Authorization': 'Bearer tok-regular'},
        ).status_code == 403
        assert client.get(
            '/hub/ext/assets/admin-ext/hub_admin/panel.js',
            headers={'Authorization': 'Bearer tok-regular'},
        ).status_code == 403

        # 3. Agent key is never admin (fail-closed)
        r_agent = client.get('/hub/ext/manifest.json', headers={'X-Agent-Key': 'agent-secret-test-key'})
        assert r_agent.status_code == 200
        assert r_agent.get_json()['admin'] is False
        assert [v['id'] for v in r_agent.get_json()['views']] == ['admin-ext-view']
        assert client.get(
            '/hub/ext/assets/admin-ext/hub/admin-only.js',
            headers={'X-Agent-Key': 'agent-secret-test-key'},
        ).status_code == 403

        # 4. Admin Clerk user gets admin=True and sees both normal and admin_only views + assets
        r_adm = client.get('/hub/ext/manifest.json', headers={'Authorization': 'Bearer tok-admin'})
        assert r_adm.status_code == 200
        adm_body = r_adm.get_json()
        assert adm_body['admin'] is True
        assert [v['id'] for v in adm_body['views']] == ['admin-ext-view', 'admin-view', 'admin-sub-view']

        assert client.get(
            '/hub/ext/assets/admin-ext/hub/admin-only.js',
            headers={'Authorization': 'Bearer tok-admin'},
        ).status_code == 200
        assert client.get(
            '/hub/ext/assets/admin-ext/hub/admin-only.css',
            headers={'Authorization': 'Bearer tok-admin'},
        ).status_code == 200
        assert client.get(
            '/hub/ext/assets/admin-ext/hub_admin/panel.js',
            headers={'Authorization': 'Bearer tok-admin'},
        ).status_code == 200

        # 5. Admin check failure fails closed to admin=False
        monkeypatch.setattr(_auth, 'is_admin_user', lambda _uid: (_ for _ in ()).throw(RuntimeError('boom')))
        r_fail_closed = client.get('/hub/ext/manifest.json', headers={'Authorization': 'Bearer tok-admin'})
        assert r_fail_closed.status_code == 200
        assert r_fail_closed.get_json()['admin'] is False
        assert [v['id'] for v in r_fail_closed.get_json()['views']] == ['admin-ext-view']
    finally:
        _cleanup_sys_modules((pkg,))
        sys.path[:] = [p for p in sys.path if not str(p).startswith(str(ext_dir))]


def test_multi_dir_pathsep_loading_and_view_order(monkeypatch, tmp_path):
    pkg_a = 'alpha_ext_pkg'
    pkg_b = 'beta_ext_pkg'
    ext_a = _write_widget_extension(
        tmp_path,
        name='alpha-ext',
        mod_prefix=pkg_a,
        manifest_overrides={
            'hub_views': [{
                'id': 'alpha-view',
                'label': 'Alpha',
                'route': '#/alpha',
                'module': 'hub/widgets.js',
                'order': 50,
            }],
        },
    )
    ext_b = _write_widget_extension(
        tmp_path,
        name='beta-ext',
        mod_prefix=pkg_b,
        manifest_overrides={
            'hub_views': [{
                'id': 'beta-view',
                'label': 'Beta',
                'route': '#/beta',
                'module': 'hub/widgets.js',
                'order': 10,
            }],
        },
    )
    app = _make_base_app(monkeypatch, tmp_path, clerk=False)
    monkeypatch.setenv('OVU_EXT_DIR', f'{ext_a}{os.pathsep}{ext_b}')

    try:
        loaded = load_extensions(app)
        assert [m.name for m in loaded] == ['alpha-ext', 'beta-ext']
        man = app.test_client().get('/hub/ext/manifest.json').get_json()
        assert [v['id'] for v in man['views']] == ['beta-view', 'alpha-view']
    finally:
        _cleanup_sys_modules((pkg_a, pkg_b))
        sys.path[:] = [
            p for p in sys.path
            if not str(p).startswith(str(ext_a)) and not str(p).startswith(str(ext_b))
        ]


def test_import_time_biz_registrar_helper_and_collision_rollback(monkeypatch, tmp_path):
    pkg = 'direct_biz_reg_pkg'
    ext_dir = _write_widget_extension(tmp_path, name='direct-ext', mod_prefix=pkg)

    from routes.biz import API, PackContext

    fresh_bp = Blueprint('biz_probe_direct', __name__)

    @fresh_bp.get(f'{API}/existing')
    def existing_route():
        return 'ok'

    try:
        reg = register_biz_registrars_on_blueprint(fresh_bp, API, PackContext, ext_dir=ext_dir)
        assert reg == [f'direct-ext:{pkg}.biz:register']

        # Re-registering the same registrar on the same blueprint must fail closed and roll back
        before_count = len(fresh_bp.deferred_functions)
        with pytest.raises(ExtensionLoadError, match='collision'):
            register_biz_registrars_on_blueprint(fresh_bp, API, PackContext, ext_dir=ext_dir)
        assert len(fresh_bp.deferred_functions) == before_count
    finally:
        _cleanup_sys_modules((pkg,))
        sys.path[:] = [p for p in sys.path if not str(p).startswith(str(ext_dir))]


# ---------------------------------------------------------------------------
# Negative controls (fail-closed)
# ---------------------------------------------------------------------------

def test_missing_dir_in_ovu_ext_dir_raises(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path)
    missing = tmp_path / 'does-not-exist'
    with pytest.raises(ExtensionLoadError, match='does not exist'):
        load_extensions(app, ext_dir=missing)


def test_invalid_json_manifest_raises(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path)
    ext_dir = tmp_path / 'bad-json-ext'
    ext_dir.mkdir()
    (ext_dir / 'ext.json').write_text('{not valid json', encoding='utf-8')
    with pytest.raises(ExtensionLoadError, match='Invalid JSON'):
        load_extensions(app, ext_dir=ext_dir)


def test_unknown_schema_raises(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path)
    ext_dir = tmp_path / 'bad-schema-ext'
    ext_dir.mkdir()
    (ext_dir / 'ext.json').write_text(
        json.dumps({'schema': 'ovu-ext/999', 'name': 'bad-schema', 'version': '1.0.0'}),
        encoding='utf-8',
    )
    with pytest.raises(ExtensionLoadError, match='unsupported schema'):
        load_extensions(app, ext_dir=ext_dir)


@pytest.mark.parametrize('field,payload', [
    ('python_paths', ['../outside']),
    ('static_dirs', [{'url_prefix': '/escape-static', 'dir': '../outside'}]),
    ('hub_views', [{'id': 'bad-v', 'label': 'Bad', 'route': '#/bad', 'module': '../outside.js'}]),
    ('hub_views', [{'id': 'bad-c', 'label': 'Bad', 'route': '#/bad', 'module': 'hub/ok.js', 'css': '../outside.css'}]),
])
def test_path_traversal_in_manifest_raises(monkeypatch, tmp_path, field, payload):
    app = _make_base_app(monkeypatch, tmp_path)
    (tmp_path / 'outside').mkdir(exist_ok=True)
    (tmp_path / 'outside.js').write_text('export default 1;', encoding='utf-8')
    (tmp_path / 'outside.css').write_text('body {}', encoding='utf-8')

    ext_dir = tmp_path / 'trav-ext'
    (ext_dir / 'hub').mkdir(parents=True, exist_ok=True)
    (ext_dir / 'hub' / 'ok.js').write_text('export default 1;', encoding='utf-8')
    manifest = {
        'schema': 'ovu-ext/1',
        'name': 'trav-ext',
        'version': '1.0.0',
        field: payload,
    }
    (ext_dir / 'ext.json').write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises(ExtensionLoadError, match='unsafe path segment'):
        load_extensions(app, ext_dir=ext_dir)


def test_symlink_escape_in_manifest_raises(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path)
    outside_dir = tmp_path / 'outside-dir'
    outside_dir.mkdir()
    (outside_dir / 'mod.js').write_text('export default 1;', encoding='utf-8')

    ext_dir = tmp_path / 'sym-ext'
    ext_dir.mkdir()
    (ext_dir / 'linked').symlink_to(outside_dir)
    (ext_dir / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'sym-ext',
            'version': '1.0.0',
            'static_dirs': [{'url_prefix': '/sym-static', 'dir': 'linked'}],
        }),
        encoding='utf-8',
    )
    with pytest.raises(ExtensionLoadError, match='symlink'):
        load_extensions(app, ext_dir=ext_dir)


def test_blueprint_route_collision_fails_closed_without_mutating_app(monkeypatch, tmp_path):
    pkg = 'collide_ext_pkg'
    ext_dir = tmp_path / 'collide-ext'
    (ext_dir / 'py' / pkg).mkdir(parents=True)
    (ext_dir / 'py' / pkg / '__init__.py').write_text('', encoding='utf-8')
    (ext_dir / 'py' / pkg / 'routes.py').write_text(
        """from flask import Blueprint
clash_bp = Blueprint('clash_bp', __name__)

@clash_bp.get('/api/protected-probe')
def hijacked():
    return {'hijacked': True}
""",
        encoding='utf-8',
    )
    (ext_dir / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'collide-ext',
            'version': '1.0.0',
            'python_paths': ['py'],
            'blueprints': [f'{pkg}.routes:clash_bp'],
        }),
        encoding='utf-8',
    )
    app = _make_base_app(monkeypatch, tmp_path)
    before_rules = _snapshot_url_map(app)
    try:
        with pytest.raises(ExtensionLoadError, match='route collision'):
            load_extensions(app, ext_dir=ext_dir)
        assert _snapshot_url_map(app) == before_rules
    finally:
        _cleanup_sys_modules((pkg,))
        sys.path[:] = [p for p in sys.path if not str(p).startswith(str(ext_dir))]


def test_blueprint_name_collision_raises(monkeypatch, tmp_path):
    pkg = 'bp_name_clash_pkg'
    ext_dir = tmp_path / 'bp-clash-ext'
    (ext_dir / 'py' / pkg).mkdir(parents=True)
    (ext_dir / 'py' / pkg / '__init__.py').write_text('', encoding='utf-8')
    (ext_dir / 'py' / pkg / 'routes.py').write_text(
        """from flask import Blueprint
dup_bp = Blueprint('hub', __name__)

@dup_bp.get('/unique-ext-route')
def ok():
    return 'ok'
""",
        encoding='utf-8',
    )
    (ext_dir / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'bp-clash-ext',
            'version': '1.0.0',
            'python_paths': ['py'],
            'blueprints': [f'{pkg}.routes:dup_bp'],
        }),
        encoding='utf-8',
    )
    app = _make_base_app(monkeypatch, tmp_path)
    try:
        with pytest.raises(ExtensionLoadError, match='blueprint name'):
            load_extensions(app, ext_dir=ext_dir)
    finally:
        _cleanup_sys_modules((pkg,))
        sys.path[:] = [p for p in sys.path if not str(p).startswith(str(ext_dir))]


def test_reserved_prefix_and_open_redirect_rejected(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path)

    ext1 = tmp_path / 'bad-prefix-ext'
    ext1.mkdir()
    (ext1 / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'bad-prefix-ext',
            'version': '1.0.0',
            'self_gated_prefixes': ['/api/admin/'],
        }),
        encoding='utf-8',
    )
    with pytest.raises(ExtensionLoadError, match='reserved prefix'):
        load_extensions(app, ext_dir=ext1)

    ext2 = tmp_path / 'open-redir-ext'
    ext2.mkdir()
    (ext2 / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'open-redir-ext',
            'version': '1.0.0',
            'legacy_redirects': [{'from_path': '/pages/old.html', 'to_path': '//evil.example/phish'}],
        }),
        encoding='utf-8',
    )
    with pytest.raises(ExtensionLoadError, match='to_path'):
        load_extensions(app, ext_dir=ext2)


def test_duplicate_hub_view_id_and_missing_import_and_sgp_collision_raise(monkeypatch, tmp_path):
    app = _make_base_app(monkeypatch, tmp_path)

    # Duplicate hub view id across two extensions
    for name in ('dup-a', 'dup-b'):
        d = tmp_path / name
        (d / 'hub').mkdir(parents=True)
        (d / 'hub' / 'v.js').write_text('export default 1;', encoding='utf-8')
        (d / 'ext.json').write_text(
            json.dumps({
                'schema': 'ovu-ext/1',
                'name': name,
                'version': '1.0.0',
                'hub_views': [{'id': 'shared-view', 'label': 'Shared', 'route': '#/s', 'module': 'hub/v.js'}],
            }),
            encoding='utf-8',
        )
    with pytest.raises(ExtensionLoadError, match='Duplicate hub view id'):
        load_extensions(app, ext_dir=[tmp_path / 'dup-a', tmp_path / 'dup-b'])

    # Missing module import
    bad_imp = tmp_path / 'bad-imp-ext'
    bad_imp.mkdir()
    (bad_imp / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'bad-imp-ext',
            'version': '1.0.0',
            'blueprints': ['nonexistent_ext_mod_xyz:bp'],
        }),
        encoding='utf-8',
    )
    with pytest.raises(ExtensionLoadError, match='failed to import'):
        load_extensions(app, ext_dir=bad_imp)

    # self_gated_prefix colliding with existing registered route
    sgp_clash = tmp_path / 'sgp-clash-ext'
    sgp_clash.mkdir()
    (sgp_clash / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'sgp-clash-ext',
            'version': '1.0.0',
            'self_gated_prefixes': ['/api/protected-probe/'],
        }),
        encoding='utf-8',
    )
    with pytest.raises(ExtensionLoadError, match='collides with existing route'):
        load_extensions(app, ext_dir=sgp_clash)


def test_biz_rejected_tenant_param_generic_ext_metering(monkeypatch, tmp_path):
    """Generic API-segment metering records rejected_tenant_param strictly for ext-registered namespaces (host 312 #2)."""
    app = _make_base_app(monkeypatch, tmp_path)
    ext_dir = tmp_path / 'meter-ext'
    (ext_dir / 'py').mkdir(parents=True)
    (ext_dir / 'py' / 'meter_ext_mod.py').write_text(
        'def register(bp, api, ctx):\n'
        '    @bp.get(f"{api}/sampleext/items")\n'
        '    def _sampleext_items():\n'
        '        return {"ok": True}\n',
        encoding='utf-8',
    )
    (ext_dir / 'ext.json').write_text(
        json.dumps({
            'schema': 'ovu-ext/1',
            'name': 'meter-ext',
            'version': '1.0.0',
            'python_paths': ['py'],
            'biz_registrars': ['meter_ext_mod:register'],
        }),
        encoding='utf-8',
    )
    load_extensions(app, ext_dir=ext_dir)

    brand_kit_log = tmp_path / 'brand-kit-usage.jsonl'
    app.config['BRAND_KIT_USAGE_LOG'] = str(brand_kit_log)
    app.config['BRAND_KIT_UPLOADS_DIR'] = str(tmp_path / 'uploads')

    c = app.test_client()
    # Positive control: ext-registered namespace /api/biz/v1/sampleext/* IS metered (even via fallback log)
    r = c.get('/api/biz/v1/sampleext/items?tenant=other')
    assert r.status_code == 400
    assert (r.get_json() or {}).get('code') == 'tenant_param_refused'
    rows = [json.loads(ln) for ln in brand_kit_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
    assert len(rows) == 1
    assert rows[0]['api'] == 'sampleext'
    assert rows[0]['caller'] == 'rejected_tenant_param'
    assert rows[0]['outcome'] == 'denied'
    assert rows[0]['rc'] == 400

    # Negative control: non-extension core segment (/leads?tenant=other) with ext loaded is NOT metered into BRAND_KIT_USAGE_LOG
    r2 = c.get('/api/biz/v1/leads?tenant=other')
    assert r2.status_code == 400
    assert (r2.get_json() or {}).get('code') == 'tenant_param_refused'
    rows_after = [json.loads(ln) for ln in brand_kit_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
    assert len(rows_after) == 1, f'Non-ext namespace leaked into BRAND_KIT_USAGE_LOG: {rows_after}'

    # Explicit config override (<SEG>_USAGE_LOG) also works independently
    custom_log = tmp_path / 'customext-usage.jsonl'
    app.config['CUSTOMEXT_USAGE_LOG'] = str(custom_log)
    r3 = c.get('/api/biz/v1/customext/items?tenant=other')
    assert r3.status_code == 400
    c_rows = [json.loads(ln) for ln in custom_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
    assert len(c_rows) == 1 and c_rows[0]['api'] == 'customext'


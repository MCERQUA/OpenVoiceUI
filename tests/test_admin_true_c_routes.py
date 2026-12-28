"""What the admin screens are told by the server: the framework that answers, not one built-in; the state of
now, not of an old log; and a change that did not happen is not reported as done.
"""
import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask


def _client(*blueprints):
    app = Flask('t')
    for bp in blueprints:
        app.register_blueprint(bp)
    return app.test_client()


@pytest.fixture()
def other_brain(monkeypatch):
    """A registered framework that is not the built-in one answers for the active profile."""
    import routes.admin as admin
    import services.health as health
    from services.gateway_manager import gateway_manager
    from services.gateways.base import GatewayBase

    class Other(GatewayBase):
        gateway_id = 'other-brain'
        up = True

        def is_configured(self):
            return True

        def stream_to_queue(self, *a, **k):
            pass

        def check_health(self):
            return (self.up, 4.0 if self.up else None)

    gw = Other()
    monkeypatch.setitem(gateway_manager._gateways, 'other-brain', gw)
    monkeypatch.setattr(admin, '_active_gateway_id', lambda: 'other-brain')
    monkeypatch.setattr(health, '_active_gateway_id', lambda: 'other-brain')
    monkeypatch.delenv('CLAWDBOT_AUTH_TOKEN', raising=False)
    return gw


def test_readiness_checks_the_framework_that_answers(other_brain):
    from services.health import _check_gateway
    assert _check_gateway().healthy, _check_gateway().message
    other_brain.up = False
    assert not _check_gateway().healthy and 'other-brain' in _check_gateway().message


def test_the_connection_test_names_the_framework_that_answers(other_brain, monkeypatch):
    from routes.admin import admin_bp
    d = _client(admin_bp).get('/api/admin/gateway/status').get_json()
    assert d['connected'] is True and d['gateway'] == 'other-brain' and d['rpc_gateway'] == 'openclaw', d
    assert d['checked'] == 'live'
    monkeypatch.setattr(other_brain, 'check_health', lambda: (True, None))
    assert _client(admin_bp).get('/api/admin/gateway/status').get_json()['checked'] == 'settings'
    monkeypatch.setattr(other_brain, 'check_health', lambda: (False, None))
    assert _client(admin_bp).get('/api/admin/gateway/status').get_json()['connected'] is False


def test_an_unreachable_server_is_not_called_a_failed_sign_in(monkeypatch):
    import routes.admin as admin
    monkeypatch.setattr(admin, '_active_gateway_id', lambda: 'openclaw')
    monkeypatch.setattr(admin, '_run_rpc', lambda *a, **k: {'ok': False, 'error': 'Gateway unreachable: refused'})
    d = _client(admin.admin_bp).get('/api/admin/gateway/status').get_json()
    assert d['connected'] is False and d['message'] == 'Gateway unreachable: refused', d


def test_a_client_is_shown_with_its_own_address_and_no_guessed_state(monkeypatch, tmp_path):
    import routes.admin as admin
    import services.paths as paths
    root, runtime = tmp_path / 'clients', tmp_path / 'runtime'
    for name, env in (('alpha', 'DOMAIN=shop.example.org\nSOMETHING=1\n'), ('beta', ''), ('gamma', '')):
        (root / name / 'compose').mkdir(parents=True)
        (root / name / 'compose' / '.env').write_text(env)
    (runtime / 'monitoring-events').mkdir(parents=True)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=30)).isoformat()
    events = {'alpha': [{'ts': old, 'type': 'startup', 'source': 'ovu'}, {'ts': old, 'type': 'claw_listening'}],
              'beta': [{'ts': now.isoformat(), 'type': 'startup', 'source': 'ovu'}]}
    for name, rows in events.items():
        (runtime / 'monitoring-events' / f'{name}.jsonl').write_text('\n'.join(map(json.dumps, rows)))
    monkeypatch.setattr(paths, 'clients_root', lambda: root)
    monkeypatch.setattr(paths, 'RUNTIME_DIR', runtime)
    rows = {c['username']: c for c in _client(admin.admin_bp).get('/api/admin/clients').get_json()['clients']}
    assert rows['alpha']['domain'] == 'shop.example.org' and rows['beta']['domain'] is None
    # an old start is not "running", and silence is not "suspended"
    assert (rows['alpha']['ovu_status'], rows['alpha']['agent_status']) == ('unknown', 'unknown')
    assert (rows['beta']['ovu_status'], rows['beta']['agent_status']) == ('running', 'unknown')
    assert rows['gamma']['ovu_status'] == 'unknown'


def test_songs_are_listed_without_the_key_that_makes_new_ones(monkeypatch, tmp_path):
    import routes.canvas as canvas
    import routes.suno as suno
    (tmp_path / 'a.mp3').write_bytes(b'x' * 10)
    monkeypatch.setattr(suno, 'SUNO_API_KEY', '')
    monkeypatch.setattr(suno, 'GENERATED_MUSIC_DIR', tmp_path)
    monkeypatch.setattr(suno, '_songs', lambda: type('S', (), {'hidden': lambda self: []})())
    monkeypatch.setattr(canvas, '_private_canvas_api_denied', lambda what: None)
    c = _client(suno.suno_bp)
    assert [s['filename'] for s in c.get('/api/suno?action=list').get_json().get('songs', [])] == ['a.mp3']
    assert 'SUNO_API_KEY' in c.get('/api/suno?action=status').get_json()['response']


@pytest.fixture()
def faces(monkeypatch, tmp_path):
    import routes.custom_faces as cf
    monkeypatch.setattr(cf, 'FACES_DIR', tmp_path / 'faces')
    monkeypatch.setattr(cf, 'FACE_MANIFEST_PATH', tmp_path / 'face-manifest.json')
    monkeypatch.setattr(cf, '_manifest_cache', None, raising=False)
    monkeypatch.setattr(cf, '_manifest_mtime', 0, raising=False)
    monkeypatch.setattr(cf, '_last_sync', 0, raising=False)
    return cf, _client(cf.custom_faces_bp), tmp_path / 'faces'


def test_saving_a_face_again_keeps_its_name_and_description(faces):
    cf, c, _ = faces
    c.post('/api/custom-faces', json={'html': '<p>1</p>', 'filename': 'owl.html', 'title': 'Wise owl',
                                      'description': 'Blinks'})
    assert c.post('/api/custom-faces', json={'html': '<p>2</p>', 'filename': 'owl.html'}).status_code == 201
    face = c.get('/api/custom-faces/owl').get_json()
    assert (face['name'], face['description']) == ('Wise owl', 'Blinks')


def test_a_face_sent_without_name_or_file_name_is_still_saved(faces):
    cf, c, folder = faces
    assert c.post('/api/custom-faces', json={'html': '<p>1</p>'}).get_json()['filename'] == 'custom-face.html'


def test_removing_a_face_twice_keeps_both_old_copies(faces):
    cf, c, folder = faces
    for text in ('first', 'second'):
        c.post('/api/custom-faces', json={'html': text, 'filename': 'owl.html'})
        assert c.delete('/api/custom-faces/owl').status_code == 200
    assert sorted(p.read_text() for p in folder.glob('owl.html.bak*')) == ['first', 'second']


def _repo(path):
    def git(*a):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.org', *a], cwd=path,
                              check=True, capture_output=True, text=True).stdout.strip()
    git('init', '-q', '-b', 'main')
    (path / 'f').write_text('1')
    git('add', 'f')
    git('commit', '-q', '-m', 'one')
    return git('rev-parse', '--short', 'HEAD')


def test_the_build_shown_is_the_one_checked_out_and_a_failed_rollback_says_so(monkeypatch, tmp_path):
    import routes.admin as admin
    head = _repo(tmp_path)
    (tmp_path / 'version.json').write_text(json.dumps({'commit': 'abc0000', 'branch': 'old'}))
    monkeypatch.setattr(admin, '_PROJECT_ROOT', tmp_path)
    c = _client(admin.admin_bp)
    d = c.get('/api/admin/update/status').get_json()
    assert (d['commit'], d['branch']) == (head, 'main'), d
    r = c.post('/api/admin/update/rollback', json={'target_commit': 'deadbeef'})
    assert r.status_code == 500 and r.get_json()['ok'] is False, r.get_json()
    assert c.post('/api/admin/update/rollback', json={'target_commit': head}).get_json()['ok'] is True


def test_diagnostics_report_the_voice_in_use_and_count_real_turns(tmp_path):
    from services.diagnostics_facts import turn_counts
    db = tmp_path / 'u.db'
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE conversation_metrics (created_at TEXT)')
    now = datetime.now()
    for when in (now, now - timedelta(hours=3), now - timedelta(days=70)):
        conn.execute('INSERT INTO conversation_metrics VALUES (?)', (when.isoformat(),))
    conn.commit()
    conn.close()
    this_month = sum(1 for w in (now, now - timedelta(hours=3)) if w.month == now.month)
    assert turn_counts(db) == {'this_month': this_month, 'last_hour': 1}
    assert turn_counts(tmp_path / 'none.db') is None


def test_diagnostics_name_the_voice_of_the_active_profile(monkeypatch):
    from types import SimpleNamespace
    import profiles.manager as manager
    import routes.profiles as profiles_mod
    from services.diagnostics_facts import voice_setup
    profile = SimpleNamespace(adapter_config={'gateway_id': 'own-brain'},
                              voice=SimpleNamespace(tts_provider='kettle'))
    monkeypatch.setattr(profiles_mod, '_active_profile_id', 'p')
    monkeypatch.setattr(manager, 'get_profile_manager', lambda: SimpleNamespace(get_profile=lambda _id: profile))
    assert voice_setup() == {'framework': 'own-brain', 'tts_provider': 'kettle'}

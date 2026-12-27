"""Start the app as server.py does, ask it things without a sign-in, print what happened.

Run by tests/test_open_reads_are_known.py in its own process, because the settings are read at import time and
another test may already have imported the app with other ones. Every runtime folder is moved into the folder
given on the command line, and the bundled plugins/ are installed there. Extensions (OVU_EXT_DIR) are not part
of this repository and are not loaded.

stdin:  {"own_gate": {name: address to ask}, "bodies": {name: form or json}, "private": [paths]}
stdout: one line starting with PROBE, the rest is the app's own log
"""
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
STUB = b'reached-by-a-stranger:'


def _move_runtime(tmp):
    import services.paths as paths
    runtime = paths.RUNTIME_DIR
    for name, value in list(vars(paths).items()):
        if name.isupper() and isinstance(value, (str, Path)):
            path = Path(value)
            if path == runtime or runtime in path.parents:
                moved = tmp / path.relative_to(runtime)
                setattr(paths, name, str(moved) if isinstance(value, str) else moved)
    shutil.copytree(ROOT / 'plugins', tmp / 'plugins', ignore=shutil.ignore_patterns('__pycache__'))
    paths.PLUGIN_DIR = tmp / 'plugins'
    for folder in ('uploads', 'canvas-pages', 'music', 'generated_music', 'faces', 'profiles', 'db'):
        (tmp / folder).mkdir(exist_ok=True)
    os.environ['BIZ_DB_DIR'] = str(tmp / 'db')    # the form and review-link stores


def _fill(rule):
    """An address that this rule matches."""
    def value(match):
        kind = (match.group(1) or '').split('(')[0]
        if kind == 'any':
            return match.group(1)[4:].split(',')[0].strip(' \'")')
        return {'int': '1', 'float': '1.0'}.get(kind, 'x')
    return re.sub(r'<(?:([^<>:]+(?:\([^)]*\))?):)?[^<>]+>', value, rule)


def _ask_everything(app, rules):
    """(reached, unasked): which rules let a stranger through to their handler. The handlers are not run."""
    from flask import request

    def stub(**_):
        return STUB + request.url_rule.rule.encode()

    real = dict(app.view_functions)
    for endpoint in real:
        app.view_functions[endpoint] = stub
    client = app.test_client(use_cookies=False)
    reached, unasked = [], []
    for rule in rules:
        for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
            answer = client.open(_fill(rule.rule), method=method)
            if answer.data.startswith(STUB):
                matched = answer.data[len(STUB):].decode()
                reached.append([method, matched])
                if matched != rule.rule:
                    unasked.append([method, rule.rule, 'answered by ' + matched])
            elif answer.status_code not in (301, 302, 308, 400, 401, 403, 503):
                unasked.append([method, rule.rule, answer.status_code])
    app.view_functions.update(real)
    return reached, unasked


def main(tmp):
    spec = json.load(sys.stdin)
    _move_runtime(tmp)
    import server
    import services.vault as vault
    from services.paths import PLUGIN_DIR
    app = server.app
    for limiter in app.extensions.get('limiter', ()):
        limiter.enabled = False

    exchanged = []
    vault.exchange_oauth_code = lambda *a, **kw: exchanged.append(a) or {'ok': False}

    reached, unasked = _ask_everything(app, list(app.url_map.iter_rules()))

    # load_plugins names each module it imports plugin_<id>_<variable>; one it could not import is absent
    loaded = {bp.import_name for bp in app.blueprints.values()}
    missing_plugins = []
    for manifest in sorted(PLUGIN_DIR.glob('*/plugin.json')):
        data = json.loads(manifest.read_text())
        for entry in data.get('routes', []):
            name = f"plugin_{data.get('id', manifest.parent.name)}_{entry.get('blueprint')}"
            # a module the manifest names but that does not exist has no routes anywhere
            if name not in loaded and (manifest.parent / str(entry.get('module'))).is_file():
                missing_plugins.append(f"{manifest.parent.name}/{entry.get('module')}")

    client = app.test_client(use_cookies=False)
    adapter = app.url_map.bind('localhost')

    def ask(path, method='GET', **body):
        try:
            rule = adapter.match(path.split('?')[0], method, return_rule=True)[0].rule
        except Exception as exc:  # noqa: BLE001 -- reported as "no rule"
            rule = f'no rule ({type(exc).__name__})'
        answer = client.open(path, method=method, **body)
        return {'rule': rule, 'status': answer.status_code, 'location': answer.headers.get('Location'),
                'title': (re.search(rb'<title>([^<]*)</title>', answer.data) or [b'', b''])[1].decode()}

    own = {name: ask(path, name.split()[0] if ' ' in name else 'GET', **spec['bodies'].get(name, {}))
           for name, path in spec['own_gate'].items()}
    private = {path: ask(path) for path in spec['private']}

    # the check of the check: routes added in every way the source reader could not see
    from flask import Blueprint

    def made_up():
        return 'x'

    app._got_first_request = False
    part = 'whispers'
    bp = Blueprint('made_up', __name__)
    bp.add_url_rule(f'/{part}', 'by_add_url_rule', made_up, methods=['GET'])
    bp.add_url_rule('/' + part + '/<name>', 'variable', lambda name: name)
    app.register_blueprint(bp, url_prefix='/api/tts')
    app.add_url_rule(rule=f'/api/music/{part}', endpoint='by_keyword', view_func=made_up)
    new = [r for r in app.url_map.iter_rules() if part in r.rule]
    noticed, _ = _ask_everything(app, new)

    print('PROBE' + json.dumps({
        'reached': reached, 'unasked': unasked, 'missing_plugins': missing_plugins, 'own': own,
        'private': private, 'exchanged': len(exchanged), 'made_up': noticed,
        'rules': len(list(app.url_map.iter_rules())),
    }), flush=True)


if __name__ == '__main__':
    main(Path(sys.argv[1]))
    os._exit(0)     # the app starts threads that are not ours to wait for

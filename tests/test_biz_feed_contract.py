"""Control C1 (feed app design section 9, S13): one card contract for both feed backends.

tests/fixtures/feed_contract/card-contract.json is the contract. This file proves, for the business backend:
  * every card the real /api/biz/v1/feed serves (every view, after actions) meets it;
  * the action semantics it lists (favorite, unfavorite, archive, unarchive, a repeated idempotency key) hold;
  * the two sample answers the renderer test draws (tests/js/jb-feed.test.js) meet it, so the renderer is
    tested on contract-valid input from BOTH backends: biz-feed.sample.json (a real answer of this backend,
    synthetic businesses) and mesh-items.sample.json (the host operator feed's shape, neutral text).
The host side validates its own real output against the same file (operator-repo scripts/feed/tests/contract_check.py).
The validator is fired once on known-bad cards first, so a validator that accepts anything cannot pass here.
"""
import copy
import json
from pathlib import Path

import pytest

from tests.test_biz_feed import B, _act, _feed, _seed, cid, clerk, platform, world  # noqa: F401 (fixtures)

HERE = Path(__file__).resolve().parent / 'fixtures' / 'feed_contract'
CONTRACT = json.loads((HERE / 'card-contract.json').read_text())
_TYPES = {'string': str, 'boolean': bool, 'integer': int, 'array': list, 'object': dict, 'null': type(None)}


def _check(value, spec, where, out):
    import re
    types = spec.get('type')
    if types is not None:
        types = [types] if isinstance(types, str) else types
        ok = any(isinstance(value, _TYPES[t]) and not (t == 'integer' and isinstance(value, bool)) for t in types)
        if not ok:
            out.append(f'{where}: type {type(value).__name__} not in {types}')
            return
    if value is None:
        return
    if 'enum' in spec and value not in spec['enum']:
        out.append(f'{where}: {value!r} not in enum')
    if 'pattern' in spec and isinstance(value, str) and not re.search(spec['pattern'], value):
        out.append(f'{where}: {value!r} does not match {spec["pattern"]}')
    if 'max_length' in spec and isinstance(value, str) and len(value) > spec['max_length']:
        out.append(f'{where}: longer than {spec["max_length"]}')
    if isinstance(value, dict) and 'keys' in spec:
        for k, sub in spec['keys'].items():
            if k not in value:
                out.append(f'{where}.{k}: missing')
            else:
                _check(value[k], sub, f'{where}.{k}', out)
    if isinstance(value, list) and 'items' in spec:
        for i, v in enumerate(value):
            _check(v, spec['items'], f'{where}[{i}]', out)


def violations(card: dict) -> list:
    out = []
    if not isinstance(card, dict):
        return ['card: not an object']
    for k, spec in CONTRACT['card'].items():
        if k not in card:
            out.append(f'{k}: missing')
        else:
            _check(card[k], spec, k, out)
    out += [f'{k}: private key served' for k in card if k.startswith('_')]
    return out


BAD_CARDS = {
    'missing key': lambda c: c.pop('mine'),
    'bad id': lambda c: c.update(id='card-1'),
    'unknown kind': lambda c: c.update(kind='banner'),
    'needs_you not a bool': lambda c: c.update(needs_you='yes'),
    'unknown verb': lambda c: c.update(verbs=c['verbs'] + ['delete']),
    'private key leaked': lambda c: c.update(_item='m1'),
    'mine without archived_at': lambda c: c['mine'].pop('archived_at'),
    'off-site media url': lambda c: c.update(media=[{'type': 'image', 'url': 'https://evil.example/x.png'}]),
    'update without text': lambda c: c.update(updates=[{'id': 'u', 'at': None, 'by': 'you', 'kind': 'update',
                                                         'full': True}]),
    'title too long': lambda c: c.update(title='x' * 91),
}


def _sample(name):
    raw = json.loads((HERE / name).read_text())
    return raw.get('cards') or raw.get('items')


def test_the_validator_rejects_every_known_bad_card():
    """Negative control first: each planted defect is caught, and the unbroken card passes."""
    good = _sample('biz-feed.sample.json')[0]
    assert violations(good) == []
    for name, breaker in BAD_CARDS.items():
        c = copy.deepcopy(good)
        breaker(c)
        assert violations(c), f'the validator accepted a card with: {name}'


@pytest.mark.parametrize('name', ['biz-feed.sample.json', 'mesh-items.sample.json'])
def test_both_backends_samples_meet_the_contract(name):
    cards = _sample(name)
    assert cards, name
    for c in cards:
        assert violations(c) == [], (name, c.get('id'), violations(c))


def test_the_real_business_feed_meets_the_contract_in_every_view(world):
    a = world['a']
    _seed(a, 'CONTRACT')
    page = cid('canvas', 'tenant-a-quote-tool')
    course = cid('course', f'tenant-a/m1.gbp.claim')
    assert _act(a, page, 'favorite', if_match=0).status_code == 200
    assert _act(a, page, 'archive', if_match=1).status_code == 200
    assert _act(a, course, 'approve', if_match=0).status_code == 200
    seen = 0
    for view in ('needs', 'recent', 'favorites', 'done', 'all'):
        f = _feed(a, view)
        for c in f['cards']:
            seen += 1
            assert violations(c) == [], (view, c['id'], violations(c))
            assert c['tenant'] is None
            assert isinstance(c.get('state_version'), int)          # the business backend's If-Match handle
        one = a.owner('GET', f'{B}/feed/{f["cards"][0]["id"]}').get_json() if f['cards'] else None
        if one:
            assert violations(one) == []
    assert seen >= 8


def test_the_business_backend_keeps_the_contracts_action_semantics(world):
    a = world['a']
    card = cid('canvas', 'tenant-a-quote-tool')
    version = 0
    for verb in ('favorite', 'unfavorite', 'archive', 'unarchive'):
        want = CONTRACT['actions'][verb]
        r = _act(a, card, verb, if_match=version)
        assert r.status_code == 200, (verb, r.get_json())
        version = r.get_json()['state_version']
        mine = r.get_json()['card']['mine']
        for k, v in want['mine'].items():
            if v == 'set':
                assert mine[k], (verb, k)
            else:
                assert mine[k] == v, (verb, k, mine[k])
        for view in want.get('in_views', []):
            assert card in {c['id'] for c in _feed(a, view)['cards']}, (verb, view)
        for view in want.get('not_in_views', []):
            assert card not in {c['id'] for c in _feed(a, view)['cards']}, (verb, view)
    # the same idempotency key twice: one write, the second answer is a replay
    first = _act(a, card, 'read', if_match=version, idem='contract-same-key-1')
    again = _act(a, card, 'read', if_match=version, idem='contract-same-key-1')
    assert first.get_json()['replayed'] is False and again.get_json()['replayed'] is True
    assert again.get_json()['state_version'] == first.get_json()['state_version']
    # approve where the card does not offer it: refused, nothing sent
    r = _act(a, card, 'approve', if_match=first.get_json()['state_version'])
    assert r.status_code == 409 and r.get_json()['code'] == 'not_approvable'


def test_the_renderer_is_served_from_the_image(world):
    """Step 3: /jb/v1/feed.js comes from the image (never a tenant folder), fresh on every load."""
    a = world['a']
    r = a.owner('GET', '/jb/v1/feed.js')
    assert r.status_code == 200 and r.mimetype == 'application/javascript'
    src = r.get_data(as_text=True)
    assert "contract: 'v1'" in src and 'data-jb-feed' in src
    assert 'no-cache' in r.headers.get('Cache-Control', '')
    assert a.call('GET', '/jb/v1/feed.html').status_code == 404       # only the listed files are served


def test_the_renderer_suite_runs_in_ci():
    """tests/js/jb-feed.test.js: the renderer half of C1 (both backends' samples, If-Match, same idem on retry,
    409 reload, escaping, unreadable sources said, no browser storage). Skips visibly only without node."""
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    proc = subprocess.run([node, str(Path(__file__).resolve().parent / 'js' / 'jb-feed.test.js')],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr

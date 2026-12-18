"""The post feed: one component (/jb/v1/social-approvals.js) on one set of server records (/api/biz/v1/soc),
mounted twice: the page seeded onto every business's desktop (default-pages/post-feed.html) and the Hub's
Social Media > Approvals view.

What is proved here, against the REAL backend (two synthetic businesses, tests/test_biz_soc_pack.py's world):
  * the component is served from the image (/jb/v1/social-approvals.js);
  * the page ships, is re-seedable (version stamp where server.py reads it), mounts the component, keeps
    nothing in the browser, and carries the Hub's design tokens character for character;
  * the lists the backend serves an owner and a team login draw in the component with exactly the buttons the
    backend allows each of them (tests/js/jb-soc.test.js, fed the live lists);
  * the requests the component sends are accepted by the backend as sent (approve with the version; ask for a
    change with kind + notes + version; a note; send for approval), and what one mount does the other reads;
  * the composer's new post and the "set a date" form are taken by the backend as sent, and the calendar and
    integrations answers have the shape the calendar draws (a scheduler that is not connected is said so);
  * the committed sample the JS tests draw has the same card shape the backend serves today;
  * the vendored Hub mounts the same component on Social Media > Approvals and > Calendar & Queue (one feed,
    one calendar, no second copy).
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_biz_feed import B, clerk, platform  # noqa: F401
from tests.test_biz_soc_pack import S, SRC, world  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / 'default-pages' / 'post-feed.html'
COMPONENT = ROOT / 'jb' / 'v1' / 'social-approvals.js'
HUB = ROOT / 'hub'
SAMPLE = ROOT / 'tests' / 'fixtures' / 'soc_feed' / 'owner-list.sample.json'
STORAGE_RE = re.compile(r'localStorage|sessionStorage|indexedDB|document\.cookie', re.I)
EMOJI_RE = re.compile('[\U0001F000-\U0001FAFF\u2600-\u27BF]')


def _text(p):
    return p.read_text(encoding='utf-8')


# ── a synthetic business's posts, made through the real routes ─────────────────────────────────
def _post(c, who, title, **kw):
    body = {'title': title, 'send': True, 'platforms': ['facebook']}
    if who == 'agent':
        body['source'] = SRC
    body.update(kw)
    r = getattr(c, who)('POST', f'{S}/posts', json=body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def build_posts(c):
    """Six posts across the stages a person works: two waiting, one approved, one with a change asked, one
    draft, one waiting with a date. Returns them by a short name."""
    out = {}
    out['attic'] = _post(
        c, 'agent', 'Winter attic special',
        caption='Cold rooms upstairs? A well insulated attic keeps the heat where you paid for it.\n\n'
                'Book a free attic check this month and we will show you where the heat is getting out.',
        hashtags=['#HomeComfort', '#AtticInsulation'],
        per_platform={
            'instagram': {'raw_text': 'Cold rooms upstairs?\n\nThe heat you pay for is leaving through the attic. '
                                      'A free attic check shows you exactly where.\n\nWhat room in your house is '
                                      'the coldest?', 'hashtags': ['#HomeComfort', '#AtticInsulation', '#WinterReady']},
            'google_business': {'raw_text': 'Free attic check this month. We show you where the heat gets out and '
                                            'what it costs to fix. Call (555) 010-0142.'}},
        media=[{'url': '/uploads/postfeed-sample/attic.jpg', 'kind': 'image', 'alt': 'A freshly insulated attic'}],
        post_by='2099-12-20T17:00:00Z', approve_by='2099-12-15T17:00:00Z', occasion='Winter special',
        note='The photo is from the Maple Street job. Tell us if you would rather not show it.')
    out['crew'] = _post(
        c, 'agent', 'Meet the crew: 12 years on the job',
        caption='Twelve years, a few thousand attics, and still the first truck out every morning.\n\n'
                'Say hello if you see us in your neighborhood.',
        media=[{'url': '/uploads/postfeed-sample/crew.jpg', 'kind': 'image', 'alt': 'The crew beside the truck'},
               {'url': '/uploads/postfeed-sample/truck.jpg', 'kind': 'image', 'alt': 'The work truck'}])
    out['crawl'] = _post(
        c, 'agent', 'Before and after: a dry crawl space',
        caption='Damp, musty and cold on Monday. Sealed, dry and warm by Wednesday.',
        hashtags=['#CrawlSpace'],
        media=[{'url': '/uploads/postfeed-sample/crawl.jpg', 'kind': 'image', 'alt': 'A sealed crawl space'}])
    out['hours'] = _post(
        c, 'agent', 'Holiday hours',
        caption='We are closed December 24 to 26 and back on the 27th. Happy holidays from all of us.',
        media=[{'url': '/uploads/postfeed-sample/holiday.jpg', 'kind': 'image', 'alt': 'A holiday greeting'}])
    out['spring'] = _post(
        c, 'team', 'Spring tune-up reminder', send=False,
        caption='Spring is the easy time to fix what winter showed you. Booking opens in March.')
    out['thanks'] = _post(
        c, 'agent', 'New year thank-you',
        caption='To every family that let us into their home this year: thank you.',
        media=[{'url': '/uploads/postfeed-sample/thanks.jpg', 'kind': 'image', 'alt': 'A thank-you card'}],
        scheduled_at='2099-12-31T15:00:00Z', tz='America/New_York')
    r = c.owner('POST', f'{S}/posts/{out["crawl"]["id"]}/approve', json={'version': 1})
    assert r.status_code == 200, r.get_json()
    r = c.owner('POST', f'{S}/posts/{out["hours"]["id"]}/request-changes',
                json={'version': 1, 'kind': 'change_text', 'notes': 'We are also closed on the 31st. Please add it.'})
    assert r.status_code == 200, r.get_json()
    return out


def _list(c, who):
    r = getattr(c, who)('GET', f'{S}/posts?view=all')
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _node():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    return node


# ── the component and the page ship in the image ───────────────────────────────────────────────
def test_the_component_is_served_from_the_image(world):  # noqa: F811
    a = world['a']
    r = a.call('GET', '/jb/v1/social-approvals.js')
    assert r.status_code == 200, r.status_code
    assert 'javascript' in r.headers['Content-Type']
    assert b'jbSoc' in r.data
    assert 'no-cache' in r.headers.get('Cache-Control', '')
    assert a.call('GET', '/jb/v1/social-approvals.css').status_code == 404        # only listed files are served


def test_the_page_ships_and_is_reseeded_on_existing_installs():
    from tests.test_default_page_version_stamps import seeder_version
    html = _text(PAGE)
    assert seeder_version(html), 'no openvoiceui-version stamp in the first 5 lines: existing installs never get updates'
    assert 'data-jb-soc' in html and 'data-variant="page"' in html
    assert '<script src="/jb/v1/social-approvals.js"></script>' in html
    assert 'name="viewport" content="width=device-width, initial-scale=1' in html
    assert '/hub/#/social/approvals' in html, 'the page links to the same feed in the Hub'
    assert not re.search(r'<link[^>]+rel="stylesheet"[^>]+href="/', html), 'a canvas page cannot link a same-origin stylesheet (CSP)'


def test_nothing_is_kept_in_the_browser():
    for p in (PAGE, COMPONENT):
        code = re.sub(r'/\*.*?\*/|<!--.*?-->', '', _text(p), flags=re.S)
        assert not STORAGE_RE.search(code), f'{p.name} touches browser storage'


def test_no_emoji_and_no_purple():
    for p in (PAGE, COMPONENT):
        text = _text(p)
        assert not EMOJI_RE.search(text), f'{p.name} has an emoji'
        own = text.split('/* JAMDASH-TOKENS-BEGIN */')[0] + text.split('/* JAMDASH-TOKENS-END */')[-1]
        assert not re.search(r'purple|violet|indigo|fuchsia|magenta', own, re.I), p.name
        assert not re.search(r'#[0-9a-fA-F]{3,8}\b', re.sub(r'<meta[^>]+>', '', own) if p is PAGE else
                             own.split('var CSS = [')[1].split("].join('')")[0]), f'{p.name} defines a colour of its own'


def test_the_page_carries_the_hubs_design_tokens_character_for_character():
    html = _text(PAGE)
    block = html.split('/* JAMDASH-TOKENS-BEGIN */\n')[1].split('\n/* JAMDASH-TOKENS-END */')[0]
    hub = _text(HUB / 'assets' / 'css' / 'jamdash.css').split('\n', 1)[1].strip('\n')     # minus the stamp line
    assert block == hub, 'default-pages/post-feed.html tokens differ from hub/assets/css/jamdash.css: copy the file again'
    assert '--accent:#006fd6' in block and '--sand-light' in block


# ── the real backend's answers draw, with the right buttons for each person ────────────────────
def test_the_real_backends_lists_draw_with_each_persons_buttons(world, tmp_path):  # noqa: F811
    a = world['a']
    build_posts(a)
    owner, team = _list(a, 'owner'), _list(a, 'team')
    assert owner['you']['role'] == 'owner' and team['you']['role'] == 'team'
    assert owner['counts']['needs_me'] == 3 and owner['counts']['approved'] == 1 and owner['counts']['changes'] == 1
    assert team['counts']['needs_me'] == 0 and team['counts']['waiting'] == 3
    (tmp_path / 'owner.json').write_text(json.dumps(owner))
    (tmp_path / 'team.json').write_text(json.dumps(team))
    env = dict(os.environ, JBSOC_LIVE_OWNER=str(tmp_path / 'owner.json'), JBSOC_LIVE_TEAM=str(tmp_path / 'team.json'))
    r = subprocess.run([_node(), str(ROOT / 'tests' / 'js' / 'jb-soc.test.js')], capture_output=True, text=True,
                       env=env, timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert 'PASS LIVE (owner)' in r.stdout and 'PASS LIVE (team)' in r.stdout
    assert 'FAIL' not in r.stdout


def test_the_requests_the_component_sends_are_what_the_backend_takes(world):  # noqa: F811
    """Body for body what socBackend() sends (jb/v1/social-approvals.js); the JS tests pin those bodies."""
    a, b = world['a'], world['b']
    posts = build_posts(a)
    src = _text(COMPONENT)
    for needle in ("'/approve', { version: version }", "'/send', {}", "'/request-changes', { version: version, kind: kind, notes: notes }",
                   "'/comment', { text: text }", "'/posts?view=all'"):
        assert needle in src, needle
    pid = posts['attic']['id']
    r = a.owner('POST', f'{S}/posts/{pid}/comment', json={'text': 'Love the photo.'})
    assert r.status_code in (200, 201), r.get_json()
    r = a.owner('POST', f'{S}/posts/{pid}/approve', json={'version': 1})
    assert r.status_code == 200 and r.get_json()['state'] == 'approved', r.get_json()
    # the other mount (any other session of this business) reads the same record: in step, no second copy
    seen = {p['id']: p for p in _list(a, 'team')['posts']}
    assert seen[pid]['state'] == 'approved'
    detail = a.team('GET', f'{S}/posts/{pid}').get_json()
    assert [c['text'] for c in detail['comments']] == ['Love the photo.']
    # a stale tap is refused, so the component reloads instead of approving something unseen
    r = a.owner('POST', f'{S}/posts/{posts["crew"]["id"]}/approve', json={'version': 7})
    assert r.status_code == 409 and r.get_json()['code'] == 'stale_version'
    r = a.team('POST', f'{S}/posts/{posts["spring"]["id"]}/send', json={})
    assert r.status_code == 200 and r.get_json()['state'] == 'awaiting_approval', r.get_json()
    r = a.team('POST', f'{S}/posts/{posts["crew"]["id"]}/request-changes',
               json={'version': 1, 'kind': 'change_image', 'notes': 'Use the photo with the whole crew.'})
    assert r.status_code == 200 and r.get_json()['state'] == 'changes_requested', r.get_json()
    # another business never sees any of it
    assert _list(b, 'owner')['posts'] == []


def test_the_composer_and_the_calendar_speak_the_backends_contract(world):  # noqa: F811
    """Body for body what create() / schedule() / calendar() send in jb/v1/social-approvals.js."""
    a, b = world['a'], world['b']
    src = _text(COMPONENT)
    for needle in ("call('POST', '/posts', body)", "'/schedule', b)", "var b = { scheduled_at: iso };",
                   "'/calendar?from=' + enc(from) + '&to=' + enc(to)", "call('GET', '/integrations')",
                   "var body = { title: title, caption: String(fields.caption || '').trim(), platforms: fields.platforms, send: !!send };",
                   "body.media = [{ url: C.media.url, kind: C.media.kind }]"):
        assert needle in src, needle
    # a team login plans a Facebook post for a day and sends it to the owner
    r = a.team('POST', f'{S}/posts', json={
        'title': 'Spring tune-up', 'caption': 'Book early.', 'platforms': ['facebook'], 'send': True,
        'media': [{'url': '/uploads/postfeed-sample/spring.jpg', 'kind': 'image'}],
        'scheduled_at': '2099-03-02T14:30:00Z', 'tz': 'America/New_York'})
    assert r.status_code == 201, r.get_json()
    post = r.get_json()
    assert post['state'] == 'awaiting_approval' and post['content']['platforms'] == ['facebook']
    assert post['scheduled_at'].startswith('2099-03-02T14:30') and post['view'] == 'waiting'
    assert a.owner('GET', f'{S}/posts/{post["id"]}').get_json()['you']['can_approve'] is True   # it reaches the owner's feed
    # a draft with no day
    r = a.team('POST', f'{S}/posts', json={'title': 'Idea', 'caption': '', 'platforms': ['facebook'], 'send': False})
    assert r.status_code == 201 and r.get_json()['state'] == 'draft', r.get_json()
    # a platform the business has not switched on is refused in plain words (the composer never offers it)
    r = a.team('POST', f'{S}/posts', json={'title': 'X', 'caption': '', 'platforms': ['linkedin'], 'send': False})
    assert r.status_code == 422 and r.get_json().get('error'), r.get_json()
    # the calendar holds it on its day, with the fields the grid reads
    cal = a.team('GET', f'{S}/calendar?from=2099-03-01&to=2099-03-31').get_json()
    assert set(cal) >= {'from', 'to', 'days', 'postiz_items'}
    item = cal['days']['2099-03-02'][0]
    assert set(item) >= {'id', 'title', 'state', 'scheduled_at', 'platforms'} and item['id'] == post['id']
    assert cal['postiz_items']['state'] == 'not_connected', 'no scheduler is wired in this world: it must say so'
    assert not cal['postiz_items'].get('items'), 'nothing is made up for a scheduler that is not connected'
    # moving the day: same post, no new approval needed
    r = a.team('POST', f'{S}/posts/{post["id"]}/schedule', json={'scheduled_at': '2099-03-05T15:00:00Z', 'tz': 'America/New_York'})
    assert r.status_code == 200 and r.get_json()['scheduled_at'].startswith('2099-03-05T15:00'), r.get_json()
    assert r.get_json()['state'] == 'awaiting_approval'
    cal = a.owner('GET', f'{S}/calendar?from=2099-03-01&to=2099-03-31').get_json()
    assert list(cal['days']) == ['2099-03-05']
    # accounts: the shape the connection strip reads; nothing connected here, and it says so
    integ = a.team('GET', f'{S}/integrations').get_json()
    assert isinstance(integ.get('accounts'), list) and integ.get('connected') is False, integ
    # another business sees none of it
    assert b.owner('GET', f'{S}/calendar?from=2099-03-01&to=2099-03-31').get_json()['days'] == {}


def test_the_committed_sample_has_the_card_shape_the_backend_serves(world):  # noqa: F811
    a = world['a']
    build_posts(a)
    live = _list(a, 'owner')
    if os.environ.get('JBSOC_WRITE_SAMPLE') == '1':          # regenerate: JBSOC_WRITE_SAMPLE=1 pytest tests/test_post_feed.py
        SAMPLE.parent.mkdir(parents=True, exist_ok=True)
        SAMPLE.write_text(json.dumps(live, indent=1, sort_keys=True) + '\n')
    sample = json.loads(_text(SAMPLE))
    assert set(sample) == set(live)
    assert set(sample['counts']) == set(live['counts'])
    assert [p['title'] for p in sample['posts']] and {p['title'] for p in sample['posts']} == {p['title'] for p in live['posts']}
    for s, l in zip(sorted(sample['posts'], key=lambda p: p['title']), sorted(live['posts'], key=lambda p: p['title'])):
        assert set(s) == set(l), s['title']
        assert set(s['content']) == set(l['content']) and set(s['you']) == set(l['you'])
        assert (s['state'], s['view'], s['you']['can_approve']) == (l['state'], l['view'], l['you']['can_approve'])
    blob = json.dumps(sample)
    assert not re.search(r'jam-bot\.com|/mnt/' + 'clients', blob), 'the sample is synthetic: no deployment names or paths'


def test_the_component_passes_its_own_js_tests():
    r = subprocess.run([_node(), str(ROOT / 'tests' / 'js' / 'jb-soc.test.js')], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


# ── the Hub mounts the same component (no second copy of the feed or the calendar) ──────────────
def test_the_hub_mounts_the_same_component_for_approvals_and_the_calendar():
    import hashlib
    social = _text(HUB / 'assets' / 'js' / 'views' / 'social.js')
    mount = _text(HUB / 'assets' / 'js' / 'jb-mount.js')
    app = _text(HUB / 'assets' / 'js' / 'app.js')
    assert 'data-jb-soc data-variant="hub" data-mode="${mode}"' in social, 'the Hub views do not leave the mount point'
    assert "socMount('calendar'" in social and "socMount('feed'" in social
    assert "src: '/jb/v1/social-approvals.js'" in mount, 'the Hub does not load the shared component'
    assert 'hydrateJbMounts(viewEl' in app, 'the Hub router never mounts it'
    assert not STORAGE_RE.search(re.sub(r'/\*.*?\*/', '', mount, flags=re.S))
    pin = json.loads(_text(HUB / 'VENDORED.json'))
    for rel in ('assets/js/views/social.js', 'assets/js/app.js', 'assets/js/jb-mount.js'):
        assert pin['sha256'][rel] == hashlib.sha256((HUB / rel).read_bytes()).hexdigest(), f'{rel} differs from the vendored pin'


# ── Facebook only for now: ONE list of allowed platforms, enforced by the server, not just the page ──────────
def test_facebook_only_the_server_refuses_any_other_platform(world, monkeypatch):  # noqa: F811
    a = world['a']
    monkeypatch.delenv('SOC_CALENDAR_PLATFORMS', raising=False)
    ok = a.team('POST', f'{S}/posts', json={'title': 'Facebook post', 'caption': 'Hi', 'platforms': ['facebook'], 'send': False})
    assert ok.status_code == 201 and ok.get_json()['content']['platforms'] == ['facebook'], ok.get_json()
    for bad in (['instagram'], ['facebook', 'instagram'], ['google_business'], ['linkedin']):
        r = a.team('POST', f'{S}/posts', json={'title': 'No', 'caption': 'x', 'platforms': bad, 'send': False})
        assert r.status_code == 422 and r.get_json()['code'] == 'platform_not_allowed', (bad, r.get_json())
        assert r.get_json()['allowed'] == ['facebook']
    # a post that names nothing defaults to Facebook, and the settings the composer reads say the same
    d = a.team('POST', f'{S}/posts', json={'title': 'Default', 'caption': 'x', 'send': False})
    assert d.status_code == 201 and d.get_json()['content']['platforms'] == ['facebook']
    lst = a.owner('GET', f'{S}/posts?view=all').get_json()['settings']
    assert lst['allowed_platforms'] == ['facebook'] and lst['platforms_enabled'] == ['facebook']
    # the owner cannot switch another one on either
    r = a.owner('PUT', f'{S}/settings', json={'platforms_enabled': ['facebook', 'instagram'], 'record_version': 0})
    assert r.status_code == 422 and r.get_json()['code'] == 'bad_platforms', r.get_json()
    # widening is ONE setting (the same one the Postiz calendar filter reads)
    monkeypatch.setenv('SOC_CALENDAR_PLATFORMS', 'facebook,instagram')
    r = a.team('POST', f'{S}/posts', json={'title': 'Wide', 'caption': 'x', 'platforms': ['instagram'], 'send': False})
    assert r.status_code == 201, r.get_json()
    assert a.owner('GET', f'{S}/posts?view=all').get_json()['settings']['allowed_platforms'] == ['facebook', 'instagram']


def test_the_composer_follows_the_servers_allowed_list_and_the_tab_row_wraps():
    src = _text(COMPONENT)
    assert 'settings.allowed_platforms' in src, 'the composer reads the server list, not its own'
    bar = re.search(r"'\.jbs-filterbar\{([^}]*)\}'", src).group(1)
    assert 'flex-wrap:wrap' in bar and 'overflow-x:auto' not in bar, 'the stage tabs wrap; they are never clipped at the edge'
    chip = re.search(r"'\.jbs \.jbs-chip\{([^}]*)\}'", src).group(1)
    assert re.search(r'min-height:(4[4-9]|[5-9]\d)px', chip), 'tabs keep a 44px touch target'

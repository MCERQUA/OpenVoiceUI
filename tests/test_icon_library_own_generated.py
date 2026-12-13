"""Icon library page shows the signed-in owner's OWN generated icons, and only theirs.

The page calls login-gated /api/icons/generated (tenant-scoped server side) with the same
auth as the other canvas pages (cookie, then Clerk bearer retry). Tenant isolation is proven
against the real route with a planted foreign tenant dir, plus a negative control that makes
the leak detector fire on known-bad input.
"""
import re
from pathlib import Path

import pytest

from tests.test_icons_global_library_isolation import isolated_env  # noqa: F401  (fixture)
import routes.icons as icons_mod

PAGE = Path(__file__).resolve().parent.parent / 'default-pages' / 'icon-library.html'
VERSION_RE = re.compile(r'<!--\s*openvoiceui-version:\s*(\S+)\s*-->')
FOREIGN = 'tenant-a-biz-secret-logo'


def _page():
    return PAGE.read_text(encoding='utf-8')


def _leaks_foreign(body_text):
    return FOREIGN in body_text or 'tenant-a-biz' in body_text or 'TENANT_A_CONFIDENTIAL' in body_text


def test_page_has_version_stamp_in_first_5_lines():
    head = _page().splitlines()[:5]
    assert any(VERSION_RE.search(l) for l in head), 'no openvoiceui-version stamp: tenant copies never re-seed'


def test_page_fetches_own_generated_icons_with_shared_auth_and_no_browser_storage():
    s = _page()
    assert "authedFetch('/api/icons/generated')" in s
    assert 'Clerk.session.getToken()' in s            # same Clerk bearer retry as other pages
    assert "credentials: 'same-origin'" in s          # __session cookie
    for banned in ('localStorage', 'sessionStorage', 'indexedDB'):
        assert banned not in s, banned
    # generated list is only ever fetched from this origin, relative path
    assert not re.search(r'https?://[^"\']*icons/generated', s)


def test_page_stamp_check_fires_on_known_bad_input():
    bad = '<!DOCTYPE html>\n<html>\n<head>\n<meta>\n<title>x</title>\n<!-- openvoiceui-version: 1 -->\n'
    assert not any(VERSION_RE.search(l) for l in bad.splitlines()[:5])


def test_generated_list_is_scoped_to_own_tenant_and_leak_detector_works(isolated_env, monkeypatch):
    c = isolated_env['client']
    h = {'X-Agent-Key': isolated_env['agent_key']}
    # unauthenticated: nothing
    assert c.get('/api/icons/generated').status_code == 401
    # authenticated: own icon yes, foreign tenant never
    r = c.get('/api/icons/generated', headers=h)
    assert r.status_code == 200
    text = r.get_data(as_text=True)
    assert 'my-private-quote-badge' in text
    assert not _leaks_foreign(text)

    # NEGATIVE CONTROL: point the scope at the shared clients root (the pre-#725 bug shape).
    # The same detector must now fire, proving the check can fail.
    bad_gen = isolated_env['tenant_a_png'].parent
    monkeypatch.setattr(icons_mod, 'GENERATED_DIR', bad_gen)
    bad = c.get('/api/icons/generated', headers=h).get_data(as_text=True)
    assert _leaks_foreign(bad), 'leak detector did not fire on known-bad scope'

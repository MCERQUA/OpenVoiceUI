"""Suno result-download SSRF guard: redirects re-validated per hop, IPv6 transition
addresses refused. No real network or DNS: socket.getaddrinfo and requests.get are faked."""
import socket
from unittest.mock import patch

import pytest

import routes.suno as suno

DNS = {
    'cdn.example.com': '93.184.216.34',
    'evil.example.com': '93.184.216.35',
    'loop.example.com': '127.0.0.1',
    'meta.example.com': '169.254.169.254',
    'mapped.example.com': '::ffff:127.0.0.1',
    'sixtofour.example.com': '2002:7f00:1::1',
    'teredo.example.com': '2001:0:4136:e378:8000:63bf:3fff:fdd2',
    'compat.example.com': '::127.0.0.1',
    'sitelocal.example.com': 'fec0::1',
    'v6public.example.com': '2606:4700:4700::1111',
}


def fake_getaddrinfo(host, port, *a, **k):
    if host not in DNS:
        raise socket.gaierror('nx')
    addr = DNS[host]
    fam = socket.AF_INET6 if ':' in addr else socket.AF_INET
    return [(fam, socket.SOCK_STREAM, 6, '', (addr, port))]


class Resp:
    def __init__(self, status=200, headers=None, body=b'audio'):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.content = body

    def iter_content(self, chunk_size=8192):
        yield self._body

    def close(self):
        pass


class Net:
    """Fake requests.get that honours allow_redirects like the real library."""
    def __init__(self, routes):
        self.routes = routes
        self.fetched = []

    def get(self, url, timeout=None, stream=False, allow_redirects=True, **k):
        self.fetched.append(url)
        r = self.routes[url]
        if r.status_code in (301, 302, 303, 307, 308) and allow_redirects:
            return self.get(r.headers['Location'], timeout, stream, True)
        return r


@pytest.fixture(autouse=True)
def _dns():
    with patch.object(suno.socket, 'getaddrinfo', fake_getaddrinfo):
        yield


def _download(tmp_path, net, url, require_https=True):
    dest = tmp_path / 'out.mp3'
    with patch.object(suno.http_requests, 'get', net.get), \
            patch.object(suno, 'GENERATED_MUSIC_DIR', tmp_path):
        ok = suno._download_capped(url, dest, require_https=require_https)
    return ok, dest


def test_public_url_allowed(tmp_path):
    net = Net({'https://cdn.example.com/a.mp3': Resp(200, {'Content-Length': '5'})})
    ok, dest = _download(tmp_path, net, 'https://cdn.example.com/a.mp3')
    assert ok and dest.read_bytes() == b'audio'


def test_redirect_to_loopback_refused(tmp_path):
    net = Net({
        'https://cdn.example.com/a.mp3': Resp(302, {'Location': 'https://loop.example.com/secret'}),
        'https://loop.example.com/secret': Resp(200, {'Content-Length': '5'}, b'SECRET'),
    })
    ok, dest = _download(tmp_path, net, 'https://cdn.example.com/a.mp3')
    assert not ok and not dest.exists()
    assert 'https://loop.example.com/secret' not in net.fetched


def test_redirect_to_metadata_ip_literal_refused(tmp_path):
    net = Net({
        'https://cdn.example.com/a.mp3': Resp(301, {'Location': 'http://169.254.169.254/latest/'}),
        'http://169.254.169.254/latest/': Resp(200, {}, b'creds'),
    })
    ok, _ = _download(tmp_path, net, 'https://cdn.example.com/a.mp3', require_https=False)
    assert not ok and 'http://169.254.169.254/latest/' not in net.fetched


def test_redirect_downgrade_to_http_refused_when_https_required(tmp_path):
    net = Net({
        'https://cdn.example.com/a.mp3': Resp(302, {'Location': 'http://evil.example.com/a.mp3'}),
        'http://evil.example.com/a.mp3': Resp(200, {}, b'x'),
    })
    ok, _ = _download(tmp_path, net, 'https://cdn.example.com/a.mp3')
    assert not ok and 'http://evil.example.com/a.mp3' not in net.fetched


def test_public_redirect_followed_and_hop_cap(tmp_path):
    net = Net({
        'https://cdn.example.com/a.mp3': Resp(302, {'Location': '/b.mp3'}),
        'https://cdn.example.com/b.mp3': Resp(200, {'Content-Length': '5'}),
    })
    ok, _ = _download(tmp_path, net, 'https://cdn.example.com/a.mp3')
    assert ok
    loop = {f'https://cdn.example.com/{i}': Resp(302, {'Location': f'https://cdn.example.com/{i+1}'})
            for i in range(20)}
    net2 = Net(loop)
    ok2, _ = _download(tmp_path, net2, 'https://cdn.example.com/0')
    assert not ok2 and len(net2.fetched) <= 5


@pytest.mark.parametrize('host', ['mapped', 'sixtofour', 'teredo', 'compat', 'sitelocal', 'loop', 'meta'])
def test_non_public_addresses_refused(host):
    assert suno._is_safe_download_url(f'https://{host}.example.com/a.mp3') is False


@pytest.mark.parametrize('host', ['cdn', 'v6public'])
def test_public_addresses_allowed(host):
    assert suno._is_safe_download_url(f'https://{host}.example.com/a.mp3') is True


def test_unresolvable_and_bad_scheme_refused():
    assert suno._is_safe_download_url('https://nx.example.com/a') is False
    assert suno._is_safe_download_url('file:///etc/passwd') is False

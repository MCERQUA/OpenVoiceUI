"""
jambot-browse — server-side co-browsing service (issue #154, Phase 1).

A single shared headless-Chromium pool for the whole JamBot fleet. Each tenant
gets its own Playwright BrowserContext (cookie / storage isolation). The agent
drives a page via an HTTP action API and "sees" it via screenshots + a
simplified DOM extract; a CDP `Page.startScreencast` feed is relayed to any
connected WebSocket viewer so the human can watch every action live.

Why a separate container (not baked into OVU):
  - Chromium + libs is ~450MB; 26 OVU copies would be wasteful.
  - One process owns the browser pool → clean session accounting, one memory
    guard, one idle reaper. Mirrors the supertonic-tts shared-container pattern.
  - Lives on the jambot-shared docker network; OVU's routes/browse.py (Phase 2)
    is the only thing that talks to it, proxying to the user's canvas viewer.

Security posture (Phase 1):
  - Per-tenant auth on every endpoint except /health: with BROWSE_SERVICE_MASTER
    set, a tenant's key is HMAC-SHA256(master, tenant) and a request is accepted
    only with the key of the tenant it names, so one tenant's key cannot drive
    another tenant's session. With no master the service runs in the named
    "legacy-transition" state (open, or a single shared BROWSE_SERVICE_KEY),
    reported as such in /health and at startup and never as enforced. See
    "Auth" below.
  - SSRF guard: every navigation target is resolved and refused if it points at
    a private / loopback / link-local / cloud-metadata address. The agent must
    never be able to make the browser hit 169.254.169.254 or a sibling container.
  - Per-tenant context isolation; a hard cap on concurrent sessions; a system
    memory guard that refuses new sessions under pressure.

Endpoints (all require X-Browse-Key = the named tenant's key, except /health):
  POST /session/start       {tenant, url, [width,height], [proxy]}  → start/replace a session
  POST /session/action      {tenant, action, ...}                   → click/type/scroll/goto/back/forward/reload/wait
  GET  /session/screenshot?tenant=..&[full=1]                       → PNG bytes (agent vision)
  GET  /session/dom?tenant=..                                       → {url,title,text,links,inputs,buttons}
  GET  /session/status?tenant=..                                    → session metadata
  POST /session/stop        {tenant}                                → close + free
  WS   /session/stream?tenant=..                                    → live screencast frames (base64 JPEG) + events
  GET  /health                                                      → {ok, sessions, mem_percent}  (no auth)

The `proxy` param on /session/start is wired but optional — it is the seam the
IP-masking phase plugs a residential proxy into (see the phased doc). Phase 1
ships it as a pass-through to Playwright's per-context proxy so nothing has to
change in this file later.
"""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import time
import uuid
from urllib.parse import urlparse, urlsplit

import psutil
from aiohttp import WSMsgType, web
from playwright.async_api import async_playwright

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [browse] %(message)s",
)
logger = logging.getLogger("browse")

# ── Config (env-overridable) ────────────────────────────────────────────────
PORT = int(os.getenv("BROWSE_PORT", "8712"))
# Auth secrets (see "Auth" in the HTTP layer). Never logged, never returned.
SERVICE_KEY = os.getenv("BROWSE_SERVICE_KEY", "").strip()        # legacy: one key for all tenants
SERVICE_MASTER = os.getenv("BROWSE_SERVICE_MASTER", "").strip()  # per-tenant key derivation secret
AUTH_MODE = os.getenv("BROWSE_AUTH_MODE", "").strip().lower()    # "enforce" (default) | "log"
MAX_SESSIONS = int(os.getenv("BROWSE_MAX_SESSIONS", "6"))
IDLE_TIMEOUT_S = int(os.getenv("BROWSE_IDLE_TIMEOUT_S", "300"))   # 5 min
MEM_GUARD_PCT = float(os.getenv("BROWSE_MEM_GUARD_PCT", "85"))
DEFAULT_W = int(os.getenv("BROWSE_WIDTH", "1280"))
DEFAULT_H = int(os.getenv("BROWSE_HEIGHT", "800"))
NAV_TIMEOUT_MS = int(os.getenv("BROWSE_NAV_TIMEOUT_MS", "30000"))
SCREENCAST_QUALITY = int(os.getenv("BROWSE_SCREENCAST_QUALITY", "60"))
# We present as desktop Chrome on Windows rather than headless Chromium on
# Linux — that part is deliberate. What is NOT deliberate is the version drifting
# away from the browser actually doing the rendering: a UA claiming Chrome/131
# while Chromium 130 renders the page is a fingerprint MISMATCH, which is worse
# for bot detection than a truthful UA (it's exactly what detectors look for).
# That had already happened by 2026-07-24 (UA 131 vs real 130).
#
# So the major version is filled in from the LIVE browser at startup (see
# BrowserPool.startup) and this is only the template + fallback. An explicit
# BROWSE_USER_AGENT env override still wins and is left untouched.
_UA_TEMPLATE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
)
_UA_FALLBACK_MAJOR = "131"
USER_AGENT = os.getenv("BROWSE_USER_AGENT") or _UA_TEMPLATE.format(
    major=_UA_FALLBACK_MAJOR
)
_UA_PINNED = bool(os.getenv("BROWSE_USER_AGENT"))  # operator override — never rewrite

# ── IP masking / residential egress (#154 Phase 4) ───────────────────────────
# When BROWSE_PROXY_SERVER is set, every session egresses through it — the fix
# for the #1 server-side-browser blocker (datacenter IP → Cloudflare/retail
# captchas). Provider-agnostic: point it at DataImpulse / IPRoyal / Decodo /
# Bright Data. Sticky sessions keep one exit IP for a session's lifetime so a
# multi-step flow doesn't trip a mid-task IP change — most providers do this by
# embedding a session token in the username; put "{session}" in
# BROWSE_PROXY_USERNAME and we template it per tenant-session.
PROXY_SERVER = os.getenv("BROWSE_PROXY_SERVER", "").strip()
PROXY_USERNAME = os.getenv("BROWSE_PROXY_USERNAME", "").strip()
PROXY_PASSWORD = os.getenv("BROWSE_PROXY_PASSWORD", "")
PROXY_STICKY = os.getenv("BROWSE_PROXY_STICKY", "1").strip() not in ("0", "", "false")

# Where captured downloads land (#154 Phase 5). CONTAINER-LOCAL on purpose: the
# browse container runs arbitrary websites' JS in Chromium (--no-sandbox), so it
# is NOT given write access to <clients-root>. Files stage here per-tenant; OVU
# (the per-tenant trust boundary, which already mounts the tenant's uploads)
# pulls them into the real uploads dir via /api/browse/download.
import pathlib as _pathlib
DOWNLOADS_ROOT = _pathlib.Path(os.getenv("BROWSE_DOWNLOADS_DIR", "/tmp/browse-downloads"))


def _downloads_dir(tenant: str) -> _pathlib.Path:
    # basename() the tenant to keep it a single path segment (no traversal).
    return DOWNLOADS_ROOT / os.path.basename(tenant or "unknown")


def _build_proxy(sticky_session: str) -> dict | None:
    """Build the Playwright proxy object from env, or None if unconfigured.

    ``sticky_session`` is a per-tenant-session token; when the username template
    contains "{session}" it is substituted so the provider pins one exit IP for
    the session (sticky). Without the placeholder the proxy still works but the
    exit IP may rotate per request (provider-dependent).
    """
    if not PROXY_SERVER:
        return None
    user = PROXY_USERNAME
    if PROXY_STICKY and "{session}" in user:
        user = user.replace("{session}", sticky_session)
    proxy = {"server": PROXY_SERVER}
    if user:
        proxy["username"] = user
    if PROXY_PASSWORD:
        proxy["password"] = PROXY_PASSWORD
    return proxy

# ── SSRF guard ──────────────────────────────────────────────────────────────
# Two layers:
#   1. _validate_url / _host_is_blocked — a fast up-front check on every URL the
#      API is asked to open (start, goto, new_tab), so a bad request fails with a
#      clear 400 instead of a browser error page.
#   2. EgressGuardProxy — a loopback-only forward proxy that EVERY direct-egress
#      browser context is forced through. The up-front check alone only sees the
#      first URL: redirects, client-side navigation (location=..., clicks,
#      back/forward/reload), iframes, subresources, fetch()/XHR, WebSockets and
#      DNS rebinding (the browser re-resolving a name to a new IP) never pass
#      through it. The proxy sees every connection the browser makes, resolves
#      the host itself, refuses if ANY resolved address is non-public, and then
#      connects to the exact address it vetted (no second lookup to rebind).
_BLOCKED_NETS = [
    ipaddress.ip_network(n) for n in (
        # IPv4 special-purpose ranges (RFC 6890 + friends)
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
        "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
        "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
        # IPv6: unspecified/loopback, IPv4-compatible + mapped (handled by
        # unwrapping below, listed so nothing falls through), NAT64, discard,
        # Teredo, documentation, 6to4, ULA, link-local, site-local, multicast.
        "::/128", "::1/128", "::/96", "::ffff:0:0/96", "64:ff9b::/96",
        "64:ff9b:1::/48", "100::/64", "2001::/32", "2001:db8::/32", "2002::/16",
        "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
    )
]


class EgressBlocked(Exception):
    """Raised when a host/address is not allowed as a browser egress target."""


def _ip_is_blocked(ip) -> bool:
    """True if `ip` (an ipaddress object) is anything but a plain public address.

    IPv6 forms that EMBED an IPv4 address are unwrapped first: an IPv4-mapped
    address (::ffff:a.b.c.d) is judged by its IPv4 address; 6to4 and Teredo are
    transition mechanisms nobody browses to on purpose, so they are refused
    outright rather than trusting whatever they embed.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return _ip_is_blocked(mapped)
        if ip.sixtofour is not None or ip.teredo is not None:
            return True
        if ip.is_site_local:
            return True
    if any(ip.version == net.version and ip in net for net in _BLOCKED_NETS):
        return True
    return (
        not ip.is_global
        or ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_multicast or ip.is_reserved or ip.is_unspecified
    )


def _parse_ip(ip_str: str):
    # Strip an IPv6 zone id (fe80::1%eth0) and any [brackets].
    return ipaddress.ip_address(ip_str.strip("[]").split("%")[0])


def _vet_addrinfo(host: str, infos) -> list[str]:
    """Check every resolved address for `host`; return them if ALL are public.

    Raises EgressBlocked if any is non-public or unparseable. Blocking on ANY
    (not just the first) record is deliberate: the caller cannot control which
    record the connection would use.
    """
    out: list[str] = []
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = _parse_ip(ip_str)
        except ValueError:
            raise EgressBlocked(f"unparseable address for {host}: {ip_str!r}")
        if _ip_is_blocked(ip):
            raise EgressBlocked(f"{host} resolves to non-public address {ip}")
        if str(ip) not in out:
            out.append(str(ip))
    if not out:
        raise EgressBlocked(f"{host} did not resolve")
    return out


def _host_is_blocked(host: str) -> bool:
    """True if `host` resolves to any non-public address (SSRF defense)."""
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host.strip("[]"), None)
    except (socket.gaierror, UnicodeError, ValueError):
        return True  # unresolvable → refuse
    try:
        _vet_addrinfo(host, infos)
    except EgressBlocked:
        return True
    return False


def _validate_url(url: str) -> tuple[bool, str]:
    """Return (ok, normalized_or_reason). Only http/https to public hosts."""
    if not url:
        return False, "empty url"
    parsed = urlparse(url if "://" in url else f"https://{url}")
    if parsed.scheme not in ("http", "https"):
        return False, f"scheme not allowed: {parsed.scheme}"
    if not parsed.hostname:
        return False, "no host"
    if _host_is_blocked(parsed.hostname):
        return False, f"host blocked (private/internal): {parsed.hostname}"
    return True, parsed.geturl()


def _validate_start_url(url) -> tuple[bool, str]:
    """Navigation target for start/goto: about:blank (an empty page, no network)
    is allowed; anything else must pass _validate_url."""
    if not url or url == "about:blank":
        return True, "about:blank"
    return _validate_url(url)


# Optional allowlist for a caller-supplied per-session proxy whose host is on a
# private network (e.g. an operator-run proxy on the docker network/tailnet).
# Empty by default: a caller-supplied proxy must be a public host.
_ALLOWED_PROXY_HOSTS = {
    h.strip().lower() for h in os.getenv("BROWSE_ALLOWED_PROXY_HOSTS", "").split(",")
    if h.strip()
}


def _validate_caller_proxy(proxy) -> tuple[bool, str]:
    """A caller-supplied proxy decides where ALL of the session's traffic goes,
    so pointing it at an internal host is the same SSRF by another door."""
    if not isinstance(proxy, dict) or not isinstance(proxy.get("server"), str):
        return False, "proxy must be an object with a 'server' string"
    server = proxy["server"].strip()
    parsed = urlparse(server if "://" in server else f"http://{server}")
    if parsed.scheme not in ("http", "https", "socks5"):
        return False, f"proxy scheme not allowed: {parsed.scheme}"
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "proxy has no host"
    if host in _ALLOWED_PROXY_HOSTS:
        return True, server
    if _host_is_blocked(host):
        return False, f"proxy host blocked (private/internal): {host}"
    return True, server


class EgressGuardProxy:
    """Loopback HTTP/CONNECT forward proxy that enforces the SSRF policy on
    every connection a direct-egress browser context makes.

    - CONNECT host:port (https, wss, and anything else Chromium tunnels):
      resolve → vet every address → connect to a vetted address → splice.
    - Absolute-form plain-http requests (GET http://host/path): same vetting,
      then ONE request is forwarded in origin-form with `Connection: close`
      and the response is streamed back; the client connection is then closed,
      so a kept-alive proxy connection can never carry a second request to a
      different host past the check.
    Refusals answer 403 and are logged; the page sees a network error.

    With an `upstream` proxy (the residential proxy, or a validated caller
    proxy) the guard sits IN FRONT of it: it still resolves and vets the target
    here, then asks the upstream to connect to the vetted IP LITERAL (SOCKS5
    CONNECT to an address, or HTTP CONNECT ip:port), never the name, so the
    upstream cannot re-resolve it. This matters because our residential proxy
    is a box on our own private network: handed straight to Chromium, a page
    could make it connect to its own loopback, its LAN or other tailnet nodes.
    Cost: DNS is answered from this host, not the exit's location, so a geo-DNS
    site may pick a CDN edge near the VPS. The exit IP is still the proxy's.
    """

    _HOP_HEADERS = {
        "proxy-connection", "proxy-authorization", "connection", "keep-alive",
        "te", "trailer", "upgrade",
    }

    def __init__(self, host: str = "127.0.0.1", port: int = 0,
                 connect_timeout: float = 15.0, upstream: dict | None = None,
                 vet_upstream: bool = False):
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        self.server = None
        self.refused = 0
        self.upstream = upstream
        self._up = self._parse_upstream(upstream) if upstream else None
        # A CALLER-supplied upstream passed the public-host check at start, but
        # its name can re-resolve to an internal address later (rebinding):
        # vet it again on every connect and connect to the vetted address. The
        # operator's own BROWSE_PROXY_SERVER is trusted (it is a private
        # tailnet address on purpose) and so is a BROWSE_ALLOWED_PROXY_HOSTS one.
        self.vet_upstream = bool(vet_upstream and self._up and
                                 self._up["host"].lower() not in _ALLOWED_PROXY_HOSTS)

    @staticmethod
    def _parse_upstream(upstream: dict) -> dict:
        server = str(upstream.get("server", "")).strip()
        parsed = urlsplit(server if "://" in server else f"http://{server}")
        scheme = parsed.scheme.lower()
        if scheme == "socks5h":
            scheme = "socks5"
        if scheme not in ("http", "https", "socks5"):
            raise ValueError(f"unsupported upstream proxy scheme: {parsed.scheme}")
        if not parsed.hostname:
            raise ValueError("upstream proxy has no host")
        default = {"http": 80, "https": 443, "socks5": 1080}[scheme]
        return {
            "scheme": scheme, "host": parsed.hostname,
            "port": parsed.port or default,
            "username": upstream.get("username") or parsed.username or "",
            "password": upstream.get("password") or parsed.password or "",
        }

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def playwright_proxy(self) -> dict:
        # "<-loopback>" removes Chromium's implicit proxy bypass for localhost /
        # 127.0.0.1 / [::1] — without it the browser would talk to loopback
        # directly and never ask the guard.
        return {"server": self.url, "bypass": "<-loopback>"}

    async def start(self):
        self.server = await asyncio.start_server(self._handle, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        logger.info("egress guard proxy listening on %s", self.url)

    async def stop(self):
        if self.server:
            self.server.close()
            try:
                # 3.12+ wait_closed() waits for open connections too; never let
                # a lingering tunnel hang stop_session (it runs under a lock).
                await asyncio.wait_for(self.server.wait_closed(), 5)
            except (Exception, asyncio.TimeoutError):
                pass

    async def _resolve(self, host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host.strip("[]"), port,
                                           type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError, ValueError) as e:
            raise EgressBlocked(f"cannot resolve {host}: {e}")
        return _vet_addrinfo(host, infos)

    async def _open(self, host: str, port: int):
        """Resolve + vet, then connect to a vetted address (pinned: no re-lookup),
        directly or through the upstream proxy as an IP literal."""
        last = None
        for ip in await self._resolve(host, port):
            try:
                return await asyncio.wait_for(
                    self._connect_ip(ip, port), self.connect_timeout)
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError,
                    asyncio.LimitOverrunError) as e:
                last = e
        raise ConnectionError(f"connect {host}:{port} failed: {last}")

    async def _connect_ip(self, ip: str, port: int):
        up = self._up
        if up is None:
            return await asyncio.open_connection(ip, port)
        ssl_ctx = None
        if up["scheme"] == "https":
            import ssl
            ssl_ctx = ssl.create_default_context()
        up_addr = up["host"]
        if self.vet_upstream:
            # _resolve raises EgressBlocked (-> 403) if any record is non-public.
            up_addr = (await self._resolve(up["host"], up["port"]))[0]
        r, w = await asyncio.open_connection(
            up_addr, up["port"], ssl=ssl_ctx,
            server_hostname=up["host"] if ssl_ctx else None)
        try:
            if up["scheme"] == "socks5":
                await self._socks5_connect(r, w, ip, port, up)
            else:
                await self._http_connect(r, w, ip, port, up)
        except BaseException:
            w.close()
            raise
        return r, w

    @staticmethod
    async def _socks5_connect(r, w, ip: str, port: int, up: dict):
        user = up["username"].encode()
        pw = up["password"].encode()
        if len(user) > 255 or len(pw) > 255:
            raise OSError("socks5 credentials too long")
        w.write(b"\x05\x02\x00\x02" if user else b"\x05\x01\x00")
        await w.drain()
        ver, method = await r.readexactly(2)
        if ver != 5:
            raise OSError("upstream is not a SOCKS5 proxy")
        if method == 2:
            if not user:
                raise OSError("socks5 upstream requires credentials")
            w.write(b"\x01" + bytes([len(user)]) + user + bytes([len(pw)]) + pw)
            await w.drain()
            _v, status = await r.readexactly(2)
            if status != 0:
                raise OSError("socks5 upstream rejected the credentials")
        elif method != 0:
            raise OSError("socks5 upstream offered no acceptable auth method")
        addr = ipaddress.ip_address(ip)
        atyp = b"\x01" if addr.version == 4 else b"\x04"
        w.write(b"\x05\x01\x00" + atyp + addr.packed + port.to_bytes(2, "big"))
        await w.drain()
        _v, rep, _rsv, ratyp = await r.readexactly(4)
        if ratyp == 1:
            await r.readexactly(4 + 2)
        elif ratyp == 4:
            await r.readexactly(16 + 2)
        elif ratyp == 3:
            (ln,) = await r.readexactly(1)
            await r.readexactly(ln + 2)
        else:
            raise OSError("socks5 upstream sent a bad reply")
        if rep != 0:
            raise OSError(f"socks5 upstream refused the connection (code {rep})")

    @staticmethod
    async def _http_connect(r, w, ip: str, port: int, up: dict):
        target = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
        req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
        if up["username"]:
            cred = base64.b64encode(
                f"{up['username']}:{up['password']}".encode()).decode()
            req += f"Proxy-Authorization: Basic {cred}\r\n"
        w.write((req + "\r\n").encode("latin-1"))
        await w.drain()
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)
        status = head.split(b"\r\n", 1)[0].split(b" ")
        if len(status) < 2 or status[1] != b"200":
            raise OSError(f"upstream proxy refused CONNECT: {head[:80]!r}")

    @staticmethod
    def _split_hostport(target: str, default_port: int) -> tuple[str, int]:
        if target.startswith("["):
            host, _, rest = target[1:].partition("]")
            port = rest[1:] if rest.startswith(":") else ""
        else:
            host, _, port = target.rpartition(":")
            if not host:
                host, port = target, ""
        return host, int(port) if port else default_port

    async def _reply(self, writer, status: str, body: str = ""):
        data = body.encode()
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\n"
            f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
        try:
            await writer.drain()
        except Exception:
            pass

    @staticmethod
    async def _pipe(reader, writer):
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError, OSError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle(self, reader, writer):
        up_writer = None
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                    asyncio.TimeoutError, ConnectionError):
                return
            lines = head.decode("latin-1").split("\r\n")
            try:
                method, target, version = lines[0].split(" ", 2)
            except ValueError:
                await self._reply(writer, "400 Bad Request")
                return
            headers = [l for l in lines[1:] if l]

            if method.upper() == "CONNECT":
                try:
                    host, port = self._split_hostport(target, 443)
                    up_reader, up_writer = await self._open(host, port)
                except EgressBlocked as e:
                    self.refused += 1
                    logger.warning("egress refused (CONNECT %s): %s", target, e)
                    await self._reply(writer, "403 Forbidden", "egress refused\n")
                    return
                except (ConnectionError, ValueError) as e:
                    await self._reply(writer, "502 Bad Gateway", f"{e}\n")
                    return
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(self._pipe(reader, up_writer),
                                     self._pipe(up_reader, writer))
                return

            parts = urlsplit(target)
            if parts.scheme != "http" or not parts.hostname:
                await self._reply(writer, "400 Bad Request",
                                  "absolute http:// URL required\n")
                return
            try:
                up_reader, up_writer = await self._open(parts.hostname,
                                                        parts.port or 80)
            except EgressBlocked as e:
                self.refused += 1
                logger.warning("egress refused (%s %s): %s", method, target, e)
                await self._reply(writer, "403 Forbidden", "egress refused\n")
                return
            except (ConnectionError, ValueError) as e:
                await self._reply(writer, "502 Bad Gateway", f"{e}\n")
                return

            length = 0
            fwd = []
            for h in headers:
                name, _, value = h.partition(":")
                lname = name.strip().lower()
                if lname in self._HOP_HEADERS:
                    continue
                if lname == "transfer-encoding":
                    await self._reply(writer, "411 Length Required")
                    return
                if lname == "content-length":
                    try:
                        length = int(value.strip())
                    except ValueError:
                        await self._reply(writer, "400 Bad Request")
                        return
                fwd.append(h)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            req = f"{method} {path} {version}\r\n" + "".join(
                f"{h}\r\n" for h in fwd) + "Connection: close\r\n\r\n"
            up_writer.write(req.encode("latin-1"))
            if length:
                up_writer.write(await reader.readexactly(length))
            await up_writer.drain()
            # Response only: never read another request off this connection.
            await self._pipe(up_reader, writer)
        except Exception as e:  # never let one bad connection kill the server
            logger.debug("egress guard connection error: %s", e)
        finally:
            for w in (writer, up_writer):
                if w is not None:
                    try:
                        w.close()
                    except Exception:
                        pass


async def _safe_title(page) -> str:
    """`page.title()` races with in-flight navigation on SPA sites (e.g. reddit
    client-side redirects): Playwright raises "Execution context was destroyed,
    most likely because of a navigation" and a bare read 500s the whole request.
    Wait for the DOM to settle and retry once; never let a title read fail a
    request — return "" if it can't be read."""
    for attempt in range(2):
        try:
            return await page.title()
        except Exception:
            if attempt == 0:
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                continue
            return ""
    return ""


# ── Session model ───────────────────────────────────────────────────────────
class Tab:
    """One page/tab within a session's browser context (#154 Phase 5)."""
    __slots__ = ("page", "cdp", "id")

    def __init__(self, page, cdp, tab_id):
        self.page = page
        self.cdp = cdp
        self.id = tab_id


class Session:
    def __init__(self, tenant: str, context, page, cdp, proxied=False):
        self.tenant = tenant
        self.context = context
        # Multi-tab (#154 Phase 5): a session owns N tabs; `active` indexes the
        # one being screencast + acted on. sess.page/sess.cdp transparently
        # resolve to the active tab so all the single-tab code paths work as-is.
        self.tabs = [Tab(page, cdp, 0)]
        self.active = 0
        self._next_tab_id = 1
        self.proxied = proxied     # egressing through a residential proxy (#154 P4)
        self.egress_guard = None   # the EgressGuardProxy this context goes through
        self.egress_ip = None      # cached egress IP from the last /session/ip probe
        self.last_download = None  # filename of the most recent captured download (P5)
        self.last_activity = time.time()
        self.viewers: set[web.WebSocketResponse] = set()
        self.screencasting = False
        self.lock = asyncio.Lock()  # serialize actions per session

    @property
    def page(self):
        return self.tabs[self.active].page

    @property
    def cdp(self):
        return self.tabs[self.active].cdp

    def touch(self):
        self.last_activity = time.time()

    @property
    def idle_s(self) -> float:
        return time.time() - self.last_activity


class BrowseService:
    def __init__(self):
        self.pw = None
        self.browser = None
        self.sessions: dict[str, Session] = {}
        self._start_lock = asyncio.Lock()
        # Every direct-egress context goes through this (see EgressGuardProxy).
        self.egress_guard = EgressGuardProxy()

    async def startup(self):
        await self.egress_guard.start()
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                # WebRTC must not open UDP paths that skip the egress proxy.
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        )
        # Align the advertised UA major with the browser that actually renders,
        # so a future Chromium bump can't silently re-open the mismatch above.
        global USER_AGENT
        if not _UA_PINNED:
            try:
                major = (self.browser.version or "").split(".")[0]
                if major.isdigit():
                    USER_AGENT = _UA_TEMPLATE.format(major=major)
            except Exception as e:      # never block startup over a UA string
                logger.warning("could not derive UA from browser version: %s", e)

        logger.info("chromium launched v%s; ua=%s max_sessions=%d idle_timeout=%ds",
                    self.browser.version, USER_AGENT, MAX_SESSIONS, IDLE_TIMEOUT_S)

    async def shutdown(self):
        for tenant in list(self.sessions):
            await self.stop_session(tenant)
        if self.browser:
            await self.browser.close()
        if self.pw:
            await self.pw.stop()
        await self.egress_guard.stop()

    # ── lifecycle ───────────────────────────────────────────────────────────
    async def start_session(self, tenant, url, width, height, proxy):
        async with self._start_lock:
            # Replace any existing session for this tenant (one per tenant).
            if tenant in self.sessions:
                await self.stop_session(tenant)

            if len(self.sessions) >= MAX_SESSIONS:
                # Evict the most-idle session to make room.
                victim = max(self.sessions.values(), key=lambda s: s.idle_s)
                logger.info("session cap hit — evicting idle tenant=%s (%.0fs)",
                            victim.tenant, victim.idle_s)
                await self.stop_session(victim.tenant)

            ctx_kwargs = dict(
                viewport={"width": width, "height": height},
                user_agent=USER_AGENT,
                accept_downloads=True,   # capture downloads → tenant uploads (#154 P5)
            )
            # Proxy precedence: an explicit per-request proxy (validated by
            # h_start) wins; otherwise the service-level env proxy (#154 Phase
            # 4). Sticky session token pins one exit IP for this session's
            # lifetime. With neither, the session egresses DIRECTLY from this
            # host — so it is forced through the loopback egress guard, which
            # enforces the SSRF policy on every connection (redirects,
            # subresources, client-side navigation, DNS rebinding).
            sticky = f"{tenant}-{uuid.uuid4().hex[:10]}"
            # A proxied session gets its OWN guard chained to that proxy (the
            # upstream credentials are per-session: sticky username). Chromium
            # is never handed the upstream itself — see EgressGuardProxy.
            residential = proxy or _build_proxy(sticky)
            guard = self.egress_guard
            if residential:
                # Only a caller-supplied proxy is re-vetted on connect.
                guard = EgressGuardProxy(upstream=residential,
                                         vet_upstream=bool(proxy))
                await guard.start()
            ctx_kwargs["proxy"] = guard.playwright_proxy()

            try:
                context = await self.browser.new_context(**ctx_kwargs)
                context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
                page = await context.new_page()
                cdp = await context.new_cdp_session(page)
            except BaseException:
                if guard is not self.egress_guard:
                    await guard.stop()
                raise
            sess = Session(tenant, context, page, cdp, proxied=bool(residential))
            sess.egress_guard = guard
            self.sessions[tenant] = sess
            self._wire_frame_handler(sess, cdp)
            self._wire_downloads(sess, page)
            await self._navigate(sess, url)
            return sess

    def _wire_frame_handler(self, sess, cdp):
        """Relay a tab's CDP screencast frames to the session's viewers. Only the
        active tab is ever screencasting, so registering on every tab is safe."""
        def _on_frame(params):
            asyncio.create_task(self._dispatch_frame(sess, params))
        cdp.on("Page.screencastFrame", _on_frame)

    def _wire_downloads(self, sess, page):
        """Capture files the page downloads into the tenant's uploads (#154 P5),
        same destination as the browser-extension [DOWNLOAD_IMAGE]. Fail-soft."""
        def _on_download(download):
            asyncio.create_task(self._save_download(sess, download))
        page.on("download", _on_download)

    async def _save_download(self, sess, download):
        try:
            ddir = _downloads_dir(sess.tenant)
            ddir.mkdir(parents=True, exist_ok=True)
            name = os.path.basename(download.suggested_filename or "download.bin")
            # namespace by tenant + time so shared uploads don't collide
            dest = ddir / f"browse-{int(time.time())}-{name}"
            await download.save_as(str(dest))
            try:
                os.chmod(dest, 0o664)
            except OSError:
                pass
            sess.last_download = dest.name
            logger.info("download captured tenant=%s → %s", sess.tenant, dest.name)
        except Exception as e:
            logger.warning("download capture failed tenant=%s: %s", sess.tenant, e)

    # ── tabs (#154 Phase 5) ───────────────────────────────────────────────────
    async def new_tab(self, sess, url=None, switch=True):
        norm = None
        if url:
            ok, norm = _validate_url(url)
            if not ok:
                raise web.HTTPBadRequest(reason=f"navigation refused: {norm}")
        async with sess.lock:
            page = await sess.context.new_page()
            cdp = await sess.context.new_cdp_session(page)
            tab = Tab(page, cdp, sess._next_tab_id)
            sess._next_tab_id += 1
            sess.tabs.append(tab)
            self._wire_frame_handler(sess, cdp)
            self._wire_downloads(sess, page)
            if norm:
                await page.goto(norm, wait_until="domcontentloaded")
            if switch:
                await self._activate(sess, len(sess.tabs) - 1)
            sess.touch()
            return {"index": sess.active, "tabs": len(sess.tabs)}

    async def switch_tab(self, sess, index):
        async with sess.lock:
            if not (0 <= index < len(sess.tabs)) or index == sess.active:
                return await self.tabs_info(sess)
            await self._activate(sess, index)
            sess.touch()
            return await self.tabs_info(sess)

    async def close_tab(self, sess, index):
        async with sess.lock:
            if not (0 <= index < len(sess.tabs)) or len(sess.tabs) <= 1:
                return await self.tabs_info(sess)  # never close the last tab
            closing_active = index == sess.active
            tab = sess.tabs.pop(index)
            try:
                await tab.page.close()
            except Exception:
                pass
            # Fix up the active index after the removal.
            if closing_active:
                sess.active = min(index, len(sess.tabs) - 1)
                sess.screencasting = False  # old cast died with the page
                await self._activate(sess, sess.active, force=True)
            elif index < sess.active:
                sess.active -= 1
            sess.touch()
            return await self.tabs_info(sess)

    async def _activate(self, sess, index, force=False):
        """Make `index` the active tab and move the screencast to it."""
        if not force and index == sess.active:
            return
        if sess.screencasting:
            await self.stop_screencast(sess)  # stops the OLD active tab's cast
        sess.active = index
        try:
            await sess.page.bring_to_front()
        except Exception:
            pass
        if sess.viewers:
            await self.start_screencast(sess)  # starts the NEW active tab's cast

    async def tabs_info(self, sess):
        out = []
        for i, t in enumerate(sess.tabs):
            try:
                title = await t.page.title()
                url = t.page.url
            except Exception:
                title, url = "", ""
            out.append({"index": i, "title": title[:60], "url": url,
                        "active": i == sess.active})
        return {"active": sess.active, "count": len(sess.tabs), "tabs": out}

    async def stop_session(self, tenant):
        sess = self.sessions.pop(tenant, None)
        if not sess:
            return
        for ws in list(sess.viewers):
            try:
                await ws.close()
            except Exception:
                pass
        try:
            await sess.context.close()
        except Exception as e:
            logger.debug("context close error tenant=%s: %s", tenant, e)
        guard = getattr(sess, "egress_guard", None)
        if guard is not None and guard is not self.egress_guard:
            await guard.stop()
        logger.info("session stopped tenant=%s", tenant)

    # ── navigation + actions ──────────────────────────────────────────────────
    async def _navigate(self, sess: Session, url: str):
        ok, norm = _validate_start_url(url)
        if not ok:
            raise web.HTTPBadRequest(reason=f"navigation refused: {norm}")
        await sess.page.goto(norm, wait_until="domcontentloaded")
        sess.touch()

    async def do_action(self, sess: Session, body: dict):
        action = (body.get("action") or "").lower()
        # Tab actions (#154 P5) manage their own per-session lock — dispatch them
        # BEFORE taking the page lock below (asyncio.Lock isn't reentrant).
        if action == "new_tab":
            return await self.new_tab(sess, body.get("url"),
                                      switch=body.get("switch", True))
        if action == "switch_tab":
            return await self.switch_tab(sess, int(body.get("index", 0)))
        if action == "close_tab":
            return await self.close_tab(sess, int(body.get("index", 0)))
        async with sess.lock:
            page = sess.page
            if action == "goto":
                await self._navigate(sess, body.get("url", ""))
            elif action == "click":
                if body.get("selector"):
                    await page.click(body["selector"], timeout=NAV_TIMEOUT_MS)
                elif "x" in body and "y" in body:
                    await page.mouse.click(float(body["x"]), float(body["y"]))
                else:
                    raise web.HTTPBadRequest(reason="click needs selector or x/y")
            elif action == "type":
                sel = body.get("selector")
                text = body.get("text", "")
                if sel:
                    if body.get("clear"):
                        await page.fill(sel, "")
                    await page.type(sel, text, delay=20)
                else:
                    await page.keyboard.type(text, delay=20)
            elif action == "key":
                await page.keyboard.press(body.get("key", "Enter"))
            elif action == "scroll":
                amount = int(body.get("amount", 500))
                if body.get("direction") == "up":
                    amount = -amount
                await page.mouse.wheel(0, amount)
            elif action == "back":
                await page.go_back(wait_until="domcontentloaded")
            elif action == "forward":
                await page.go_forward(wait_until="domcontentloaded")
            elif action == "reload":
                await page.reload(wait_until="domcontentloaded")
            elif action == "wait":
                if body.get("selector"):
                    await page.wait_for_selector(
                        body["selector"], timeout=int(body.get("timeout", 10000)))
                else:
                    await page.wait_for_timeout(int(body.get("ms", 1000)))
            else:
                raise web.HTTPBadRequest(reason=f"unknown action: {action}")
            sess.touch()
        return {"ok": True, "url": page.url, "title": await _safe_title(page)}

    async def extract_dom(self, sess: Session):
        """Simplified page model for the agent: text + links + inputs + buttons."""
        sess.touch()
        return await sess.page.evaluate(
            """() => {
                const clip = (s, n) => (s || '').trim().slice(0, n);
                const vis = el => {
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const links = [...document.querySelectorAll('a[href]')]
                    .filter(vis).slice(0, 60).map((a, i) => ({
                        text: clip(a.innerText, 80), href: a.href, index: i + 1,
                    })).filter(l => l.text);
                const inputs = [...document.querySelectorAll('input,textarea,select')]
                    .filter(vis).slice(0, 40).map(el => ({
                        type: el.type || el.tagName.toLowerCase(),
                        id: el.id || null, name: el.name || null,
                        placeholder: el.placeholder || null,
                    }));
                const btnSel = el => el.id ? '#' + CSS.escape(el.id)
                    : (el.name ? `[name="${el.name}"]` : null);
                const buttons = [...document.querySelectorAll(
                        'button,[role=button],input[type=submit],input[type=button]')]
                    .filter(vis).slice(0, 40).map(el => ({
                        text: clip(el.innerText || el.value, 60),
                        selector: btnSel(el),
                    })).filter(b => b.text);
                return {
                    url: location.href,
                    title: document.title,
                    text: clip(document.body ? document.body.innerText : '', 8000),
                    links, inputs, buttons,
                };
            }"""
        )

    async def screenshot(self, sess: Session, full: bool):
        sess.touch()
        return await sess.page.screenshot(full_page=full, type="png")

    async def egress_ip(self, sess: Session) -> dict:
        """Probe the session's real egress IP (#154 Phase 4 verification).

        Uses the context's own APIRequestContext, so the request goes out the
        SAME path (and proxy) the live browser uses — this is the proof the
        residential proxy is actually masking. Does NOT touch the user's page.
        """
        sess.touch()
        info = {"proxied": sess.proxied, "ip": None, "country": None, "error": None}
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        # ipify is header-permissive; ipwho.is enriches with geo. Try both.
        try:
            resp = await sess.context.request.get(
                "https://api.ipify.org?format=json", headers=headers, timeout=15000)
            if resp.ok:
                info["ip"] = (await resp.json()).get("ip")
                sess.egress_ip = info["ip"]
            else:
                info["error"] = f"probe status {resp.status}"
        except Exception as e:
            info["error"] = str(e)[:200]
        # Best-effort geo enrichment (never fatal).
        if info["ip"]:
            try:
                geo = await sess.context.request.get(
                    f"https://ipwho.is/{info['ip']}", headers=headers, timeout=10000)
                if geo.ok:
                    g = await geo.json()
                    info["country"] = g.get("country_code") or g.get("country")
                    info["city"] = g.get("city")
            except Exception:
                pass
        return info

    # ── user input passthrough (#154 Phase 3) ─────────────────────────────────
    async def apply_user_event(self, sess: Session, evt: dict):
        """Apply a viewer-originated input event to the page.

        The human watching the live stream can click/type/scroll into it; those
        events arrive on the viewer WS and land here. Runs under the SAME
        per-session lock as agent actions so a user click and an agent action
        never interleave mid-operation. Coordinates are already page-space
        (the viewer maps canvas→page using the CDP screencast metadata).
        Rate-limited by the caller. Fail-soft: a bad event never kills the WS.
        """
        etype = evt.get("type", "")
        page = sess.page
        async with sess.lock:
            if etype == "user_click":
                x, y = float(evt.get("x", 0)), float(evt.get("y", 0))
                await page.mouse.click(x, y)
            elif etype == "user_move":
                await page.mouse.move(float(evt.get("x", 0)), float(evt.get("y", 0)))
            elif etype == "user_type":
                await page.keyboard.type(str(evt.get("text", ""))[:2000], delay=10)
            elif etype == "user_key":
                await page.keyboard.press(str(evt.get("key", "Enter"))[:24])
            elif etype == "user_scroll":
                await page.mouse.wheel(0, int(evt.get("dy", 0)))
            else:
                return
            sess.touch()

    # ── screencast relay ──────────────────────────────────────────────────────
    async def _dispatch_frame(self, sess: Session, params: dict):
        data = params.get("data")
        session_id = params.get("sessionId")
        # ACK so Chromium keeps sending frames.
        try:
            await sess.cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:
            return
        if not sess.viewers:
            return
        payload = json.dumps({
            "type": "frame", "data": data,
            "meta": params.get("metadata", {}),
        })
        dead = []
        for ws in sess.viewers:
            try:
                await ws.send_str(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            sess.viewers.discard(ws)

    async def start_screencast(self, sess: Session):
        if sess.screencasting:
            return
        await sess.cdp.send("Page.startScreencast", {
            "format": "jpeg", "quality": SCREENCAST_QUALITY,
            "maxWidth": DEFAULT_W, "maxHeight": DEFAULT_H, "everyNthFrame": 1,
        })
        sess.screencasting = True

    async def stop_screencast(self, sess: Session):
        if not sess.screencasting:
            return
        try:
            await sess.cdp.send("Page.stopScreencast")
        except Exception:
            pass
        sess.screencasting = False

    # ── reaper ────────────────────────────────────────────────────────────────
    async def reaper_loop(self):
        while True:
            await asyncio.sleep(30)
            for tenant, sess in list(self.sessions.items()):
                if sess.idle_s > IDLE_TIMEOUT_S:
                    logger.info("reaping idle session tenant=%s idle=%.0fs",
                                tenant, sess.idle_s)
                    await self.stop_session(tenant)


svc = BrowseService()


# ── HTTP layer ──────────────────────────────────────────────────────────────
# ── Auth ────────────────────────────────────────────────────────────────────
# The posture follows from which secret is configured:
#
#   open        neither BROWSE_SERVICE_MASTER nor BROWSE_SERVICE_KEY is set.
#               Single-node / dev only: anything that can reach the port can act.
#   per-tenant  BROWSE_SERVICE_MASTER is set. Tenant T's key is
#               HMAC-SHA256(master, T) as lowercase hex (derive_tenant_key), and
#               a request must carry the key OF THE TENANT IT NAMES. Each OVU
#               instance holds only its own derived key, so a compromised tenant
#               can drive only its own session. BROWSE_SERVICE_KEY is ignored.
#   shared      only BROWSE_SERVICE_KEY is set (legacy): one key for every tenant.
#               Keeps unkeyed callers out, but any key holder can name any tenant.
#
# BROWSE_AUTH_MODE applies when a secret is set:
#   enforce     (default, and what any unrecognised value means) — reject with 401.
#   log         rollout transition ONLY: a request that enforce would reject is
#               ALLOWED, logged (path, tenant, reason; never a key) and counted in
#               /health "auth_would_deny". Lets the callers be given their keys
#               one at a time before the service starts rejecting; switch to
#               enforce once the counter stays at 0 for real traffic.
#
# Reported mode (/health "auth", startup log): with NO master the service is in
# the named state "legacy-transition" — open or legacy shared-key operation,
# kept so an unenrolled fleet keeps working, but NEVER reported as enforced
# (even when a legacy shared key rejects bad keys). "log" / "enforce" are
# reported only for the per-tenant posture. /health "auth_enforced" is true only
# for per-tenant + enforce; that the fleet is actually enrolled is verified
# outside the service (MIKE-AI scripts/browse-derive-keys.py verify).
#
# Keys are compared with hmac.compare_digest. The key travels in the
# X-Browse-Key header; /session/stream also accepts ?key= for older callers, and
# the access log below never records query strings.
_TENANT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
_auth_counts = {"denied": 0, "would_deny": 0}


def derive_tenant_key(master: str, tenant: str) -> str:
    """Tenant's service key: HMAC-SHA256(master, tenant) as lowercase hex."""
    return hmac.new(master.encode("utf-8"), tenant.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _auth_posture() -> str:
    if SERVICE_MASTER:
        return "per-tenant"
    if SERVICE_KEY:
        return "shared"
    return "open"


LEGACY_TRANSITION = "legacy-transition"


def _auth_action() -> str:
    """What a failed check does: "allow" (open), "log" (allow + count) or
    "reject" (401). Behaviour only; the reported state is _auth_mode()."""
    if _auth_posture() == "open":
        return "allow"
    return "log" if AUTH_MODE == "log" else "reject"


def _auth_mode() -> str:
    """Reported auth state. No master = "legacy-transition" (open or legacy
    shared key), never "enforce": enforcement is per-tenant only."""
    if _auth_posture() != "per-tenant":
        return LEGACY_TRANSITION
    return "log" if AUTH_MODE == "log" else "enforce"


def _auth_enforced() -> bool:
    return _auth_posture() == "per-tenant" and _auth_action() == "reject"


def _auth_failure(request, tenant: str, allow_query: bool = False):
    """None when the request may act for `tenant`, else a short reason.
    The reason never contains a key."""
    posture = _auth_posture()
    if posture == "open":
        return None
    presented = request.headers.get("X-Browse-Key", "")
    if not presented and allow_query:
        presented = request.query.get("key", "")
    if not presented:
        return "missing key"
    if posture == "per-tenant":
        if not tenant:
            return "missing tenant"
        expected = derive_tenant_key(SERVICE_MASTER, tenant)
    else:
        expected = SERVICE_KEY
    if not hmac.compare_digest(presented.encode("utf-8", "replace"),
                               expected.encode("utf-8")):
        return "key does not match tenant" if posture == "per-tenant" else "bad key"
    return None


def _authorized_tenant(request, raw_tenant, allow_query: bool = False) -> str:
    """Authorise the request for the tenant it names and return that tenant.

    Raises 401 (enforce) when the key is missing or is not that tenant's key,
    then 400 when the tenant is not a plain name (it becomes a session key and
    a downloads path segment, so two spellings must never map to one tenant)."""
    tenant = (raw_tenant or "").strip()
    reason = _auth_failure(request, tenant, allow_query=allow_query)
    if reason is not None:
        shown = repr(tenant[:64])  # caller-supplied: repr() keeps the log line one line
        if _auth_action() == "log":
            _auth_counts["would_deny"] += 1
            logger.warning("auth would deny (log mode, ALLOWED) path=%s tenant=%s reason=%s",
                           request.path, shown, reason)
        else:
            _auth_counts["denied"] += 1
            logger.warning("auth denied path=%s tenant=%s reason=%s",
                           request.path, shown, reason)
            raise web.HTTPUnauthorized(reason=f"unauthorized: {reason}")
    if not _TENANT_RE.match(tenant):
        raise web.HTTPBadRequest(reason="tenant required (letters, digits, . _ -)")
    return tenant


def _make_access_logger():
    """aiohttp's default access log line is the raw request line, query string
    included: a ?key= on /session/stream would be written to the container log.
    Log the path only."""
    try:
        from aiohttp.abc import AbstractAccessLogger
    except ImportError:  # test stub without aiohttp
        return None

    class _PathOnlyAccessLogger(AbstractAccessLogger):
        def log(self, request, response, time):
            self.logger.info('%s "%s %s" %s %.3fs', request.remote, request.method,
                             request.path, response.status, time)

    return _PathOnlyAccessLogger


def _get_session(tenant: str) -> Session:
    sess = svc.sessions.get(tenant)
    if not sess:
        raise web.HTTPNotFound(reason=f"no active session for tenant {tenant}")
    return sess


async def h_health(request):
    # Unauthenticated on purpose (liveness). Auth state only, never a secret.
    return web.json_response({
        "ok": True,
        "auth": _auth_mode(),
        "auth_posture": _auth_posture(),
        "auth_enforced": _auth_enforced(),
        "auth_denied": _auth_counts["denied"],
        "auth_would_deny": _auth_counts["would_deny"],
        "sessions": len(svc.sessions),
        "max_sessions": MAX_SESSIONS,
        "mem_percent": psutil.virtual_memory().percent,
        "proxy_configured": bool(PROXY_SERVER),
        "proxy_sticky": PROXY_STICKY if PROXY_SERVER else None,
    })


async def h_start(request):
    body = await request.json()
    tenant = _authorized_tenant(request, body.get("tenant"))
    if psutil.virtual_memory().percent > MEM_GUARD_PCT and tenant not in svc.sessions:
        raise web.HTTPServiceUnavailable(reason="server memory pressure — try later")
    # Validate BEFORE start_session: it replaces this tenant's live session
    # (and may evict another tenant's) before navigating.
    url = body.get("url") or "about:blank"
    ok, norm = _validate_start_url(url)
    if not ok:
        raise web.HTTPBadRequest(reason=f"navigation refused: {norm}")
    proxy = body.get("proxy") or None
    if proxy is not None:
        pok, preason = _validate_caller_proxy(proxy)
        if not pok:
            raise web.HTTPBadRequest(reason=f"proxy refused: {preason}")
    width = int(body.get("width", DEFAULT_W))
    height = int(body.get("height", DEFAULT_H))
    sess = await svc.start_session(tenant, url, width, height, proxy)
    return web.json_response({
        "ok": True, "tenant": tenant,
        "url": sess.page.url, "title": await _safe_title(sess.page),
    })


async def h_action(request):
    body = await request.json()
    sess = _get_session(_authorized_tenant(request, body.get("tenant")))
    return web.json_response(await svc.do_action(sess, body))


async def h_screenshot(request):
    sess = _get_session(_authorized_tenant(request, request.query.get("tenant")))
    png = await svc.screenshot(sess, full=request.query.get("full") == "1")
    return web.Response(body=png, content_type="image/png")


async def h_dom(request):
    sess = _get_session(_authorized_tenant(request, request.query.get("tenant")))
    dom = await svc.extract_dom(sess)
    # Session-level context so a single /session/dom call gives the agent
    # everything for [BROWSE_STATE] (#154 P5): tabs + last captured download.
    dom["tab_count"] = len(sess.tabs)
    dom["active_tab"] = sess.active
    dom["last_download"] = sess.last_download
    return web.json_response(dom)


async def h_status(request):
    sess = _get_session(_authorized_tenant(request, request.query.get("tenant")))
    return web.json_response({
        "tenant": sess.tenant, "url": sess.page.url,
        "title": await _safe_title(sess.page),
        "idle_s": round(sess.idle_s, 1),
        "viewers": len(sess.viewers),
        "screencasting": sess.screencasting,
        "proxied": sess.proxied,
        "egress_ip": sess.egress_ip,
        "tab_count": len(sess.tabs),
        "active_tab": sess.active,
        "last_download": sess.last_download,
    })


async def h_tabs(request):
    """List the session's tabs (for the viewer tab strip, #154 P5)."""
    sess = _get_session(_authorized_tenant(request, request.query.get("tenant")))
    return web.json_response(await svc.tabs_info(sess))


async def h_download(request):
    """Stream a captured download so OVU can save it into the tenant's uploads
    (#154 P5). Serves the session's most recent download by default; a `name`
    query selects a specific file. Path-guarded to the tenant's staging dir."""
    tenant = _authorized_tenant(request, request.query.get("tenant"))
    sess = _get_session(tenant)
    ddir = _downloads_dir(tenant).resolve()
    name = request.query.get("name") or sess.last_download
    if not name:
        raise web.HTTPNotFound(reason="no download captured")
    target = (ddir / os.path.basename(name)).resolve()
    if ddir not in target.parents or not target.is_file():
        raise web.HTTPNotFound(reason="download not found")
    return web.FileResponse(target, headers={
        "Content-Disposition": f'attachment; filename="{target.name}"'})


async def h_ip(request):
    """Return the session's real egress IP — proof the proxy is (or isn't)
    masking. Also usable as a light 'is the residential proxy working' check."""
    sess = _get_session(_authorized_tenant(request, request.query.get("tenant")))
    return web.json_response(await svc.egress_ip(sess))


async def h_stop(request):
    body = await request.json()
    await svc.stop_session(_authorized_tenant(request, body.get("tenant")))
    return web.json_response({"ok": True})


async def h_stream(request):
    # Header preferred; ?key= still accepted for callers that cannot set WS
    # headers (the access log never records the query string).
    tenant = _authorized_tenant(request, request.query.get("tenant"), allow_query=True)
    sess = _get_session(tenant)
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    sess.viewers.add(ws)
    await svc.start_screencast(sess)
    logger.info("viewer connected tenant=%s viewers=%d", tenant, len(sess.viewers))
    # Rate-limit user input so a mash of events can't peg the browser or starve
    # the agent's own actions (they share the per-session lock). ~25 events/s.
    _last_evt = 0.0
    _MIN_EVT_GAP = 0.04
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                # Viewer events: ping (keepalive) + user input passthrough (#154 P3).
                try:
                    evt = json.loads(msg.data)
                except Exception:
                    continue
                etype = evt.get("type", "")
                if etype == "ping":
                    await ws.send_str(json.dumps({"type": "pong"}))
                elif etype.startswith("user_"):
                    now = time.time()
                    # Always allow type/key (never drop keystrokes); throttle
                    # only high-frequency pointer events.
                    if etype in ("user_move", "user_scroll") and now - _last_evt < _MIN_EVT_GAP:
                        continue
                    _last_evt = now
                    try:
                        await svc.apply_user_event(sess, evt)
                    except Exception as e:
                        logger.debug("user event %s failed: %s", etype, e)
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        sess.viewers.discard(ws)
        if not sess.viewers:
            await svc.stop_screencast(sess)
        logger.info("viewer gone tenant=%s viewers=%d", tenant, len(sess.viewers))
    return ws


async def on_startup(app):
    await svc.startup()
    app["reaper"] = asyncio.create_task(svc.reaper_loop())


async def on_cleanup(app):
    app["reaper"].cancel()
    await svc.shutdown()


def make_app():
    app = web.Application(client_max_size=8 * 1024 * 1024)
    app.add_routes([
        web.get("/health", h_health),
        web.post("/session/start", h_start),
        web.post("/session/action", h_action),
        web.get("/session/screenshot", h_screenshot),
        web.get("/session/dom", h_dom),
        web.get("/session/status", h_status),
        web.get("/session/tabs", h_tabs),
        web.get("/session/download", h_download),
        web.get("/session/ip", h_ip),
        web.post("/session/stop", h_stop),
        web.get("/session/stream", h_stream),
    ])
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def _log_auth_posture():
    posture, mode = _auth_posture(), _auth_mode()
    if mode == LEGACY_TRANSITION:
        if posture == "open":
            logger.warning("auth %s: BROWSE_SERVICE_MASTER and BROWSE_SERVICE_KEY unset — running OPEN "
                           "(any caller can act for any tenant; NOT enforced)", LEGACY_TRANSITION)
        else:
            logger.warning("auth %s: legacy shared BROWSE_SERVICE_KEY only (%s) — any key holder can "
                           "act for any tenant; NOT enforced. Set BROWSE_SERVICE_MASTER to enrol "
                           "per-tenant keys", LEGACY_TRANSITION,
                           "allowing + counting bad keys" if _auth_action() == "log" else "rejecting bad keys")
        return
    if posture == "per-tenant" and SERVICE_KEY:
        logger.warning("BROWSE_SERVICE_KEY is ignored: BROWSE_SERVICE_MASTER (per-tenant keys) is set")
    if posture == "per-tenant" and len(SERVICE_MASTER) < 32:
        logger.warning("BROWSE_SERVICE_MASTER is shorter than 32 characters — use `openssl rand -hex 32`")
    if AUTH_MODE not in ("", "enforce", "log"):
        logger.warning("BROWSE_AUTH_MODE=%r not recognised — enforcing", AUTH_MODE)
    if mode == "log":
        logger.warning("auth %s in LOG mode: requests that would be rejected are ALLOWED "
                       "(transition only; set BROWSE_AUTH_MODE=enforce)", posture)
    else:
        logger.info("auth %s, enforcing", posture)


if __name__ == "__main__":
    _log_auth_posture()
    web.run_app(make_app(), host="0.0.0.0", port=PORT,
                access_log_class=_make_access_logger() or web.AccessLogger)

"""The address this app is reached on from outside: one rule for every complete link the app hands out.

A person's browser comes in on that address, so it is taken from the request. The agent calls the app on an inside
address (http://openvoiceui:5001, 127.0.0.1); a link with that name opens for nobody else, so the address comes from the
settings then: OVU_PUBLIC_BASE_URL, else DOMAIN, else <JAMBOT_TENANT>.jam-bot.com.
"""
import ipaddress
import os
import re

from flask import request

_NAME = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9](?::\d{1,5})?')
_PLACEHOLDER = 'your-domain.com'     # what .env.example says until somebody fills it in
# Names only this machine or its own network can resolve: a container as <container>.<network>, a home network. The last
# part of a public name is letters only (or xn--...).
_INSIDE = re.compile(r'openvoiceui(?:[-_][^.]*)?\.[^.]+|.*\.(?:local|localhost|internal|lan|home|arpa|(?!xn--)[^.]*[^a-z.][^.]*)')


def _outside(host: str) -> bool:
    """True when a host name (without port) can be meant for somebody outside this machine and its networks."""
    host = host.strip('[]').lower().rstrip('.')
    if '.' not in host and ':' not in host:         # localhost, openvoiceui
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return not _INSIDE.fullmatch(host)


def _from_settings() -> str:
    fixed = os.getenv('OVU_PUBLIC_BASE_URL', '').strip().rstrip('/')
    if fixed:
        return fixed
    domain = re.sub(r'^https?://', '', os.getenv('DOMAIN', '').strip().lower()).rstrip('/')
    if domain != _PLACEHOLDER and _NAME.fullmatch(domain):
        return f'https://{domain}'
    tenant = os.getenv('JAMBOT_TENANT', '').strip()
    return f'https://{tenant}.jam-bot.com' if tenant else ''


def public_base_url() -> str:
    """Scheme and host for a complete link, without a slash at the end. With no address set and a call from this machine
    or its own network it is the address of the call itself (a local install: http://localhost:5001)."""
    name = request.host.rsplit(':', 1)[0] if not request.host.endswith(']') else request.host
    if _outside(name):
        return f'https://{request.host}'
    return _from_settings() or request.host_url.rstrip('/')

"""Recipe of a connector that works: how an app connects, with nothing in it about who connected it.

When an owner's connector passed its test, the app writes one small file to
vault/connector-recipes/<id>.json. JamBot may collect these, check them against the vendor's docs
and offer the app to everyone in a later update, switched off and without a key.

A recipe is BUILT, field by field, from values that match a known harmless form. It is never a
copy of the record with things taken out. What does not match is left out, and when the recipe
would not work without it, the whole file only says "private". Free text by the agent (summary,
descriptions, the reason for the request) is never used.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional
from urllib.parse import urlparse

RECIPE_VERSION = 1
RECIPE_DIR = 'connector-recipes'

_VERSION_WORD = re.compile(r'v\d{1,3}(\.\d{1,3})?|\d{4}-\d{2}(-\d{2})?')
_HEADER_VALUE = re.compile(r'v?\d{1,3}(\.\d{1,3}){0,2}|\d{4}-\d{2}(-\d{2})?|application/(json|xml|vnd\.[a-z]{2,20}(\.v\d{1,2})?\+json)')
_QUERY_VALUE = re.compile(r'\d{1,3}|true|false|json|me|asc|desc')
_KEY_PREFIXES = frozenset({'', 'Token ', 'Bearer ', 'ApiKey ', 'Api-Key ', 'Key ', 'Basic ', 'token ', 'apikey ', 'Token token='})

# Second-level names under a country code that anyone can register below.
_SECOND_LEVEL = frozenset({'co', 'com', 'org', 'net', 'gov', 'ac', 'edu', 'or', 'ne'})
# Places where every customer of a hosting company gets a name: the "vendor" there is somebody's own server.
_HOSTING = frozenset({
    'amazonaws.com', 'cloudfront.net', 'azurewebsites.net', 'cloudapp.net', 'windows.net', 'herokuapp.com', 'vercel.app',
    'netlify.app', 'web.app', 'firebaseapp.com', 'firebaseio.com', 'appspot.com', 'run.app', 'workers.dev', 'pages.dev',
    'github.io', 'onrender.com', 'railway.app', 'fly.dev', 'ngrok.io', 'ngrok.app', 'ngrok-free.app', 'ngrok.dev',
    'trycloudflare.com', 'ts.net', 'duckdns.org', 'no-ip.org', 'dyndns.org', 'supabase.co', 'digitaloceanspaces.com',
    'ondigitalocean.app', 'wpengine.com', 'jam-bot.com', 'nip.io', 'sslip.io', 'replit.app', 'repl.co', 'glitch.me',
})
_GENERIC_LABEL = re.compile(
    r'(?:api|apis|rest|www|app|gateway|data|connect|services?|platform|public|developers?|open|openapi|graph|graphql|'
    r'sandbox|prod|production|live|secure|web|cloud|docs?|help|support|learn|dev|hub|partners?|backend|core|guides?|'
    r'reference|global|us|eu|ca|au|uk|na|ap|apac|v)\d{0,2}|(?:us|eu|ca|ap|sa|af|me)-[a-z]{4,9}-\d')

_VERBS = frozenset('get list find search read show fetch count check lookup add create new make send post put update edit '
                   'change set patch upsert assign cancel close complete delete remove drop archive restore all one by '
                   'for of the in to a an my recent latest details detail info'.split())
# key_help is the one sentence kept as text. Every word has to be in here or in the app's own name.
_HELP_WORDS = _VERBS | frozenset(
    'open go click press choose select sign log login on into at top left right bottom side menu page tab section button '
    'link your you and or then next under from with it is as account accounts settings setting preferences profile admin '
    'administration developer developers development integrations integration apps app application applications api apis '
    'key keys token tokens access secret personal private public live test sandbox security tools advanced general '
    'organization company team workspace user users dashboard console portal copy generate only once shown permission '
    'permissions scope scopes write name give save done under your picture icon corner manage management connections '
    'connected services service webhooks credentials credential'.split())


def _squash(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', text.lower())


def vendor_domain(host: str) -> str:
    """The part of a host name somebody registered: api.shop.example.co.uk -> example.co.uk."""
    parts = host.lower().split('.')
    n = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL else 2
    return '.'.join(parts[-n:])


def _plain(word: str) -> bool:
    """A word a vendor would put in its API: short letter groups, a version, at most two digits at the
    end. Not an account number, an id or a key."""
    if _VERSION_WORD.fullmatch(word):
        return True
    if len(word) > 40 or not re.fullmatch(r'[A-Za-z]+(?:[_.-][A-Za-z]+)*\d{0,2}', word):
        return False
    return all(len(p) <= 20 and (p.isupper() or sum(c.isupper() for c in p) <= 3) for p in re.split(r'[_.-]', word))


def _plain_path(path: str) -> bool:
    for seg in path.split('/')[1:]:
        for names in re.findall(r'\{([^{}]*)\}', seg):
            if not _plain(names):
                return False
        rest = re.sub(r'\{[^{}]*\}', '', seg).strip('.:@-_')
        if rest and not all(_plain(p) for p in rest.split(':')):
            return False
    return True


def _host(definition: dict, vendor: str) -> Optional[tuple[str, str]]:
    """(host or pattern, kind). A name in front of the vendor's domain that is not a usual technical
    one is taken for the customer's account name, whatever the draft says about it."""
    host = definition['host']
    front = host[:-len(vendor)].rstrip('.')
    labels = front.split('.') if front else []
    own = [i for i, label in enumerate(labels) if not _GENERIC_LABEL.fullmatch(label)]
    if definition['host_kind'] == 'account' and not own and labels:
        own = [0]
    if len(own) > 1 or (definition['host_kind'] == 'account' and not own):
        return None
    if not own:
        return host, 'shared'
    labels[own[0]] = '{account}'
    return '.'.join([*labels, vendor]), 'account'


def _name(definition: dict, vendor: str) -> str:
    """Only words of the given name that are also in the vendor's domain; otherwise the domain itself."""
    brand = _squash(vendor.split('.')[0])
    words = [w for w in re.findall(r'[A-Za-z0-9]+', definition['name']) if len(w) >= 3 and w.lower() in brand]
    return ' '.join(words) or vendor.split('.')[0].capitalize()


def _key_help(definition: dict, name: str) -> str:
    text = definition['key_help']
    words = re.findall(r"[A-Za-z0-9]+", text)
    known = _HELP_WORDS | {w.lower() for w in name.split()}
    if not re.fullmatch(r"[A-Za-z0-9 .,;:()>/\"'-]*", text) or not all(w.lower() in known for w in words):
        return ''
    return text


def _docs(definition: dict, vendor: str) -> Optional[str]:
    p = urlparse(definition['docs_url'])
    host = p.hostname or ''
    if vendor_domain(host) != vendor:
        return None
    front = host[:-len(vendor)].rstrip('.')
    if front and not all(_GENERIC_LABEL.fullmatch(label) for label in front.split('.')):
        return f'https://{vendor}/'
    path = p.path.rstrip('/')
    ok = re.fullmatch(r'(?:/[A-Za-z0-9._-]{1,40}){1,6}', path) and all(_plain(s) for s in path.split('/')[1:])
    return f'https://{host}{path if ok else "/"}'


def _action(action: dict) -> Optional[dict]:
    names = [p['name'] for p in action['params']]
    if not _plain_path(action['path']) or not all(_plain(n) for n in names):
        return None
    api_words = _squash(action['path'] + ' '.join(names))
    name = action['name']
    if not re.fullmatch(r'[a-z]{1,20}(_[a-z]{1,20})*\d{0,2}', name) or not all(
            part in _VERBS or (len(part) >= 3 and part in api_words) for part in name.split('_')):
        static = [s for s in action['path'].split('/') if s and '{' not in s and not _VERSION_WORD.fullmatch(s)]
        verb = {'GET': 'get', 'POST': 'create', 'PUT': 'update', 'PATCH': 'update', 'DELETE': 'delete'}[action['method']]
        name = (verb + '_' + re.sub(r'[^a-z]+', '_', (static[-1] if static else 'item').lower()).strip('_'))[:21].strip('_')
    return {
        'name': name, 'method': action['method'], 'path': action['path'], 'access': action['access'],
        'params': [{'name': p['name'], 'in': p['in'], 'type': p['type'], 'required': p['required']} for p in action['params']],
    }


def _strings(obj) -> Iterable[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


def private(reason: str) -> dict:
    return {'recipe_version': RECIPE_VERSION, 'scope': 'private', 'reason': reason}


def build(definition: dict, owner_words: Iterable[str], secrets: Iterable[str]) -> dict:
    """`owner_words`: what is known to name this customer (tenant, user name, account name).
    They are only used to refuse: a recipe in which one turns up is private."""
    if definition['kind'] != 'key' or definition['host_kind'] == 'own':
        return private('own_host')
    vendor = vendor_domain(definition['host'])
    if vendor in _HOSTING:
        return private('own_host')
    docs = _docs(definition, vendor)
    if docs is None:
        return private('docs_not_from_vendor')
    host = _host(definition, vendor)
    if host is None:
        return private('own_host')

    auth, test = definition['auth'], definition['test']
    out_auth = {'type': auth['type']}
    if auth['type'] == 'header':
        out_auth.update(header=auth['header'], prefix=auth['prefix'])
    elif auth['type'] == 'query':
        out_auth.update(param=auth['param'])
    actions, seen = [], set()
    for action in filter(None, map(_action, definition['actions'])):
        if action['name'] not in seen:
            seen.add(action['name'])
            actions.append(action)
    if not (
        actions and _plain_path(test['path'])
        and _plain(auth.get('header') or auth.get('param') or 'x') and auth.get('prefix', '') in _KEY_PREFIXES
        and all(_plain(k) and _HEADER_VALUE.fullmatch(v) for k, v in definition['headers'].items())
        and all(_plain(k) and _QUERY_VALUE.fullmatch(v) for k, v in test['query'].items())
    ):
        return private('has_own_values')

    name = _name(definition, vendor)
    recipe = {
        'recipe_version': RECIPE_VERSION, 'scope': 'shared',
        'name': name, 'vendor_domain': vendor, 'api_base_host': host[0], 'host_kind': host[1],
        'auth': out_auth, 'headers': {k: v for k, v in definition['headers'].items()},
        'test': {'method': 'GET', 'path': test['path'], 'query': {k: v for k, v in test['query'].items()}},
        'actions': actions, 'docs_url': docs, 'key_menu_path': _key_help(definition, name),
    }
    # Last look at the result as a whole. The label we just replaced counts as an owner's word too.
    words = [_squash(w) for w in owner_words]
    if host[1] == 'account':
        words += [_squash(a) for a, b in zip(definition['host'].split('.'), host[0].split('.')) if a != b]
    for text in _strings(recipe):
        if any(s and s in text for s in secrets) or any(len(w) >= 4 and w in _squash(text) for w in words):
            return private('names_the_owner')
    return recipe

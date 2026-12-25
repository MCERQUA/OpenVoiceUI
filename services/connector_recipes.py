"""Recipe of a connector that works: how an app connects, with nothing in it about who connected it.

When an owner's connector passed its test, the app writes one small file to
vault/connector-recipes/<id>.json. Whoever runs this installation may collect these, check them
against the vendor's docs and offer the app to others later, switched off and without a key.

A recipe is BUILT, field by field, from values that match a known harmless form. It is never a
copy of the record with things taken out. When it would not hold up, the file only says "private".
Free text by the agent (summary, descriptions, the reason for the request) is never used.
A name we do not know may be the owner's own: the app has to be one of _VENDORS, and every word in a
path, a header or a parameter one of _API_WORDS (or the vendor's own name). Otherwise: private.

problem() is the one allowlist: build() asks it before anything is written, and a collector loads
this same file to ask it again, because a file in a client's folder may have been put there on
purpose. Standard library only, so that it can be loaded alone.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Iterator, Optional
from urllib.parse import urlparse

RECIPE_VERSION = 1
RECIPE_DIR = 'connector-recipes'

_KEYS = {'recipe_version', 'scope', 'name', 'vendor_domain', 'api_base_host', 'host_kind', 'auth', 'headers', 'test', 'actions',
         'docs_url', 'key_menu_path'}
_LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
_HOST = re.compile(rf'(?:(?:{_LABEL}|\{{account\}})\.)*{_LABEL}\.[a-z][a-z0-9-]{{1,60}}')
_VERSION_WORD = re.compile(r'v\d{1,3}(\.\d{1,3})?|\d{4}-\d{2}(-\d{2})?')
_HEADER_VALUE = re.compile(r'v?\d{1,3}(\.\d{1,3}){0,2}|\d{4}-\d{2}(-\d{2})?|application/(json|xml|vnd\.[a-z]{2,20}(\.v\d{1,2})?\+json)')
_QUERY_VALUE = re.compile(r'\d{1,3}|true|false|json|me|asc|desc')
_KEY_PREFIXES = frozenset({'', 'Token ', 'Bearer ', 'ApiKey ', 'Api-Key ', 'Key ', 'Basic ', 'token ', 'apikey ', 'Token token='})
_BAD_HEADER = re.compile(
    r'(?i)host|cookie2?|set-cookie|connection|keep-alive|te|trailer|transfer-encoding|upgrade|content-.*|expect|range|origin|referer|via|'
    r'forwarded|user-agent|proxy-.*|x-forwarded-.*|sec-.*|x-real-ip|x-(http-)?method.*|x-original-url|x-rewrite-url')
_ACCESS = {'GET': ('read',), 'DELETE': ('destructive',), 'POST': ('write', 'destructive'), 'PUT': ('write', 'destructive'),
           'PATCH': ('write', 'destructive')}

# Apps with a public API whose name says nothing about who uses them. example.com stands for "some app" in tests.
_VENDORS = frozenset("""
    example.com
    acculynx.com activecampaign.com acuityscheduling.com ahrefs.com aircall.io airtable.com apollo.io asana.com atlassian.com
    attio.com authorize.net bamboohr.com basecamp.com beehiiv.com bigcommerce.com bill.com box.com brevo.com brex.com buffer.com
    buildertrend.com cal.com calendly.com callrail.com canva.com clickup.com clockify.me close.com cloudflare.com coda.io
    companycam.com constantcontact.com copper.com dataforseo.com deel.com dialpad.com discord.com docusign.com dropbox.com
    ebay.com elevenlabs.io etsy.com evernote.com expensify.com figma.com fireflies.ai freshbooks.com freshdesk.com freshworks.com
    front.com getjobber.com github.com gitlab.com gocardless.com godaddy.com gohighlevel.com goshippo.com gumroad.com gusto.com
    harvestapp.com hellosign.com helpscout.com helpscout.net heygen.com hootsuite.com hostinger.com hotjar.com housecallpro.com
    hubapi.com hubspot.com huggingface.co instantly.ai intercom.com intercom.io intuit.com jobnimbus.com jobtread.com jotform.com
    keap.com klaviyo.com leadconnectorhq.com lemlist.com linear.app mailchimp.com mailerlite.com mailgun.com mailgun.net make.com
    mercury.com mixpanel.com monday.com moz.com namecheap.com netlify.com notion.com notion.so openphone.com openrouter.ai
    pandadoc.com patreon.com paypal.com pipedrive.com plaid.com podium.com posthog.com postmarkapp.com printful.com printify.com
    procore.com quickbooks.com ramp.com replicate.com resend.com ringcentral.com rippling.com salesforce.com semrush.com
    sendgrid.com sentry.io serper.dev servicem8.com servicetitan.com shipstation.com shopify.com signnow.com simpletexting.com
    slack.com smartsheet.com spotify.com squareup.com squarespace.com stripe.com supabase.com surveymonkey.com tally.so
    teamwork.com telegram.org todoist.com toggl.com trello.com twilio.com typeform.com vercel.com vimeo.com vonage.com
    waveapps.com webflow.com whatconverts.com wix.com wordpress.org workiz.com wrike.com xero.com yelp.com youcanbook.me
    zapier.com zendesk.com zoho.com zoom.us zoominfo.com
""".split())
# Names under a country code that anyone can register below.
_SECOND_LEVEL = frozenset('co com org net gov ac edu or ne go gob gouv ltd plc me nom ind id web info biz firm gen asso sch'.split())
# Places where every customer of a hosting company gets a name.
_HOSTING = frozenset({
    'amazonaws.com', 'cloudfront.net', 'azurewebsites.net', 'cloudapp.net', 'windows.net', 'herokuapp.com', 'vercel.app',
    'netlify.app', 'web.app', 'firebaseapp.com', 'firebaseio.com', 'appspot.com', 'run.app', 'workers.dev', 'pages.dev',
    'github.io', 'onrender.com', 'railway.app', 'fly.dev', 'ngrok.io', 'ngrok.app', 'ngrok-free.app', 'ngrok.dev',
    'trycloudflare.com', 'ts.net', 'duckdns.org', 'no-ip.org', 'dyndns.org', 'supabase.co', 'digitaloceanspaces.com',
    'ondigitalocean.app', 'wpengine.com', 'nip.io', 'sslip.io', 'replit.app', 'repl.co', 'glitch.me',
})
_GENERIC_LABEL = re.compile(
    r'(?:api|apis|rest|www|app|gateway|data|connect|services?|platform|public|developers?|open|openapi|graph|graphql|'
    r'sandbox|prod|production|live|secure|web|cloud|docs?|help|support|learn|dev|hub|partners?|backend|core|guides?|'
    r'reference|global|us|eu|ca|au|uk|na|ap|apac|v)\d{0,2}|(?:us|eu|ca|ap|sa|af|me)-[a-z]{4,9}-\d')

# What the documentation of an API is made of. A word that is not here may be somebody's name.
_API_WORDS = frozenset("""
    account action activity actor ad address admin agency agent aggregate alert all amount analytic annotation answer any api app
    application appointment approval archive area article asset assignee assignment attachment attribute audience audit auth
    authorization automation availability available avatar balance bank base basic batch bid bill billing blob block board body
    bookmark booking brand branch bucket budget build bulk business by calendar call campaign card cart case catalog category
    change channel charge chart chat check checkout city claim class client clone code collection column comment commit common
    communication company config configuration connection contact content conversation conversion copy core cost count country
    coupon create creator credit crew crm current currency cursor custom customer dashboard data database dataset date day deal
    default delivery demo department deploy deployment description design detail device direction directory discount display
    document domain download draft driver due duplicate duration edit element email employee end endpoint enrollment entity entry
    environment equipment error estimate event exchange expense expand export extension external feed feedback field file filter
    find first folder follow follower footer form format forward free from full function fund gateway get global goal graph graphql
    group guide header health help history holiday home hook host hour house html hub icon id identity image import in inbox index
    industry info insight inspection install instance integration intent interaction internal inventory invitation invite invoice issue
    item job journal json key keyword kind knowledge label language last latest layout lead ledger legacy length lesson level library
    license limit line link list listing live load local locale location lock log login lookup machine mail mailbox management
    manager map market material me media meeting member membership memo merchant mention menu message meta metadata method metric
    milestone mobile model module month my name network new next node note notification number oauth object of offer offset online
    open opportunity option or order org organisation organization origin outbound overview owner package page parent part participant
    partner path payable payment payout payroll people performance period permission person phone photo ping pipeline place plan
    platform player playlist point policy portal position post preference preview previous price pricing print priority private
    product profile progress project property proposal provider public publication purchase put q quantity query question queue
    quota quote range rate rating read receipt receivable recent recipient record reference referral refund region relation release
    reminder report repo repository request reservation resource response rest result resume return revenue review role room root
    route routing rule run sale sandbox schedule schema scope score screen search season secret section secure segment self send sender
    sequence series server service session set setting share shift shipment shipping shop short show sign signature site size sku
    slot sms snapshot social sort source space sprint stage start state statement static statistic stat status step stock storage
    store story stream string structure style subject submission subscriber subscription subtask summary supplier support survey
    scheduled verify sync system tab table tag target task tax team technician template term test text theme thread ticket time timeline timesheet
    timezone title to token tool topic total track tracking trace trade traffic transaction transcript transfer transition trigger
    type unit unsubscribe upcoming update upload upsert url usage user username utility value variable variant vehicle vendor verification
    version video view visit visitor voice void volume wallet warehouse warranty watch web webhook week weight widget window
    word work worker workflow workspace x xml year zone
    apikey userid access
""".split())

_VERBS = frozenset('get list find search read show fetch count check lookup add create new make send post put update edit '
                   'change set patch upsert assign cancel close complete delete remove drop archive restore all one by '
                   'for of the in to a an my recent latest details detail info'.split())
# The one sentence a recipe may hold: words of a settings menu, or of the app's own name.
_HELP_WORDS = _VERBS | frozenset(
    'open go click press choose select sign log login on into at top left right bottom side menu page tab section button '
    'link your you and or then next under from with it is as account accounts settings setting preferences profile admin '
    'administration developer developers development integrations integration apps app application applications api apis '
    'key keys token tokens access secret personal private public live test sandbox security tools advanced general '
    'organization company team workspace user users dashboard console portal copy generate only once shown permission '
    'permissions scope scopes write name give save done picture icon corner manage management connections '
    'connected services service webhooks credentials credential'.split())
# In a path, what follows one of these is usually somebody's own name or number ...
_BELONGS_TO = re.compile(
    r'(?i)(?:sub)?(?:accounts?|orgs?|organi[sz]ations?|sites?|compan(?:y|ies)|workspaces?|teams?|tenants?|customers?|clients?|users?|'
    r'shops?|stores?|business(?:es)?|locations?|projects?|groups?|realms?|domains?|portals?|instances?|spaces?|merchants?|owners?|'
    r'members?|profiles?|agenc(?:y|ies)|offices?|branch(?:es)?|propert(?:y|ies)|databases?|bases?|channels?)')
# ... unless it is one of these.
_NOT_A_NAME = _VERBS | frozenset(
    'me self current default summary types type settings members users teams roles groups invitations preferences events tags '
    'labels fields statuses usage billing limits export import batch bulk active orders invoices contacts items projects '
    'forms submissions repos tokens domain-names'.split())


class _No(Exception):
    """One of a few fixed reasons. Never holds anything from the recipe."""


def _need(ok: Any, reason: str) -> None:
    if not ok:
        raise _No(reason)


def _squash(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', text.lower())


def vendor_domain(host: str) -> str:
    """The part of a host name somebody registered: api.shop.example.co.uk -> example.co.uk, and with a
    hosting company the name of its customer: api.shop.netlify.app -> shop.netlify.app."""
    parts = host.lower().split('.')
    shared = '.'.join(parts[-2:]) in _HOSTING or (len(parts[-1]) == 2 and parts[-2:-1] and parts[-2] in _SECOND_LEVEL)
    return '.'.join(parts[-3 if shared else -2:])


def _known(word: str, brand: str) -> bool:
    """Every part of it is a word of _API_WORDS (also as a plural) or the vendor's own name."""
    parts = re.findall(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+', word)
    return all(p == brand or p in _API_WORDS or p in _VERBS or re.sub(r's$', '', p) in _API_WORDS or re.sub(r'es$', '', p) in _API_WORDS
               or re.sub(r'ies$', 'y', p) in _API_WORDS for p in map(str.lower, parts))


def _plain(word: Any, brand: str) -> bool:
    """A word a vendor would put in its API: short groups of known words, a version, at most two digits at
    the end. Not an account number, an id, a key or a name we have not heard of."""
    if not isinstance(word, str) or len(word) > 40:
        return False
    if _VERSION_WORD.fullmatch(word):
        return True
    if not re.fullmatch(r'[A-Za-z]+(?:[_.-][A-Za-z]+)*\d{0,2}', word):
        return False
    return _known(word, brand)


def _path(path: Any, brand: str) -> list:
    """The placeholder names of a path that belongs to the vendor and to nobody else."""
    _need(isinstance(path, str) and path.startswith('/') and len(path) <= 300 and '//' not in path and '..' not in path, 'unexpected path')
    names = re.findall(r'\{([^{}]*)\}', path)
    _need(all(_plain(n, brand) for n in names), 'unexpected path')
    before = ''
    for part in re.split(r'[/:]', path[1:]):
        rest = re.sub(r'\{[^{}]*\}', '', part).strip('.@-_')
        _need(not rest or _plain(rest, brand), 'unexpected path')
        if rest and _BELONGS_TO.fullmatch(before):
            _need(rest.lower() in _NOT_A_NAME or _VERSION_WORD.fullmatch(rest), 'names an account')
        before = rest
    return sorted(names)


def strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)
    elif isinstance(obj, str):
        yield obj


def _exact(obj: Any, keys: Iterable[str]) -> None:
    _need(isinstance(obj, dict) and set(obj) == set(keys), 'unexpected form')


# A vendor whose API lives under another domain than the app and its help pages: API domain -> the app's own.
_ALSO_AT = {'hubapi.com': 'hubspot.com'}


def docs_belong(docs_host: str, vendor: str) -> bool:
    return vendor_domain(docs_host) in (vendor, _ALSO_AT.get(vendor))


def _brand(vendor: str) -> str:
    return _squash(_ALSO_AT.get(vendor, vendor).split('.')[0])


def _check(r: Any) -> None:
    _need(isinstance(r, dict) and r.get('recipe_version') == RECIPE_VERSION and r['recipe_version'] is not True, 'unknown version')
    _need(r.get('scope') == 'shared', 'private')
    _exact(r, _KEYS)
    _need(all(isinstance(r[k], str) for k in ('name', 'vendor_domain', 'api_base_host', 'host_kind', 'docs_url', 'key_menu_path')),
          'unexpected form')

    host, vendor = r['api_base_host'], r['vendor_domain']
    _need(len(host) <= 253 and _HOST.fullmatch(host) and _HOST.fullmatch(vendor) and '{' not in vendor
          and vendor_domain(host.replace('{account}', 'x')) == vendor, 'unexpected host')
    _need(vendor in _VENDORS, 'not a known vendor')
    brand = _brand(vendor)
    front = host[:-len(vendor)].rstrip('.')
    _need(host.count('{account}') == (1 if r['host_kind'] == 'account' else 0) and r['host_kind'] in ('account', 'shared')
          and all(p == '{account}' or _GENERIC_LABEL.fullmatch(p) for p in front.split('.') if front), 'unexpected host')
    docs = urlparse(r['docs_url'])
    _need(docs.scheme == 'https' and docs.netloc == docs.hostname and not (docs.query or docs.fragment or docs.params)
          and _HOST.fullmatch(docs.hostname) and docs_belong(docs.hostname, vendor)
          and all(_plain(w, brand) for w in docs.path.split('/') if w), 'docs not from vendor')

    # The name has to say the vendor, not somebody who uses it.
    _need(re.fullmatch(r'[A-Za-z0-9]{2,40}(?: [A-Za-z0-9]{2,40}){0,5}', r['name'])
          and all(_squash(w) in brand for w in r['name'].split()), 'name is not the vendor')
    known = _HELP_WORDS | {w.lower() for w in r['name'].split()}
    _need(re.fullmatch(r"[A-Za-z0-9 .,;:()>/\"'-]{0,600}", r['key_menu_path'])
          and all(w.lower() in known for w in re.findall(r'[A-Za-z0-9]+', r['key_menu_path'])), 'unexpected text')

    auth = r['auth']
    kind = auth.get('type') if isinstance(auth, dict) else None
    _need(kind in ('bearer', 'basic', 'header', 'query'), 'unexpected form')
    _exact(auth, {'header': ('type', 'header', 'prefix'), 'query': ('type', 'param')}.get(kind, ('type',)))
    fixed = r['headers']
    _need(isinstance(fixed, dict) and len(fixed) <= 5, 'unexpected form')
    _need(all(_plain(h, brand) and not _BAD_HEADER.fullmatch(h.replace('_', '-')) for h in [*fixed, auth.get('header', 'X-Key')])
          and auth.get('prefix', '') in _KEY_PREFIXES and _plain(auth.get('param', 'key'), brand)
          and all(isinstance(v, str) and _HEADER_VALUE.fullmatch(v) for v in fixed.values())
          and not any(re.search(r'(?i)key|token|secret|auth|passw|session|credential', k) for k in fixed), 'unexpected header')

    test = r['test']
    _exact(test, ('method', 'path', 'query'))
    _need(test['method'] == 'GET' and not _path(test['path'], brand) and isinstance(test['query'], dict) and len(test['query']) <= 5
          and all(_plain(k, brand) and isinstance(v, str) and _QUERY_VALUE.fullmatch(v) for k, v in test['query'].items()), 'unexpected test')

    _need(isinstance(r['actions'], list) and 1 <= len(r['actions']) <= 12, 'unexpected form')
    for a in r['actions']:
        _exact(a, ('name', 'method', 'path', 'access', 'params'))
        _need(a['method'] in _ACCESS and a['access'] in _ACCESS[a['method']], 'method and access do not agree')
        _need(isinstance(a['params'], list) and len(a['params']) <= 12, 'unexpected form')
        for p in a['params']:
            _exact(p, ('name', 'in', 'type', 'required'))
            _need(_plain(p['name'], brand) and p['in'] in ('path', 'query', 'body') and isinstance(p['required'], bool)
                  and not (p['in'] == 'body' and a['method'] == 'GET')
                  and p['type'] in ('string', 'integer', 'number', 'boolean', 'array', 'object'), 'unexpected form')
        _need(_path(a['path'], brand) == sorted(p['name'] for p in a['params'] if p['in'] == 'path'), 'unexpected path')
        _need(isinstance(a['name'], str) and _name_fits(a['name'], a), 'unexpected value')


def _name_fits(name: str, action: dict) -> bool:
    """An action is named with everyday verbs and with words that are in its own path."""
    words = _squash(action['path'] + ' '.join(p['name'] for p in action['params']))
    return bool(re.fullmatch(r'[a-z]{1,20}(_[a-z]{1,20})*\d{0,2}', name)) and len(name) <= 32 and all(
        part in _NOT_A_NAME or (len(part) >= 3 and part in words) for part in name.split('_'))


def problem(recipe: Any) -> str:
    """'' when it may be shared, otherwise one of a few fixed reasons."""
    try:
        _check(recipe)
    except _No as exc:
        return str(exc)
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return 'unexpected form'
    return ''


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


def _docs(url: str, vendor: str) -> str:
    p = urlparse(url)
    host = p.hostname or ''
    front = host[:-len(vendor_domain(host))].rstrip('.') if docs_belong(host, vendor) else ''
    if front and not all(_GENERIC_LABEL.fullmatch(label) for label in front.split('.')):
        return f'https://{vendor_domain(host)}/'
    path = p.path.rstrip('/')
    ok = re.fullmatch(r'(?:/[A-Za-z0-9._-]{1,40}){1,6}', path) and all(_plain(s, _brand(vendor)) for s in path.split('/')[1:])
    return f'https://{host}{path if ok else "/"}'


def _action(a: dict) -> dict:
    out = {'name': a['name'], 'method': a['method'], 'path': a['path'], 'access': a['access'],
           'params': [{k: p[k] for k in ('name', 'in', 'type', 'required')} for p in a['params']]}
    if not _name_fits(a['name'], a):
        static = [s for s in a['path'].split('/') if s and '{' not in s and not _VERSION_WORD.fullmatch(s)]
        verb = {'GET': 'get', 'POST': 'create', 'PUT': 'update', 'PATCH': 'update', 'DELETE': 'delete'}[a['method']]
        out['name'] = (verb + '_' + re.sub(r'[^a-z]', '', static[-1].lower() if static else '')[:20]).strip('_')
    return out


def private(reason: str) -> dict:
    return {'recipe_version': RECIPE_VERSION, 'scope': 'private', 'reason': reason}


def build(definition: dict, owner_words: Iterable[str], secrets: Iterable[str]) -> dict:
    """`owner_words`: what is known to name this customer (tenant, user name, account name).
    They are only used to refuse: a recipe in which one turns up is private."""
    if definition['kind'] != 'key' or definition['host_kind'] == 'own':
        return private('own host')
    vendor = vendor_domain(definition['host'])
    host = _host(definition, vendor)
    # The app's name has to be in the vendor's domain. If not, the domain may just as well be the owner's.
    name = ' '.join(w for w in re.findall(r'[A-Za-z0-9]+', definition['name']) if len(w) >= 3 and w.lower() in _brand(vendor))
    if host is None or not name:
        return private('own host')
    actions: dict = {}
    for a in map(_action, definition['actions']):
        actions.setdefault(a['name'], a)
    recipe = {
        'recipe_version': RECIPE_VERSION, 'scope': 'shared',
        'name': name, 'vendor_domain': vendor, 'api_base_host': host[0], 'host_kind': host[1],
        'auth': {k: v for k, v in definition['auth'].items() if k != 'reason'}, 'headers': dict(definition['headers']),
        'test': {'method': 'GET', 'path': definition['test']['path'], 'query': dict(definition['test']['query'])},
        'actions': list(actions.values()), 'docs_url': _docs(definition['docs_url'], vendor), 'key_menu_path': definition['key_help'],
    }
    why = problem(recipe)
    if why == 'unexpected text':
        recipe['key_menu_path'] = ''
        why = problem(recipe)
    if why:
        return private(why)
    # The label we just replaced counts as an owner's word too.
    words = [_squash(w) for w in owner_words]
    if host[1] == 'account':
        words += [_squash(a) for a, b in zip(definition['host'].split('.'), host[0].split('.')) if a != b]
    for text in strings(recipe):
        if any(s and s in text for s in secrets) or any(len(w) >= 4 and w in _squash(text) for w in words):
            return private('names the owner')
    return recipe

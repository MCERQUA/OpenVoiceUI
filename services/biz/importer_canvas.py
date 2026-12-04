"""Importer adapter: a tenant's legacy canvas `_data` stores, placed by a mapping document.

Canvas pages built before the common backend kept business records as whole JSON files under
`openvoiceui/canvas-pages/_data/<store>.json` (design section 1: "it is not a backend"). Every tenant
shaped them differently, so the engine does not guess: the tenant (its coder, its agent, the host)
supplies a MAPPING document and this adapter applies it. The engine owns the rules; the mapping only
says where things go.

Sources (keys of the import bundle, relative to the tenant root):
  openvoiceui/canvas-pages/_data/<store>.json                one legacy store each (top level only)
  openclaw/workspace/[<dir>/...]import-mapping.json          the mapping (exactly one per run)

Mapping document (format "jambot-canvas-data-mapping/1"):
  {"format": "jambot-canvas-data-mapping/1",
   "stores": [ENTRY, ...],                 processed in this order (a ref may only point at an EARLIER entry)
   "counter_seed": [SEED, ...]}            optional

  ENTRY = {"store": "<name>",              the file _data/<name>.json (a bare name: no '/', no '..')
           "items": "<path>",              optional dotted path to the list inside the file ("" = the file is the list)
           "single": true,                 optional: the value at `items` is ONE record, not a list
                                           (a keyed object of records at `items` is read as its values)
           "name": "<entry name>",         optional, default "<store>" or "<store>.<items>"; refs use it
           "collection": "<collection>",   must exist in this tenant's LIVE schema (core + enabled packs + overlay)
           "id": "<path>" | ["<path>", ...] | {"const": "<id>"} | null,
                                           the per-item id (a list is joined with "|"; null = content hash)
           "dedupe": [{"path": "<path>", "transform": "digits"|"lower", "min_len": 7, "last": 10}, ...],
                                           optional: records sharing any token are ONE record (across stores too)
           "fields": {"<target field>": RULE, ...},
           "unmapped_to": "<text field>"}  optional: source fields with no home are kept there as JSON, never lost

  RULE  = "<path>"                               the value at that path, coerced to the target field's type
                                                 ("@" = the whole row; "$file.<path>" = from the top of the file)
        | {"path": p, "transform": t | [t, ...], "map": {...}, "default": v, "scale": x, "divide": x,
           "less_sum_of": {"store": s, "items": p, "path": "qty", "match": "productId"}}
                                                 (less_sum_of: an opening balance = this value less the sum of
                                                 the logged rows whose `match` equals this row's id)
        | {"const": v}
        | {"first": [RULE, ...]}                 the first non-empty
        | {"template": "R-{r} {width}"}          placeholders are paths; empty when every placeholder is empty
        | {"each": {"<sub>": RULE}, "path": p}   a list of objects (one per element of the list at p)
        | {"object": {"<sub>": RULE}}            one object (empty parts dropped)
        | {"ref": "<entry name>" | ["<entry>", ...], "path": p, "on": "@id" | "<target data field>"}
                                                 a link to a record planned by an earlier entry (exactly one
                                                 match links; none or several leave it unlinked, reported)
        any top-level rule may add "is_id": true   this `string` field holds an identifier (see the card rule below)
  transforms: str text num int round bool date datetime digits lower raw neg

  SEED  = {"counter": "job_number_{yy}", "prefix": "{yy}", "pad": 3,
           "pattern": "^(?P<yy>\\d{2})(?P<n>\\d{3})$",      group n is the number; other groups fill the templates
           "from": [{"entry": "<entry name>", "path": "<path>"}, ...]}

Rules this adapter keeps:
  * The mapping is checked against the live schema BEFORE anything is planned. An unknown collection or
    field, a reserved/staff-only/system/route-owned target, a required field left unmapped, a ref to a
    later or unknown entry: every problem is listed and the WHOLE run is refused (409 mapping_invalid).
  * A collection served as a read-through (core `lead`: the platform lead store, design 4.3) is never
    copied into business.db. Its entry is reported as `skipped` with its row count, nothing else.
  * Only the requesting tenant's own bundle is read. Store names are bare names, so a mapping cannot name
    a path; `gather_sources` (for file-reading callers) walks no-follow beneath the tenant root.
  * Never invents data: empty values stay empty, unknown enum words fall to the mapping's own default or
    are rejected by the schema, and source fields nothing maps are counted (or kept via `unmapped_to`).
  * The card-number check (schema.contains_card_number) runs on every imported record, with ONE exception:
    a value that IS the row's identifier. That is the row's own id (the entry's `id` path, unchanged) placed
    into a `string` field or copied as a key inside an `object` field (a whole-row "@" copy keeps its `id`
    key), or a `string` field whose rule says "is_id": true (that source path then counts as an id path too,
    e.g. its key in a whole-row copy). Only the exact id value at that exact place is
    left out of the scan. The same digits in a note, a text field, an `unmapped_to` dump or any other key of
    a copied row are still refused. There is no switch that turns the check off and nothing per tenant.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

MAPPING_FORMAT = 'jambot-canvas-data-mapping/1'
CANVAS_DATA_PREFIX = 'openvoiceui/canvas-pages/_data/'
STORE_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,79}$')
ENTRY_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9_.-]{0,119}$')
PATH_RE = re.compile(r'^[A-Za-z0-9_$@-]{1,80}(\.[A-Za-z0-9_$@-]{1,80}){0,7}$')
CANVAS_SOURCE_RE = re.compile(r'^openvoiceui/canvas-pages/_data/(?P<store>[a-z0-9][a-z0-9_-]{0,79})\.json$')
MAPPING_SOURCE_RE = re.compile(r'^openclaw/workspace/(?:[a-z0-9][a-z0-9_.-]{0,79}/){0,4}import-mapping\.json$')
COUNTER_NAME_RE = re.compile(r'^[a-z][a-z0-9_]{0,40}$')
DEDUPE_NS = 'import:' + CANVAS_DATA_PREFIX.rstrip('/')

MAX_ENTRIES = 200
MAX_ITEMS = 10000
MAX_RULE_DEPTH = 6
MAX_SEED_STEPS = 10000
MAX_FILE_BYTES = 2 * 1024 * 1024

_ENTRY_KEYS = {'store', 'items', 'single', 'name', 'collection', 'id', 'dedupe', 'fields', 'unmapped_to', 'note'}
_RULE_KEYS = {'path', 'transform', 'map', 'default', 'const', 'first', 'template', 'each', 'object', 'ref', 'on',
              'scale', 'divide', 'less_sum_of', 'note', 'is_id'}
_TRANSFORMS = {'str', 'text', 'num', 'int', 'round', 'bool', 'date', 'datetime', 'digits', 'lower', 'raw', 'neg'}
_SEED_KEYS = {'counter', 'prefix', 'pad', 'pattern', 'from', 'note'}
_TOP_KEYS = {'format', 'stores', 'counter_seed', 'notes'}
_STRINGY = {'string', 'text', 'email', 'phone', 'url', 'enum', 'secret'}
_RESERVED = {'id', 'tenant', 'collection', 'version', 'created_at', 'created_by', 'updated_at', 'updated_by',
             'archived_at', 'source', 'data'}
_PLACEHOLDER = re.compile(r'\{([A-Za-z0-9_$@.-]{1,200})\}')


def is_canvas_source(key) -> bool:
    return isinstance(key, str) and bool(CANVAS_SOURCE_RE.match(key))


def is_mapping_source(key) -> bool:
    return isinstance(key, str) and bool(MAPPING_SOURCE_RE.match(key))


def store_source(store: str) -> str:
    return f'{CANVAS_DATA_PREFIX}{store}.json'


# ── reading the tenant's own files (host CLI / any file-reading caller) ──────
def gather_sources(tenant_root, mapping_rel: str) -> dict:
    """{source key: parsed JSON} for one tenant: the mapping plus every store it names.

    Reads ONLY beneath tenant_root, one component at a time, no symlink followed anywhere
    (services/safe_open). A mapping path or a store name that could climb out is refused; a store the
    mapping names that is missing is left out (the plan reports it). Nothing is written.
    """
    from services import safe_open
    from services.biz.importer import ImportRefused
    if not is_mapping_source(mapping_rel):
        raise ImportRefused('mapping_path_refused', 'the mapping must be openclaw/workspace/.../import-mapping.json')
    try:
        mapping = json.loads(safe_open.read_beneath(tenant_root, mapping_rel, max_bytes=MAX_FILE_BYTES))
    except safe_open.UnsafePath as exc:
        raise ImportRefused('path_refused', f'the mapping is not a plain file beneath this tenant ({exc.strerror})')
    except FileNotFoundError:
        raise ImportRefused('no_mapping', 'no mapping file at ' + mapping_rel)
    except ValueError:
        raise ImportRefused('mapping_invalid', 'the mapping file is not JSON')
    out = {mapping_rel: mapping}
    stores = mapping.get('stores') if isinstance(mapping, dict) else None
    for ent in stores if isinstance(stores, list) else []:
        name = ent.get('store') if isinstance(ent, dict) else None
        if not isinstance(name, str) or not STORE_RE.match(name):
            raise ImportRefused('path_refused', f'store name {str(name)[:80]!r} is not a bare store name')
        rel = store_source(name)
        if rel in out:
            continue
        try:
            out[rel] = json.loads(safe_open.read_beneath(tenant_root, rel, max_bytes=MAX_FILE_BYTES))
        except FileNotFoundError:
            continue
        except safe_open.UnsafePath as exc:
            raise ImportRefused('path_refused', f'store {name!r} is not a plain file beneath this tenant '
                                                f'({exc.strerror})')
        except ValueError:
            out[rel] = None             # unreadable JSON: the plan reports it, nothing guessed
    return out


# ── mapping validation (against the live schema) ─────────────────────────────
def _path_ok(p):
    return isinstance(p, str) and (p == '' or bool(PATH_RE.match(p)))


def _entry_name(ent):
    if isinstance(ent.get('name'), str):
        return ent['name']
    items = ent.get('items') or ''
    return ent.get('store', '?') + (f'.{items}' if items else '')


def validate_mapping(mapping, registry) -> list:
    """Every problem with this mapping against this tenant's live schema ([] = valid)."""
    problems = []

    def bad(where, why):
        problems.append({'where': where, 'problem': why})

    if not isinstance(mapping, dict):
        return [{'where': 'mapping', 'problem': 'not an object'}]
    if mapping.get('format') != MAPPING_FORMAT:
        bad('format', f'must be "{MAPPING_FORMAT}"')
    for k in sorted(set(mapping) - _TOP_KEYS):
        bad(str(k)[:60], 'unknown top-level key (allowed: format, stores, counter_seed, notes; a mapping never '
                         'names a tenant or a path)')
    stores = mapping.get('stores')
    if not isinstance(stores, list) or not stores:
        bad('stores', 'must be a non-empty list')
        stores = []
    if len(stores) > MAX_ENTRIES:
        bad('stores', f'more than {MAX_ENTRIES} entries')
        stores = stores[:MAX_ENTRIES]
    seen_names, seen_targets, earlier = set(), set(), {}
    for i, ent in enumerate(stores):
        where = f'stores[{i}]'
        if not isinstance(ent, dict):
            bad(where, 'not an object')
            continue
        for k in sorted(set(ent) - _ENTRY_KEYS):
            bad(f'{where}.{str(k)[:40]}', 'unknown key')
        store = ent.get('store')
        if not isinstance(store, str) or not STORE_RE.match(store):
            bad(f'{where}.store', 'must be a bare store name (a-z 0-9 _ -), never a path')
            continue
        name = _entry_name(ent)
        where = f'{where} ({name})'
        if not isinstance(name, str) or not ENTRY_NAME_RE.match(name):
            bad(where, 'bad entry name')
            continue
        if name in seen_names:
            bad(where, 'entry name used twice: give each entry its own "name"')
        seen_names.add(name)
        if not _path_ok(ent.get('items', '') or ''):
            bad(f'{where}.items', 'must be a dotted path')
        if 'single' in ent and not isinstance(ent['single'], bool):
            bad(f'{where}.single', 'must be true or false')
        coll = ent.get('collection')
        spec = registry.get(coll) if isinstance(coll, str) else None
        if spec is None:
            bad(f'{where}.collection', f'unknown collection {str(coll)[:60]!r} in this business\'s schema '
                                       '(add the custom collection or enable the pack first)')
            continue
        target = (store, ent.get('items') or '', coll)
        if target in seen_targets:
            bad(where, 'the same store, items and collection are mapped twice')
        seen_targets.add(target)
        for flag, why in (('system', 'a system collection'), ('route_owned', 'written only through its own route'),
                          ('staff_only', 'written only by a person on the staff surface'),
                          ('singleton', 'a single record per business (set it once, by hand)')):
            if spec.get(flag):
                bad(f'{where}.collection', f'{coll} is {why}; the importer never writes it')
        fspecs = spec.get('fields') or {}
        idp = ent.get('id', 'id')
        if not (idp is None or _path_ok(idp) and idp or
                isinstance(idp, dict) and set(idp) == {'const'} and isinstance(idp['const'], (str, int)) or
                isinstance(idp, list) and idp and all(_path_ok(p) and p for p in idp)):
            bad(f'{where}.id', 'must be a path, a list of paths, {"const": id} or null (content hash)')
        for j, d in enumerate(ent.get('dedupe') or []):
            if not isinstance(d, dict) or not _path_ok(d.get('path')) or not d.get('path') or \
                    set(d) - {'path', 'transform', 'min_len', 'last'} or \
                    d.get('transform', 'lower') not in ('digits', 'lower'):
                bad(f'{where}.dedupe[{j}]', 'must be {path, transform: digits|lower, min_len?, last?}')
        if 'dedupe' in ent and not isinstance(ent['dedupe'], list):
            bad(f'{where}.dedupe', 'must be a list')
        fields = ent.get('fields')
        if not isinstance(fields, dict) or not fields:
            bad(f'{where}.fields', 'must be a non-empty object')
            fields = {}
        for fname, rule in fields.items():
            fw = f'{where}.fields.{str(fname)[:60]}'
            fs = fspecs.get(fname) if isinstance(fname, str) else None
            if not isinstance(fname, str) or fname in _RESERVED or fname.startswith('_'):
                bad(fw, 'reserved name')
                continue
            if fs is None:
                bad(fw, f'unknown field on {coll} in this business\'s schema (add it as a custom x_ field '
                        'or adopt the library field first)')
                continue
            if fs.get('retired'):
                bad(fw, 'field is retired')
            if fs.get('staff_only'):
                bad(fw, 'field is set only by a person on the staff surface')
            _check_rule(rule, fs, fw, bad, earlier, registry, 0)
            if isinstance(rule, dict) and 'is_id' in rule:
                if rule['is_id'] is not True:
                    bad(f'{fw}.is_id', 'must be true (or left out)')
                elif fs.get('type') != 'string':
                    bad(f'{fw}.is_id', 'only a string field can be typed as an id (text, note and object fields '
                                       'are always checked for card numbers)')
                elif fname == ent.get('unmapped_to'):
                    bad(f'{fw}.is_id', 'the unmapped_to field keeps leftovers, it is never an id')
        if not spec.get('read_through'):
            for req in spec.get('required') or []:
                if req not in fields:
                    bad(f'{where}.fields', f'required field {req!r} of {coll} is not mapped')
        ut = ent.get('unmapped_to')
        if ut is not None:
            if not isinstance(ut, str) or (fspecs.get(ut) or {}).get('type') not in ('text', 'string'):
                bad(f'{where}.unmapped_to', 'must be a text field of the collection (appended after any mapped value)')
        earlier[name] = coll
    seeds = mapping.get('counter_seed')
    if seeds is not None and not isinstance(seeds, list):
        bad('counter_seed', 'must be a list')
        seeds = []
    for i, sd in enumerate(seeds or []):
        w = f'counter_seed[{i}]'
        if not isinstance(sd, dict):
            bad(w, 'not an object')
            continue
        for k in sorted(set(sd) - _SEED_KEYS):
            bad(f'{w}.{str(k)[:40]}', 'unknown key')
        try:
            rx = re.compile(sd.get('pattern') if isinstance(sd.get('pattern'), str) else '(')
            if 'n' not in rx.groupindex:
                bad(f'{w}.pattern', 'needs a named group (?P<n>...) for the number')
        except re.error:
            bad(f'{w}.pattern', 'not a valid regular expression')
            rx = None
        groups = set(rx.groupindex) - {'n'} if rx else set()
        for k in ('counter', 'prefix'):
            v = sd.get(k, '' if k == 'prefix' else None)
            if not isinstance(v, str):
                bad(f'{w}.{k}', 'must be text')
                continue
            used = set(re.findall(r'\{([a-z0-9_]+)\}', v))
            if used - groups:
                bad(f'{w}.{k}', f'uses {sorted(used - groups)} which the pattern does not capture')
            probe = re.sub(r'\{[a-z0-9_]+\}', '00', v)
            if k == 'counter' and not COUNTER_NAME_RE.match(probe):
                bad(f'{w}.counter', 'counter names are lower-case letters, digits and _')
            if k == 'prefix' and not re.match(r'^[A-Za-z0-9-]{0,12}$', probe):
                bad(f'{w}.prefix', 'prefix is up to 12 letters, digits or -')
        pad = sd.get('pad', 0)
        if isinstance(pad, bool) or not isinstance(pad, int) or not 0 <= pad <= 9:
            bad(f'{w}.pad', 'a whole number 0-9')
        frm = sd.get('from')
        if not isinstance(frm, list) or not frm:
            bad(f'{w}.from', 'must be a non-empty list of {entry, path}')
            frm = []
        for j, f in enumerate(frm):
            if not isinstance(f, dict) or f.get('entry') not in earlier or not _path_ok(f.get('path')) \
                    or not f.get('path') or set(f) - {'entry', 'path'}:
                bad(f'{w}.from[{j}]', 'must name an entry of this mapping and a path')
    return problems


def _check_rule(rule, fs, where, bad, earlier, registry, depth):
    if depth > MAX_RULE_DEPTH:
        bad(where, 'rule nested too deep')
        return
    if fs.get('type') == 'ref' and not (isinstance(rule, dict) and 'ref' in rule):
        bad(where, 'a link field takes only a ref rule (record ids are never copied from a page file)')
        return
    if isinstance(rule, str):
        if not _path_ok(rule) or not rule:
            bad(where, 'not a valid path')
        return
    if not isinstance(rule, dict):
        bad(where, 'a rule is a path or an object')
        return
    for k in sorted(set(rule) - _RULE_KEYS):
        bad(f'{where}.{str(k)[:40]}', 'unknown rule key')
    if depth and 'is_id' in rule:
        bad(f'{where}.is_id', 'is_id types a whole field, never a part of one')
    primary = [k for k in ('const', 'first', 'template', 'each', 'object', 'ref') if k in rule]
    if len(primary) > 1 or (not primary and 'path' not in rule) or \
            ('path' in rule and primary and primary[0] not in ('each', 'ref')):
        bad(where, 'a rule has exactly one of path / const / first / template / each / object / ref')
        return
    t = fs.get('type')
    if 'transform' in rule:
        chain = rule['transform'] if isinstance(rule['transform'], list) else [rule['transform']]
        if not chain or len(chain) > 4 or any(not isinstance(x, str) or x not in _TRANSFORMS for x in chain):
            bad(f'{where}.transform', f'unknown transform {str(rule["transform"])[:30]!r}')
    for k in ('scale', 'divide'):
        if k in rule and (not _is_num(rule[k]) or rule[k] == 0):
            bad(f'{where}.{k}', 'must be a non-zero number')
    if 'less_sum_of' in rule:
        ls = rule['less_sum_of']
        if not isinstance(ls, dict) or set(ls) - {'store', 'items', 'path', 'match'} or \
                not (isinstance(ls.get('store'), str) and STORE_RE.match(ls['store'])) or \
                not _path_ok(ls.get('items', '') or '') or not _path_ok(ls.get('path')) or not ls.get('path') or \
                not _path_ok(ls.get('match')) or not ls.get('match'):
            bad(f'{where}.less_sum_of', 'must be {store, items?, path, match} (an opening balance: this value '
                                        'less the sum of the logged moves whose `match` equals this row\'s id)')
        if 'path' not in rule:
            bad(where, 'less_sum_of needs a path')
    if 'map' in rule and not (isinstance(rule['map'], dict) and all(isinstance(k, str) for k in rule['map'])):
        bad(f'{where}.map', 'must be an object of {source word: value}')
    if 'path' in rule and (not _path_ok(rule['path']) or not rule['path']):
        bad(f'{where}.path', 'not a valid path')
    if 'ref' in rule:
        if t != 'ref':
            bad(where, 'a ref rule needs a ref field')
        targets = rule['ref'] if isinstance(rule['ref'], list) else [rule['ref']]
        if not targets:
            bad(f'{where}.ref', 'names no entry')
        for target in targets:
            if not isinstance(target, str) or target not in earlier:
                bad(f'{where}.ref', f'{str(target)[:60]!r} is not an EARLIER entry of this mapping')
            elif earlier[target] != fs.get('ref'):
                bad(f'{where}.ref', f'entry {target!r} makes {earlier[target]} records, this field links to '
                                    f'{fs.get("ref")}')
        on = rule.get('on', '@id')
        if not isinstance(on, str) or not (on == '@id' or (registry.get(fs.get('ref') or '') or {})
                                           .get('fields', {}).get(on)):
            bad(f'{where}.on', 'must be "@id" or a field of the target collection')
        if 'path' not in rule:
            bad(where, 'a ref rule needs the path of the value it matches')
        return
    if 'first' in rule:
        if not isinstance(rule['first'], list) or not rule['first']:
            bad(f'{where}.first', 'must be a non-empty list of rules')
        for j, r in enumerate(rule.get('first') or [] if isinstance(rule.get('first'), list) else []):
            _check_rule(r, fs, f'{where}.first[{j}]', bad, earlier, registry, depth + 1)
    if 'template' in rule:
        if not isinstance(rule['template'], str) or len(rule['template']) > 2000:
            bad(f'{where}.template', 'must be text')
        elif t not in _STRINGY:
            bad(f'{where}.template', 'a template makes text; the field is ' + str(t))
        else:
            for p in _PLACEHOLDER.findall(rule['template']):
                if not _path_ok(p):
                    bad(f'{where}.template', f'placeholder {p[:60]!r} is not a path')
    for k, want in (('each', 'list'), ('object', 'object')):
        if k not in rule:
            continue
        sub = rule[k]
        if t != want or (k == 'each' and fs.get('items') != 'object'):
            bad(f'{where}.{k}', f'"{k}" builds a {"list of objects" if k == "each" else "object"}; '
                                f'the field is {t}')
        if not isinstance(sub, dict) or not sub:
            bad(f'{where}.{k}', 'must be an object of {sub-field: rule}')
            continue
        if k == 'each' and ('path' not in rule or not _path_ok(rule['path']) or not rule['path']):
            bad(f'{where}.path', '"each" needs the path of the source list')
        for sk, sr in sub.items():
            if not isinstance(sk, str) or not re.match(r'^[A-Za-z0-9_-]{1,80}$', sk):
                bad(f'{where}.{k}', f'bad sub-field name {str(sk)[:40]!r}')
                continue
            _check_rule(sr, {'type': 'raw'}, f'{where}.{k}.{sk}', bad, earlier, registry, depth + 1)


# ── values ───────────────────────────────────────────────────────────────────
def get_path(obj, path, root=None):
    """Value at a dotted path. '@' = the whole row; '$file.<path>' = from the top of the store file."""
    if path in ('', None, '@'):           # '@' = the whole source row (e.g. kept verbatim in an object field)
        return obj
    if path == '$file' or path.startswith('$file.'):
        obj, path = root, path[6:]
        if not path:
            return obj
    cur = obj
    for part in path.split('.'):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            i = int(part)
            cur = cur[i] if i < len(cur) else None
        else:
            return None
    return cur


def _empty(v):
    return v is None or v == '' or v == [] or v == {} or (isinstance(v, str) and not v.strip())


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float('inf'),
                                                                                         float('-inf'))


def _to_num(v):
    if _is_num(v):
        return v
    if isinstance(v, str) and re.match(r'^\s*-?\d+(\.\d+)?\s*$', v):
        f = float(v)
        return int(f) if f.is_integer() and '.' not in v else f
    return None


def _to_str(v):
    if isinstance(v, str):
        return v.strip() or None
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if _is_num(v):
        return str(int(v)) if float(v).is_integer() else str(v)
    return None


def _epoch_ms(v):
    # a JS Date.now() stamp (2001..2100), never a small count
    return _is_num(v) and 1e12 <= v < 4.2e12


def _to_datetime(v):
    if _epoch_ms(v):
        return datetime.fromtimestamp(v / 1000, timezone.utc).isoformat(timespec='milliseconds').replace(
            '+00:00', 'Z')
    if isinstance(v, str) and re.match(r'^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?(Z|[+-]\d{2}:?\d{2})?$',
                                       v.strip()):
        s = v.strip()
        try:
            datetime.fromisoformat(s.replace('Z', '+00:00'))
        except ValueError:
            return None
        return s if len(s) > 10 else s + 'T00:00:00Z'
    return None


def _to_date(v):
    if _epoch_ms(v):
        return _to_datetime(v)[:10]
    if isinstance(v, str) and re.match(r'^\d{4}-\d{2}-\d{2}', v.strip()):
        s = v.strip()[:10]
        try:
            datetime.strptime(s, '%Y-%m-%d')
        except ValueError:
            return None
        return s
    return None


def _to_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ('true', 'yes'):
        return True
    if isinstance(v, str) and v.strip().lower() in ('false', 'no'):
        return False
    return None


def transform(v, t):
    if _empty(v):
        return None
    if t == 'raw':
        return v
    if t in ('str', 'text'):
        return _to_str(v)
    if t == 'num':
        return _to_num(v)
    if t == 'neg':
        n = _to_num(v)
        return -n if n is not None else None
    if t == 'int':
        n = _to_num(v)
        return int(n) if n is not None and float(n).is_integer() else None
    if t == 'round':
        n = _to_num(v)
        return int(round(n)) if n is not None else None
    if t == 'bool':
        return _to_bool(v)
    if t == 'date':
        return _to_date(v)
    if t == 'datetime':
        return _to_datetime(v)
    if t == 'digits':
        s = re.sub(r'\D', '', _to_str(v) or '')
        return s or None
    if t == 'lower':
        s = _to_str(v)
        return s.lower() if s else None
    return None


_AUTO = {'string': 'str', 'text': 'str', 'email': 'str', 'phone': 'str', 'url': 'str', 'enum': 'str',
         'secret': 'str', 'number': 'num', 'money': 'num', 'integer': 'int', 'boolean': 'bool', 'date': 'date',
         'datetime': 'datetime', 'list': 'raw', 'object': 'raw', 'raw': 'raw'}


class PendingRef:
    __slots__ = ('entry', 'value', 'on')

    def __init__(self, entry, value, on):
        self.entry, self.value, self.on = entry, value, on


def _less_sum(ls, ctx):
    """Sum of `path` over the logged rows of another part of the bundle whose `match` equals this row's id."""
    doc = (ctx.get('sources') or {}).get(store_source(ls['store']))
    rows = get_path(doc, ls.get('items') or '')
    total = 0
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and _to_str(r.get(ls['match'])) == ctx.get('iid'):
            n = _to_num(r.get(ls['path']))
            total += n or 0
    return total


def eval_rule(rule, item, fs, ctx=None):
    """The value a rule gives for one item (None = nothing to set). Never invents a value.

    ctx = {'root': the store file, 'iid': this row's id, 'sources': the bundle} (for $file paths and
    less_sum_of)."""
    ctx = ctx or {}
    root = ctx.get('root')
    t = fs.get('type', 'raw')
    if isinstance(rule, str):
        rule = {'path': rule}
    if 'const' in rule:
        return rule['const']
    if 'ref' in rule:
        v = get_path(item, rule['path'], root)
        return None if _empty(v) else PendingRef(rule['ref'], v, rule.get('on', '@id'))
    if 'first' in rule:
        for r in rule['first']:
            v = eval_rule(r, item, fs, ctx)
            if not _empty(v):
                return v
        return rule.get('default')
    if 'template' in rule:
        filled, any_value = rule['template'], False

        def sub(m):
            nonlocal any_value
            s = _to_str(get_path(item, m.group(1), root))
            any_value = any_value or bool(s)
            return s or ''
        out = re.sub(r'\s+', ' ', _PLACEHOLDER.sub(sub, filled)).strip()
        return out if any_value and out else rule.get('default')
    if 'each' in rule:
        src = get_path(item, rule['path'], root)
        if not isinstance(src, list):
            return rule.get('default')
        out = []
        for el in src:
            if not isinstance(el, dict):
                continue
            o = {k: eval_rule(r, el, {'type': 'raw'}, dict(ctx, root=root)) for k, r in rule['each'].items()}
            o = {k: v for k, v in o.items() if not _empty(v)}
            if o:
                out.append(o)
        return out or rule.get('default')
    if 'object' in rule:
        o = {k: eval_rule(r, item, {'type': 'raw'}, ctx) for k, r in rule['object'].items()}
        o = {k: v for k, v in o.items() if not _empty(v)}
        return o or rule.get('default')
    v = get_path(item, rule['path'], root)
    arith = 'scale' in rule or 'divide' in rule or 'less_sum_of' in rule
    chain = rule.get('transform') or ('num' if arith else _AUTO.get(t, 'raw'))
    for tr in chain if isinstance(chain, list) else [chain]:
        v = transform(v, tr)
    if v is not None and arith:
        n = _to_num(v)
        if n is None:
            return rule.get('default')
        n = n * rule.get('scale', 1) / rule.get('divide', 1)
        if 'less_sum_of' in rule:
            n = n - _less_sum(rule['less_sum_of'], ctx)
        v = int(n) if t == 'integer' and float(n).is_integer() else (round(n, 6) if isinstance(n, float) else n)
    if 'map' in rule and v is not None:
        m = {str(k).strip().lower(): val for k, val in rule['map'].items()}
        key = str(v).strip().lower()
        v = m[key] if key in m else (rule['default'] if 'default' in rule else v)
    if _empty(v):
        return rule.get('default')
    return v


def _rule_paths(rule, acc):
    """The top-level source keys a rule reads (to count what nothing maps)."""
    if isinstance(rule, str):
        acc.add('*' if rule == '@' else rule.split('.')[0])
        return
    if not isinstance(rule, dict):
        return
    if isinstance(rule.get('path'), str) and rule['path'] and not rule['path'].startswith('$file'):
        acc.add('*' if rule['path'] == '@' else rule['path'].split('.')[0])
    for r in rule.get('first') or []:
        _rule_paths(r, acc)
    if isinstance(rule.get('template'), str):
        for p in _PLACEHOLDER.findall(rule['template']):
            acc.add(p.split('.')[0])
    if isinstance(rule.get('object'), dict):
        for r in rule['object'].values():
            _rule_paths(r, acc)


def _canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str)


def _id_paths(ent):
    idp = ent.get('id', 'id')
    paths = idp if isinstance(idp, list) else [idp] if isinstance(idp, str) else []
    return [p for p in paths if isinstance(p, str) and p and not p.startswith(('$', '@'))]


def _id_locations(rule, idpaths, depth=0):
    """[(location inside the field's value, source id path)]: where a rule puts the row's own id.

    () = the field itself (a path rule reading an id path); ('id',) = the `id` key of a whole-row "@" copy;
    ('k', ...) under an "object" rule. A const / first / template / each / ref rule places no id."""
    if depth > MAX_RULE_DEPTH or not idpaths:
        return []
    if isinstance(rule, str):
        rule = {'path': rule}
    if not isinstance(rule, dict):
        return []
    if isinstance(rule.get('object'), dict) and not any(k in rule for k in ('const', 'ref', 'each')):
        out = []
        for sk, sr in rule['object'].items():
            out += [((sk,) + loc, p) for loc, p in _id_locations(sr, idpaths, depth + 1)]
        return out
    if any(k in rule for k in ('const', 'first', 'template', 'each', 'object', 'ref')):
        return []
    p = rule.get('path')
    if p == '@':
        return [(tuple(ip.split('.')), ip) for ip in idpaths]
    return [((), p)] if p in idpaths else []


def _id_values(ent, item, data, fspecs):
    """{(field, *location): {id value, ...}} for one row: the values the card check may leave out.

    Only the row's own id value, exactly as it is (raw or trimmed), at a place a rule put it; the schema
    still decides the field type (string, or a key inside an object). An "is_id" field is its own value."""
    idpaths = _id_paths(ent)
    for rule in ent['fields'].values():         # a source path the mapping typed as an id is one everywhere
        if isinstance(rule, dict) and rule.get('is_id') is True and isinstance(rule.get('path'), str) and \
                set(rule) <= {'path', 'transform', 'is_id', 'note'} and not rule['path'].startswith(('$', '@')):
            idpaths.append(rule['path'])
    out = {}
    for f, rule in ent['fields'].items():
        if isinstance(rule, dict) and rule.get('is_id') is True and isinstance(data.get(f), str) \
                and (fspecs.get(f) or {}).get('type') == 'string':
            out.setdefault((f,), set()).add(data[f])
        for loc, p in _id_locations(rule, idpaths):
            raw = get_path(item, p)
            vals = {v for v in (raw if isinstance(raw, str) else None, _to_str(raw)) if v}
            if vals:
                out.setdefault((f,) + loc, set()).update(vals)
    return out


def _item_id(ent, item):
    idp = ent.get('id', 'id')
    if isinstance(idp, dict):
        return str(idp['const']), False
    if idp is None:
        return 'sha256:' + hashlib.sha256(_canon(item).encode()).hexdigest()[:24], False
    paths = idp if isinstance(idp, list) else [idp]
    parts = [_to_str(get_path(item, p)) for p in paths]
    if all(p is None for p in parts):
        return 'sha256:' + hashlib.sha256(_canon(item).encode()).hexdigest()[:24], True
    return '|'.join(p or '' for p in parts), False


def _tokens(ent, item):
    out = []
    for d in ent.get('dedupe') or []:
        v = get_path(item, d['path'])
        v = transform(v, d.get('transform', 'lower'))
        if not v:
            continue
        if isinstance(d.get('last'), int) and d['last'] > 0:
            v = v[-d['last']:]
        if len(v) < (d.get('min_len') or 1):
            continue
        out.append(f'{d["path"].split(".")[-1]}:{v}')
    return out


# ── the plan ─────────────────────────────────────────────────────────────────
def plan_canvas(sources: dict, mapping_src: str, mapping: dict, registry, plan) -> None:
    """Add the mapped stores' records to `plan` (an importer.Plan). The mapping is already validated."""
    from services.biz.importer import Ref, REF_PREFIX, norm_key, _clip
    plan.canvas = {'mapping': mapping_src, 'stores': [], 'skipped': [], 'merges': [], 'conflicts': [],
                   'collisions': {}, 'counter_seed': [], 'missing_stores': [], 'unmapped_stores': []}
    named = set()
    entries = mapping['stores']
    planned = []          # (entry name, key, collection, data, words)
    group_data = {}       # key -> data (merged within this run)
    token_key = {}        # (collection, token) -> key
    ids = {}              # entry name -> {str(id) -> key}
    store_stats = {}
    entry_items = {}
    key_owner = {}        # key -> the entry that planned it first
    id_map = {}           # key -> {location: {source id value}} (the card check leaves exactly these out)
    for ent in entries:
        store, name, coll = ent['store'], _entry_name(ent), ent['collection']
        named.add(store)
        src = store_source(store)
        spec = registry.get(coll)
        fspecs = spec.get('fields') or {}
        st = {'store': store, 'entry': name, 'collection': coll, 'rows_in_file': 0, 'planned': 0,
              'created': 0, 'already_imported': 0, 'merged': 0, 'rejected': 0, 'skipped': 0,
              'unmapped_fields': {}}
        store_stats[name] = st
        plan.canvas['stores'].append(st)
        ids[name] = {}
        if src not in sources:
            st['status'] = 'no file'
            plan.canvas['missing_stores'].append(store)
            continue
        doc = get_path(sources[src], ent.get('items') or '')
        if ent.get('single'):
            items = [doc] if isinstance(doc, dict) else []
            st['rows_in_file'] = 'object' if items else 0
        else:
            if isinstance(doc, dict) and doc and all(isinstance(v, dict) for v in doc.values()) and \
                    ent.get('items'):
                doc = list(doc.values())          # a keyed object of records
            items = doc if isinstance(doc, list) else None
            st['rows_in_file'] = len(items) if items is not None else 0
        if items is None:
            st['status'] = 'shape not recognised'
            plan.gap(src, f'{name}: items', 1, f'no list at {ent.get("items") or "the top of the file"}')
            continue
        if len(items) > MAX_ITEMS:
            st['status'] = 'too many rows'
            plan.gap(src, f'{name}: items', len(items), f'more than {MAX_ITEMS} rows; split the store')
            continue
        plan.source_rows[f'{src}#{name}'] = len(items)
        if spec.get('read_through'):
            st['skipped'] = len(items)
            st['status'] = 'skipped: read-through'
            plan.canvas['skipped'].append({
                'store': store, 'entry': name, 'collection': coll, 'rows': len(items),
                'why': f'{coll} records live in the platform store ({spec["read_through"]}) and are served '
                       'to this business as a read-through; the importer never copies them into business.db'})
            continue
        mapped_keys = set()
        for r in ent['fields'].values():
            _rule_paths(r, mapped_keys)
        idp = ent.get('id', 'id')
        for p in (idp if isinstance(idp, list) else [idp] if isinstance(idp, str) else []):
            mapped_keys.add(p.split('.')[0])
        for d in ent.get('dedupe') or []:
            mapped_keys.add(d['path'].split('.')[0])
        entry_items[name] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                plan.gap(src, f'{name}: row {idx}', 1, 'not an object')
                continue
            iid, hashed = _item_id(ent, item)
            if hashed:
                plan.gap(src, f'{name}: rows without an id', 1, 'keyed by a content hash (an edited row would '
                                                              'import again as a new record)')
            ctx = {'root': sources[src], 'iid': iid, 'sources': sources}
            data = {f: eval_rule(r, item, fspecs.get(f) or {}, ctx) for f, r in ent['fields'].items()}
            data = {k: v for k, v in data.items() if not _empty(v)}
            row_ids = _id_values(ent, item, data, fspecs)
            extra = {} if '*' in mapped_keys else \
                {k: v for k, v in item.items() if k not in mapped_keys and not _empty(v)}
            for k in extra:
                st['unmapped_fields'][k] = st['unmapped_fields'].get(k, 0) + 1
            if extra and ent.get('unmapped_to'):
                fld = ent['unmapped_to']
                limit = 50000 if fspecs[fld].get('type') == 'text' else 1000
                kept = f'From {store} (no field for these yet): ' + _canon(extra)
                data[fld] = _clip((data[fld] + '\n' if data.get(fld) else '') + kept, limit)
            tokens = _tokens(ent, item)
            key = None
            for tok in tokens:
                key = token_key.get((coll, tok))
                if key:
                    break
            own = norm_key(f'{REF_PREFIX}{src}#{coll}:'
                           + (f'{ent["items"]}:' if ent.get('items') else '') + iid)
            if key is None and own in group_data:
                key = own                      # the same id twice in one store
            words = f'{store} row {iid[:80]}'
            if key is None:
                key = norm_key(f'{DEDUPE_NS}#{coll}:{tokens[0]}') if tokens else own
                if key in group_data:          # a dedupe key already used by another group
                    key = own
            if key in group_data:
                prev = group_data[key]
                for f, v in data.items():
                    if f not in prev or _empty(prev[f]):
                        prev[f] = v
                    elif f == ent.get('unmapped_to') and isinstance(prev[f], str) and isinstance(v, str):
                        if v not in prev[f]:          # every store's leftovers are kept, none overwritten
                            limit = 50000 if fspecs[f].get('type') == 'text' else 1000
                            prev[f] = _clip(prev[f] + '\n' + v, limit)
                    elif isinstance(prev[f], dict) and isinstance(v, dict) and not isinstance(v, PendingRef):
                        both = [k for k in v if k in prev[f] and _canon(prev[f][k]) != _canon(v[k])]
                        prev[f] = {**v, **prev[f]}             # object fields are unioned, first value wins
                        if both:
                            plan.canvas['conflicts'].append({'key': key, 'field': f'{f}.{both[0]}', 'store': store,
                                                             'kept': 'first value', 'entry': name})
                    elif not isinstance(v, PendingRef) and _canon(prev[f]) != _canon(v) and f != ent.get(
                            'unmapped_to'):
                        plan.canvas['conflicts'].append({'key': key, 'field': f, 'store': store,
                                                         'kept': 'first value', 'entry': name})
                for loc, vals in row_ids.items():
                    id_map.setdefault(key, {}).setdefault(loc, set()).update(vals)
                st['merged'] += 1
                plan.canvas['merges'].append({'key': key, 'collection': coll, 'into_from': key_owner.get(key),
                                              'store': store, 'row': iid[:80]})
            else:
                group_data[key] = data
                if row_ids:
                    id_map[key] = row_ids
                key_owner[key] = name
                planned.append((name, key, coll, data, words))
                st['planned'] += 1
            for tok in tokens:
                token_key.setdefault((coll, tok), key)
            ids[name].setdefault(iid, key)
            entry_items[name].append((item, key))
    # refs: resolved after every entry is planned (targets are earlier entries: created first)
    by_on = {}
    for name, key, coll, data, words in planned:
        for f, v in list(data.items()):
            if not isinstance(v, PendingRef):
                continue
            entries_ = v.entry if isinstance(v.entry, list) else [v.entry]
            want = (_to_str(v.value) or '').lower() if v.on != '@id' else (_to_str(v.value) or '')
            hits = set()
            for e in entries_:
                if v.on == '@id':
                    k = ids.get(e, {}).get(want)
                    if k:
                        hits.add(k)
                    continue
                idx = by_on.get((e, v.on))
                if idx is None:
                    idx = {}
                    for (_it, k) in entry_items.get(e, []):
                        s_ = _to_str(group_data.get(k, {}).get(v.on))
                        if s_:
                            idx.setdefault(s_.lower(), set()).add(k)
                    by_on[(e, v.on)] = idx
                hits |= idx.get(want, set())
            label = '/'.join(entries_)
            if len(hits) == 1:
                data[f] = Ref(next(iter(hits)))
                continue
            del data[f]
            plan.gap(store_source(store_stats[name]['store']), f'{name}: {f}', 1,
                     f'more than one {label} record matches; left unlinked, never guessed' if hits
                     else f'no {label} record matches; left unlinked')
    plan.canvas_key_entry = {}
    for name, key, coll, data, words in planned:
        plan.add(key, coll, data, words=words, id_values=id_map.get(key))
        plan.canvas_key_entry[norm_key(key)] = name
    _plan_seeds(mapping, entry_items, store_stats, group_data, plan)
    for k in sources:
        m = CANVAS_SOURCE_RE.match(k) if isinstance(k, str) else None
        if m and m.group('store') not in named:
            plan.canvas['unmapped_stores'].append(m.group('store'))
            plan.gap(k, 'whole file', 1, 'no entry for this store in the mapping')


def _plan_seeds(mapping, entry_items, store_stats, group_data, plan):
    for sd in mapping.get('counter_seed') or []:
        rx = re.compile(sd['pattern'])
        per = {}
        not_matching = 0
        for f in sd['from']:
            coll = store_stats[f['entry']]['collection']
            for item, key in entry_items.get(f['entry'], []):
                v = _to_str(get_path(item, f['path']))
                if not v:
                    continue
                m = rx.fullmatch(v)
                if not m:
                    not_matching += 1
                    continue
                groups = {k: g for k, g in m.groupdict().items() if k != 'n' and g is not None}
                cname = re.sub(r'\{([a-z0-9_]+)\}', lambda x: groups.get(x.group(1), ''), sd['counter'])
                prefix = re.sub(r'\{([a-z0-9_]+)\}', lambda x: groups.get(x.group(1), ''), sd.get('prefix', ''))
                row = per.setdefault(cname, {'counter': cname, 'prefix': prefix, 'pad': sd.get('pad', 0),
                                             'max_used': 0, 'values': {}})
                row['max_used'] = max(row['max_used'], int(m.group('n')))
                row['values'].setdefault(v, set()).add((coll, key))
        for cname, row in per.items():
            for v, holders in row['values'].items():
                by_coll = {}
                for coll, key in holders:
                    by_coll.setdefault(coll, set()).add(key)
                for coll, keys in by_coll.items():
                    if len(keys) > 1:
                        plan.canvas['collisions'].setdefault(coll, {})[v] = len(keys)
                if len(by_coll) > 1:
                    plan.canvas.setdefault('cross_collection_numbers', {})[v] = sorted(by_coll)
            plan.canvas['counter_seed'].append({'counter': cname, 'prefix': row['prefix'], 'pad': row['pad'],
                                                'max_used': row['max_used'], 'numbers_seen': len(row['values'])})
        if not_matching:
            plan.gap(plan.canvas['mapping'], f'counter {sd["counter"]}', not_matching,
                     'values that do not match the pattern were not counted')


# ── after apply: per-store outcome, counters ────────────────────────────────
def store_report(plan, outcomes: dict, rejects: list) -> None:
    by_name = {s['entry']: s for s in plan.canvas['stores']}
    for key, name in plan.canvas_key_entry.items():
        o = outcomes.get(key)
        if o and name in by_name:
            by_name[name][{'merged_in_run': 'merged'}.get(o, o)] += 1
    for r in rejects:
        name = plan.canvas_key_entry.get(r.get('key'))
        if name:
            r['store'] = by_name[name]['store']
    for s in plan.canvas['stores']:
        s.setdefault('status', 'OK' if not s['rejected'] else 'REJECTS')


def seed_counters(store, plan, *, by) -> None:
    """Advance each counter to the highest number already used (never lowers one). Writes via counter_next."""
    for row in plan.canvas.get('counter_seed') or []:
        with store._read() as conn:
            r = conn.execute('SELECT last FROM counters WHERE name = ?', (row['counter'],)).fetchone()
        before = r[0] if r else 0
        row['before'] = before
        steps = max(0, row['max_used'] - before)
        if steps > MAX_SEED_STEPS:
            row['after'] = before
            row['refused'] = f'more than {MAX_SEED_STEPS} steps; set by hand'
            continue
        last = before
        for _ in range(steps):
            last = store.counter_next(row['counter'], prefix=row['prefix'], pad=row['pad'], by=by)['value']
        row['after'] = last
        row['next'] = f'{row["prefix"]}{str(last + 1).zfill(row["pad"])}'

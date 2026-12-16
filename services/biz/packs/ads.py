"""pack:ads hooks: the human-authored half of a business's Ads Hub as records (2026-11-30, the platform host). NEWBORN [probation].

What the Mr Glass Ads Hub kept in agent-typed workspace files (owner-requests.jsonl, hub-updates.jsonl, alerts.jsonl,
experiments.jsonl, go-live-steps.json, build-requests.jsonl, ad-copy.json, creative.json, readiness-manual.json,
client.json, hub-tabs.json) becomes per-business records in that business's own business.db:

  task (core, extended)  ads_request = true marks an owner request; status gains waiting_on_admin / waiting_on_owner /
                         in_progress / not_doing; ads_quotes keeps his verbatim words; notes is the open text.
  ads_config             ONE per business (a second is refused here): brand, market, time zone, budget plan, stop
                         lines, gauges, status chips, hub layout, owner-view settings ...
  ads_update             insert-only feed (updates, alerts, learnings, change log); closes_id settles an open one.
  ads_experiment         the Test Board / Decision Queue.
  ads_go_live_step       the Go-Live stepper.
  ads_build_request      change requests to the ads operator (Tracking page).
  ads_copy / ads_creative / ads_readiness_item   drafts, creative records, manual readiness checks.

Every collection has an open `body` text field and a `details` object, so the agent can write anything that does not
fit a field. Measured ad numbers are NEVER here (they come from the platform ads store via the hub summary).

Writes: the generic record API (POST /api/biz/v1/<collection> with this business's X-Agent-Key and a source), after
POST /api/biz/v1/packs/ads/enable. The tenant is the container's; nothing here takes one.
Read:   GET /api/biz/v1/ads/board  -> counts by status for each list + whether settings exist (no record content);
        the records themselves through GET /api/biz/v1/<collection>.
Migration of Mr Glass's files into these records is a LATER, separate step (nothing is moved or deleted by this pack).
"""
from __future__ import annotations

from services.biz.schema import SchemaError

PACK = 'ads'
LISTS = ('ads_update', 'ads_experiment', 'ads_go_live_step', 'ads_build_request', 'ads_copy', 'ads_creative',
         'ads_readiness_item')
STATUS_FIELD = {'ads_experiment': 'status', 'ads_go_live_step': 'status', 'ads_build_request': 'status',
                'ads_copy': 'status', 'ads_creative': 'status', 'ads_readiness_item': 'state', 'ads_update': 'kind'}
REQUEST_OPEN = ('open', 'waiting_on_admin', 'waiting_on_owner', 'in_progress')


def _live_configs(store, exclude=None):
    recs = store.list('ads_config', limit=5)['records']
    return [r for r in recs if r['id'] != exclude]


def check_write(store, op, collection, data, current, *, by, agent, via_pack):
    if collection != 'ads_config':
        return
    if op == 'create' and _live_configs(store):
        raise SchemaError(409, 'ads_config_exists', 'This business already has its advertising settings; edit that '
                                                    'record instead of adding a second one')
    if op == 'unarchive' and _live_configs(store, exclude=(current or {}).get('id')):
        raise SchemaError(409, 'ads_config_exists', 'Another advertising settings record is active; archive it first')


def _groups(store, collection, field, where=None):
    agg = store.aggregate(collection, where=where, group_by=field)
    return agg['count'], {str(g['key']) if g['key'] is not None else 'not_set': g['count'] for g in agg.get('groups', [])}


def _all(store, collection):
    cursor = None
    while True:
        page = store.list(collection, limit=500, cursor=cursor, sort='created_at')
        yield from page['records']
        cursor = page['next_cursor']
        if not cursor:
            return


def board(store) -> dict:
    """Counts only (no record content): what the Hub needs to draw tiles and chips for the ads pages."""
    cfg = _live_configs(store)
    out = {'pack': PACK, 'tenant': store.tenant,
           'config': ({'exists': True, 'id': cfg[0]['id'], 'version': cfg[0].get('version'),
                       'updated_at': cfg[0].get('updated_at')} if cfg else {'exists': False}),
           'lists': {}}
    n, by = _groups(store, 'task', 'status', where={'ads_request': True})
    out['lists']['owner_requests'] = {'collection': 'task', 'where': {'ads_request': True}, 'total': n, 'by_status': by,
                                      'open': sum(v for k, v in by.items() if k in REQUEST_OPEN)}
    for coll in LISTS:
        n, by = _groups(store, coll, STATUS_FIELD[coll])
        entry = {'collection': coll, 'total': n, 'by_' + STATUS_FIELD[coll]: by}
        if coll == 'ads_update':
            open_ids, closed = set(), set()
            for r in _all(store, coll):
                if r['data'].get('open') is True:
                    open_ids.add(r['id'])
                if r['data'].get('closes_id'):
                    closed.add(r['data']['closes_id'])
            entry['open'] = len(open_ids - closed)
        if coll == 'ads_go_live_step':
            entry['done'] = by.get('done', 0)
        out['lists'][coll] = entry
    out['empty'] = not cfg and all(v['total'] == 0 for v in out['lists'].values())
    return out


def register_routes(bp, api, ctx):
    from flask import jsonify

    def ads_board():
        ctx.require_pack(PACK)
        return jsonify(board(ctx.store()))

    bp.add_url_rule(f'{api}/ads/board', endpoint='ads_board', view_func=ads_board, methods=['GET'])

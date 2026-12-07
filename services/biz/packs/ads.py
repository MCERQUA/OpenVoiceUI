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

APPROVE FLOW (added 2026-12-07, the platform host, NEWBORN [probation]; Mike: "i dont want to approve anything if theres no
system to run it yet"). ads_proposal is route-owned: only these routes write it.
  POST /api/biz/v1/ads/proposals            agent key only. {kind: campaign_build|budget_change, title, summary?,
                                            hypothesis, metric, review_date: YYYY-MM-DD (today..+180 days), money:
                                            {daily_budget_micros?, max_cpc_micros?, monthly_micros?} (whole-cent micros,
                                            at least one of daily/monthly), claim_check: {by, model sonnet|opus, verdict
                                            PASS, at <=7 days}, draft_ref?, details?, body?, idem, source}
                                            -> 201 {proposal, experiment}; also writes an ads_experiment (status queued,
                                            question = hypothesis, metric, details.review_date / proposal_id / money).
                                            A retried idem returns the first proposal (200, replayed).
  GET  /api/biz/v1/ads/proposals[?state=]   owner or agent: newest first.
  GET  /api/biz/v1/ads/proposals/<id>
  POST /api/biz/v1/ads/proposals/<id>/decide   the OWNER only: the ONE Clerk user id in BIZ_OWNER_USER_ID, signed in
                                            with Clerk on this business's origin (owner_refusal). An agent key -> 403
                                            owner_only; the platform admin (any origin) -> 403 admin_read_only; a
                                            staff-origin or local session -> 403 owner_only; owner id unset -> 403
                                            owner_not_configured; any other allowlisted user -> 403 not_the_owner
                                            (PR #668 review B1/B2). If-Match: <version>.
                                            {decision: approve|decline, reason? (<=500), idem}. Only from proposed
                                            (409 already_decided otherwise; the same idem replays). approve -> state
                                            approved + experiment details.decision approved; decline -> declined +
                                            experiment status stopped with the owner's reason. Activity
                                            ads_proposal_decided. NOTHING is sent to Google: google-ops executes later,
                                            inside the ceilings, with Mike's words too while NEWBORN.
                                            The linked ads_experiment's details.decision / decided_at / proposal_id
                                            are written only by these routes (check_write refuses them through the
                                            generic record API: 403 decision_route_owned, review N1).
  POST /api/biz/v1/ads/proposals/<id>/withdraw  agent only, {reason, source}; from proposed only.
The tenant is the container's. A proposal id from another business is 404 (it is not in this business.db).
Migration of Mr Glass's files into these records is a LATER, separate step (nothing is moved or deleted by this pack).
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone

from services.biz.schema import SchemaError

PACK = 'ads'
LISTS = ('ads_update', 'ads_experiment', 'ads_go_live_step', 'ads_build_request', 'ads_copy', 'ads_creative',
         'ads_readiness_item', 'ads_proposal')
STATUS_FIELD = {'ads_experiment': 'status', 'ads_go_live_step': 'status', 'ads_build_request': 'status',
                'ads_copy': 'status', 'ads_creative': 'status', 'ads_readiness_item': 'state', 'ads_update': 'kind',
                'ads_proposal': 'state'}
REQUEST_OPEN = ('open', 'waiting_on_admin', 'waiting_on_owner', 'in_progress')


def _live_configs(store, exclude=None):
    recs = store.list('ads_config', limit=5)['records']
    return [r for r in recs if r['id'] != exclude]


# details keys of an ads_experiment that record the owner's decision on its proposal: written ONLY by this pack's
# own routes (propose / decide), never through the generic record API (PR #668 review N1).
DECISION_DETAIL_KEYS = ('decision', 'decided_at', 'proposal_id')


def _decision_details(data):
    det = (data or {}).get('details')
    det = det if isinstance(det, dict) else {}
    return {k: det[k] for k in DECISION_DETAIL_KEYS if k in det}


def check_write(store, op, collection, data, current, *, by, agent, via_pack):
    if collection == 'ads_experiment' and not via_pack and op in ('create', 'edit'):
        before = _decision_details((current or {}).get('data')) if op == 'edit' else {}
        if _decision_details(data) != before:
            raise SchemaError(403, 'decision_route_owned',
                              'details.decision, details.decided_at and details.proposal_id record the owner\'s '
                              'decision on a proposal; only POST /api/biz/v1/ads/proposals/<id>/decide writes them',
                              fields=[f'details.{k}' for k in DECISION_DETAIL_KEYS])
        return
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


# ── approve flow (2026-12-07) ────────────────────────────────────────────────────────────────────
PROPOSAL = 'ads_proposal'
PROPOSAL_KINDS = ('campaign_build', 'budget_change')
PROPOSAL_STATES = ('proposed', 'approved', 'declined', 'withdrawn')
_PROPOSAL_KEYS = {'kind', 'title', 'summary', 'hypothesis', 'metric', 'review_date', 'money', 'claim_check',
                  'draft_ref', 'details', 'body', 'idem', 'source'}
_MONEY_KEYS = ('daily_budget_micros', 'max_cpc_micros', 'monthly_micros')
_IDEM_RE = re.compile(r'^[A-Za-z0-9_.:-]{8,80}\Z')
_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9-]{2,80}\Z')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}\Z')
_CHECK_KEYS = {'by', 'model', 'verdict', 'at'}
TITLE_MAX, TEXT_MAX, REASON_MAX, REVIEW_MAX_DAYS = 120, 4000, 500, 180
MONEY_MAX_MICROS = 100_000 * 1_000_000      # a typo guard, never a ceiling (ceilings live with the ads operator)


def _err(status, code, msg, **extra):
    return SchemaError(status, code, msg, **extra)


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec='seconds').replace('+00:00', 'Z')


def _text(body, key, maxlen, *, required=False):
    v = body.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.strip() or len(v) > maxlen:
        raise _err(422, f'bad_{key}', f'{key} is plain words, 1-{maxlen} characters')
    return v.strip()


def _hash(idem, what='idem'):
    if not isinstance(idem, str) or not _IDEM_RE.match(idem):
        raise _err(422, 'idem_required', f'Send an idempotency key "{what}" (8-80 letters, digits, _.:-)')
    return hashlib.sha256(idem.encode()).hexdigest()


def _money(v):
    if not isinstance(v, dict) or not v or set(v) - set(_MONEY_KEYS):
        raise _err(422, 'bad_money', 'money is {daily_budget_micros?, max_cpc_micros?, monthly_micros?}')
    for k, x in v.items():
        if not isinstance(x, int) or isinstance(x, bool) or x <= 0 or x % 10_000 or x > MONEY_MAX_MICROS:
            raise _err(422, 'bad_money', f'money.{k} is a positive whole-cent integer in micros (1 dollar = 1,000,000)')
    if 'daily_budget_micros' not in v and 'monthly_micros' not in v:
        raise _err(422, 'bad_money', 'money needs daily_budget_micros or monthly_micros: the owner approves an amount')
    return {k: v[k] for k in _MONEY_KEYS if k in v}


def _claim_check(v, now):
    """A proposal always carries money: a sonnet/opus second reader checked every figure (same rule as feed posts)."""
    if not isinstance(v, dict) or set(v) != _CHECK_KEYS:
        raise _err(422, 'claim_check_required', 'A proposal carries money. Have a second reader (a sonnet or opus model) '
                                                'check every figure against its source, then send claim_check = '
                                                '{by, model, verdict: "PASS", at}')
    if not isinstance(v['model'], str) or not re.search(r'sonnet|opus', v['model'], re.IGNORECASE):
        raise _err(422, 'claim_check_required', 'claim_check.model must be a sonnet or opus model')
    if v['verdict'] != 'PASS':
        raise _err(422, 'claim_check_failed', 'The second reader did not pass this proposal; fix it first')
    if not isinstance(v['by'], str) or not 1 <= len(v['by']) <= 120:
        raise _err(422, 'claim_check_required', 'claim_check.by names who checked it')
    try:
        at = datetime.fromisoformat(str(v['at']).replace('Z', '+00:00'))
    except ValueError:
        at = None
    if at is None or at.tzinfo is None or at > now + timedelta(minutes=5) or now - at > timedelta(days=7):
        raise _err(422, 'claim_check_required', 'claim_check.at is when it was checked (ISO time, within 7 days)')
    return {'by': v['by'], 'model': v['model'][:80], 'verdict': 'PASS', 'at': v['at']}


def _review_date(v, now):
    if not isinstance(v, str) or not _DATE_RE.match(v):
        raise _err(422, 'bad_review_date', 'review_date is YYYY-MM-DD: when the result is read back')
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise _err(422, 'bad_review_date', 'review_date is not a real date')
    if not now.date() <= d <= now.date() + timedelta(days=REVIEW_MAX_DAYS):
        raise _err(422, 'bad_review_date', f'review_date is between today and {REVIEW_MAX_DAYS} days from now')
    return v


def _by_idem(store, field, idem_h):
    with store._read() as conn:
        row = conn.execute("SELECT id FROM records WHERE tenant = ? AND collection = ? "
                           f"AND json_extract(data, '$.{field}') = ? LIMIT 1", (store.tenant, PROPOSAL, idem_h)).fetchone()
    return store.get(PROPOSAL, row['id']) if row else None


def _get_proposal(store, pid):
    if not isinstance(pid, str) or not re.match(r'^[A-Za-z0-9_-]{1,80}\Z', pid):
        raise _err(404, 'not_found', 'No such proposal in this business')
    try:
        rec = store.get(PROPOSAL, pid)
    except Exception:
        rec = None
    if rec is None:
        raise _err(404, 'not_found', 'No such proposal in this business')
    return rec


def create_proposal(store, body, *, by, agent, now=None) -> tuple:
    """The business's agent proposes one change. -> (status, {proposal, experiment, replayed})."""
    if not agent:
        raise _err(403, 'agent_only', 'Proposals come from this business\'s assistant; the owner approves or declines')
    if not isinstance(body, dict):
        raise _err(400, 'bad_json', 'Body must be a JSON object')
    extra = set(body) - _PROPOSAL_KEYS
    if extra:
        raise _err(422, 'bad_request', 'Unknown keys: ' + ', '.join(sorted(extra)[:10]))
    now = now or _now()
    idem_h = _hash(body.get('idem'))
    prior = _by_idem(store, 'idem_sha256', idem_h)
    if prior is not None:
        exp = store.get('ads_experiment', prior['data']['experiment_id']) if prior['data'].get('experiment_id') else None
        return 200, {'proposal': prior, 'experiment': exp, 'replayed': True}
    kind = body.get('kind')
    if kind not in PROPOSAL_KINDS:
        raise _err(422, 'bad_kind', 'kind must be one of: ' + ', '.join(PROPOSAL_KINDS))
    title = _text(body, 'title', TITLE_MAX, required=True)
    summary = _text(body, 'summary', TEXT_MAX)
    hypothesis = _text(body, 'hypothesis', TEXT_MAX, required=True)
    metric = _text(body, 'metric', 300, required=True)
    review = _review_date(body.get('review_date'), now)
    money = _money(body.get('money'))
    check = _claim_check(body.get('claim_check'), now)
    draft = body.get('draft_ref')
    if draft is not None and (not isinstance(draft, str) or not _SLUG_RE.match(draft)):
        raise _err(422, 'bad_draft_ref', 'draft_ref is the operator draft id (a lower-case slug)')
    details = body.get('details')
    if details is not None and not isinstance(details, dict):
        raise _err(422, 'bad_details', 'details is an object')
    note = _text(body, 'body', TEXT_MAX)
    source = body.get('source')
    exp = store.create('ads_experiment', {
        'name': title, 'question': hypothesis, 'metric': metric, 'status': 'queued',
        'start': 'after the owner approves and the ads operator builds it',
        'details': {'proposal_kind': kind, 'review_date': review, 'money': money, 'draft_ref': draft,
                    'decision': 'proposed'}}, by=by, source=source, agent=True, via_pack=True)
    data = {'kind': kind, 'title': title, 'summary': summary, 'hypothesis': hypothesis, 'metric': metric,
            'review_date': review, 'money': money, 'state': 'proposed', 'draft_ref': draft,
            'experiment_id': exp['id'], 'proposed_by_role': 'agent', 'claim_check': check, 'idem_sha256': idem_h,
            'details': details, 'body': note}
    rec = store.create(PROPOSAL, {k: v for k, v in data.items() if v is not None}, by=by, source=source, agent=True,
                       via_pack=True, route=True)
    exp_d = dict(exp['data'])
    exp_d['details'] = dict(exp_d.get('details') or {}, proposal_id=rec['id'])
    exp = store.update('ads_experiment', exp['id'], {'details': exp_d['details']}, expected_version=exp['version'],
                       by=by, source=source, agent=True, via_pack=True)
    return 201, {'proposal': rec, 'experiment': exp, 'replayed': False}


def owner_refusal(*, agent, admin, session, uid, owner_id):
    """Why this caller may NOT decide for the owner, as a SchemaError, or None when it is the owner.
    The owner is ONE named Clerk user id (BIZ_OWNER_USER_ID), signed in with Clerk on this business's own origin.
    Never: an agent key, the platform admin (any origin), a staff-origin session, a local no-Clerk session, any other
    allowlisted user. Unset owner id -> refused for everyone (fail closed). PR #668 review B1/B2."""
    if agent:
        return _err(403, 'owner_only', 'Only the owner approves or declines; an agent key cannot decide')
    if admin:
        return _err(403, 'admin_read_only', 'The platform admin may read a proposal, never decide it for the owner')
    if session != 'clerk' or not uid:
        return _err(403, 'owner_only', 'Only the owner\'s own sign-in on this business\'s app decides; a staff-page '
                                       'or local session cannot')
    if not owner_id:
        return _err(403, 'owner_not_configured', 'This business has no named owner (BIZ_OWNER_USER_ID is not set), '
                                                 'so nobody can approve or decline yet')
    if uid != owner_id:
        return _err(403, 'not_the_owner', 'Only the business owner approves or declines; this sign-in is not the owner')
    return None


def decide_proposal(store, pid, body, *, by, agent, admin, session, uid, owner_id, if_match, now=None) -> dict:
    """The OWNER approves or declines. Approval only moves the proposal to approved: nothing is sent anywhere."""
    why = owner_refusal(agent=agent, admin=admin, session=session, uid=uid, owner_id=owner_id)
    if why is not None:
        raise why
    if not isinstance(body, dict) or set(body) - {'decision', 'reason', 'idem'}:
        raise _err(400, 'bad_json', 'Body is {decision: approve|decline, reason?, idem}')
    decision = body.get('decision')
    if decision not in ('approve', 'decline'):
        raise _err(422, 'bad_decision', 'decision must be approve or decline')
    reason = _text(body, 'reason', REASON_MAX)
    idem_h = _hash(body.get('idem'))
    rec = _get_proposal(store, pid)
    d = rec['data']
    if d.get('decision_idem_sha256') == idem_h:
        return {'proposal': rec, 'replayed': True}
    if d.get('state') != 'proposed':
        raise _err(409, 'already_decided', f'This proposal is already {d.get("state")}', state=d.get('state'))
    if if_match is None:
        raise _err(428, 'if_match_required', 'Send If-Match: <version> (the proposal\'s version)')
    if if_match != rec['version']:
        raise _err(409, 'version_conflict', 'This proposal changed since you loaded it. Reload to see it.',
                   version=rec['version'])
    now = now or _now()
    state = 'approved' if decision == 'approve' else 'declined'
    patch = {'state': state, 'decided_by': by, 'decided_at': _iso(now), 'decision_idem_sha256': idem_h}
    if reason:
        patch['decision_reason'] = reason
    out = store.update(PROPOSAL, pid, patch, expected_version=rec['version'], by=by, agent=False, via_pack=True,
                       route=True)
    exp_id = d.get('experiment_id')
    if exp_id:
        try:
            exp = store.get('ads_experiment', exp_id)
        except Exception:
            exp = None
        if exp is not None:
            det = dict(exp['data'].get('details') or {}, decision=state, decided_at=_iso(now))
            ep = {'details': det}
            if state == 'declined':
                ep['status'] = 'stopped'
                ep['decision'] = f'The owner declined on {now.date().isoformat()}' + (f': {reason}' if reason else '')
            store.update('ads_experiment', exp_id, ep, expected_version=exp['version'], by=by, agent=False,
                         via_pack=True)
    store.note_activity(collection=PROPOSAL, record_id=pid, type_='ads_proposal_decided', by=by,
                        diff={'decision': state})
    return {'proposal': out, 'replayed': False,
            'next': ('The ads operator builds it only inside this account\'s limits; nothing has changed in the ad '
                     'account yet') if state == 'approved' else 'Nothing will be built'}


def withdraw_proposal(store, pid, body, *, by, agent) -> dict:
    if not agent:
        raise _err(403, 'agent_only', 'Only this business\'s assistant withdraws its own proposal')
    if not isinstance(body, dict):
        raise _err(400, 'bad_json', 'Body must be a JSON object')
    reason = _text(body, 'reason', REASON_MAX, required=True)
    rec = _get_proposal(store, pid)
    if rec['data'].get('state') == 'withdrawn':
        return {'proposal': rec, 'replayed': True}
    if rec['data'].get('state') != 'proposed':
        raise _err(409, 'already_decided', f'This proposal is already {rec["data"].get("state")}')
    out = store.update(PROPOSAL, pid, {'state': 'withdrawn', 'withdraw_reason': reason}, expected_version=rec['version'],
                       by=by, source=body.get('source'), agent=True, via_pack=True, route=True)
    return {'proposal': out, 'replayed': False}


def list_proposals(store, state=None) -> dict:
    if state is not None and state not in PROPOSAL_STATES:
        raise _err(400, 'bad_query', 'state is one of: ' + ', '.join(PROPOSAL_STATES))
    page = store.list(PROPOSAL, where={'state': state} if state else None, sort='-created_at', limit=200)
    return {'proposals': page['records'], 'count': len(page['records'])}


def register_routes(bp, api, ctx):
    from flask import jsonify, request

    def ads_board():
        ctx.require_pack(PACK)
        return jsonify(board(ctx.store()))

    def proposals():
        ctx.require_pack(PACK)
        if request.method == 'GET':
            return jsonify(list_proposals(ctx.store(), request.args.get('state')))
        status, out = create_proposal(ctx.store(), ctx.body(), by=ctx.by(), agent=ctx.is_agent())
        return jsonify(out), status

    def proposal_one(pid):
        ctx.require_pack(PACK)
        return jsonify({'proposal': _get_proposal(ctx.store(), pid)})

    def proposal_decide(pid):
        ctx.require_pack(PACK)
        im = request.headers.get('If-Match')
        try:
            im = int(im) if im is not None else None
        except ValueError:
            raise _err(400, 'bad_if_match', 'If-Match is the proposal\'s version number')
        session, uid = ctx.person_session()
        return jsonify(decide_proposal(ctx.store(), pid, ctx.body(), by=ctx.by(), agent=ctx.is_agent(),
                                       admin=ctx.is_platform_admin(), session=session, uid=uid,
                                       owner_id=ctx.owner_user_id(), if_match=im))

    def proposal_withdraw(pid):
        ctx.require_pack(PACK)
        return jsonify(withdraw_proposal(ctx.store(), pid, ctx.body(), by=ctx.by(), agent=ctx.is_agent()))

    bp.add_url_rule(f'{api}/ads/board', endpoint='ads_board', view_func=ads_board, methods=['GET'])
    bp.add_url_rule(f'{api}/ads/proposals', endpoint='ads_proposals', view_func=proposals, methods=['GET', 'POST'])
    bp.add_url_rule(f'{api}/ads/proposals/<pid>', endpoint='ads_proposal_one', view_func=proposal_one,
                    methods=['GET'])
    bp.add_url_rule(f'{api}/ads/proposals/<pid>/decide', endpoint='ads_proposal_decide', view_func=proposal_decide,
                    methods=['POST'])
    bp.add_url_rule(f'{api}/ads/proposals/<pid>/withdraw', endpoint='ads_proposal_withdraw',
                    view_func=proposal_withdraw, methods=['POST'])

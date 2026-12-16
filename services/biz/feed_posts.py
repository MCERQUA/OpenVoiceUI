"""services/biz/feed_posts.py — what the business's own agent posts to its owner's feed (feed app phase 2, step 4).

The agent (X-Agent-Key of THIS business) posts a card with POST /api/biz/v1/feed/posts. The owner answers on any
card with the `comment` verb (services/biz/feed.py act) or approves a post the agent asked to have approved. The
agent reads those answers at GET /api/biz/v1/feed/responses. All of it is `feed_post` records in this business's
own business.db: nothing is sent anywhere, and no other business can reach it (the store is the container's).

What this route checks that the generic record routes cannot (they refuse feed_post: route_owned):
  * author_role comes from the caller (agent key -> agent, a person's session -> owner), never from the body;
  * links and media are paths on this business's own site (/pages/..., /uploads/...): never another host,
    never another business's domain, never a scheme;
  * a post that carries money (a $ figure, or a number followed by dollars / USD / CAD) needs a second reader
    first: claim_check = {by, model (sonnet or opus), verdict: PASS, at (within 7 days)}. Rule: tenant agents
    run on GLM, and a money figure an owner reads gets a Claude re-read against its source first (memory
    glm-tenant-agent-output-gets-claude-review). [probation] The backend can check that the record says a
    second reader passed it, not that one did: an independent audit of a sample is owed.
  * a reply (reply_to) must answer a card that is in THIS business's feed (else 404, nothing written);
  * one idempotency key per post: a retried POST returns the first post and writes nothing.
There is no delete. The agent withdraws its own post (it stays, marked withdrawn), or posts a replacement with
`supersedes`, which shows the old one as withdrawn.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from services.biz.feed import (CARD_ID_RE, IDEM_RE, FeedError, _lock_for, _parse, _short, post_card_id, project)

POST_KINDS = ('deliverable', 'notice', 'approval', 'media')
TITLE_MAX = 90
BODY_MAX = 4000
MEDIA_MAX = 6
REASON_MAX = 300
_PATH_RE = re.compile(r'^/(pages|uploads)/[A-Za-z0-9][A-Za-z0-9._~%/-]{0,300}(\?[A-Za-z0-9=&._%-]{0,200})?\Z')
_MEDIA_RE = re.compile(r'^/uploads/[A-Za-z0-9][A-Za-z0-9._~%/-]{0,300}\Z')
_MONEY_RE = re.compile(r'\$\s?\d|\b\d[\d,]*(\.\d+)?\s?(k\s)?(dollars|usd|cad)\b', re.IGNORECASE)
_CHECK_KEYS = {'by', 'model', 'verdict', 'at'}
_POST_KEYS = {'kind', 'title', 'body', 'url', 'media', 'topic', 'reply_to', 'supersedes', 'claim_check', 'idem',
              'source'}
CLAIM_CHECK_MAX_AGE = timedelta(days=7)


def _same_origin_path(v, rx, what):
    if v is None:
        return None
    if not isinstance(v, str) or '..' in v or '//' in v or '\\' in v or not rx.match(v):
        raise FeedError(422, 'bad_link', f'{what} must be a path on this business\'s own site '
                                         '(/pages/<file> or /uploads/<file>), never another site')
    return v


def carries_money(*texts) -> bool:
    return any(isinstance(t, str) and _MONEY_RE.search(t) for t in texts)


def _claim_check(v, now):
    if not isinstance(v, dict) or set(v) - _CHECK_KEYS or not _CHECK_KEYS <= set(v):
        raise FeedError(422, 'claim_check_required',
                        'This post carries money. Have a second reader (a sonnet or opus model) check every figure '
                        'against its source first, then send claim_check = {by, model, verdict: "PASS", at}')
    model = v.get('model')
    if not isinstance(model, str) or not re.search(r'sonnet|opus', model, re.IGNORECASE):
        raise FeedError(422, 'claim_check_required', 'claim_check.model must be a sonnet or opus model')
    if v.get('verdict') != 'PASS':
        raise FeedError(422, 'claim_check_failed', 'The second reader did not pass this post; fix it before posting')
    if not isinstance(v.get('by'), str) or not 1 <= len(v['by']) <= 120:
        raise FeedError(422, 'claim_check_required', 'claim_check.by names who checked it (up to 120 characters)')
    at = _parse(v.get('at'))
    if at is None or at > now + timedelta(minutes=5) or now - at > CLAIM_CHECK_MAX_AGE:
        raise FeedError(422, 'claim_check_required', 'claim_check.at is when it was checked (ISO time, '
                                                     'within the last 7 days)')
    return {'by': v['by'], 'model': model[:80], 'verdict': 'PASS', 'at': v['at']}


def _idem(body):
    idem = body.get('idem')
    if not isinstance(idem, str) or not IDEM_RE.match(idem):
        raise FeedError(422, 'idem_required', 'Send an idempotency key "idem" (8-80 letters, digits, _.:-)')
    return hashlib.sha256(idem.encode()).hexdigest()


def _post_by_idem(store, idem_h, role):
    with store._read() as conn:
        row = conn.execute("SELECT id FROM records WHERE tenant = ? AND collection = 'feed_post' "
                           "AND json_extract(data, '$.idem_sha256') = ? "
                           "AND json_extract(data, '$.author_role') = ? LIMIT 1",
                           (store.tenant, idem_h, role)).fetchone()
    return store.get('feed_post', row['id']) if row else None


def comment_by_idem(store, idem_h):
    return _post_by_idem(store, idem_h, 'owner')


def create_post(store, body, *, by, agent) -> dict:
    """The agent posts one card (or one reply on a card). -> {post, card_id, replayed}."""
    if not agent:
        raise FeedError(403, 'agent_only', 'Posts come from this business\'s assistant; the owner comments on a card')
    if not isinstance(body, dict):
        raise FeedError(400, 'bad_json', 'Body must be a JSON object')
    extra = set(body) - _POST_KEYS
    if extra:
        raise FeedError(422, 'bad_request', 'Unknown keys: ' + ', '.join(sorted(extra)[:10]))
    idem_h = _idem(body)
    kind = body.get('kind')
    if kind not in POST_KINDS:
        raise FeedError(422, 'bad_kind', 'kind must be one of: ' + ', '.join(POST_KINDS))
    title = body.get('title')
    if not isinstance(title, str) or not title.strip() or len(title) > TITLE_MAX:
        raise FeedError(422, 'bad_title', f'title is plain words, 1-{TITLE_MAX} characters')
    text = body.get('body')
    if text is not None and (not isinstance(text, str) or len(text) > BODY_MAX):
        raise FeedError(422, 'bad_body', f'body is text up to {BODY_MAX} characters')
    url = _same_origin_path(body.get('url'), _PATH_RE, 'url')
    media = body.get('media')
    if media is not None:
        if not isinstance(media, list) or len(media) > MEDIA_MAX:
            raise FeedError(422, 'bad_media', f'media is a list of up to {MEDIA_MAX} items')
        clean = []
        for m in media:
            if not isinstance(m, dict) or set(m) - {'type', 'url'} or m.get('type') not in ('image', 'video', 'audio'):
                raise FeedError(422, 'bad_media', 'each media item is {type: image|video|audio, url: /uploads/...}')
            clean.append({'type': m['type'], 'url': _same_origin_path(m.get('url'), _MEDIA_RE, 'media url')})
        media = clean
    topic = body.get('topic')
    if topic is not None and (not isinstance(topic, str) or not re.match(r'^[a-z][a-z0-9_-]{0,39}\Z', topic)):
        raise FeedError(422, 'bad_topic', 'topic is a short lower-case word (social, quote, report, ...)')
    now = datetime.now(timezone.utc)
    check = None
    if carries_money(title, text):
        check = _claim_check(body.get('claim_check'), now)
    elif body.get('claim_check') is not None:
        check = _claim_check(body.get('claim_check'), now)
    reply_to, supersedes = body.get('reply_to'), body.get('supersedes')
    if reply_to is not None and (not isinstance(reply_to, str) or not CARD_ID_RE.match(reply_to)):
        raise FeedError(404, 'not_found', 'reply_to is a card id of this business\'s feed')
    with _lock_for(store):
        prior = _post_by_idem(store, idem_h, 'agent')
        if prior is not None:
            d = prior['data']
            return {'post': prior, 'card_id': d.get('reply_to') or post_card_id(prior['id']), 'replayed': True}
        if reply_to is not None and reply_to not in project(store)['cards']:
            # the same wall as an owner action: a card that is not in THIS business's feed is not found
            raise FeedError(404, 'not_found', 'No such card in this business')
        if supersedes is not None:
            try:
                old = store.get('feed_post', supersedes) if isinstance(supersedes, str) else None
            except Exception:
                old = None
            if old is None or old['data'].get('author_role') != 'agent' or old['data'].get('reply_to'):
                raise FeedError(404, 'not_found', 'supersedes names a post of this business\'s assistant')
        data = {'kind': kind, 'title': title.strip(), 'body': text, 'url': url, 'media': media, 'topic': topic,
                'reply_to': reply_to, 'supersedes': supersedes, 'author_role': 'agent', 'status': 'posted',
                'claim_check': check, 'idem_sha256': idem_h}
        rec = store.create('feed_post', {k: v for k, v in data.items() if v is not None}, by=by,
                           source=body.get('source'), agent=True, route=True)
    return {'post': rec, 'card_id': reply_to or post_card_id(rec['id']), 'replayed': False}


def withdraw_post(store, post_id, body, *, by, agent, if_match) -> dict:
    """The agent withdraws its own post. It stays (no delete), shown as withdrawn with the reason."""
    if not agent:
        raise FeedError(403, 'agent_only', 'Only this business\'s assistant withdraws its own posts')
    if not isinstance(body, dict):
        raise FeedError(400, 'bad_json', 'Body must be a JSON object')
    reason = body.get('reason')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > REASON_MAX:
        raise FeedError(422, 'bad_reason', f'Say why in "reason" (1-{REASON_MAX} characters)')
    with _lock_for(store):
        try:
            post = store.get('feed_post', post_id)
        except Exception:
            raise FeedError(404, 'not_found', 'No such post in this business')
        if post['data'].get('author_role') != 'agent':
            raise FeedError(404, 'not_found', 'No such post of this business\'s assistant')
        if post['data'].get('status') == 'withdrawn':
            return {'post': post, 'replayed': True}
        if if_match is None:
            raise FeedError(428, 'if_match_required', 'Send If-Match: <version> (the post\'s version)')
        if if_match != post['version']:
            raise FeedError(409, 'version_conflict', 'This post changed since you read it', version=post['version'])
        rec = store.update('feed_post', post_id, {'status': 'withdrawn', 'withdraw_reason': reason.strip(),
                                                   'withdrawn_at': datetime.now(timezone.utc).isoformat(
                                                       timespec='seconds').replace('+00:00', 'Z')},
                           expected_version=post['version'], by=by, source=body.get('source'), agent=True,
                           route=True)
    return {'post': rec, 'replayed': False}


def owner_comment(store, cid, text, *, by, idem_h) -> dict:
    """An owner's comment on a card of this business's feed (the caller already checked the card is in it)."""
    return store.create('feed_post', {'kind': 'comment', 'title': _short(text, TITLE_MAX), 'body': text,
                                      'reply_to': cid, 'author_role': 'owner', 'status': 'posted',
                                      'idem_sha256': idem_h}, by=by, agent=False, route=True)


def responses(store, *, since=None, unanswered=False) -> dict:
    """What the owner said back: comments on any card, and approvals of posts the agent asked about."""
    since_dt = _parse(since) if since else None
    if since and since_dt is None:
        raise FeedError(400, 'bad_query', 'since is an ISO time, e.g. 2026-12-02T10:00:00Z')
    cards = project(store)['cards']
    with store._read() as conn:
        rows = conn.execute("SELECT id, data, created_at FROM records WHERE tenant = ? AND collection = 'feed_post' "
                            "AND archived_at IS NULL ORDER BY created_at, id", (store.tenant,)).fetchall()
        approvals = conn.execute("SELECT record_id, at, diff FROM activity WHERE tenant = ? "
                                 "AND type = 'feed_post_approved' ORDER BY id", (store.tenant,)).fetchall()
    posts = [(r['id'], json.loads(r['data'] or '{}'), r['created_at']) for r in rows]
    agent_replies: dict = {}
    for pid, d, at in posts:
        if d.get('author_role') == 'agent' and d.get('reply_to'):
            agent_replies.setdefault(d['reply_to'], []).append(at)
    items = []
    for pid, d, at in posts:
        if d.get('author_role') != 'owner':
            continue
        target = d.get('reply_to')
        answered = any(a > at for a in agent_replies.get(target, []))
        items.append({'type': 'comment', 'id': pid, 'card_id': target,
                      'card_title': (cards.get(target) or {}).get('title'), 'at': at, 'text': d.get('body') or '',
                      'answered': answered})
    for r in approvals:
        diff = json.loads(r['diff'] or '{}')
        target = diff.get('card_id')
        answered = any(a > r['at'] for a in agent_replies.get(target, []))
        items.append({'type': 'approved', 'id': r['record_id'], 'card_id': target,
                      'card_title': (cards.get(target) or {}).get('title'), 'at': r['at'], 'text': None,
                      'answered': answered})
    if since_dt is not None:
        items = [i for i in items if (_parse(i['at']) or since_dt) > since_dt]
    if unanswered:
        items = [i for i in items if not i['answered']]
    items.sort(key=lambda i: (i['at'] or '', i['id']))
    return {'responses': items, 'count': len(items),
            'reply_with': 'POST /api/biz/v1/feed/posts {kind: "notice", title, body, reply_to: <card_id>, idem, source}'}

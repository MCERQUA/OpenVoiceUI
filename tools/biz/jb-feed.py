#!/usr/bin/env python3
"""jb-feed — the business agent's command line for its owner's feed (feed app phase 2, step 4).

Runs INSIDE the tenant's openclaw container (python3 stdlib only). It talks to this business's own backend,
http://openvoiceui:5001/api/biz/v1, with this business's own agent key ($AGENT_API_KEY). It never names a
business (the backend is the container's) and never sends anything to the owner: the feed shows the card, and
the agent tells its owner about it in its own words, from its own number or mailbox.

  jb-feed post   --kind deliverable|notice|approval|media --title "..." [--body "..."] [--url /pages/x.html]
                 [--image /uploads/a.png] [--video /uploads/b.mp4] [--topic social] [--reply-to c-0123456789]
                 [--supersedes <post id>] [--check-by <lane> --check-model <sonnet|opus model> --check-at <iso>]
                 --why "<where this came from: the message, the file>" [--channel sms|voice|email|photo|web]
  jb-feed withdraw <post id> --reason "..." --version <n> --why "..."
  jb-feed responses [--unanswered] [--since <iso>]       what the owner said back (comments, approvals)
  jb-feed list [--view needs|recent|favorites|done|all]  the feed as the owner sees it

A post that names money ($ or a number with dollars/USD/CAD) is refused until a second reader (a sonnet or opus
model) checked every figure against its source: pass --check-by/--check-model/--check-at (verdict PASS).
Exit: 0 ok, 1 refused by the backend (the reason is printed), 2 cannot reach it, 64 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get('JB_BASE', 'http://openvoiceui:5001') + '/api/biz/v1'


def _call(method, path, body=None, headers=None):
    key = os.environ.get('AGENT_API_KEY', '')
    if not key:
        print('jb-feed: AGENT_API_KEY is not set in this container', file=sys.stderr)
        return 2, None
    h = {'X-Agent-Key': key, 'Accept': 'application/json', 'User-Agent': 'jb-feed/1'}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:          # noqa: S310 (fixed in-network base)
            return 0, json.loads(r.read() or b'null')
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b'null')
        except ValueError:
            payload = {'error': f'HTTP {e.code}'}
        return 1, dict(payload if isinstance(payload, dict) else {}, http=e.code)
    except (urllib.error.URLError, OSError) as e:
        print(f'jb-feed: cannot reach the business backend ({e})', file=sys.stderr)
        return 2, None


def _source(a):
    return {'channel': a.channel, 'ref': a.ref or f'jb-feed:{int(time.time())}', 'words': a.why}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='jb-feed', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('post')
    p.add_argument('--kind', required=True, choices=['deliverable', 'notice', 'approval', 'media'])
    p.add_argument('--title', required=True)
    p.add_argument('--body')
    p.add_argument('--url')
    p.add_argument('--image', action='append', default=[])
    p.add_argument('--video', action='append', default=[])
    p.add_argument('--audio', action='append', default=[])
    p.add_argument('--topic')
    p.add_argument('--reply-to')
    p.add_argument('--supersedes')
    p.add_argument('--check-by')
    p.add_argument('--check-model')
    p.add_argument('--check-at')
    p.add_argument('--idem', help='idempotency key; reuse it when you retry the same post')
    w = sub.add_parser('withdraw')
    w.add_argument('post_id')
    w.add_argument('--reason', required=True)
    w.add_argument('--version', required=True, type=int)
    for q in (p, w):
        q.add_argument('--why', required=True, help='where this came from (the message, the file)')
        q.add_argument('--channel', default='web', choices=['sms', 'voice', 'email', 'photo', 'web'])
        q.add_argument('--ref')
    r = sub.add_parser('responses')
    r.add_argument('--unanswered', action='store_true')
    r.add_argument('--since')
    li = sub.add_parser('list')
    li.add_argument('--view', default='needs', choices=['needs', 'recent', 'favorites', 'done', 'all'])
    a = ap.parse_args(argv)

    if a.cmd == 'post':
        body = {'kind': a.kind, 'title': a.title, 'idem': a.idem or f'jbf-{uuid.uuid4()}', 'source': _source(a)}
        for k in ('body', 'url', 'topic', 'supersedes'):
            if getattr(a, k):
                body[k] = getattr(a, k)
        if a.reply_to:
            body['reply_to'] = a.reply_to
        media = [{'type': 'image', 'url': u} for u in a.image] + [{'type': 'video', 'url': u} for u in a.video] + \
            [{'type': 'audio', 'url': u} for u in a.audio]
        if media:
            body['media'] = media
        if a.check_by or a.check_model or a.check_at:
            body['claim_check'] = {'by': a.check_by, 'model': a.check_model, 'verdict': 'PASS', 'at': a.check_at}
        rc, out = _call('POST', '/feed/posts', body)
    elif a.cmd == 'withdraw':
        rc, out = _call('POST', f'/feed/posts/{a.post_id}/withdraw', {'reason': a.reason, 'source': _source(a)},
                        {'If-Match': str(a.version)})
    elif a.cmd == 'responses':
        q = []
        if a.unanswered:
            q.append('unanswered=1')
        if a.since:
            q.append('since=' + urllib.request.quote(a.since))
        rc, out = _call('GET', '/feed/responses' + ('?' + '&'.join(q) if q else ''))
    else:
        rc, out = _call('GET', f'/feed?view={a.view}')
    if out is not None:
        print(json.dumps(out, indent=1))
    return rc


if __name__ == '__main__':
    sys.exit(main())

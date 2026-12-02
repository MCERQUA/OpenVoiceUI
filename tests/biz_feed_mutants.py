"""Negative controls for the client feed (routes/biz_feed.py, services/biz/feed.py, feed_state).

    python3 tests/biz_feed_mutants.py [name ...]      (repo root as cwd; BIZ_MUTANTS_DIR = where copies go)

Each mutant is a deliberately broken copy of the code (one edit). The named tests MUST fail on it; a
mutant the tests do not catch is a test that never proved anything. A control run of the same tests on an
unbroken copy must pass first, so a "caught" is not just a broken harness. Same contract as
tests/biz_mutants.py; kept separate so a feed run does not re-run the whole risk-transfer suite.
Copies are left in BIZ_MUTANTS_DIR (about 26 MB each) for inspection; this harness never deletes.
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRATCH = os.environ.get('BIZ_MUTANTS_DIR', '/tmp/biz-feed-mutants')
FD = 'services/biz/feed.py'
SJ = 'default-schemas/core/feed_state.json'
T = 'tests/test_biz_feed.py::'
P = 'tests/test_biz_feed_posts.py::'
FP = 'services/biz/feed_posts.py'

# (name, [(file, old, new)], [tests that must fail])
MUTANTS = [
    # TENANT CHECK 1: a platform answer for another business becomes cards
    ('tenant-check-1-off', [(FD, "    if body.get('tenant') != tenant:\n        logger.error",
                             "    if False:\n        logger.error")],
     [T + 'test_n10_a_platform_answer_for_another_business_is_refused']),
    # TENANT CHECK 2: an action on a card id that is not in this business's projection is accepted
    ('tenant-check-2-off', [(FD, "        card = p['cards'].get(cid)\n        if card is None:\n"
                                 "            raise FeedError(404, 'not_found', 'No such card in this business')",
                             "        card = p['cards'].get(cid) or {'id': cid, 'mine': {}, '_approvable': False,\n"
                             "            'source': {'type': 'record', 'ref': str(body.get('source_ref') or cid)}}")],
     [T + 'test_n10_one_business_never_reaches_another_businesss_feed']),
    # course card ids without the tenant: the same course item has the same card id in every business
    ('course-ref-without-tenant', [(FD, "            cards.append(_card(stype='course', ref=f'{tenant}/{it[\"id\"]}',",
                                    "            cards.append(_card(stype='course', ref=it['id'],")],
     [T + 'test_n10_one_business_never_reaches_another_businesss_feed']),
    # an agent key may act on a card
    ('owner-only-off', [(FD, "    if agent:\n        raise FeedError(403, 'owner_only'",
                         "    if False:\n        raise FeedError(403, 'owner_only'")],
     [T + 'test_an_agent_reads_the_feed_but_never_acts']),
    # both walls off at once: the feed route's owner check AND feed_state's staff_only
    ('owner-only-and-staff-only-off', [(FD, "    if agent:\n        raise FeedError(403, 'owner_only'",
                                        "    if False:\n        raise FeedError(403, 'owner_only'"),
                                       (SJ, '  "staff_only": true,', '  "staff_only": false,')],
     [T + 'test_an_agent_reads_the_feed_but_never_acts']),
    # feed_state writable by an agent through the generic record routes
    ('feed-state-not-staff-only', [(SJ, '  "staff_only": true,', '  "staff_only": false,')],
     [T + 'test_an_agent_reads_the_feed_but_never_acts']),
    # If-Match ignored: last write wins
    ('if-match-ignored', [(FD, "        if if_match != version:", "        if False:")],
     [T + 'test_actions_need_if_match_and_survive_a_restart']),
    # the idempotency key ignored: a retried tap writes twice
    ('idem-ignored', [(FD, "        if cur and cur['data'].get('last_idem') == idem_h:", "        if False:")],
     [T + 'test_a_repeated_idempotency_key_writes_once']),
    # approve allowed on any card
    ('approve-any-card', [(FD, "            if not card.get('_approvable') or card['source']['type'] not in ('course', 'deliverable'):",
                           "            if False:")],
     [T + 'test_only_course_approval_cards_can_be_approved']),
    # the raw idempotency key stored (a long digit run trips the card-number guard)
    ('idem-stored-raw', [(FD, "        patch, clear = {'last_verb': verb, 'last_idem': idem_h}, []",
                          "        patch, clear = {'last_verb': verb, 'last_idem': idem}, []"),
                         (SJ, '      "format": "sha256",\n      "label": "sha256 of the idempotency key',
                          '      "label": "sha256 of the idempotency key')],
     [T + 'test_keys_and_page_ids_that_look_like_card_numbers_still_work']),
    # from the independent verifier (2026-11-25), written from the spec
    ('v2-tenant-check-1-accepts-nameless', [(FD, "    if body.get('tenant') != tenant:\n        logger.error",
                                             "    if body.get('tenant') not in (tenant, None):\n        logger.error")],
     [T + 'test_a_course_answer_that_names_no_business_is_refused']),
    ('v3-approve-item-from-request', [(FD, "receipt = course_confirm(store, card['_item'], token)",
                                       "receipt = course_confirm(store, body.get('item_id') or card['_item'], token)")],
     [T + 'test_approve_confirms_the_cards_own_item_whatever_the_body_says']),
    ('v4-limit-cap-off', [(FD, "limit = max(1, min(int(limit), MAX_LIMIT))", "limit = max(1, int(limit))")],
     [T + 'test_page_size_is_capped']),
    ('v7-canvas-unreadable-looks-empty', [(FD, "        return _source('unreachable', 'The page list could not be read')",
                                           "        return _source('empty', 'No pages have been made yet')")],
     [T + 'test_an_unreadable_page_list_is_said_not_hidden']),
    # the verifier's blocker: needs-you built only from the activity window; a cut window not said
    ('flagged-only-from-window', [(FD, "        missing = [r['id'] for r in flagged_rows if r['id'] not in in_window]",
                                   "        missing = []")],
     [T + 'test_needs_you_survives_a_full_activity_window']),
    ('truncated-never-set', [(FD, "        truncated = len(acts) >= ACTIVITY_LIMIT", "        truncated = False")],
     [T + 'test_needs_you_survives_a_full_activity_window']),
    # verifier round 1/2 (spec-derived), run against the whole feed test file
    ('v1-route-agent-flag-off', [('routes/biz_feed.py', "by=ctx.by(), agent=ctx.is_agent(), token=token",
                                  "by=ctx.by(), agent=False, token=token")], ['tests/test_biz_feed.py']),
    ('v5-needs-shows-done', [(FD, "            return c['needs_you'] and not done", "            return c['needs_you']")],
     ['tests/test_biz_feed.py']),
    ('v8-confirm-without-tenant', [(FD, "f'/api/course/confirm?tenant={tenant}', tenant,", "'/api/course/confirm', '',")],
     ['tests/test_biz_feed.py']),
    ('w1-only-first-missing-flagged', [(FD, "        missing = [r['id'] for r in flagged_rows if r['id'] not in in_window]",
                                        "        missing = [r['id'] for r in flagged_rows if r['id'] not in in_window][:1]")],
     [T + 'test_needs_you_survives_a_full_activity_window']),
    ('w2-flagged-cap-not-said', [(FD, "            truncated = True\n            flagged_rows = flagged_rows[:FLAGGED_LIMIT]",
                                  "            flagged_rows = flagged_rows[:FLAGGED_LIMIT]")],
     [T + 'test_more_flagged_records_than_the_cap_says_so_with_the_real_total']),
    ('archived-flagged-needs-you', [(FD, "needs_you=bool(flagged) and not rec['archived_at'],", "needs_you=bool(flagged),")],
     [T + 'test_an_archived_flagged_record_never_needs_you_inside_or_outside_the_window']),
    # verifier round 3: archived records counted by the COUNT query (m4) or the flagged query (m10)
    ('m4-count-includes-archived', [(FD, "                f\"SELECT COUNT(*) FROM records WHERE tenant = ? AND archived_at IS NULL \"",
                                     "                f\"SELECT COUNT(*) FROM records WHERE tenant = ? \"")],
     [T + 'test_archived_flagged_records_are_never_counted']),
    ('m10-flagged-query-includes-archived', [(FD, "            f\"SELECT id, collection FROM records WHERE tenant = ? AND archived_at IS NULL \"",
                                              "            f\"SELECT id, collection FROM records WHERE tenant = ? \"")],
     [T + 'test_archived_flagged_records_are_never_counted',
      T + 'test_an_archived_flagged_record_outside_the_window_is_not_counted']),
    # an unreachable source shown as "nothing" instead of saying so
    ('unreachable-looks-empty', [(FD, "        return _source('unreachable', 'The course service could not be reached from this server')",
                                  "        return _source('empty', 'This business has no course set up')")],
     [T + 'test_unreachable_course_is_said_not_hidden']),
]


# ── 2026-12-02: N10 403 + step 3 (renderer, jb.feed, contract C1) ──────────────────────────────────
TC = 'tests/test_biz_feed_contract.py::'
FJ = 'jb/v1/feed.js'
RENDER = [TC + 'test_the_renderer_suite_runs_in_ci']
MUTANTS += [
    # a real session of another business gets 401 again (the 403 classifier removed from the app gate)
    ('n10-403-off', [('app.py', "                    if token_failure_reason(token) == TOKEN_NOT_ALLOWED:",
                      "                    if False:")],
     [T + 'test_n10_one_business_never_reaches_another_businesss_feed',
      T + 'test_only_a_real_session_of_another_business_is_403_everything_else_stays_401']),
    # 403 for any genuine-looking failure: an expired session of the RIGHT owner can no longer refresh
    ('n10-403-for-expired-too', [('app.py', "                    if token_failure_reason(token) == TOKEN_NOT_ALLOWED:",
                                  "                    if token_failure_reason(token) in (TOKEN_NOT_ALLOWED, 'expired'):")],
     [T + 'test_only_a_real_session_of_another_business_is_403_everything_else_stays_401']),
    # the renderer is not served from the image
    ('feed-js-not-served', [('routes/biz.py', "    'feed.js': 'application/javascript',",
                             "    'feed.js-off': 'application/javascript',")],
     [TC + 'test_the_renderer_is_served_from_the_image']),
    # a retried tap gets a NEW idempotency key (the server would act twice)
    ('feed-js-retry-new-key', [(FJ, "var key = prev && prev.verb === verb ? prev.idem : backend.idem();",
                                "var key = backend.idem();")], RENDER),
    # buttons not taken from the card's verbs (Approve on every card)
    ('feed-js-ignores-verbs', [(FJ, "    if (has(v, 'approve')) {", "    if (true) {")], RENDER),
    # values not escaped
    ('feed-js-no-escape', [(FJ, "    return String(s === null || s === undefined ? '' : s).replace(/[&<>\"']/g,",
                            "    return String(s === null || s === undefined ? '' : s).replace(/[]/g,")], RENDER),
    # off-site links and media drawn
    ('feed-js-any-url', [(FJ, "    return typeof u === 'string' && /^\\/(?!\\/)[^\\s\"'<>\\\\]*$/.test(u) ? u : null;",
                          "    return typeof u === 'string' ? u : null;")], RENDER),
    # a stale version (409) is retried blindly instead of re-reading the card
    ('feed-js-409-overwrites', [(FJ, "        if (e && e.status === 409) {", "        if (false) {")], RENDER),
    # a source that could not be read is drawn as nothing
    ('feed-js-unreachable-hidden', [(FJ, "      if (s.status === 'unreachable' || s.status === 'refused') bad.push(",
                                     "      if (false) bad.push(")], RENDER),
    # state kept in the browser
    ('feed-js-browser-storage', [(FJ, "  function mount(el, opts) {\n    opts = opts || {};",
                                  "  function mount(el, opts) {\n    opts = opts || {};\n"
                                  "    try { global.localStorage.setItem('jbf-view', opts.view || ''); } catch (e) {}")], RENDER),
    # jb.feed.act without If-Match (last write wins from the page)
    ('jb-feed-act-no-if-match', [('jb/v1/jb.js', "return call('POST', '/feed/' + enc(id) + '/actions', body, { 'If-Match': String(version) });",
                                  "return call('POST', '/feed/' + enc(id) + '/actions', body);")], RENDER),
    # the contract validator accepts anything (C1 would then prove nothing)
    ('contract-validator-accepts-all', [('tests/test_biz_feed_contract.py',
                                         "    out += [f'{k}: private key served' for k in card if k.startswith('_')]\n    return out",
                                         "    return []")],
     [TC + 'test_the_validator_rejects_every_known_bad_card']),
    # ── steps 4-5 (feed_post, comments, host snapshots) ──
    # the generic record routes may write feed_post (skipping the post route's checks)
    ('route-owned-off', [('services/biz/store.py', "        if spec.get('route_owned') and not route:",
                          "        if False:")],
     [P + 'test_only_the_agent_posts_and_never_through_the_generic_record_routes']),
    # a link to another site is accepted
    ('same-origin-off', [(FP, "    if not isinstance(v, str) or '..' in v or '//' in v or '\\\\' in v or not rx.match(v):",
                          "    if not isinstance(v, str):")],
     [P + 'test_links_and_media_stay_on_this_businesss_own_site']),
    # money goes out without a second reader
    ('money-check-off', [(FP, "    if carries_money(title, text):\n        check = _claim_check(body.get('claim_check'), now)",
                          "    if False:\n        check = _claim_check(body.get('claim_check'), now)")],
     [P + 'test_a_post_that_carries_money_needs_a_second_reader']),
    # any model counts as the second reader
    ('money-any-model', [(FP, "re.search(r'sonnet|opus', model, re.IGNORECASE)", "model")],
     [P + 'test_a_post_that_carries_money_needs_a_second_reader']),
    # a reply may answer another business's card
    ('reply-to-any-card', [(FP, "        if reply_to is not None and reply_to not in project(store)['cards']:",
                            "        if False:")],
     [P + 'test_n10_posts_comments_and_responses_never_cross_businesses']),
    # the body picks its author
    ('author-from-body', [(FP, "'author_role': 'agent', 'status': 'posted',",
                           "'author_role': body.get('author_role') or 'agent', 'status': 'posted',"),
                          (FP, "              'source'}", "              'source', 'author_role'}")],
     [P + 'test_only_the_agent_posts_and_never_through_the_generic_record_routes']),
    # the owner may post cards
    ('agent-only-off', [(FP, "    if not agent:\n        raise FeedError(403, 'agent_only', 'Posts come",
                         "    if False:\n        raise FeedError(403, 'agent_only', 'Posts come")],
     [P + 'test_only_the_agent_posts_and_never_through_the_generic_record_routes']),
    # a repeated post is written twice
    ('post-idem-off', [(FP, "        if prior is not None:\n            d = prior['data']",
                        "        if False:\n            d = prior['data']")],
     [P + 'test_a_repeated_post_is_written_once']),
    # a host snapshot that names another business is shown
    ('snapshot-tenant-off', [(FD, "    if payload.get('tenant') != store.tenant:\n        logger.error",
                              "    if False:\n        logger.error")],
     [P + 'test_n10_the_same_snapshot_item_is_a_different_card_in_each_business',
      P + 'test_a_snapshot_for_another_business_or_in_another_shape_shows_nothing']),
    # promise card ids without the tenant
    ('promise-ref-without-tenant', [(FD, "    return _card(stype='promise', ref=f'{tenant}/{pid}',",
                                     "    return _card(stype='promise', ref=pid,")],
     [P + 'test_n10_the_same_snapshot_item_is_a_different_card_in_each_business']),
    # an unreviewed social picture is shown
    ('social-unreviewed-shown', [(FD, "a.get('reviewed') is True\n", "True\n")],
     [P + 'test_social_snapshot_shows_only_checked_pictures_on_this_site']),
    # an old snapshot is shown as current
    ('snapshot-stale-ok', [(FD, "    if age_h > INBOUND_STALE_H:", "    if False:")],
     [P + 'test_a_missing_old_or_unreadable_snapshot_is_said']),
    # a withdrawn approval can still be approved
    ('withdrawn-approvable', [(FD, "        approvable = kind == 'approval' and not withdrawn",
                               "        approvable = kind == 'approval'")],
     [P + 'test_the_agent_withdraws_its_own_post_and_it_stays']),
    # an owner comment is not handed to the agent (responses forgets comments)
    ('responses-drop-comments', [(FP, "        if d.get('author_role') != 'owner':\n            continue",
                                  "        if True:\n            continue")],
     [P + 'test_comments_reach_the_agent_and_its_reply_lands_on_the_same_card']),
]


def _copy(name):
    dest = os.path.join(SCRATCH, name)
    n = 0
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(SCRATCH, f'{name}-{n}')
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns('.git', '__pycache__', 'runtime', 'node_modules'))
    return dest


def _run(cwd, tests):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    p = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', *tests],
                       cwd=cwd, env=env, capture_output=True, text=True)
    tail = [ln for ln in p.stdout.splitlines() if ln.strip()][-1:] or ['']
    return p.returncode, tail[0]


def main():
    only = [a for a in sys.argv[1:] if not a.startswith('-')]
    os.makedirs(SCRATCH, exist_ok=True)
    chosen = [m for m in MUTANTS if not only or m[0] in only]
    every_test = sorted({t for _, _, tests in chosen for t in tests})
    ctl = _copy('control')
    rc, tail = _run(ctl, every_test)
    print(f'control (unbroken copy, {len(every_test)} tests): rc={rc} {tail}')
    if rc != 0:
        print('CONTROL FAILED: the harness itself is broken, mutants prove nothing')
        return 1
    rows = []
    for name, edits, tests in chosen:
        d = _copy(name)
        for f, old, new in edits:
            path = os.path.join(d, f)
            text = open(path, encoding='utf-8').read()
            assert text.count(old) == 1, f'mutant {name}: anchor not unique ({text.count(old)}) in {f}'
            open(path, 'w', encoding='utf-8').write(text.replace(old, new))
        rc, tail = _run(d, tests)
        caught = rc != 0
        rows.append((name, caught))
        print(f"{'CAUGHT  ' if caught else 'SURVIVED'} {name:28s} tests={len(tests)} {tail}")
    caught = sum(1 for r in rows if r[1])
    print(f'--- mutants caught {caught}/{len(rows)}')
    return 0 if caught == len(rows) else 1


if __name__ == '__main__':
    sys.exit(main())

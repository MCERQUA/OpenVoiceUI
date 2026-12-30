"""routes/biz_questions.py — Onboarding Questions Feed routes on the common backend (/api/biz/v1/questions/*).

Registered onto `biz_bp` by `routes/biz.py` so the single tenant/Clerk/X-Agent-Key gate runs first.
Default-OFF and restricted to the pilot allowlist (`test-dev`) until operator enables it; `.off` always wins;
text-only pilot refuses JamDash tap writes (`403 text_only_pilot`); undo/retract still works while off.
"""
from __future__ import annotations

from flask import g, jsonify, request

from services.biz import questions as _q
from services.biz import verified_owner as _vo


def register(bp, api, ctx):
    def _err(exc: _q.QuestionError):
        return jsonify(exc.to_dict()), exc.status

    def _if_match_raw() -> str | None:
        raw = (request.headers.get('If-Match') or '').strip()
        if raw.startswith('W/'):
            raw = raw[2:]
        raw = raw.strip('"')
        return raw or None

    def _booking_arg() -> bool | None:
        raw = request.args.get('booking')
        if raw is None:
            return None
        v = raw.strip().lower()
        if v in ('0', 'false', 'no', 'off'):
            return False
        if v in ('1', 'true', 'yes', 'on'):
            return True
        return None

    def _block_sandbox_or_admin(*, allow_verified_owner_login: bool = False):
        if getattr(g, 'biz_sandbox', None):
            return jsonify({'error': 'Onboarding questions are not served in a dev sandbox',
                            'code': 'sandbox_refused'}), 403
        if getattr(g, 'biz_admin', False):
            if allow_verified_owner_login and not ctx.is_agent():
                proof_st, proof_why, _ = _vo.verify_login_proof(ctx.by(), session=getattr(g, 'biz_session', ''))
                if proof_st == 'yes':
                    return None
                if proof_st == 'proof_expired':
                    return jsonify({'error': proof_why, 'code': 'proof_expired'}), 409
            return jsonify({'error': 'An admin session may not mutate onboarding question facts',
                            'code': 'admin_read_only'}), 403
        return None

    @bp.get(f'{api}/questions/next')
    def questions_next():
        if getattr(g, 'biz_sandbox', None):
            return jsonify({'error': 'Onboarding questions are not served in a dev sandbox',
                            'code': 'sandbox_refused'}), 403
        try:
            n = max(1, min(int(request.args.get('n', 2)), 20))
        except ValueError:
            return jsonify({'error': 'n must be an integer', 'code': 'bad_query'}), 400
        try:
            out = _q.next_questions(
                ctx.store(),
                n=n,
                channel=request.args.get('channel', 'sms'),
                booking_enabled=_booking_arg(),
            )
            return jsonify(out)
        except _q.QuestionError as exc:
            return _err(exc)

    @bp.get(f'{api}/questions/facts')
    def questions_facts():
        if getattr(g, 'biz_sandbox', None):
            return jsonify({'error': 'Onboarding questions are not served in a dev sandbox',
                            'code': 'sandbox_refused'}), 403
        try:
            return jsonify(_q.list_facts(ctx.store(), booking_enabled=_booking_arg()))
        except _q.QuestionError as exc:
            return _err(exc)

    @bp.post(f'{api}/questions/<qid>/ask')
    def questions_ask(qid):
        refused = _block_sandbox_or_admin()
        if refused:
            return refused
        try:
            out = _q.ask_question(ctx.store(), qid, request.get_json(silent=True), by=ctx.by())
            return jsonify(out), 201
        except _q.QuestionError as exc:
            return _err(exc)

    @bp.post(f'{api}/questions/<qid>/readback')
    def questions_readback(qid):
        refused = _block_sandbox_or_admin()
        if refused:
            return refused
        try:
            out = _q.send_readback(ctx.store(), qid, request.get_json(silent=True), by=ctx.by())
            return jsonify(out), 201
        except _q.QuestionError as exc:
            return _err(exc)

    @bp.post(f'{api}/questions/answer')
    def questions_answer():
        refused = _block_sandbox_or_admin()
        if refused:
            return refused
        try:
            out = _q.answer_from_message(
                ctx.store(),
                request.get_json(silent=True),
                if_match=_if_match_raw(),
                by=ctx.by(),
                agent=ctx.is_agent(),
            )
            return jsonify(out), (200 if out.get('status') == 'idle' else 201)
        except _q.QuestionError as exc:
            return _err(exc)

    @bp.post(f'{api}/questions/<qid>/tap')
    def questions_tap(qid):
        refused = _block_sandbox_or_admin(allow_verified_owner_login=True)
        if refused:
            return refused
        try:
            out = _q.tap_answer(
                ctx.store(),
                qid,
                request.get_json(silent=True),
                if_match=_if_match_raw(),
                by=ctx.by(),
                session=getattr(g, 'biz_session', ''),
                agent=ctx.is_agent(),
            )
            return jsonify(out), 201
        except _q.QuestionError as exc:
            return _err(exc)

    @bp.post(f'{api}/questions/<qid>/retract')
    def questions_retract(qid):
        refused = _block_sandbox_or_admin(allow_verified_owner_login=True)
        if refused:
            return refused
        try:
            out = _q.retract_fact(
                ctx.store(),
                qid,
                request.get_json(silent=True),
                if_match=_if_match_raw(),
                by=ctx.by(),
                agent=ctx.is_agent(),
            )
            return jsonify(out), 201
        except _q.QuestionError as exc:
            return _err(exc)

    return [
        f'{api}/questions/next',
        f'{api}/questions/facts',
        f'{api}/questions/<qid>/ask',
        f'{api}/questions/<qid>/readback',
        f'{api}/questions/answer',
        f'{api}/questions/<qid>/tap',
        f'{api}/questions/<qid>/retract',
    ]

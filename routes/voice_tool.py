"""
routes/voice_tool.py — voices as an agent TOOL (Mike, 2026-12-08).

  GET  /api/tts/agent-voices     voices on WORKING providers, free/paid + usable flags,
                                 the profile (default) voice, the sticky state, the markup
  POST /api/tts/story            [{voice,text},...] -> one stitched MP3 saved to
                                 uploads/voice-stories/ + manifest row, server URL back
  GET  /api/tts/stories          the saved-story manifest
  POST /api/tts/voice/stick      {voice, provider?, asked_by, reason?}: the owner asked the
                                 agent to speak in this voice from now on (profile, server-side)
  POST /api/tts/voice/revert     {asked_by, reason?}: switch back to the voice before
  GET  /api/tts/voice/state      current sticky voice + change history (who asked, when)

USE (per-reply markup ``[voice:name]...[/voice]``) lives in the /api/conversation TTS path;
MAKE is the existing POST /api/tts/clone (routes/conversation.py). Policy and markup rules:
services/voice_markup.py. Auth: GETs are public-read under /api/tts/ like /api/tts/voices;
POSTs need the tenant agent key (X-Agent-Key) or a Clerk session (app.py gate).
[probation] NEWBORN 2026-12-08.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, g, jsonify, request

from services.paths import UPLOADS_DIR
from services.safe_open import Anchored
from services.safe_proc import minimal_env
from services import voice_markup as vm

logger = logging.getLogger(__name__)
voice_tool_bp = Blueprint('voice_tool', __name__)

STORIES_DIR_NAME = 'voice-stories'
MAX_SEGMENTS = 40
MAX_SEGMENT_CHARS = 2000
MAX_TOTAL_CHARS = 8000
SAFE_SLUG = re.compile(r'[^a-zA-Z0-9_-]+')

MARKUP_HELP = {
    'use': '[voice:<name>]words in that voice[/voice] inside a spoken reply; '
           '<name> = a voice id or clone name from this list, or <provider>/<voice>. '
           'Unmarked text = the profile voice. Lower case tags.',
    'story': 'POST /api/tts/story {"segments":[{"voice":"...","text":"..."}],"label":"..."} '
             '-> saved MP3 url',
    'stick': 'POST /api/tts/voice/stick {"voice":"...","asked_by":"<who asked>"}; '
             'switch back: POST /api/tts/voice/revert {"asked_by":"..."}',
    'make': 'POST /api/tts/clone (multipart audio=@file name=... provider=qwen3, or JSON '
            '{"audio_url":"/uploads/<file>","name":"...","provider":"qwen3"})',
}


def _stories(rel) -> Anchored:
    return Anchored(UPLOADS_DIR, f'{STORIES_DIR_NAME}/{rel}')


def _load_manifest() -> dict:
    try:
        mf = _stories('manifest.json')
        if not mf.is_file():
            return {'stories': []}
        d = json.loads(mf.read_text(max_bytes=16 * 1024 * 1024))
        return d if isinstance(d, dict) and isinstance(d.get('stories'), list) else {'stories': []}
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        logger.warning('voice-stories manifest unreadable, starting a new list (old file left)')
        return {'stories': []}


def _profile_voice():
    try:
        import routes.profiles as _profiles_mod
        from profiles.manager import get_profile_manager
        prof = get_profile_manager().get_profile(_profiles_mod._active_profile_id)
        return {'profile_id': prof.id, 'provider': prof.voice.tts_provider, 'voice': prof.voice.voice_id}
    except Exception:  # noqa: BLE001
        return {'profile_id': None, 'provider': None, 'voice': None}


@voice_tool_bp.route('/api/tts/agent-voices', methods=['GET'])
def agent_voices():
    refresh = request.args.get('refresh') == '1'
    try:
        cat = vm.agent_voice_catalog(refresh=refresh)
    except Exception as e:  # noqa: BLE001
        logger.exception('voice catalog failed')
        return jsonify({'error': f'voice catalog failed: {e}'}), 500
    if request.args.get('all') != '1':
        cat = [e for e in cat if e['usable']] + [
            {k: v for k, v in e.items() if k != 'voices'} | {'voice_count': len(e['voices'])}
            for e in cat if not e['usable']]
    from services.voice_tool_state import load_state
    st = load_state()
    sticky = st.get('sticky')
    if sticky and g.get('signed_out', False):   # app.py: the voice, not who asked for it, why or when
        sticky = {k: sticky.get(k) for k in ('profile_id', 'provider', 'voice')}
    return jsonify({
        'default_voice': _profile_voice(),
        'sticky': sticky,
        'providers': cat,
        'cast': [{k: c[k] for k in ('name', 'aliases', 'voice', 'provider')}
                 for c in vm.cast_for(vm.agent_voice_catalog())],
        'how_to': MARKUP_HELP,
    })


def _encode_mp3(wav: bytes) -> bytes:
    work = Path(tempfile.mkdtemp(prefix='story-'))
    src, dst = work / 'in.wav', work / 'out.mp3'
    try:
        src.write_bytes(wav)
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', str(src), '-ac', '1',
                        '-c:a', 'libmp3lame', '-b:a', '96k', str(dst)],
                       check=True, capture_output=True, timeout=180, env=minimal_env())
        return dst.read_bytes()
    finally:
        for f in (src, dst):
            f.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass


LIST_LINK_TTL_S = 24 * 3600     # the links in GET /api/tts/stories: long enough to listen, not to keep


def _story_links(filename: str, list_view: bool = False) -> dict:
    """The owner-shareable link for a saved story (SEC-062). `url` stays the bare path (back-compat);
    `signed_url` is the ABSOLUTE public link the agent texts to the owner. It reuses
    routes.static_files.agent_upload_url (the one signer, this instance's UPLOADS_SIGNING_KEY) and is
    signed whenever auth is required, because voice-stories/ is meant to be an always-private prefix.
    TTL: OVU_STORY_LINK_TTL_D days, default 29 (the signer's cap is 30): owners open texted links days
    later. Never stored in the manifest (it expires); GET /api/tts/stories re-mints it each read: one day for the
    list (list_view), the long one when a single story is asked for by its file name."""
    try:
        from routes.static_files import agent_upload_url, public_base_url
        from services import upload_links
        try:
            days = float(os.getenv('OVU_STORY_LINK_TTL_D', '29'))
        except ValueError:
            days = 29.0
        ttl = max(60, min(int(days * 86400), upload_links.MAX_TTL_SECONDS - 3600))
        if list_view:
            ttl = min(ttl, LIST_LINK_TTL_S)
        return {'signed_url': agent_upload_url(f'{STORIES_DIR_NAME}/{filename}', ttl=ttl,
                                               always_sign=True, base_url=public_base_url()),
                'signed_url_ttl_s': ttl}
    except Exception as e:  # never fail a saved story over its link
        logger.warning('story signed link not minted for %s: %s', str(filename)[:80], e)
        return {}


@voice_tool_bp.route('/api/tts/story', methods=['POST'])
def tts_story():
    from services.reply_mode import text_only
    if text_only():
        return jsonify({'error': 'Replies are set to text only.'}), 409
    data = request.get_json(silent=True) or {}
    segs = data.get('segments')
    if not isinstance(segs, list) or not segs:
        return jsonify({'error': 'segments must be a non-empty list of {voice, text}'}), 400
    if len(segs) > MAX_SEGMENTS:
        return jsonify({'error': f'too many segments (max {MAX_SEGMENTS})'}), 400
    total = 0
    parsed = []
    default_provider = (data.get('provider') or '').strip() or None
    for i, s in enumerate(segs):
        if not isinstance(s, dict):
            return jsonify({'error': f'segment {i} is not an object'}), 400
        text = str(s.get('text') or '').strip()
        if not text:
            return jsonify({'error': f'segment {i} has no text'}), 400
        if len(text) > MAX_SEGMENT_CHARS:
            return jsonify({'error': f'segment {i} too long (max {MAX_SEGMENT_CHARS})'}), 400
        total += len(text)
        voice = str(s.get('voice') or '').strip() or None
        prov = str(s.get('provider') or '').strip() or default_provider
        if voice and prov and '/' not in voice:
            voice = f'{prov}/{voice}'
        parsed.append((voice, text))
    if total > MAX_TOTAL_CHARS:
        return jsonify({'error': f'story too long (max {MAX_TOTAL_CHARS} chars)'}), 400
    label = str(data.get('label') or 'story').strip() or 'story'
    try:
        gap_ms = max(0, min(2000, int(data.get('gap_ms', 250))))
    except (TypeError, ValueError):
        gap_ms = 250

    pv = _profile_voice()
    d_prov, d_voice = pv['provider'] or 'supertonic', pv['voice'] or 'M1'
    from services.tts import generate_tts_b64
    from routes.conversation import clean_for_tts

    def _default(t):
        return generate_tts_b64(t, voice=d_voice, tts_provider=d_prov)

    def _one(seg):
        voice, text = seg
        ev = []
        b64 = vm.render_segments([(voice, text)], default_provider=d_prov, default_voice=d_voice,
                                 default_generate=_default, clean=clean_for_tts, events=ev,
                                 budget_s=None)  # a saved story waits for every voice
        return b64, ev

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='story') as pool:
        results = list(pool.map(_one, parsed))  # order kept
    parts, report = [], []
    for b64, ev in results:
        report.extend(ev)
        if b64:
            parts.append(base64.b64decode(b64))
    if not parts:
        return jsonify({'error': 'no audio could be generated', 'segments': report}), 502
    wav = vm.stitch(parts, gap_ms=gap_ms)
    duration_ms = vm.wav_duration_ms(wav)
    try:
        mp3 = _encode_mp3(wav)
    except subprocess.CalledProcessError as e:
        logger.error('story ffmpeg failed: %s', e.stderr.decode(errors='replace')[:300])
        return jsonify({'error': 'audio encoding failed'}), 500

    slug = SAFE_SLUG.sub('-', label)[:40].strip('-').lower() or 'story'
    sid = f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{slug}-{uuid.uuid4().hex[:6]}"
    (UPLOADS_DIR / STORIES_DIR_NAME).mkdir(parents=True, exist_ok=True)
    _stories(f'{sid}.mp3').write_bytes(mp3)  # saved the moment it exists (no browser copy)
    entry = {
        'id': sid,
        'label': label,
        'url': f'/uploads/{STORIES_DIR_NAME}/{sid}.mp3',
        'filename': f'{sid}.mp3',
        'duration_ms': duration_ms,
        'size_bytes': len(mp3),
        'segments': [{'voice': v, 'text': t[:500]} for v, t in parsed],
        'voices_used': report,
        'fallbacks': sum(1 for e in report if e.get('fallback')),
        'default_voice': pv,
        'created_at': datetime.now(timezone.utc).isoformat(),
    }
    m = _load_manifest()
    m['stories'].insert(0, entry)
    _stories('manifest.json').atomic_write_text(json.dumps(m, indent=2))
    logger.info(f"### VOICE TOOL story saved: {entry['url']} {duration_ms}ms "
                f"segments={len(parsed)} fallbacks={entry['fallbacks']}")
    return jsonify({**entry, **_story_links(entry['filename'])}), 200


@voice_tool_bp.route('/api/tts/stories', methods=['GET'])
def tts_stories():
    # PRIVATE: every row carries a signed address, and that opens the recording without a login. Under app.py's public-read
    # /api/tts/ prefix, so it gates itself like /api/faces: signed-in user or the tenant's own agent key (2026-12-24).
    from routes.canvas import _private_canvas_api_denied
    denied = _private_canvas_api_denied('stories')
    if denied:
        return denied
    m = _load_manifest()
    rows = m.get('stories', [])
    one = (request.args.get('file') or '').strip()
    if one:                                       # the link to send an owner again, who may open it days later
        rows = [e for e in rows if e.get('filename') == one]
        if not rows:
            return jsonify({'error': f'no saved story named {one[:120]!r}'}), 404
    return jsonify({**m, 'stories': [{**e, **_story_links(e['filename'], list_view=not one)} if e.get('filename') else e
                                     for e in rows]})


@voice_tool_bp.route('/api/tts/voice/stick', methods=['POST'])
def voice_stick():
    data = request.get_json(silent=True) or {}
    spec = str(data.get('voice') or '').strip()
    prov = str(data.get('provider') or '').strip()
    asked_by = str(data.get('asked_by') or '').strip()
    if not spec:
        return jsonify({'error': 'voice is required'}), 400
    if not asked_by:
        return jsonify({'error': 'asked_by is required (who asked for this voice)'}), 400
    if prov and '/' not in spec:
        spec = f'{prov}/{spec}'
    pv = _profile_voice()
    pid, vid, why = vm.resolve_voice(spec, prefer_provider=pv['provider'])
    if not pid and (spec.startswith('qwen3-mlx/') or '/' not in spec):
        # An OWNER request may reach a served qwen3-mlx voice outside the default set
        # (never a denied one): resolve it against the live host list.
        try:
            from tts_providers.qwen3_mlx_provider import served_voices, voice_denied, tool_voice_ok
            name = spec.partition('/')[2] if spec.startswith('qwen3-mlx/') else spec
            if name in served_voices():
                if voice_denied(name):
                    return jsonify({'error': f'voice {name!r} is on this tenant\'s deny list'}), 403
                if not tool_voice_ok(name):
                    # The shared stream host also serves OTHER tenants' persona voices
                    # (*-local-mc, named characters). A client's request never reaches
                    # another client's persona: only stock (tool-prefix) voices, its own
                    # allow-list and its own clones. Widening = an admin env change.
                    return jsonify({'error': f'voice {name!r} is a persona voice that is not '
                                             f'available to this business (not a stock voice)'}), 403
                pid, vid, why = 'qwen3-mlx', name, ''
        except Exception:  # noqa: BLE001
            pass
    if not pid:
        return jsonify({'error': why, 'hint': 'GET /api/tts/agent-voices for the voice list'}), 400
    # Prove the voice speaks BEFORE it becomes the default (a dead default = silence).
    try:
        from services.voice_tool_state import stick
        entry = stick(pid, vid, asked_by=asked_by, reason=str(data.get('reason') or ''))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    try:
        vm.speak_one(pid, vid, 'Okay.')
    except Exception as e:  # noqa: BLE001
        from services.voice_tool_state import revert
        revert(asked_by='voice-tool (auto: new voice failed its test line)', reason=str(e)[:200])
        return jsonify({'error': f'{pid}/{vid} did not speak a test line; kept the old voice: {e}'}), 502
    return jsonify({'ok': True, 'now': entry['to'], 'previous': entry['from'], 'entry': entry})


@voice_tool_bp.route('/api/tts/voice/revert', methods=['POST'])
def voice_revert():
    data = request.get_json(silent=True) or {}
    asked_by = str(data.get('asked_by') or '').strip()
    if not asked_by:
        return jsonify({'error': 'asked_by is required (who asked to switch back)'}), 400
    try:
        from services.voice_tool_state import revert
        entry = revert(asked_by=asked_by, reason=str(data.get('reason') or ''))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True, 'now': entry['to'], 'previous': entry['from'], 'entry': entry})


@voice_tool_bp.route('/api/tts/voice/state', methods=['GET'])
def voice_state():
    from services.voice_tool_state import load_state
    st = load_state()
    return jsonify({'default_voice': _profile_voice(), 'sticky': st.get('sticky'),
                    'history': st.get('history', [])[-50:], 'mlx_granted': st.get('mlx_granted', [])})


def _pct(vals, q):
    if not vals:
        return None
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(round(q * (len(vals) - 1))))]


@voice_tool_bp.route('/api/tts/voice/timing', methods=['GET'])
def voice_timing():
    """Speed summary from RUNTIME_DIR/voice-tool/timing-<day>.jsonl (default today, UTC):
    per (kind, provider, host) count / p50 / p90 of gen_ms, fallbacks; per-turn TTFA.
    ?raw=N returns the last N raw lines too."""
    day = re.sub(r'[^0-9]', '', request.args.get('day') or datetime.now(timezone.utc).strftime('%Y%m%d'))[:8]
    path = vm.voice_tool_dir() / f'timing-{day}.jsonl'
    rows = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except FileNotFoundError:
        pass
    groups = {}
    ttfa = {'markup': [], 'plain': []}
    for r in rows:
        if r.get('kind') == 'turn':
            ttfa['markup' if r.get('markup') else 'plain'].append(r.get('ttfa_ms') or 0)
            continue
        key = f"{r.get('kind')}|{r.get('provider')}|{r.get('host') or '-'}"
        g = groups.setdefault(key, {'gen': [], 'fallbacks': 0, 'chars': 0})
        if r.get('gen_ms') is not None:
            g['gen'].append(r['gen_ms'])
        g['fallbacks'] += 1 if r.get('fallback') else 0
        g['chars'] += r.get('chars') or 0
    summary = []
    for key, g in sorted(groups.items()):
        kind, prov, host = key.split('|')
        summary.append({'kind': kind, 'provider': prov, 'host': None if host == '-' else host,
                        'count': len(g['gen']), 'gen_ms_p50': _pct(g['gen'], 0.5),
                        'gen_ms_p90': _pct(g['gen'], 0.9), 'fallbacks': g['fallbacks'], 'chars': g['chars']})
    out = {'day': day, 'lines': len(rows), 'summary': summary,
           'ttfa_ms': {k: {'count': len(v), 'p50': _pct(v, 0.5), 'p90': _pct(v, 0.9)} for k, v in ttfa.items()}}
    try:
        from tts_providers.qwen3_mlx_provider import host_latency_ms
        out['qwen3_mlx_host_first_byte_ewma_ms'] = host_latency_ms()
    except Exception:  # noqa: BLE001
        pass
    try:
        n = int(request.args.get('raw') or 0)
    except ValueError:
        n = 0
    if n > 0:
        out['raw'] = rows[-min(n, 500):]
    return jsonify(out)

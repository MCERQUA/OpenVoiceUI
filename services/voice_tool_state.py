"""
services/voice_tool_state.py — the server-side memory of the voice TOOL's STICK verb.

"Use / stick to / change your voice" (Mike, 2026-12-08): when the tenant's owner asks
their agent to speak in another voice from now on, the agent calls
``POST /api/tts/voice/stick``. That:

  * writes the new engine + voice into the ACTIVE PROFILE through the profile manager
    (``apply_partial_update`` — the same validated path as the admin UI; never a
    hand-edited file, never browser storage);
  * records who asked, when, why, and the PREVIOUS voice here, so
    ``POST /api/tts/voice/revert`` ("switch back") restores it exactly;
  * for qwen3-mlx, records the voice as OWNER-GRANTED so the per-tenant allow-list
    (QWEN_MLX_TTS_VOICES, the DEFAULT set) no longer hard-pins against the owner's own
    request. Deny prefixes still win (tts_providers/qwen3_mlx_provider.voice_denied).

Why a sticky override at speak time: the browser holds the voice it read at page load and
sends it with every turn. Until the page reloads it would keep sending the OLD voice. So
while the sticky entry still matches the active profile's voice, /api/conversation uses
the sticky voice regardless of what the browser sent. If the owner later picks a voice in
the UI, the profile no longer matches and the sticky entry yields (UI wins).

State file: RUNTIME_DIR/db/voice-tool/state.json (the persisted per-tenant db volume;
RUNTIME_DIR itself is wiped by a container recreate).
[probation] NEWBORN 2026-12-08.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
MAX_HISTORY = 200


def _state_path() -> Path:
    from services.voice_markup import voice_tool_dir
    return voice_tool_dir() / 'state.json'


def load_state() -> dict:
    p = _state_path()
    try:
        d = json.loads(p.read_text())
        if isinstance(d, dict):
            d.setdefault('history', [])
            d.setdefault('mlx_granted', [])
            return d
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        logger.warning(f'voice-tool state unreadable ({e}); starting empty (file left in place)')
    return {'sticky': None, 'history': [], 'mlx_granted': []}


def _save_state(d: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.state-', dir=str(p.parent))
    with os.fdopen(fd, 'w') as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, p)


def mlx_granted_voices() -> list:
    return list(load_state().get('mlx_granted') or [])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _active_profile():
    import routes.profiles as _profiles_mod
    from profiles.manager import get_profile_manager
    pm = get_profile_manager()
    pid = _profiles_mod._active_profile_id
    return pm, pid, pm.get_profile(pid)


def sticky_override() -> Optional[Tuple[str, str]]:
    """(provider, voice) the conversation path must speak in, or None.

    Only while the sticky entry belongs to the ACTIVE profile and that profile still
    holds the sticky voice (nobody changed it in the UI since)."""
    st = load_state().get('sticky')
    if not st:
        return None
    try:
        _, pid, prof = _active_profile()
        if not prof or st.get('profile_id') != pid:
            return None
        v = prof.voice
        if v.tts_provider == st.get('provider') and v.voice_id == st.get('voice'):
            return st['provider'], st['voice']
    except Exception:  # noqa: BLE001 — never break a turn over this
        return None
    return None


def stick(provider: str, voice: str, *, asked_by: str, reason: str = '') -> dict:
    """Make provider/voice the active profile's speaking voice. Returns the history entry."""
    with _LOCK:
        pm, pid, prof = _active_profile()
        if not prof:
            raise ValueError('no active profile')
        prev = {'provider': prof.voice.tts_provider, 'voice': prof.voice.voice_id}
        d = load_state()
        granted_now = False
        if provider == 'qwen3-mlx' and voice not in d['mlx_granted']:
            from tts_providers.qwen3_mlx_provider import voice_denied
            if voice_denied(voice):
                raise ValueError(f'voice {voice!r} is on this tenant\'s deny list and cannot be used')
            d['mlx_granted'].append(voice)
            granted_now = True
            _save_state(d)  # the provider must see the grant before the profile validates/speaks
        try:
            pm.apply_partial_update(pid, {'voice': {'tts_provider': provider, 'voice_id': voice}})
        except Exception:
            if granted_now:
                d['mlx_granted'].remove(voice)
                _save_state(d)
            raise
        entry = {'at': _now(), 'op': 'stick', 'profile_id': pid, 'asked_by': asked_by,
                 'reason': reason, 'from': prev, 'to': {'provider': provider, 'voice': voice}}
        d['sticky'] = {'profile_id': pid, 'provider': provider, 'voice': voice,
                       'at': entry['at'], 'asked_by': asked_by, 'previous': prev}
        d['history'] = (d['history'] + [entry])[-MAX_HISTORY:]
        _save_state(d)
        logger.info(f'### VOICE TOOL stick: profile={pid} {prev} -> {provider}/{voice} asked_by={asked_by!r}')
        return entry


def revert(*, asked_by: str, reason: str = '') -> dict:
    """Restore the voice that was active before the last STICK."""
    with _LOCK:
        pm, pid, prof = _active_profile()
        d = load_state()
        st = d.get('sticky')
        prev = (st or {}).get('previous')
        if not prev:
            # no live sticky: use the newest stick for this profile in history
            for h in reversed(d['history']):
                if h.get('op') == 'stick' and h.get('profile_id') == pid:
                    prev = h.get('from')
                    break
        if not prev:
            raise ValueError('nothing to switch back to (no earlier voice recorded)')
        cur = {'provider': prof.voice.tts_provider, 'voice': prof.voice.voice_id}
        pm.apply_partial_update(pid, {'voice': {'tts_provider': prev['provider'], 'voice_id': prev['voice']}})
        entry = {'at': _now(), 'op': 'revert', 'profile_id': pid, 'asked_by': asked_by,
                 'reason': reason, 'from': cur, 'to': prev}
        d['sticky'] = None
        d['history'] = (d['history'] + [entry])[-MAX_HISTORY:]
        _save_state(d)
        logger.info(f'### VOICE TOOL revert: profile={pid} {cur} -> {prev} asked_by={asked_by!r}')
        return entry

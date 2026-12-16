"""Read-only per-business autonomy & approval-policy reader (Batch 2, host 223).

Combines strictly THIS container's own real records (strictly read-only; zero
mutation of ``store.registry`` or SQLite during GET):
  * ``soc_settings`` (when social pack is active / a record exists; otherwise marked
    ``is_default: True`` with the real ``SETTINGS_DEFAULT`` policy).
  * ``ads_config`` summary (ONLY when ``pack:ads`` is enabled for this tenant).
  * Invariant platform hard-stop rails that never relax regardless of setting.

Tenant comes strictly from ``store.tenant`` (never from caller query/body/headers).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from services.biz.packs.social import SETTINGS as SOC_SETTINGS_COL, SETTINGS_DEFAULT

HARD_STOPS: tuple[dict[str, str], ...] = (
    {
        'id': 'spending_money',
        'title': 'Spending your money',
        'detail': 'Always requires your approval — nothing is paid, booked, or raised in ad spend without your GO.',
    },
    {
        'id': 'signing_anything',
        'title': 'Signing anything',
        'detail': 'Always requires your approval — contracts, agreements, and filings are never signed automatically.',
    },
    {
        'id': 'messaging_customers',
        'title': 'Messaging a customer directly',
        'detail': 'Waits for your approval unless a specific channel has been switched on with your rules.',
    },
)


def _live_enabled_packs(store) -> list[str]:
    """Read enabled packs directly from SQLite meta without mutating store.registry."""
    try:
        with store._read() as conn:
            raw = store._meta(conn, 'packs')
        if raw:
            return [str(n) for n in json.loads(raw) if n]
    except Exception:
        pass
    return list(store.registry.enabled_packs)


def _latest_record_readonly(store, collection: str) -> tuple[dict[str, Any] | None, str | None]:
    """Read newest non-archived record for collection via read-only SQLite (no registry mutation)."""
    try:
        with store._read() as conn:
            row = conn.execute(
                'SELECT data, updated_at FROM records '
                'WHERE tenant = ? AND collection = ? AND archived_at IS NULL '
                'ORDER BY updated_at DESC LIMIT 1',
                (store.tenant, collection),
            ).fetchone()
        if not row:
            return None, None
        raw_data = row['data'] if hasattr(row, 'keys') else row[0]
        updated_at = row['updated_at'] if hasattr(row, 'keys') else row[1]
        parsed = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
        return (parsed if isinstance(parsed, dict) else {}), (str(updated_at) if updated_at else None)
    except Exception:
        return None, None


def _read_social(store, enabled_packs: list[str]) -> dict[str, Any]:
    pack_enabled = 'social' in enabled_packs
    rec_data, updated_at = _latest_record_readonly(store, SOC_SETTINGS_COL)

    merged = {**SETTINGS_DEFAULT, **(rec_data or {})}
    return {
        'pack_enabled': pack_enabled,
        'is_default': rec_data is None,
        'approval_authority': str(merged.get('approval_authority') or 'owner_only'),
        'publisher_mode': str(merged.get('publisher_mode') or 'off'),
        'after_approve': str(merged.get('after_approve') or 'postiz_draft'),
        'pause_all': bool(merged.get('pause_all', False)),
        'undo_window_min': int(merged.get('undo_window_min') or 0),
        'platforms_enabled': list(merged.get('platforms_enabled') or []),
        'updated_at': updated_at,
    }


def _read_ads(store, enabled_packs: list[str]) -> dict[str, Any]:
    pack_enabled = 'ads' in enabled_packs
    if not pack_enabled:
        return {'pack_enabled': False, 'configured': False, 'summary': None}
    d, updated_at = _latest_record_readonly(store, 'ads_config')
    if d is None:
        return {'pack_enabled': True, 'configured': False, 'summary': None}

    guard = d.get('guard') if isinstance(d.get('guard'), dict) else {}
    changes = d.get('changes') if isinstance(d.get('changes'), dict) else {}
    budget = d.get('budget') if isinstance(d.get('budget'), dict) else {}
    platforms = d.get('platforms') if isinstance(d.get('platforms'), list) else []
    return {
        'pack_enabled': True,
        'configured': True,
        'summary': {
            'brand': str(d.get('brand') or ''),
            'platforms': [str(p) for p in platforms if p],
            'monthly_budget_plan': budget.get('monthly'),
            'guard_unattended': guard.get('unattended'),
            'guard_warn_pct': guard.get('warn_pct'),
            'allowed_changes': [str(x) for x in (changes.get('allowed') or []) if x][:10],
            'host_first_changes': [str(x) for x in (changes.get('host_first') or []) if x][:10],
        },
        'updated_at': updated_at,
    }


def build_autonomy_status(store) -> dict[str, Any]:
    """Return this tenant's real autonomy/approval settings and hard-stop rails (read-only)."""
    packs = _live_enabled_packs(store)
    return {
        'tenant': store.tenant,
        'packs_enabled': sorted(packs),
        'social': _read_social(store, packs),
        'ads': _read_ads(store, packs),
        'hard_stops': [dict(h) for h in HARD_STOPS],
        'as_of': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }

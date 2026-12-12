"""services/biz/metering.py — Generalised per-tenant API usage metering (.api-usage.jsonl).

Appends one JSONL record per call to <uploads_dir>/.api-usage.jsonl (or an
explicitly configured usage_log_path) matching docs/jambot/api-menu-catalog.md.

Security & safety guarantees:
  * Never raises — a broken or read-only log must never break an API request.
  * Never follows symlinks (Anchored open + explicit is_symlink check).
  * Never logs request bodies, auth tokens, keys, or PII.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path

from services.paths import UPLOADS_DIR
from services.safe_open import Anchored

logger = logging.getLogger(__name__)


def record_api_usage(
    *,
    api: str,
    tool: str,
    tenant: str | None,
    caller: str,
    outcome: str,
    rc: int,
    dur_ms: int,
    units: int = 1,
    unit: str = 'call',
    cost_est_usd: float | None = None,
    uploads_dir: Path | str | None = None,
    usage_log_path: Path | str | None = None,
    ref: str | None = None,
) -> None:
    """Append one per-tenant metering record. Never raises."""
    try:
        base_dir = Path(uploads_dir) if uploads_dir is not None else UPLOADS_DIR
        if usage_log_path is not None:
            log_path = Path(usage_log_path)
            log_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            if not base_dir.exists() or not base_dir.is_dir():
                return
            log_path = base_dir / '.api-usage.jsonl'

        if log_path.is_symlink():
            logger.warning('%s metering: refusing to append to symlink %s', api, log_path)
            return

        row = {
            'ts': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'api': api,
            'tool': tool,
            'caller': caller or 'unknown',
            'account': 'internal',
            'units': int(units),
            'unit': unit,
            'cost_est_usd': cost_est_usd,
            'outcome': outcome,
            'rc': int(rc),
            'dur_ms': max(0, int(dur_ms)),
            'tenant': tenant,
            'ref': ref or uuid.uuid4().hex[:12],
        }
        with Anchored(log_path.parent, log_path).open('a', encoding='utf-8') as f:
            f.write(json.dumps(row, separators=(',', ':')) + '\n')
    except Exception:  # noqa: BLE001 — metering must never break the endpoint
        logger.warning('%s: failed to record usage row', api, exc_info=True)

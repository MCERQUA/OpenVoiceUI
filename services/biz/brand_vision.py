"""Read-only JamBot internal brand/vision/journey slice reader (Step 1, host 494).

Reads ONLY this container's own Anchored ``db/feed-inbound/brand-vision-internal.json``
slice (written host-side by ``scripts/brand-vision-export.py`` exclusively for ``test-dev``).

Fail-closed jail-cell invariants:
  * Tenant comes strictly from ``store.tenant`` (server-side ``JAMBOT_TENANT``).
  * Restricted to ``store.tenant == 'test-dev'`` AND ``raw['tenant'] == 'test-dev'``:
    any other tenant ALWAYS returns ``('not_enabled', None, ...)`` -> HTTP 403, even if a
    slice file was planted inside its ``db/feed-inbound/`` directory. (The test-dev
    container bind-mounts <clients-root>, so we never rely on mount isolation.)
  * Symlinks and path traversal are refused via ``services.safe_open.Anchored``
    (``O_NOFOLLOW``) -> HTTP 403.
  * Wrong schema/payload_schema/scope or malformed JSON -> HTTP 403.
  * Absent slice on ``test-dev`` -> ``('missing', None, ...)`` -> HTTP 404 (honest
    not-ready, never demo fixture data).
  * Strictly read-only; reads from ``db/feed-inbound/``, never ``uploads/``.
"""
from __future__ import annotations

import json
from typing import Any

from services.safe_open import Anchored, UnsafePath

ALLOWED_TENANT = 'test-dev'
SLICE_REL_PATH = 'feed-inbound/brand-vision-internal.json'
SLICE_SCHEMA = 'feed-inbound/1'
PAYLOAD_SCHEMA = 'brand-vision/1'
REQUIRED_SCOPE = 'jambot-internal'


def read_internal_brand_vision(store) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return ``(status, payload, error)`` where status is ``ok`` | ``missing`` | ``not_enabled`` | ``refused``."""
    tenant = getattr(store, 'tenant', None)
    if tenant != ALLOWED_TENANT:
        return 'not_enabled', None, 'Internal JamBot brand vision is not enabled for this business'

    try:
        anc = Anchored(store.db_dir, SLICE_REL_PATH)
        raw_text = anc.read_text(encoding='utf-8')
    except FileNotFoundError:
        return 'missing', None, 'Brand vision snapshot has not been exported for test-dev yet'
    except (UnsafePath, OSError) as exc:
        return 'refused', None, f'Brand vision slice refused: {exc}'

    try:
        raw = json.loads(raw_text)
    except ValueError:
        return 'refused', None, 'Brand vision slice is not valid JSON'
    if not isinstance(raw, dict):
        return 'refused', None, 'Brand vision slice must be a JSON object'
    if raw.get('schema') != SLICE_SCHEMA:
        return 'refused', None, f"Unsupported brand vision slice schema: {raw.get('schema')!r}"
    if raw.get('payload_schema') != PAYLOAD_SCHEMA:
        return 'refused', None, f"Unsupported brand vision payload_schema: {raw.get('payload_schema')!r}"
    if raw.get('tenant') != ALLOWED_TENANT or raw.get('tenant') != tenant:
        return 'refused', None, 'Brand vision slice tenant mismatch'
    if raw.get('scope') != REQUIRED_SCOPE:
        return 'refused', None, f"Unsupported brand vision scope: {raw.get('scope')!r}"
    if not isinstance(raw.get('evidence'), list) or not isinstance(raw.get('sources'), list):
        return 'refused', None, 'Brand vision slice missing evidence/sources lists'

    return 'ok', raw, None

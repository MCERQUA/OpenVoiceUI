"""
Identity resolution — maps Clerk user_id to a human identity that the
conversation route injects as [CURRENT_USER: ...] context on every turn.

The agent uses this to know whether it's talking to:
  - admin (Mike, the platform developer — peer collaborator mode)
  - client (account owner — service mode)
  - dev (developer with multi-tenant access)
  - guest (unknown clerk_id — treat as visitor)

Registry is a JSON file mounted at /app/data/identity-registry.json.
File is re-read on every request (cheap, ~few KB) so onboarding a new user
is one JSON edit, no container restart.
"""
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

REGISTRY_PATH = os.getenv('IDENTITY_REGISTRY_PATH', '/app/data/identity-registry.json')

# The Office filing cabinet (built by host cron from transcripts + ledger + anomalies).
# Per-tenant path: <OFFICE_ROOT>/people/<slug>.md
# OPENCLAW workspace is mounted into openvoiceui at /app/runtime/workspace/Agent (RO)
# so the openvoiceui container can read these files at request time.
OFFICE_PEOPLE_DIR = os.getenv(
    'OFFICE_PEOPLE_DIR',
    '/app/runtime/workspace/Agent/office/people',
)
def _office_file(directory, name):
    """An office file for a no-follow read. The office tree lives in the agent's own
    workspace (agent-writable), so the walk starts at the workspace dir whose child
    `Agent` is the mount point; a symlinked office/, people/ or *.md is refused
    (it used to be followed straight into the prompt)."""
    from services.safe_open import Anchored
    d = os.path.normpath(str(directory))
    i = d.find('/workspace/Agent')
    root = d[:i + len('/workspace')] if i >= 0 else os.path.dirname(d)
    return Anchored(root, os.path.join(d, name))


OFFICE_MATTERS_DIR = os.getenv(
    'OFFICE_MATTERS_DIR',
    '/app/runtime/workspace/Agent/office/matters',
)

# FR-19: office files are only as fresh as the host-side extraction that
# built them (see office-build.py). Stale entries (e.g. a "last_seen"
# months old, or a commitment logged in March) should never be injected as
# if they're live/open — that reads to the agent as a current promise it
# needs to act on today. Anything older than this is summarized instead of
# quoted verbatim.
OFFICE_FOLLOWUP_MAX_AGE_DAYS = int(os.getenv('OFFICE_FOLLOWUP_MAX_AGE_DAYS', '30'))


def _slugify(s: str) -> str:
    s = re.sub(r'[^\w\s-]', '', s.lower())
    s = re.sub(r'\s+', '-', s).strip('-')
    return s[:60] or 'unknown'


def _resolve_person_file(name: str, clerk_user_id: Optional[str] = None) -> Optional[Path]:
    """Locate this person's office file.

    Resolution order, strictest first:
      1. Clerk ID against the file's `clerk_ids:` frontmatter — authoritative, and
         the only key that survives a display-name change.
      2. Exact slug of the FULL name, which is what the writer uses
         (scripts/office/office-build.py: `out_dir / f"{slugify(name)}.md"`).

    There is deliberately NO first-name fallback. Matching on `name.split()[0]`
    made the reader disagree with the writer and produced two silent failures:

      * WRONG FILE — tenant-r has both `first-user.md` (clerk user_EXAMPLE…/user_EXAMPLE…) and
        `second-user.md` (clerk user_EXAMPLE…, a different account). Second User
        resolved to "first-user" and was briefed from the other account's file — its
        open matters, commitments and history — with nothing to signal the swap.
      * SILENT MISS — tenant-b's registry name is "Example Owner — a long free-text registry name", written to
        `example-owner-with-a-long-free-text-registry-nam.md`. The
        reader looked for `owner.md`, never found it, and the briefing has simply
        never loaded for that tenant.

    Returning None (no briefing) is the correct outcome when identity is
    ambiguous — a missing briefing is recoverable, the wrong person's is not.
    """
    d = Path(OFFICE_PEOPLE_DIR)
    if not d.is_dir():
        return None

    if clerk_user_id:
        for f in sorted(d.glob('*.md')):
            try:
                head = _office_file(d, f.name).read_text(errors='ignore', max_bytes=1024 * 1024)[:2048]
            except OSError:
                continue
            # Scan the YAML frontmatter only: stop at its closing delimiter so a
            # clerk id mentioned in prose below can never resolve a person.
            for i, line in enumerate(head.splitlines()[:40]):
                if i and line.rstrip() == '---':
                    break
                if line.startswith('clerk_ids:'):
                    if clerk_user_id in line:
                        return f
                    break

    exact = d / f'{_slugify(name)}.md'
    return exact if exact.exists() else None


def _load_office_briefing(name: str, clerk_user_id: Optional[str] = None) -> Optional[str]:
    """Return a short briefing summary for `name` from the office filing cabinet.

    Pulls the person file and the top 2-3 highest-severity open matters.
    Returns None if no person file exists or office dir is missing.
    Fail-open: any error → None (CURRENT_USER tag still goes out without briefing).
    """
    try:
        person_file = _resolve_person_file(name, clerk_user_id)
        if person_file is None:
            return None

        text = _office_file(person_file.parent, person_file.name).read_text(
            errors='ignore', max_bytes=1024 * 1024)
        # Pull last_seen + total_events from frontmatter
        last_seen = None
        total_events = None
        for line in text.splitlines():
            if line.startswith('last_seen:'):
                last_seen = line.split(':', 1)[1].strip()
            elif line.startswith('total_events:'):
                total_events = line.split(':', 1)[1].strip()
            if last_seen and total_events:
                break

        # Pull commitments (first ~3 from the "Open follow-ups" section).
        # AGE-GUARD (FR-19): a follow-up older than
        # OFFICE_FOLLOWUP_MAX_AGE_DAYS is NOT injected verbatim as if it's
        # still open — it's summarized instead. Without this, a March
        # "I'll get back to you" line reads to the agent as a live promise
        # made this session, months after the fact.
        commitments = []
        has_stale_followups = False
        in_block = False
        now = datetime.now()
        for line in text.splitlines():
            if line.strip().startswith('## Open follow-ups'):
                in_block = True
                continue
            if in_block and line.startswith('## '):
                break
            if in_block and line.startswith('- ') and not line.startswith('- (none'):
                item = line[2:].strip()
                age_days = None
                m = re.match(r'^\[(\d{4}-\d{2}-\d{2})[ T]', item)
                if m:
                    try:
                        age_days = (now - datetime.strptime(m.group(1), '%Y-%m-%d')).days
                    except Exception:
                        age_days = None
                if age_days is not None and age_days > OFFICE_FOLLOWUP_MAX_AGE_DAYS:
                    has_stale_followups = True
                    continue
                commitments.append(item[:120])
                if len(commitments) >= 3:
                    break

        # Pull top 2 high/medium severity matters
        matters_top = []
        matters_dir = Path(OFFICE_MATTERS_DIR)
        if matters_dir.exists():
            scored = []
            for f in matters_dir.glob('*.md'):
                try:
                    mt = _office_file(matters_dir, f.name).read_text(errors='ignore', max_bytes=1024 * 1024)
                    title = re.search(r'^title:\s*(.+)$', mt, re.M)
                    status = re.search(r'^status:\s*(\w+)$', mt, re.M)
                    sev = re.search(r'^severity:\s*(\w+)$', mt, re.M)
                    if not title:
                        continue
                    if status and status.group(1).lower() not in ('open', 'waiting'):
                        continue
                    sev_v = sev.group(1).lower() if sev else 'medium'
                    rank = 0 if sev_v == 'high' else 1
                    scored.append((rank, title.group(1).strip()[:120]))
                except Exception:
                    continue
            scored.sort()
            matters_top = [t for _, t in scored[:2]]

        # Build the briefing block
        parts = []
        if last_seen:
            parts.append(f'last spoke {last_seen}')
        if total_events and total_events != '0':
            parts.append(f'{total_events} prior contact events')
        meta = ', '.join(parts) if parts else 'first contact'

        out = [f'Office file present ({meta}).']
        if commitments:
            out.append('Open with them: ' + ' | '.join(commitments))
            if has_stale_followups:
                out.append('(older history also on file, not shown — treat only the above as current).')
        elif has_stale_followups:
            out.append(f'No commitments in the last {OFFICE_FOLLOWUP_MAX_AGE_DAYS} days (older history available — do not treat as still open).')
        else:
            out.append('No outstanding commitments to them.')
        if matters_top:
            out.append('Live matters at this company: ' + ' | '.join(matters_top))
        out.append('Lead with their name + 1 specific item. If they ask something not in this brief, say so honestly and log a follow-up — never guess.')

        return ' '.join(out)
    except Exception as e:
        logger.debug(f'office briefing load failed (non-fatal): {e}')
        return None


def _load_registry() -> dict:
    """Return the registry dict, or empty dict if file is missing/invalid (fail-open)."""
    try:
        with open(REGISTRY_PATH, 'r') as f:
            data = json.load(f)
            return data.get('users', {}) if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning(f'identity registry load failed: {e}')
        return {}


def resolve(clerk_user_id: Optional[str]) -> Optional[dict]:
    """Look up a clerk user_id in the registry. Returns None if unknown or no id."""
    if not clerk_user_id:
        return None
    return _load_registry().get(clerk_user_id)


# Appended only when the signed-in person has a KNOWN home tenant that is not this one (the
# same measured condition as the "not their own" text). A "granted" row has no home tenant and
# can be the real owner (Example Partner is granted on tenant-k), so it never gets this line.
# 2026-10-01: a sub-admin asked tenant-c's agent for a Facebook/Instagram stats pull; the agent filed it as "Request from tenant-c tenant (Owner C)",
# and when the results came back on a mesh wake it texted them to Owner C, the owner, who never
# asked. The tag already said "not their own" tenant; it never said where the results go.
NOT_OWNER_DELIVERY = (
    ' They are not the owner of this account. Whatever they ask for is THEIR request: give the'
    ' results back to them, never to the account owner unless they say so. When you hand their'
    ' request to another agent, name them as the requester.'
)


def get_current_user_tag(clerk_user_id: Optional[str], tenant: Optional[str] = None) -> Optional[str]:
    """
    Build the [CURRENT_USER: ...] context tag that gets prepended to gateway
    messages. Returns None when there is no useful identity to report (the
    caller should skip injection in that case).

    Three shapes:
      1. Known admin/dev    → emphasizes peer-collaborator framing
      2. Known client       → emphasizes service framing
      3. Unknown clerk_id   → guest framing with the raw id (so logs show it)
    """
    if not clerk_user_id:
        return None

    identity = resolve(clerk_user_id)
    tenant = (tenant or '').strip() or None

    if not identity:
        if tenant:
            return (
                f'[CURRENT_USER: Unknown user (clerk_id: {clerk_user_id}) on tenant {tenant}. '
                f'Treat as a guest until they identify themselves.]'
            )
        return f'[CURRENT_USER: Unknown user (clerk_id: {clerk_user_id}). Treat as a guest.]'

    name = identity.get('name', 'Unknown')
    role = identity.get('role', 'guest')
    title = identity.get('title', '')
    notes = identity.get('notes', '')
    user_tenant = identity.get('tenant', '')

    title_part = f' ({role}/{title})' if title else f' ({role})'

    if role in ('admin', 'dev'):
        if tenant and user_tenant and tenant != user_tenant:
            location = f' currently logged into the {tenant} tenant (not their own).'
        elif tenant:
            location = f' currently logged into the {tenant} tenant.'
        else:
            location = ''
        body = f'{name}{title_part} —{location} {notes}'.strip()
        if tenant and user_tenant and tenant != user_tenant:
            body += NOT_OWNER_DELIVERY
        return f'[CURRENT_USER: {body}]'

    if role == 'client':
        if tenant and user_tenant and tenant != user_tenant:
            location = f' (logged into the {tenant} tenant, not their own {user_tenant}).'
        elif tenant:
            location = f' (logged into their own {tenant} tenant).'
        else:
            location = ''
        body = f'{name}{title_part}{location} {notes}'.strip()
        if tenant and user_tenant and tenant != user_tenant:
            body += NOT_OWNER_DELIVERY
        tag = f'[CURRENT_USER: {body}]'
        # Append the office briefing for clients (the secretary's brief).
        # This is the difference between greeting them as "user" vs greeting
        # them with their open follow-ups + live matters at their company.
        briefing = _load_office_briefing(name, clerk_user_id)
        if briefing:
            # Follow-ups and matters are free text; a "]" in one would end our tag early.
            briefing = briefing.replace('[', '(').replace(']', ')')
            tag += f'\n[OFFICE_BRIEFING: {briefing}]'
        return tag

    body = f'{name}{title_part}. {notes}'.strip()
    return f'[CURRENT_USER: {body}]'


def whoami_payload(clerk_user_id: Optional[str], tenant: Optional[str] = None) -> dict:
    """Return a JSON-serializable dict describing the current identity, for /api/identity/whoami."""
    identity = resolve(clerk_user_id) or {}
    return {
        'clerk_user_id': clerk_user_id,
        'tenant': tenant,
        'known': bool(identity),
        'name': identity.get('name'),
        'role': identity.get('role'),
        'title': identity.get('title'),
        'notes': identity.get('notes'),
        'home_tenant': identity.get('tenant'),
        'tag': get_current_user_tag(clerk_user_id, tenant),
    }

"""services/biz/quoting_view.py — read-only view of a tenant's quoting records for the business hub.

Serves GET /api/biz/v1/quoting/... (routes/biz_quoting.py). It READS the tenant's own quoting
files and never writes, sends or prices anything:

  <workspace>/business/jobs.json        the job record (system of record kept by the tenant's quote engine)
  <workspace>/quoting/ratecard.json     product labels + currency (the engine's own rate card)
  <workspace>/quoting/company.json      business header for the estimate image (optional)
  <workspace>/quoting/dashboard.json    a projection the quote ENGINE publishes for the hub (optional):
                                        open gaps and crew/days per job, which only the engine can compute

<workspace> is this container's own agent workspace mount (BIZ_QUOTING_WORKSPACE, default
<WORKSPACE_DIR>/Agent). The tenant is fixed by the container; nothing here takes a tenant or a path.

Honesty rules (the hub renders null as grey "unknown", never 0):
  * every dollar figure is copied from an ISSUED quote snapshot in jobs.json (the engine froze it with
    `quote.py issue`); nothing here adds, multiplies or discounts. No issued quote -> totals/lines null.
  * a field with no real source is null and its reason is in `reasons[<field>]`.
  * status "ok" only when every field came from a real source; otherwise "unknown" + reason.
  * nothing in this module executes tenant code (the engine is never imported or run here).

Every file is read no-follow beneath the workspace root (services.safe_open), size-capped.
"""
from __future__ import annotations

import io
import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from services import safe_open as _safe

JOBS_REL = 'business/jobs.json'
RATECARD_REL = 'quoting/ratecard.json'
COMPANY_REL = 'quoting/company.json'
PROJECTION_REL = 'quoting/dashboard.json'
PROJECTION_SCHEMA = 'quoting_dashboard_v1'

MAX_JOBS_BYTES = 16 * 1024 * 1024
MAX_SMALL_BYTES = 2 * 1024 * 1024
MAX_LOGO_BYTES = 4 * 1024 * 1024

STAGES = ('lead', 'quoting', 'preliminary_sent', 'hcp_estimate', 'accepted', 'lost')
SEVERITIES = ('info', 'warn', 'bad')
JOB_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')

# activity types the engine records that mean the customer said yes (or later steps of a won job)
_ACCEPTED_ACTS = ('approved', 'scheduled', 'completed', 'invoiced', 'paid')


class QuotingError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def resolve_workspace() -> Path:
    """This container's agent workspace (read per call: the container env is the truth)."""
    raw = (os.getenv('BIZ_QUOTING_WORKSPACE') or '').strip()
    if raw:
        return Path(raw)
    from services.paths import WORKSPACE_DIR
    return Path(WORKSPACE_DIR) / 'Agent'


def _read_json(root: Path, rel: str, cap: int):
    """(data, None) | (None, reason). Absent, unsafe and malformed files are reasons, never exceptions."""
    try:
        raw = _safe.read_beneath(root, rel, max_bytes=cap)
    except FileNotFoundError:
        return None, f'{rel} not found'
    except _safe.UnsafePath:
        return None, f'{rel} refused (not a plain file beneath the workspace)'
    except OSError as exc:
        return None, f'{rel} unreadable ({exc.__class__.__name__})'
    try:
        return json.loads(raw.decode('utf-8')), None
    except (UnicodeDecodeError, ValueError):
        return None, f'{rel} is not valid JSON'


def _parse_at(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip()
    if v.endswith('Z'):
        v = v[:-1] + '+00:00'
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        return None
    return d if d.tzinfo else datetime.combine(d.date(), d.time(), tzinfo=timezone.utc)


def _clean_str(v) -> str | None:
    if isinstance(v, str) and v.strip():
        return v.strip()
    return None


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    return None


# ── the sources ────────────────────────────────────────────────────────────────────────────────────

class Sources:
    """Everything one request reads, loaded once."""

    def __init__(self, root: Path):
        self.root = root
        self.jobs: list[dict] | None = None
        self.jobs_reason: str | None = None
        self.ratecard: dict | None = None
        self.ratecard_reason: str | None = None
        self.projection: dict | None = None
        self.projection_at: datetime | None = None
        self.projection_reason: str | None = None

    @classmethod
    def load(cls, root: Path) -> 'Sources':
        s = cls(root)
        if not root.is_dir():
            s.jobs_reason = 'no quoting workspace in this container'
            s.ratecard_reason = s.projection_reason = s.jobs_reason
            return s
        try:
            qst = os.lstat(root / 'quoting')
        except OSError:
            qst = None
        if qst is None or not stat.S_ISDIR(qst.st_mode):
            # every workspace starts with an empty business/jobs.json template; without the engine's own
            # quoting/ dir there is no quoting system here, so "no jobs" would be a false "ok".
            s.jobs_reason = 'no quoting engine in this workspace (quoting/ not found)'
            s.ratecard_reason = s.projection_reason = s.jobs_reason
            return s
        data, why = _read_json(root, JOBS_REL, MAX_JOBS_BYTES)
        if why:
            s.jobs_reason = why
        elif not isinstance(data, dict) or not isinstance(data.get('jobs'), list):
            s.jobs_reason = f'{JOBS_REL} has no "jobs" list'
        else:
            s.jobs = [j for j in data['jobs'] if isinstance(j, dict) and _clean_str(j.get('id'))]
        rc, why = _read_json(root, RATECARD_REL, MAX_SMALL_BYTES)
        if why or not isinstance(rc, dict):
            s.ratecard_reason = why or f'{RATECARD_REL} is not an object'
        else:
            s.ratecard = rc
        pj, why = _read_json(root, PROJECTION_REL, MAX_JOBS_BYTES)
        if why:
            s.projection_reason = f'the quote engine has not published {PROJECTION_REL} ({why})'
        elif not isinstance(pj, dict) or pj.get('schema') != PROJECTION_SCHEMA or not isinstance(pj.get('jobs'), dict):
            s.projection_reason = f'{PROJECTION_REL} is not a {PROJECTION_SCHEMA} document'
        else:
            s.projection = pj
            s.projection_at = _parse_at(pj.get('generated_at'))
            if s.projection_at is None:
                s.projection, s.projection_reason = None, f'{PROJECTION_REL} has no valid generated_at'
        return s

    def company(self) -> tuple[dict | None, str | None]:
        data, why = _read_json(self.root, COMPANY_REL, MAX_SMALL_BYTES)
        if why or not isinstance(data, dict):
            return None, why or f'{COMPANY_REL} is not an object'
        return data, None

    def find(self, job_id: str) -> dict | None:
        for j in self.jobs or []:
            if str(j.get('id')).lower() == job_id.lower():
                return j
        return None

    def projected(self, job: dict) -> tuple[dict | None, str | None]:
        """This job's engine projection, only if it is at least as new as the job record."""
        if self.projection is None:
            return None, self.projection_reason
        entry = self.projection['jobs'].get(job.get('id'))
        if not isinstance(entry, dict):
            return None, f'{PROJECTION_REL} has no entry for this job'
        updated = _parse_at(job.get('updated_at'))
        if updated is not None and self.projection_at < updated:
            return None, f'{PROJECTION_REL} is older than this job record (stale)'
        return entry, None


# ── one job ───────────────────────────────────────────────────────────────────────────────────────

def live_quote(job: dict) -> dict | None:
    """The newest issued, not-superseded quote snapshot (frozen by the engine), or None."""
    live = [q for q in (job.get('quotes') or []) if isinstance(q, dict) and not q.get('superseded_by')]
    return live[-1] if live else None


def stage_history(job: dict) -> list[dict]:
    """Stage changes read off the record's own timestamps (created, captured sections, sends, ...)."""
    prov = job.get('provenance') if isinstance(job.get('provenance'), dict) else {}
    marks: list[tuple[datetime, int, str]] = []

    def add(at, stage):
        d = _parse_at(at)
        if d is not None:
            marks.append((d, STAGES.index(stage), stage))

    add(job.get('created_at'), 'lead')
    section_ats = [p.get('at') for k, p in prov.items() if k.startswith('section:') and isinstance(p, dict)]
    section_ats = [a for a in section_ats if _parse_at(a)]
    if section_ats:
        add(min(section_ats, key=_parse_at), 'quoting')
    elif job.get('sections'):
        add(job.get('created_at'), 'quoting')
    for q in job.get('quotes') or []:
        if isinstance(q, dict):
            add(q.get('issued_at'), 'quoting')
    for a in job.get('activity') or []:
        if not isinstance(a, dict):
            continue
        t = a.get('type')
        if t == 'sent':
            add(a.get('at'), 'preliminary_sent')
        elif t in _ACCEPTED_ACTS:
            add(a.get('at'), 'accepted')
        elif t == 'declined':
            add(a.get('at'), 'lost')
    est = prov.get('hcp_estimate_no')
    if _clean_str(job.get('hcp_estimate_no')):
        add(est.get('at') if isinstance(est, dict) else job.get('updated_at'), 'hcp_estimate')
    marks.sort(key=lambda m: (m[0], m[1]))
    out: list[dict] = []
    for d, _i, stage in marks:
        if out and out[-1]['stage'] == stage:
            continue
        out.append({'stage': stage, 'at': d.isoformat().replace('+00:00', 'Z')})
    return out


def current_stage(job: dict) -> str | None:
    """Precedence of the record's artifacts: a terminal outcome wins, then the HCP estimate, then a send."""
    acts = [a for a in (job.get('activity') or []) if isinstance(a, dict)]
    types = {a.get('type') for a in acts}
    if types & set(_ACCEPTED_ACTS):
        return 'accepted'
    if 'declined' in types:
        return 'lost'
    if _clean_str(job.get('hcp_estimate_no')):
        return 'hcp_estimate'
    if 'sent' in types and live_quote(job):
        return 'preliminary_sent'
    if job.get('sections') or live_quote(job):
        return 'quoting'
    if _clean_str(job.get('id')):
        return 'lead'
    return None


def _gaps(entry: dict | None) -> list[dict] | None:
    if entry is None or not isinstance(entry.get('gaps'), list):
        return None
    out = []
    for g in entry['gaps']:
        if not isinstance(g, dict) or not _clean_str(g.get('text')):
            continue
        sev = g.get('severity') if g.get('severity') in SEVERITIES else 'warn'
        out.append({'code': _clean_str(g.get('code')), 'text': g['text'].strip(), 'severity': sev})
    return out


def _crew(entry: dict | None) -> tuple[int | None, int | float | None]:
    crew = entry.get('crew') if isinstance(entry, dict) and isinstance(entry.get('crew'), dict) else {}
    employees = crew.get('employees')
    days = _num(crew.get('days'))
    employees = employees if isinstance(employees, int) and not isinstance(employees, bool) else None
    return employees, days


def list_item(job: dict, src: Sources) -> dict:
    reasons: dict[str, str] = {}
    cust = job.get('customer') if isinstance(job.get('customer'), dict) else {}
    name = _clean_str(cust.get('name'))
    if name is None:
        reasons['contact_name'] = 'no customer name on the job record'
    hcp_id = _clean_str(job.get('hcp_id'))
    if hcp_id is None:
        reasons['hcp_id'] = 'not linked to a Housecall Pro customer on the job record'
    est_no = _clean_str(job.get('hcp_estimate_no'))
    if est_no is None:
        reasons['hcp_estimate_no'] = 'no Housecall Pro estimate number recorded on the job'
    entry, why = src.projected(job)
    gaps = _gaps(entry)
    if gaps is None:
        reasons['open_gaps_count'] = why or 'the engine projection has no gaps list for this job'
    employees, days = _crew(entry)
    if employees is None:
        reasons['crew_minutes_2'] = why or 'the engine projection has no crew size for this job'
    if days is None:
        reasons['days'] = why or 'the engine projection has no crew days for this job'
    stage = current_stage(job)
    updated = _clean_str(job.get('updated_at'))
    if updated is None:
        reasons['updated_at'] = 'no updated_at on the job record'
    return {
        'id': job['id'],
        'job_ref': job['id'],
        'contact_name': name,
        'stage': stage,
        'hcp_id': hcp_id,
        'hcp_estimate_no': est_no,
        'open_gaps_count': len(gaps) if gaps is not None else None,
        'crew_minutes_2': employees,
        'days': days,
        'updated_at': updated,
        'record_status': _clean_str(job.get('status')),
        'reasons': reasons,
    }


def _line_desc(line: dict, ratecard: dict | None) -> str | None:
    name = _clean_str(line.get('name'))
    label = None
    products = (ratecard or {}).get('products') if isinstance(ratecard, dict) else None
    if isinstance(products, dict) and isinstance(products.get(line.get('product')), dict):
        label = _clean_str(products[line['product']].get('label'))
    if name and label:
        return f'{name} — {label}'
    return name or label


def detail(job: dict, src: Sources) -> dict:
    out = list_item(job, src)
    reasons = out['reasons']
    out['stage_history'] = stage_history(job)
    entry, why = src.projected(job)
    gaps = _gaps(entry)
    out['open_gaps'] = gaps
    if gaps is None:
        reasons['open_gaps'] = reasons.get('open_gaps_count') or why
    employees, days = _crew(entry)
    out['crew'] = {'minutes_2': employees, 'days': days}
    cust = job.get('customer') if isinstance(job.get('customer'), dict) else {}
    contact = {}
    for f in ('phone', 'email', 'address', 'city'):
        contact[f] = _clean_str(cust.get(f))
        if contact[f] is None:
            reasons[f'contact.{f}'] = f'no customer {f} on the job record'
    out['contact'] = contact
    q = live_quote(job)
    if q is None:
        out['line_items'] = None
        out['totals'] = None
        out['estimate'] = None
        reasons['line_items'] = reasons['totals'] = (
            'no issued quote on the job record (the engine issues one with `quote.py issue`)')
    else:
        items = []
        for line in q.get('lines') or []:
            if not isinstance(line, dict):
                continue
            items.append({'desc': _line_desc(line, src.ratecard), 'qty': _num(line.get('quantity')),
                          'unit': _clean_str(line.get('unit')), 'amount': _num(line.get('amount'))})
        for a in q.get('adders') or []:
            if isinstance(a, dict):
                items.append({'desc': _clean_str(a.get('label')), 'qty': None, 'unit': None,
                              'amount': _num(a.get('amount'))})
        currency = _clean_str((src.ratecard or {}).get('currency')) if src.ratecard else None
        if currency is None:
            reasons['totals.currency'] = src.ratecard_reason or 'the rate card names no currency'
        disc = q.get('discount') if isinstance(q.get('discount'), dict) else None
        out['line_items'] = items
        out['totals'] = {
            'currency': currency,
            'amount': _num(q.get('total')),
            'subtotal': _num(q.get('subtotal')),
            'discount': ({'percent': _num(disc.get('percent')), 'amount': _num(disc.get('amount'))}
                         if disc else None),
        }
        if out['totals']['amount'] is None:
            reasons['totals.amount'] = 'the issued quote has no numeric total'
        out['estimate'] = {
            'quote_no': _clean_str(q.get('no')),
            'issued_at': _clean_str(q.get('issued_at')),
            'ratecard_version': _clean_str(q.get('ratecard_version')),
            'valid_until': None,
        }
    out['site'] = {k: _clean_str((job.get('site') or {}).get(k)) if isinstance(job.get('site'), dict) else None
                   for k in ('structure_type', 'dimensions')}
    company, _cwhy = src.company()
    valid_until, vwhy = validity(q, company)
    if out.get('estimate') is not None:
        out['estimate']['valid_until'] = valid_until
    if valid_until is None:
        reasons['estimate.valid_until'] = vwhy
    return out


def validity(q: dict | None, company: dict | None) -> tuple[str | None, str]:
    """valid_until from the quote itself, else issued_at + company.json estimate_validity_days."""
    if q is None:
        return None, 'no issued quote'
    own = _clean_str(q.get('valid_until'))
    if own:
        return own, ''
    days = (company or {}).get('estimate_validity_days')
    issued = _parse_at(q.get('issued_at'))
    if isinstance(days, int) and not isinstance(days, bool) and days > 0 and issued is not None:
        return (issued + timedelta(days=days)).date().isoformat(), ''
    return None, ('no validity on record (the quote has no valid_until and '
                  f'{COMPANY_REL} has no estimate_validity_days)')


# Nulls that are a true answer from the record ("not linked yet", "no email given"), not a missing source.
RECORD_NULLS = frozenset({'hcp_id', 'hcp_estimate_no', 'contact.phone', 'contact.email', 'contact.address',
                          'contact.city'})


def overall(src: Sources, items: list[dict]) -> tuple[str, str | None]:
    """'ok' only when every item's fields came from a real source; else 'unknown' + why."""
    if src.jobs is None:
        return 'unknown', src.jobs_reason
    why: dict[str, str] = {}
    for it in items:
        for field, reason in it['reasons'].items():
            if field not in RECORD_NULLS:
                why.setdefault(reason, field)
    if not why:
        return 'ok', None
    return 'unknown', '; '.join(f'{field}: {reason}' for reason, field in sorted(why.items(), key=lambda kv: kv[1]))


def detail_status(d: dict) -> tuple[str, str | None]:
    hard = {k: v for k, v in d['reasons'].items() if k not in RECORD_NULLS}
    if not hard:
        return 'ok', None
    return 'unknown', '; '.join(f'{k}: {v}' for k, v in sorted(hard.items()))


# ── the estimate image ────────────────────────────────────────────────────────────────────────────

_FONT_DIRS = ('/usr/share/fonts/truetype/dejavu', '/usr/share/fonts/dejavu', '/usr/share/fonts/TTF')


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    name = 'DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
    for d in _FONT_DIRS:
        p = Path(d) / name
        if p.is_file():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default(size)


def _money(v) -> str:
    return f'${v:,.2f}' if isinstance(v, (int, float)) else '—'


def _qty(q, unit) -> str:
    if not isinstance(q, (int, float)):
        return ''
    s = f'{q:,.0f}' if abs(q - round(q)) < 1e-9 or q >= 100 else f'{q:,.2f}'
    return f'{s} {unit}' if unit else s


def _wrap(draw, text: str, font, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ''
    for w in words:
        trial = (cur + ' ' + w).strip()
        if draw.textlength(trial, font=font) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _load_logo(root: Path, company: dict | None):
    """Optional logo named in company.json estimate_header.logo: 'uploads/<file>' or a workspace path."""
    hdr = (company or {}).get('estimate_header') if isinstance(company, dict) else None
    rel = _clean_str((hdr or {}).get('logo')) if isinstance(hdr, dict) else None
    if not rel:
        return None
    try:
        if rel.startswith('uploads/'):
            from services.paths import UPLOADS_DIR
            raw = _safe.read_beneath(UPLOADS_DIR, rel[len('uploads/'):], max_bytes=MAX_LOGO_BYTES)
        else:
            raw = _safe.read_beneath(root, rel, max_bytes=MAX_LOGO_BYTES)
        from PIL import Image
        img = Image.open(io.BytesIO(raw))
        img.load()
        return img
    except Exception:                                   # a bad logo is no logo, never a failed estimate
        return None


def render_estimate_png(d: dict, src: Sources, *, w: int = 1080, h: int = 1350, mono: bool = True) -> bytes:
    """B&W estimate image of an ISSUED quote. Layout: title + number/date/validity, business block,
    ESTIMATE FOR (name, address, phone, email), job line, line-item table, boxed TOTAL, footer.
    Drawn at 1080x1350 and scaled to (w, h)."""
    from PIL import Image, ImageDraw

    W, H, L, R = 1080, 1350, 60, 1020
    img = Image.new('L', (W, H), 255)
    dr = ImageDraw.Draw(img)
    black, grey, light = 0, 102, 187
    company, _ = src.company()
    hdr = company.get('estimate_header') if isinstance(company, dict) and isinstance(company.get('estimate_header'), dict) else {}
    biz = company.get('company') if isinstance(company, dict) and isinstance(company.get('company'), dict) else {}

    def cfield(k):
        return _clean_str(hdr.get(k)) or _clean_str(biz.get(k))

    # header: logo (or business name) left, title block right
    logo = _load_logo(src.root, company)
    if logo is not None:
        lg = logo.convert('L')
        lg.thumbnail((334, 150))
        img.paste(lg, (L - 5, 42))
    elif cfield('name'):
        y = 60
        for ln in _wrap(dr, cfield('name'), _font(40, True), 460)[:3]:
            dr.text((L, y), ln, font=_font(40, True), fill=black)
            y += 48
    est = d.get('estimate') or {}
    number = d.get('hcp_estimate_no')
    title = ['PRELIMINARY ESTIMATE', f'ESTIMATE #{number}' if number else 'NUMBER PENDING']
    f_t, f_d = _font(33, True), _font(27)
    y = 62
    for t in title:
        dr.text((R, y), t, font=f_t, fill=black, anchor='ra')
        y += 42
    issued = _parse_at(est.get('issued_at'))
    if issued is not None:
        dr.text((R, y + 2), issued.strftime('%B %-d, %Y'), font=f_d, fill=black, anchor='ra')
        y += 36
    vu = _parse_at(est.get('valid_until'))
    dr.text((R, y + 2), f'Valid until {vu.strftime("%B %-d, %Y")}' if vu else 'Validity not on record',
            font=f_d, fill=grey if vu else light, anchor='ra')
    dr.line([(L, 220), (R, 220)], fill=black, width=3)

    # business block
    y = 243
    f_n, f_l, f_lbl = _font(31, True), _font(25), _font(21)
    if cfield('name'):
        dr.text((L, y), cfield('name'), font=f_n, fill=black)
        y += 40
    if cfield('address'):
        dr.text((L, y), cfield('address'), font=f_l, fill=black)
        y += 34
    contact_bits = [b for b in (cfield('phone'), cfield('email'), cfield('web')) if b]
    if contact_bits:
        dr.text((L, y), '  ·  '.join(contact_bits), font=f_l, fill=black)
        y += 34
    y = max(y + 12, 368)
    dr.line([(L, y), (R, y)], fill=light, width=2)

    # customer block
    y += 12
    dr.text((L, y), 'ESTIMATE FOR', font=f_lbl, fill=grey)
    y += 28
    c = d.get('contact') or {}
    dr.text((L, y), d.get('contact_name') or 'Customer name not on record', font=f_n,
            fill=black if d.get('contact_name') else light)
    y += 40
    addr = c.get('address') or c.get('city')
    bits = [b for b in (addr, c.get('phone'), c.get('email')) if b]
    for ln in _wrap(dr, '  ·  '.join(bits), f_l, R - L)[:2]:
        dr.text((L, y), ln, font=f_l, fill=black)
        y += 34
    y += 10
    dr.line([(L, y), (R, y)], fill=light, width=2)

    # job line
    site = d.get('site') or {}
    job_line = ' · '.join(b for b in (site.get('structure_type'), site.get('dimensions')) if b)
    if job_line:
        y += 10
        dr.text((L, y), 'JOB', font=f_lbl, fill=grey)
        y += 28
        for ln in _wrap(dr, job_line, f_l, R - L)[:2]:
            dr.text((L, y), ln, font=f_l, fill=black)
            y += 32
    y += 18

    # line items
    f_th, f_td, f_tdb = _font(23), _font(24), _font(24, True)
    dr.rectangle([(L, y), (R, y + 46)], fill=236)
    dr.text((L + 16, y + 11), 'Line items', font=f_th, fill=grey)
    dr.text((R - 190, y + 11), 'qty', font=f_th, fill=grey, anchor='ra')
    dr.text((R - 16, y + 11), 'amount', font=f_th, fill=grey, anchor='ra')
    y += 46
    lines = d.get('line_items') or []
    bottom_limit = 1080
    shown = 0
    for i, it in enumerate(lines):
        desc = (it.get('desc') or '—').upper()
        wrapped = _wrap(dr, desc, f_td, R - L - 400)[:2]
        row_h = 18 + 30 * len(wrapped)
        remaining = len(lines) - i
        if y + row_h > bottom_limit - (40 if remaining > 1 else 0):
            dr.text((L + 16, y + 8), f'+ {remaining} more line item(s) — see the full quote', font=f_lbl, fill=grey)
            y += 40
            break
        ty = y + 9
        for ln in wrapped:
            dr.text((L + 16, ty), ln, font=f_td, fill=black)
            ty += 30
        dr.text((R - 190, y + 9), _qty(it.get('qty'), it.get('unit')), font=f_td, fill=grey, anchor='ra')
        dr.text((R - 16, y + 9), _money(it.get('amount')), font=f_tdb, fill=black, anchor='ra')
        y += row_h
        dr.line([(L, y), (R, y)], fill=light, width=2)
        shown += 1

    # total box
    totals = d.get('totals') or {}
    y += 14
    dr.rectangle([(L, y), (R, y + 96)], outline=black, width=3)
    dr.text((L + 24, y + 48), 'TOTAL', font=_font(34, True), fill=black, anchor='lm')
    dr.text((R - 24, y + 48), _money(totals.get('amount')), font=_font(58, True), fill=black, anchor='rm')
    y += 108
    disc = totals.get('discount')
    if isinstance(disc, dict) and isinstance(disc.get('amount'), (int, float)):
        pct = disc.get('percent')
        label = f'includes a {pct:g}% discount: -{_money(disc["amount"])}' if isinstance(pct, (int, float)) \
            else f'includes a discount: -{_money(disc["amount"])}'
        dr.text((R - 24, y), label, font=f_l, fill=grey, anchor='ra')

    # footer
    dr.line([(L, 1270), (R, 1270)], fill=light, width=2)
    foot_l = '  ·  '.join(b for b in (cfield('name'), cfield('web')) if b)
    if foot_l:
        dr.text((L, 1286), foot_l, font=f_lbl, fill=85)
    if est.get('quote_no'):
        dr.text((R, 1286), f'Quote {est["quote_no"]}', font=f_lbl, fill=85, anchor='ra')

    if (w, h) != (W, H):
        img = img.resize((w, h), Image.LANCZOS)
    if not mono:
        img = img.convert('RGB')
    buf = io.BytesIO()
    img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()

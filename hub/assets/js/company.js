/* ==========================================================================
   company.js — "Your company": the company-level facts a quote or takeoff needs, entered by the owner.

   Company facts ONLY (foam you spray, standard assemblies, services, crews and rigs, licenses, insurance, warranty,
   minimum charge, terms). Building facts (wall heights, areas, spray thickness) belong to the plans and the job,
   never here: thickness is worked out per job from the plan's required R-value and the product's spec sheet.

   One store: the tenant's single `company` record on the common backend (api.loadCompany / api.saveCompany).
   The page holds what is being typed in memory only while it is open; the server is the database. The page says
   whether what is shown is saved, and unsaved.js asks before a change is left behind.
   Product fields take free text now; each row also carries `product_id` (empty until the shared spec-sheet
   library exists, kept untouched when present) so the pick list can be added without a data migration.
   ========================================================================== */
import { clockTime } from './clock.js';
import { dayLabel } from './dates.js';
import { esc, icon, couldNotLoad, signInFirst } from './ui.js';
import { registerDraft } from './unsaved.js';
import * as api from './api.js';

const KIND = [['', 'Type'], ['open-cell', 'Open-cell'], ['closed-cell', 'Closed-cell'], ['roofing', 'Roofing'], ['other', 'Other']];
const WHERE = [['', 'Where'], ['walls', 'Walls'], ['attic-floor', 'Attic floor'], ['roof-deck', 'Roof deck / underside'],
  ['crawl-space', 'Crawl space'], ['rim-joist', 'Rim joist'], ['slab-floor', 'Slab / floor'], ['other', 'Other']];

/* list field -> { add label, empty copy, cells[] }. cell: { k, label, kind: text|number|select|date, options, wide } */
const LISTS = {
  preferred_products: { add: 'Add a product', empty: 'No products added yet. Add the foam you spray most.',
    cells: [{ k: 'manufacturer', label: 'Manufacturer' }, { k: 'product', label: 'Product' },
      { k: 'kind', label: 'Type', kind: 'select', options: KIND }, { k: 'notes', label: 'Notes', wide: true }] },
  standard_assemblies: { add: 'Add an assembly', empty: 'No assemblies added yet. Add the ones you quote again and again.',
    cells: [{ k: 'name', label: 'Name (e.g. Attic floor, 2x6 wall)' }, { k: 'applies_to', label: 'Where', kind: 'select', options: WHERE },
      { k: 'product', label: 'Product' }, { k: 'target_r_value', label: 'Target R-value', kind: 'number' },
      { k: 'notes', label: 'Notes', wide: true }] },
  licenses: { add: 'Add a license', empty: 'No other licenses or certifications added.',
    cells: [{ k: 'kind', label: 'What it is' }, { k: 'number', label: 'Number' }, { k: 'state', label: 'State' },
      { k: 'expires', label: 'Expires', kind: 'date' }] },
  insurance: { add: 'Add a policy', empty: 'No insurance added yet.',
    cells: [{ k: 'kind', label: 'Kind (e.g. General liability)' }, { k: 'carrier', label: 'Carrier' },
      { k: 'policy_no', label: 'Policy number' }, { k: 'expires', label: 'Expires', kind: 'date' }] }
};
const CHIPS = { services: 'Add a service', service_area: 'Add a city, county or ZIP' };
const TEXT = ['name', 'license_no', 'warranty_terms', 'travel_terms', 'payment_terms'];
const NUM = ['crew_count', 'rig_count', 'service_radius_miles', 'min_job_charge', 'deposit_percent', 'quote_valid_days'];
const INT = new Set(['crew_count', 'rig_count', 'quote_valid_days']);
export const COMPANY_FIELDS = [...TEXT, ...NUM, ...Object.keys(LISTS), ...Object.keys(CHIPS)];

let S = null;   // { record, draft, saving, msg, demo } — in memory only, rebuilt on every open of the page

/* "changed" is measured on what would be sent, so a number typed and typed back is not a change */
const asSent = (draft, record) => JSON.stringify(buildPayload(draft, record).data);
export const isDirty = () => Boolean(S) && asSent(S.draft, S.record) !== asSent(toDraft(S.record), S.record);
const chipTyped = root => [...(root.querySelectorAll?.('[data-co-chipin]') || [])].some(i => i.value.trim());
registerDraft(root => Boolean(root.querySelector?.('[data-co-root]')) && (isDirty() || chipTyped(root)));

/* field by field: what was not changed since `base` takes the newer value, what was changed keeps the owner's */
export const keepTyped = (base, mine, newer) => Object.fromEntries(Object.keys(newer)
  .map(k => [k, JSON.stringify(mine[k]) === JSON.stringify(base[k]) ? newer[k] : mine[k]]));
/* the fields both sides changed, each in its own way: there the screen keeps the owner's and the other change is not shown */
export const bothChanged = (base, mine, newer) => Object.keys(newer).filter(k => {
  const was = JSON.stringify(base[k]), his = JSON.stringify(mine[k]), theirs = JSON.stringify(newer[k]);
  return his !== was && theirs !== was && theirs !== his;
});
const FIELD_WORDS = { name: 'business name', license_no: 'license number', preferred_products: 'products',
  standard_assemblies: 'assemblies', licenses: 'licenses', services: 'services', min_job_charge: 'minimum job charge' };
const conflictText = fields => fields.length
  ? `Not saved: this was changed somewhere else a moment ago, and you both changed ${fields.map(k => FIELD_WORDS[k] || k.replace(/_/g, ' ')).join(', ')}. What you typed is on screen; the other change there is not. Saving again replaces it. To see it first, note yours down and reload the page.`
  : 'Not saved: this was changed somewhere else a moment ago. That change is now shown and what you typed is kept. Check it, then tap Save again.';

export function saveStatus() {
  if (S.saving) return { kind: '', text: 'Saving…' };
  if (S.msg && S.msg.kind !== 'ok') return S.msg;
  if (isDirty()) return { kind: 'warn', text: 'Not saved yet.' };
  if (S.msg) return S.msg;
  const day = dayLabel(S.record?.updated_at);
  return day === '—' ? { kind: '', text: '' } : { kind: 'ok', text: `Saved. Last change ${day}.` };
}

const val = v => (v === undefined || v === null ? '' : String(v));
const clone = o => JSON.parse(JSON.stringify(o));

function cellHtml(list, i, c, row) {
  const id = `co-${list}-${i}-${c.k}`;
  const at = `data-co-cell="${esc(list)}" data-i="${i}" data-k="${esc(c.k)}"`;
  const v = row[c.k];
  let input;
  if (c.kind === 'select') {
    input = `<select id="${id}" class="cform__ctl" ${at}>${c.options.map(([o, l]) =>
      `<option value="${esc(o)}"${o === val(v) ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  } else {
    const type = c.kind === 'number' ? 'number" inputmode="decimal' : c.kind === 'date' ? 'date' : 'text';
    input = `<input id="${id}" class="cform__ctl" type="${type}" value="${esc(val(v))}" ${at} autocomplete="off">`;
  }
  return `<div class="co-cell${c.wide ? ' co-cell--wide' : ''}"><label class="cform__label" for="${id}">${esc(c.label)}</label>${input}</div>`;
}

function listBlock(list) {
  const L = LISTS[list], rows = S.draft[list] || [];
  const body = rows.length ? rows.map((row, i) => `<div class="co-row" data-co-row="${esc(list)}" data-i="${i}">
      <div class="co-row__cells">${L.cells.map(c => cellHtml(list, i, c, row)).join('')}</div>
      <button type="button" class="btn btn--ghost btn--sm co-row__del" data-co-del="${esc(list)}" data-i="${i}" aria-label="Remove this row">${icon('close')}Remove</button>
    </div>`).join('') : `<div class="co-empty">${esc(L.empty)}</div>`;
  return `${body}<button type="button" class="btn btn--ghost co-add" data-co-add="${esc(list)}">${icon('add')}${esc(L.add)}</button>`;
}

function chipBlock(field) {
  const items = S.draft[field] || [];
  return `<div class="co-chips">${items.map((t, i) => `<span class="co-chip">${esc(t)}<button type="button" class="co-chip__x" data-co-chipdel="${esc(field)}" data-i="${i}" aria-label="Remove ${esc(t)}">${icon('close')}</button></span>`).join('')}</div>
    <div class="co-chipadd"><input class="cform__ctl" type="text" data-co-chipin="${esc(field)}" placeholder="${esc(CHIPS[field])}" autocomplete="off" enterkeyhint="done">
    <button type="button" class="btn btn--ghost" data-co-chipadd="${esc(field)}">${icon('add')}Add</button></div>`;
}

function scalar(field, label, { type = 'text', hint = '', area = false, prefix = '' } = {}) {
  const id = `co-f-${field}`, v = S.draft[field];
  const at = `id="${id}" class="cform__ctl" data-co="${field}"`;
  const input = area ? `<textarea ${at} rows="3">${esc(val(v))}</textarea>`
    : `<input ${at} type="${type === 'number' ? 'number" inputmode="decimal' : 'text'}" value="${esc(val(v))}" ${type === 'number' ? 'min="0" step="any"' : ''} autocomplete="off">`;
  return `<div class="co-field"><label class="cform__label" for="${id}">${esc(label)}</label>
    ${prefix ? `<div class="co-prefix"><span>${esc(prefix)}</span>${input}</div>` : input}
    ${hint ? `<div class="co-hint">${esc(hint)}</div>` : ''}</div>`;
}

const sect = (title, ic, sub, body) => `<section class="card block co-sect">
  <div class="block__head"><span class="block__icon">${icon(ic)}</span><span class="block__title">${esc(title)}</span></div>
  <div class="block__body">${sub ? `<p class="co-sub">${esc(sub)}</p>` : ''}${body}</div></section>`;

function formHtml() {
  return `
  ${S.demo ? `<div class="co-note">This is the demo. On your own hub, what you enter here is saved to your business.</div>` : ''}
  ${sect('The basics', 'storefront', '', `<div class="co-grid">${scalar('name', 'Business name')}${scalar('license_no', 'Main license number', { hint: 'For example your contractor license.' })}</div>`)}
  ${sect('Foam you spray', 'science', 'The manufacturers and products you use. Type them in; a pick list comes later.', listBlock('preferred_products'))}
  ${sect('Standard assemblies', 'layers', 'The setups you spray again and again. Spray thickness is worked out for each job from the plan\'s R-value and the product\'s spec sheet, so you do not enter it here.', listBlock('standard_assemblies'))}
  ${sect('What you offer', 'handyman', '', `<div class="cform__label">Services</div>${chipBlock('services')}
    <div class="cform__label co-gap">Where you work</div>${chipBlock('service_area')}
    <div class="co-grid co-gap">${scalar('service_radius_miles', 'How far you travel (miles)', { type: 'number' })}</div>`)}
  ${sect('Crews and equipment', 'local_shipping', '', `<div class="co-grid">${scalar('crew_count', 'Crews', { type: 'number' })}${scalar('rig_count', 'Spray rigs', { type: 'number' })}</div>`)}
  ${sect('Licenses and insurance', 'verified_user', 'Kept on file so quotes and paperwork can carry them.', `<div class="cform__label">Other licenses and certifications</div>${listBlock('licenses')}
    <div class="cform__label co-gap">Insurance</div>${listBlock('insurance')}`)}
  ${sect('Pricing and terms', 'request_quote', 'Used as the starting point on every quote.', `<div class="co-grid">
    ${scalar('min_job_charge', 'Minimum job charge', { type: 'number', prefix: '$' })}
    ${scalar('deposit_percent', 'Deposit (percent)', { type: 'number' })}
    ${scalar('quote_valid_days', 'Quote is good for (days)', { type: 'number' })}</div>
    ${scalar('travel_terms', 'Travel and mobilization charges', { area: true })}
    ${scalar('payment_terms', 'Payment terms', { area: true })}
    ${scalar('warranty_terms', 'Warranty', { area: true })}`)}
  <div class="co-savebar"><div class="co-savebar__msg${saveStatus().kind ? ` co-savebar__msg--${saveStatus().kind}` : ''}" data-co-msg role="status" aria-live="polite">${esc(saveStatus().text)}</div>
    <button type="button" class="btn btn--primary co-savebar__btn" data-co-save${S.saving ? ' disabled' : ''}>${icon('check')}${S.saving ? 'Saving…' : 'Save'}</button></div>`;
}

/** Page shell (called by the view). hydrateCompany() fills it. */
export const companyShell = () => `<div data-co-root><div class="co-note">Loading your company details…</div></div>`;

function paint(root) {
  // a service or city typed but not yet added survives a redraw of the form
  const typed = [...(root.querySelectorAll?.('[data-co-chipin]') || [])].map(i => [i.dataset.coChipin, i.value]);
  root.innerHTML = formHtml();
  for (const [f, v] of typed) {
    const i = v && root.querySelector(`[data-co-chipin="${f}"]`);
    if (i) i.value = v;
  }
}

function showStatus(root) {
  const el = root.querySelector('[data-co-msg]');
  if (!el) return;
  const { kind, text } = saveStatus();
  el.className = `co-savebar__msg${kind ? ` co-savebar__msg--${kind}` : ''}`;
  if (el.textContent !== text) el.textContent = text;
}

/* move what is typed in an "add" box into the list; true when something was there */
function takeChips(root, f) {
  const inp = root.querySelector(`[data-co-chipin="${f}"]`), t = inp && inp.value.trim();
  if (!t) return false;
  // split a pasted list ("85001, 85002") into separate chips
  for (const p of t.split(/\s*,\s*/).filter(Boolean)) if (!S.draft[f].includes(p)) S.draft[f].push(p);
  inp.value = '';
  return true;
}

/** Build the PATCH/POST payload from the draft: drop empty rows, send empty scalars as `clear` (never as junk values). */
export function buildPayload(draft, record) {
  const data = {}, clear = [];
  for (const f of TEXT) {
    const v = String(draft[f] ?? '').trim();
    if (v) data[f] = v; else if (f !== 'name' && record && record.data && record.data[f] !== undefined) clear.push(f);
  }
  for (const f of NUM) {
    const raw = draft[f];
    if (raw === '' || raw === undefined || raw === null || Number.isNaN(Number(raw))) {
      if (record && record.data && record.data[f] !== undefined) clear.push(f);
    } else { const n = Number(raw); data[f] = INT.has(f) ? Math.round(n) : n; }
  }
  for (const [f, L] of Object.entries(LISTS)) {
    const out = [];
    for (const row of draft[f] || []) {
      const r = {};
      for (const [k, v] of Object.entries(row)) {
        const c = L.cells.find(x => x.k === k);
        if (c && c.kind === 'number') { if (v !== '' && v !== null && v !== undefined && !Number.isNaN(Number(v))) r[k] = Number(v); }
        else if (String(v ?? '').trim() !== '') r[k] = typeof v === 'string' ? v.trim() : v;
      }
      const shown = L.cells.some(c => r[c.k] !== undefined && r[c.k] !== '');
      if (shown) out.push(r);   // product_id (and any other kept key) rides along on a row that is still there
    }
    data[f] = out;
  }
  for (const f of Object.keys(CHIPS)) data[f] = (draft[f] || []).map(s => String(s).trim()).filter(Boolean);
  return { data, clear };
}

async function save(root) {
  const page = S;
  if (page.saving) return;
  for (const f of Object.keys(CHIPS)) takeChips(root, f);   // typed but not added goes with the save
  if (page.demo) { page.msg = { kind: 'warn', text: 'Saving works on your own business hub; this is the demo.' }; return paint(root); }
  const { data, clear } = buildPayload(page.draft, page.record);
  if (!page.record && !data.name) { page.msg = { kind: 'bad', text: 'Not saved. Add your business name first.' }; return paint(root); }
  const going = clone(page.draft);
  page.saving = true; page.msg = null; paint(root);
  const res = await api.saveCompany(page.record, data, clear);
  page.saving = false;
  if (S !== page) return;   // the page was left and opened again while this was on its way
  if (!res.ok) {
    if (res.status === 409) {
      const latest = await api.loadCompany();
      if (latest.ok && latest.record) {
        const base = toDraft(page.record), newer = toDraft(latest.record);
        const clash = bothChanged(base, page.draft, newer);
        page.draft = keepTyped(base, page.draft, newer);
        page.record = latest.record;
        page.msg = { kind: 'bad', text: conflictText(clash) };
      } else page.msg = { kind: 'bad', text: 'Not saved: this was changed somewhere else a moment ago. What you typed is still here. Try Save again in a minute.' };
    } else page.msg = { kind: 'bad', text: res.status === 401 ? `Not saved. ${signInFirst('what you typed is still here')}`
      : `Not saved. What you typed is still here. ${res.error}` };
    return paint(root);
  }
  page.record = res.record;
  page.draft = keepTyped(going, page.draft, toDraft(res.record));   // typing during the save is not overwritten
  page.msg = { kind: 'ok', text: `Saved at ${clockTime(new Date())}.` };
  paint(root);
}

function toDraft(record) {
  const d = (record && record.data) || {}, out = {};
  for (const f of [...TEXT, ...NUM]) out[f] = d[f] === undefined || d[f] === null ? '' : d[f];
  for (const f of Object.keys(LISTS)) out[f] = Array.isArray(d[f]) ? clone(d[f]).filter(r => r && typeof r === 'object') : [];
  for (const f of Object.keys(CHIPS)) out[f] = Array.isArray(d[f]) ? d[f].map(String) : [];
  return out;
}

function wire(root) {
  if (root.__coWired) return; root.__coWired = true;
  const chipAdd = f => {
    if (!takeChips(root, f)) return;
    S.msg = null; paint(root); root.querySelector(`[data-co-chipin="${f}"]`)?.focus();
  };
  root.addEventListener('input', e => {
    const t = e.target;
    if (t.dataset.co) S.draft[t.dataset.co] = t.value;
    else if (t.dataset.coCell) {
      const row = S.draft[t.dataset.coCell][Number(t.dataset.i)];
      if (row) {
        row[t.dataset.k] = t.value;
        // free text no longer matches a spec-sheet library id: drop the stale id
        if (t.dataset.k === 'product' && row.product_id) row.product_id = '';
      }
    }
    if (S.msg?.kind === 'ok') S.msg = null;
    showStatus(root);
  });
  root.addEventListener('keydown', e => {
    const f = e.target.dataset && e.target.dataset.coChipin;
    if (f && e.key === 'Enter') { e.preventDefault(); chipAdd(f); }
  });
  root.addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b || !S) return;
    if (b.dataset.coAdd) { S.draft[b.dataset.coAdd].push({}); S.msg = null; paint(root);
      [...root.querySelectorAll(`[data-co-row="${b.dataset.coAdd}"]`)].pop()?.querySelector('input')?.focus(); }
    else if (b.dataset.coDel) { S.draft[b.dataset.coDel].splice(Number(b.dataset.i), 1); S.msg = null; paint(root); }
    else if (b.dataset.coChipdel) { S.draft[b.dataset.coChipdel].splice(Number(b.dataset.i), 1); S.msg = null; paint(root); }
    else if (b.dataset.coChipadd) chipAdd(b.dataset.coChipadd);
    else if (b.hasAttribute('data-co-save')) save(root);
  });
}

/** Called after the view's HTML is in the page. Safe to call on every render. */
export async function hydrateCompany(scope = document) {
  const root = scope.querySelector && scope.querySelector('[data-co-root]');
  if (!root) return;
  S = null;
  const res = await api.loadCompany();
  if (res.demo) S = { record: null, draft: toDraft(null), saving: false, msg: null, demo: true };
  else if (!res.ok) {
    root.innerHTML = couldNotLoad('your company details', { icon: 'storefront', from: res });
    return;
  } else S = { record: res.record, draft: toDraft(res.record), saving: false, msg: null, demo: false };
  wire(root);
  paint(root);
}

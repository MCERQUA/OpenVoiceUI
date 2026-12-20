/* ==========================================================================
   create.js — the ONE "add one" form behind every Add / New button in the Hub.

   A button carries data-create="<kind>" (ui.js btn({create:'contact'})). One document-level listener opens a
   sheet (a full-height sheet on a phone, a centred card on a desk — same .spop shell as the post pop-up), the
   person fills a few plain fields, and the sheet POSTs ONE record through api.createRecord() to the generic
   /api/biz/v1/<collection> route. On success the person lands on the list that holds the new row, which
   re-reads from the server, and that row is highlighted. Nothing is kept in the browser: the server is the
   database; the sheet only lives while it is open.

   Honest by construction: a kind with no backing collection is not saved as a record. Payment links, support tickets
   and a new service have no create route in the common backend, so their sheets are a REQUEST (special:'ask'): it goes
   to this business's own assistant through the existing POST /api/biz/v1/hub-ask, and the sheet says so ("Send" not
   "Save"). A failed save keeps what was typed and says why.
   ========================================================================== */
import { esc, icon } from './ui.js';
import * as api from './api.js';

const BIZ = globalThis.JAMDASH_BIZ_API_BASE || '/api/biz/v1';

const CONTACT_TYPES = [['residential', 'Home owner'], ['commercial', 'Business'], ['gc', 'General contractor'],
  ['supplier', 'Supplier'], ['vendor', 'Vendor'], ['other', 'Other']];

/* kind -> { title, collection, goto (the list that shows the new row), fields[], fixed{}, make(values)->data }
   field: { name, label, type: text|tel|email|number|money|date|time|select|textarea|ref, required, options, ref } */
export const FORMS = {
  customer: {
    title: 'Add a customer', collection: 'contact', goto: '#/customers/contacts', titleField: 'name',
    fields: [
      { name: 'name', label: 'Name', type: 'text', required: true, autocomplete: 'off' },
      { name: 'phone', label: 'Phone', type: 'tel' },
      { name: 'email', label: 'Email', type: 'email' },
      { name: 'address', label: 'Address', type: 'text' },
      { name: 'type', label: 'Kind of customer', type: 'select', options: CONTACT_TYPES.filter(o => o[0] !== 'vendor' && o[0] !== 'supplier'), value: 'residential' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  vendor: {
    title: 'Add a vendor', collection: 'contact', goto: '#/finances/vendors', titleField: 'name',
    fixed: { type: 'vendor' },
    fields: [
      { name: 'name', label: 'Vendor name', type: 'text', required: true, autocomplete: 'off' },
      { name: 'phone', label: 'Phone', type: 'tel' },
      { name: 'email', label: 'Email', type: 'email' },
      { name: 'address', label: 'Address', type: 'text' },
      { name: 'notes', label: 'What you buy from them', type: 'textarea' }
    ]
  },
  product: {
    title: 'Add a product', collection: 'product', goto: '#/inventory/products', titleField: 'name',
    fixed: { active: true },
    fields: [
      { name: 'name', label: 'Product name', type: 'text', required: true, autocomplete: 'off' },
      { name: 'sku', label: 'SKU or code', type: 'text' },
      { name: 'category', label: 'Category', type: 'text' },
      { name: 'unit', label: 'Sold by (each, box, sq ft)', type: 'text' },
      { name: 'unit_cost', label: 'Cost per unit ($)', type: 'money' },
      { name: 'supplier', label: 'Where you buy it', type: 'text' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  quote: {
    title: 'New quote', collection: 'estimate', goto: '#/quotes', titleField: 'title',
    fixed: { status: 'draft' },
    fields: [
      { name: 'title', label: 'What is the quote for', type: 'text', required: true, autocomplete: 'off' },
      { name: 'contact_id', label: 'Customer', type: 'ref', ref: 'contact' },
      { name: 'total', label: 'Total ($), if you know it', type: 'money' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  appointment: {
    title: 'New appointment', collection: 'event', goto: '#/schedule', titleField: 'title',
    fixed: { type: 'meeting' },
    fields: [
      { name: 'title', label: 'What is it', type: 'text', required: true, autocomplete: 'off' },
      { name: 'date', label: 'Day', type: 'date', required: true },
      { name: 'time', label: 'Time', type: 'time' },
      { name: 'type', label: 'Kind', type: 'select', value: 'meeting',
        options: [['estimate', 'Estimate visit'], ['install', 'Job'], ['inspection', 'Inspection'], ['follow_up', 'Follow-up'], ['meeting', 'Meeting'], ['other', 'Other']] },
      { name: 'contact_id', label: 'Customer', type: 'ref', ref: 'contact' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  job: {
    title: 'Add a job', collection: 'job', goto: '#/customers/jobs', titleField: 'title',
    fixed: { status: 'lead' },
    fields: [
      { name: 'title', label: 'Job name', type: 'text', required: true, autocomplete: 'off' },
      { name: 'contact_id', label: 'Customer', type: 'ref', ref: 'contact' },
      { name: 'address', label: 'Job address', type: 'text' },
      { name: 'service_type', label: 'Kind of work', type: 'text' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  invoice: {
    title: 'New invoice', collection: 'invoice', goto: '#/payments/invoices', titleField: 'number',
    fixed: { status: 'draft' },
    fields: [
      { name: 'number', label: 'Invoice number', type: 'text', required: true, autocomplete: 'off' },
      { name: 'contact_id', label: 'Bill to', type: 'ref', ref: 'contact' },
      { name: 'amount', label: 'Amount ($)', type: 'money', required: true },
      { name: 'due_on', label: 'Due', type: 'date' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  payment: {
    title: 'Record a payment', collection: 'payment', goto: '#/payments', titleField: 'reference',
    say: d => `payment of $${Number(d.amount).toFixed(2)}`, highlight: d => `$${Math.round(Number(d.amount)).toLocaleString('en-CA')}`,
    fields: [
      { name: 'amount', label: 'Amount received ($)', type: 'money', required: true },
      { name: 'paid_at', label: 'Day received', type: 'date', required: true, today: true },
      { name: 'method', label: 'How they paid', type: 'select', value: 'check',
        options: [['cash', 'Cash'], ['check', 'Check'], ['card', 'Card'], ['ach', 'Bank transfer'], ['financing', 'Financing'], ['other', 'Other']] },
      { name: 'reference', label: 'Check number or reference', type: 'text' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  person: {
    title: 'Add a team member', collection: 'person', goto: '#/team', titleField: 'name',
    fixed: { active: true },
    fields: [
      { name: 'name', label: 'Name', type: 'text', required: true, autocomplete: 'off' },
      { name: 'role', label: 'Role', type: 'text' },
      { name: 'phone', label: 'Phone', type: 'tel' },
      { name: 'email', label: 'Email', type: 'email' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  lead: {
    title: 'Add a lead', collection: 'lead', goto: '#/customers/leads', titleField: 'name',
    fixed: { status: 'new', lead_source: 'added by hand' },
    fields: [
      { name: 'name', label: 'Name', type: 'text', required: true, autocomplete: 'off' },
      { name: 'phone', label: 'Phone', type: 'tel' },
      { name: 'email', label: 'Email', type: 'email' },
      { name: 'service', label: 'What they want done', type: 'text' },
      { name: 'address', label: 'Address', type: 'text' },
      { name: 'description', label: 'What they said', type: 'textarea' }
    ]
  },
  expense: {
    title: 'Add an expense', collection: 'cost_entry', goto: '#/finances/expenses', titleField: 'description',
    say: d => `expense of $${Number(d.amount).toFixed(2)}`,
    fields: [
      { name: 'amount', label: 'Amount ($)', type: 'money', required: true },
      { name: 'kind', label: 'What kind', type: 'select', value: 'material',
        options: [['material', 'Materials'], ['labor', 'Labour'], ['fuel', 'Fuel'], ['equipment', 'Equipment'], ['sub', 'Subcontractor'], ['other', 'Other']] },
      { name: 'date', label: 'Day', type: 'date', required: true, today: true },
      { name: 'vendor', label: 'Paid to', type: 'text' },
      { name: 'description', label: 'What it was for', type: 'text' },
      { name: 'notes', label: 'Notes', type: 'textarea' }
    ]
  },
  content: { title: 'Add something', special: 'content', goto: '#/content' },
  /* Social: the composer lives in the shared post component; this opens Calendar & Queue with its New post box open */
  newpost: { title: 'New post', special: 'newpost', goto: '#/social/calendar' },
  /* requests to the business's own assistant (no record collection exists for these) */
  service: {
    title: 'Add a service', special: 'ask', view: 'account.services', submit: 'Send',
    intro: 'Tell your assistant what you want to offer. It builds the page for it and tells you when it is ready.',
    done: 'Sent. Your assistant will add it and build its page.',
    fields: [
      { name: 'service', label: 'What service do you want to add', type: 'text', required: true, autocomplete: 'off' },
      { name: 'notes', label: 'Anything we should know', type: 'textarea' }
    ],
    text: d => `Please add a new service to my business: ${d.service}.${d.notes ? ` Notes: ${d.notes}` : ''} Build its page too and tell me when it is ready.`
  },
  paylink: {
    title: 'Ask for a payment link', special: 'ask', view: 'payments.links', submit: 'Send',
    intro: 'Payment links are set up for you by your assistant once your payment processor is connected. Tell it what the link is for.',
    done: 'Sent. Your assistant will set up the link and tell you when it is ready.',
    fields: [
      { name: 'what', label: 'What is the link for', type: 'text', required: true, autocomplete: 'off' },
      { name: 'amount', label: 'Amount ($), if it is a fixed price', type: 'money' }
    ],
    text: d => `Please set up a payment link for my business: ${d.what}.${d.amount !== undefined ? ` Amount: $${Number(d.amount).toFixed(2)}.` : ''}`
  },
  article: {
    title: 'Ask for an article', special: 'ask', view: 'content.articles', submit: 'Send',
    intro: 'Tell your assistant what the article should be about. It writes it, asks you for your own stories and photos, and shows it here when it is ready for you to read.',
    done: 'Sent. Your assistant will write it and show it here.',
    fields: [
      { name: 'topic', label: 'What should the article be about', type: 'text', required: true, autocomplete: 'off' },
      { name: 'notes', label: 'Anything only you would know (a job, a story)', type: 'textarea' }
    ],
    text: d => `Please write a new article for my website about: ${d.topic}.${d.notes ? ` Things I want in it: ${d.notes}` : ''} Show it to me to read before it goes live.`
  },
  webpage: {
    title: 'Ask for a page', special: 'ask', view: 'website.pages', submit: 'Send',
    intro: 'Tell your assistant what page you want on your website. It builds it and tells you when it is ready.',
    done: 'Sent. Your assistant will build the page and tell you when it is ready.',
    fields: [
      { name: 'page', label: 'What should the page be about', type: 'text', required: true, autocomplete: 'off' },
      { name: 'notes', label: 'Anything we should know', type: 'textarea' }
    ],
    text: d => `Please add a new page to my website: ${d.page}.${d.notes ? ` Notes: ${d.notes}` : ''} Tell me when it is ready.`
  },
  adrequest: {
    title: 'Ask for a change to your ads', special: 'ask', view: 'ads.requests', submit: 'Send',
    intro: 'Tell your ads manager what you want changed or tried. Each request shows here with where it stands.',
    done: 'Sent. It will show in your requests.',
    fields: [
      { name: 'what', label: 'What do you want', type: 'textarea', required: true }
    ],
    text: d => `Ads request from my Hub: ${d.what}`
  },
  report: {
    title: 'Ask for a report', special: 'ask', view: 'found.reports', submit: 'Send',
    intro: 'Tell your assistant which report you want. It builds it and shows it here.',
    done: 'Sent. Your assistant will build it and show it here.',
    fields: [
      { name: 'what', label: 'Which report, or what do you want to know', type: 'textarea', required: true }
    ],
    text: d => `Please make me a report: ${d.what}`
  },
  location: {
    title: 'Add a location', special: 'ask', view: 'account.locations', submit: 'Send',
    intro: 'Tell your assistant about the new place. It adds it to your business profile.',
    done: 'Sent. Your assistant will add the location.',
    fields: [
      { name: 'where', label: 'Address or name of the location', type: 'text', required: true, autocomplete: 'off' },
      { name: 'notes', label: 'Anything we should know (hours, phone)', type: 'textarea' }
    ],
    text: d => `Please add a new location to my business profile: ${d.where}.${d.notes ? ` Notes: ${d.notes}` : ''}`
  },
  ticket: {
    title: 'Ask for help', special: 'ask', view: 'support.tickets', submit: 'Send',
    intro: 'Tell your team what you need. It reaches your assistant, who opens the request for you.',
    done: 'Sent. Your team has your request.',
    fields: [
      { name: 'what', label: 'What do you need help with', type: 'textarea', required: true }
    ],
    text: d => `Please open a support request for me: ${d.what}`
  }
};

const todayIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };

function fieldHtml(f, id) {
  const req = f.required ? ' required aria-required="true"' : '';
  const lab = `<label class="cform__label" for="${id}">${esc(f.label)}${f.required ? '' : ' <span class="cform__opt">optional</span>'}</label>`;
  let ctl;
  if (f.type === 'select') {
    ctl = `<select id="${id}" name="${esc(f.name)}" class="cform__ctl">${f.options.map(([v, l]) =>
      `<option value="${esc(v)}"${v === f.value ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  } else if (f.type === 'ref') {
    ctl = `<select id="${id}" name="${esc(f.name)}" class="cform__ctl" data-cform-ref="${esc(f.ref)}"><option value="">Loading…</option></select>`;
  } else if (f.type === 'textarea') {
    ctl = `<textarea id="${id}" name="${esc(f.name)}" class="cform__ctl" rows="3"${req}></textarea>`;
  } else {
    const t = f.type === 'money' ? 'text' : f.type;
    const extra = f.type === 'money' ? ' inputmode="decimal" placeholder="0.00"' : '';
    const val = f.today ? ` value="${todayIso()}"` : '';
    ctl = `<input id="${id}" name="${esc(f.name)}" class="cform__ctl" type="${esc(t)}"${extra}${val}${req}${f.autocomplete ? ` autocomplete="${esc(f.autocomplete)}"` : ''}>`;
  }
  return `<div class="cform__row">${lab}${ctl}</div>`;
}

function sheetHtml(kind, form) {
  const body = form.special === 'content'
    ? `<p class="spop__hint">Pick a photo or video from this device. It is saved to your business straight away and shows in your Content feed.</p>
       <div class="cform__row"><label class="cform__label" for="cf-file">Photo or video</label>
       <input id="cf-file" name="file" class="cform__ctl" type="file" accept="image/*,video/mp4,video/quicktime,video/webm" required></div>
       <p class="spop__hint">To write a post instead, <a href="#/social/calendar" data-spop-close>open the post planner</a> and tap New post.</p>`
    : (form.intro ? `<p class="spop__hint">${esc(form.intro)}</p>` : '') + form.fields.map((f, i) => fieldHtml(f, `cf-${i}`)).join('');
  return `<div class="spop__panel cform" role="dialog" aria-modal="true" aria-labelledby="cform-title" tabindex="-1">
    <div class="spop__head">
      <h2 id="cform-title" class="spop__title">${esc(form.title)}</h2>
      <button type="button" class="spop__close" data-cform-close aria-label="Close">&times;</button>
    </div>
    <form class="cform__form" novalidate data-cform-kind="${esc(kind)}">
      ${body}
      <p class="cform__err" role="alert" hidden></p>
      <div class="cform__foot">
        <button type="button" class="btn btn--ghost" data-cform-close>Cancel</button>
        <button type="submit" class="btn btn--primary">${form.special === 'content' ? 'Add it' : (form.submit || 'Save')}</button>
      </div>
    </form>
  </div>`;
}

/** Fill every customer / job picker from the server (the business's own contacts; never a tenant parameter). */
async function fillRefs(host) {
  for (const sel of host.querySelectorAll('select[data-cform-ref]')) {
    const ref = sel.getAttribute('data-cform-ref');
    try {
      const res = await fetch(`${BIZ}/${encodeURIComponent(ref)}?limit=200&sort=name`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      const j = res.ok ? await res.json() : null;
      const recs = (j && Array.isArray(j.records)) ? j.records : [];
      const opts = recs.map(r => ({ id: r.id, name: (r.data && (r.data.name || r.data.title || r.data.company_name)) || r.id }))
        .sort((a, b) => String(a.name).localeCompare(String(b.name)));
      sel.innerHTML = `<option value="">${opts.length ? 'Not chosen' : 'None on file yet'}</option>` +
        opts.map(o => `<option value="${esc(o.id)}">${esc(o.name)}</option>`).join('');
    } catch (_) {
      sel.innerHTML = '<option value="">Not chosen</option>';
    }
  }
}

function readValues(form, formEl) {
  const data = { ...(form.fixed || {}) };
  for (const f of form.fields) {
    const el = formEl.elements[f.name];
    if (!el) continue;
    let v = String(el.value || '').trim();
    if (v === '') {
      if (f.required) return { error: `${f.label} is needed.`, focus: el };
      continue;
    }
    if (f.type === 'money') {
      const n = Number(v.replace(/[$,\s]/g, ''));
      if (!Number.isFinite(n) || n < 0) return { error: `${f.label}: type a number, like 125.50.`, focus: el };
      v = Math.round(n * 100) / 100;
    } else if (f.type === 'number') {
      v = Number(v);
    } else if (f.name === 'paid_at') {
      v = new Date(`${v}T12:00:00`).toISOString();
    }
    data[f.name] = v;
  }
  return { data };
}

let toastTimer = null;
export function toast(text, kind = 'ok', doc = globalThis.document) {
  if (!doc) return;
  let t = doc.querySelector('[data-cform-toast]');
  if (!t) {
    t = doc.createElement('div');
    t.setAttribute('data-cform-toast', '1');
    t.setAttribute('role', 'status');
    doc.body.appendChild(t);
  }
  t.className = `cform__toast cform__toast--${kind}`;
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 5000);
}

/** After a save: go to the list that holds the new row (re-reading from the server) and mark the row. */
function showNewRow(form, title, doc = globalThis.document, win = globalThis) {
  const same = win.location.hash === form.goto;
  if (same) win.dispatchEvent(new win.HashChangeEvent('hashchange'));
  else win.location.hash = form.goto;
  if (!title) return;
  let tries = 0;
  const look = () => {
    const rows = [...doc.querySelectorAll('main tr, main .row, main .mediacard, main .jbs-post')];
    const hit = rows.find(r => (r.textContent || '').includes(title));
    if (hit) {
      hit.classList.add('is-new');
      if (hit.scrollIntoView) hit.scrollIntoView({ block: 'center', behavior: 'smooth' });
      return;
    }
    if (++tries < 12) setTimeout(look, 250);
  };
  setTimeout(look, 300);
}

/** "New post": go to Calendar & Queue and, once the shared post component has mounted, open its own New post box
    (its openCompose). The post is written and saved by that component, on the server. */
export function openNewPost(doc = globalThis.document, win = globalThis) {
  win.__jdOpenCompose = true;
  if (win.location.hash === '#/social/calendar') win.dispatchEvent(new win.HashChangeEvent('hashchange'));
  else win.location.hash = '#/social/calendar';
  return true;
}

/** After the shared component mounts: open its New post box if a "New post" button asked for it. Returns true if opened. */
export function applyPendingCompose(root, win = globalThis) {
  if (!win.__jdOpenCompose) return false;
  const node = root && root.querySelector ? root.querySelector('[data-jb-soc]') : null;
  // A node that still needs to mount may satisfy the request on this calendar.
  // An absent component or a different route must never open it later.
  if (!node || (win.location && win.location.hash !== '#/social/calendar')) {
    win.__jdOpenCompose = false;
    return false;
  }
  const ctl = node.__jbSoc;
  if (!ctl || typeof ctl.openCompose !== 'function') return false;
  win.__jdOpenCompose = false;
  ctl.openCompose('');
  return true;
}

const NEWPOST = { kind: 'newpost', label: 'New post', icon: 'edit_square' };
/* Every page that should offer an add / make action but whose own view does not draw one. One table, so the audit
   (scripts/playwright-audit-add-actions.py) and the page agree. kind -> FORMS entry; label = the button words. */
export const ROUTE_ADDS = {
  'customers/leads': [{ kind: 'lead', label: 'Add a lead', icon: 'person_add' }],
  'customers/pipeline': [{ kind: 'lead', label: 'Add a lead', icon: 'person_add' }],
  'finances': [{ kind: 'expense', label: 'Add an expense', icon: 'add' }],
  'finances/invoices': [{ kind: 'invoice', label: 'New invoice', icon: 'receipt_long' }],
  'finances/expenses': [{ kind: 'expense', label: 'Add an expense', icon: 'add' }],
  'schedule/appointments': [{ kind: 'appointment', label: 'New appointment', icon: 'add' }],
  'content/calendar': [NEWPOST, { kind: 'content', label: 'Add something', icon: 'add' }],
  'content/approvals': [NEWPOST],
  'content/social': [NEWPOST],
  'content/articles': [{ kind: 'article', label: 'Ask for an article', icon: 'article' }],
  'content/media': [{ kind: 'content', label: 'Add something', icon: 'add' }],
  'website/pages': [{ kind: 'webpage', label: 'Ask for a page', icon: 'add' }],
  'website/blog': [{ kind: 'article', label: 'Ask for an article', icon: 'article' }],
  'ads/requests': [{ kind: 'adrequest', label: 'Ask for a change', icon: 'add' }],
  'found/reports': [{ kind: 'report', label: 'Ask for a report', icon: 'add' }],
  'account/locations': [{ kind: 'location', label: 'Add a location', icon: 'add_location' }]
};

/** After a view draws: give the page any add / make button from ROUTE_ADDS that its own view did not draw. */
export function ensureAddActions(root, route, doc = globalThis.document) {
  const adds = ROUTE_ADDS[route];
  if (!adds || !root || !root.querySelector) return 0;
  const head = root.querySelector('.page__head');
  if (!head) return 0;
  let box = head.querySelector('.page__actions');
  let n = 0;
  for (const a of adds) {
    if (root.querySelector(`[data-create="${a.kind}"]`)) continue;
    if (!box) { box = doc.createElement('div'); box.className = 'page__actions'; head.appendChild(box); }
    const b = doc.createElement('button');
    b.type = 'button';
    b.className = `btn btn--${box.querySelector('.btn--primary') ? 'ghost' : 'primary'}`;
    b.setAttribute('data-create', a.kind);
    b.setAttribute('data-added-by', 'route');
    b.innerHTML = `${icon(a.icon)}${esc(a.label)}`;
    box.appendChild(b);
    n++;
  }
  return n;
}

export function closeCreate(doc = globalThis.document) {
  const n = doc && doc.querySelector ? doc.querySelector('[data-cform]') : null;
  if (n && n.parentNode) n.parentNode.removeChild(n);
}

export function openCreate(kind, doc = globalThis.document, win = globalThis) {
  const form = FORMS[kind];
  if (!form || !doc) return false;
  if (form.special === 'newpost') return openNewPost(doc, win);
  closeCreate(doc);
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-cform', kind);
  host.innerHTML = sheetHtml(kind, form);
  const formEl = host.querySelector('form');
  const errEl = host.querySelector('.cform__err');
  const submit = host.querySelector('button[type=submit]');
  const fail = (msg, focus) => { errEl.textContent = msg; errEl.hidden = false; if (focus && focus.focus) focus.focus(); };

  host.addEventListener('click', e => {
    if (e.target === host || (e.target.closest && e.target.closest('[data-cform-close],[data-spop-close]'))) closeCreate(doc);
  });
  host.addEventListener('keydown', e => { if (e.key === 'Escape') closeCreate(doc); });
  formEl.addEventListener('submit', async e => {
    e.preventDefault();
    errEl.hidden = true;
    if (submit.disabled) return;
    if (form.special === 'content') {
      const file = formEl.elements.file && formEl.elements.file.files[0];
      if (!file) return fail('Choose a photo or video first.', formEl.elements.file);
      submit.disabled = true; submit.textContent = 'Adding…';
      const r = await api.uploadMedia(file);
      if (!r.ok) { submit.disabled = false; submit.textContent = 'Add it'; return fail(r.error); }
      closeCreate(doc);
      toast('Added. It is in your Content feed.');
      showNewRow(form, file.name.replace(/\.[^.]+$/, ''), doc, win);
      return;
    }
    const got = readValues(form, formEl);
    if (got.error) return fail(got.error, got.focus);
    if (form.special === 'ask') {
      submit.disabled = true; submit.textContent = 'Sending…';
      const a = await api.sendHubAsk(form.text(got.data), form.view);
      if (!a.ok) { submit.disabled = false; submit.textContent = form.submit || 'Send'; return fail(`Not sent: ${a.error}`); }
      closeCreate(doc);
      toast(a.delivered !== true && a.message ? a.message : form.done);
      return;
    }
    submit.disabled = true; submit.textContent = 'Saving…';
    const r = await api.createRecord(form.collection, got.data);
    if (!r.ok) { submit.disabled = false; submit.textContent = 'Save'; return fail(`Not saved: ${r.error}`); }
    const title = String(form.highlight ? form.highlight(got.data) : (got.data[form.titleField] || ''));
    const said = String(form.say ? form.say(got.data) : (got.data[form.titleField] || ''));
    closeCreate(doc);
    toast(said ? `Added ${said}.` : 'Added.');
    showNewRow(form, title, doc, win);
  });
  doc.body.appendChild(host);
  fillRefs(host);
  const first = host.querySelector('input,select,textarea');
  if (first && first.focus) first.focus();
  return true;
}

let wired = false;
/** One document-level listener: any [data-create="<kind>"] opens its sheet. */
export function wireCreate(doc = globalThis.document, win = globalThis) {
  if (wired || !doc) return;
  wired = true;
  doc.addEventListener('click', e => {
    const t = e.target.closest ? e.target.closest('[data-create]') : null;
    if (!t) return;
    e.preventDefault();
    openCreate(t.getAttribute('data-create'), doc, win);
  });
}

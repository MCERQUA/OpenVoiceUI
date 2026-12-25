/* QUOTES & ESTIMATES — tenant-scoped read view for GET /api/biz/v1/estimate + /api/biz/v1/line_item.
   Honesty contract:
     - Live mode NEVER reads fixture data and NEVER shows sample rows.
     - Empty tenant (0 estimates) renders an honest empty state ("No quotes or estimates yet").
     - Server/parse errors render an honest error state via liveBody(), never fallback rows.
     - Fixture mode renders data/quotes.json (test_data: true) with an explicit "Sample data" banner.
     - Pure in-DOM filtering/search; zero browser storage; brand-blue token palette only. */

import { pageHead, tiles, block, table, rows, pill, filterbar, empty, demobar, note,
         liveBody, openText, esc, icon } from '../ui.js';
import { usd, quoteActions, checkAmounts } from '../money.js';

function quoteStatusPill(status, label) {
  const s = String(status || '').toLowerCase();
  const text = label || (s ? s.charAt(0).toUpperCase() + s.slice(1) : 'Status not recorded');
  if (s === 'accepted') return pill(text, 'ok');
  if (s === 'sent' || s === 'issued') return pill(text, 'info');
  if (s === 'declined' || s === 'expired') return pill(text, 'bad');
  if (s === 'draft') return pill(text, 'warn');
  return pill(text, 'neutral');
}

function statusBucket(status) {
  const s = String(status || '').toLowerCase();
  if (s === 'issued' || s === 'sent') return 'sent';
  if (s === 'accepted') return 'accepted';
  if (s === 'declined') return 'declined';
  if (s === 'expired') return 'expired';
  if (s === 'draft') return 'draft';
  return 'other';
}

function sampleBanner(api, data) {
  if (api && api.isLive) return '';
  if (!data || data.test_data !== true) return '';
  return `<div data-sample-banner="true">${demobar('Sample data — preview quotes only. Live business hubs show only your own recorded estimates.')}</div>`;
}

const amount = n => (n === null || n === undefined ? '—'
  : n > 0 && n < 0.01 ? 'less than 0.01' : n.toLocaleString('en-US', { maximumFractionDigits: 2 }));

/* What a takeoff measured, one row per surface, with no money in it. On a phone each surface is a small card
   (app.css .quote-areas); the roles keep it a table for a screen reader there too. */
function areasTable(areas) {
  const recorded = areas.some(a => a.recorded_sqft !== null);      // an area that does not say what is taken off is never called net
  const cell = (label, value, num = true) => `<td role="cell" class="${num ? 'num' : ''}" data-label="${label}">${esc(value)}</td>`;
  return `<div class="tablewrap quote-areas"><table role="table">
    <thead role="rowgroup"><tr role="row">
      <th role="columnheader">Surface</th><th role="columnheader">Material</th><th role="columnheader" class="num">Thickness</th>
      <th role="columnheader" class="num">Net sq ft</th>${recorded ? '<th role="columnheader" class="num">Area as recorded, sq ft</th>' : ''}<th role="columnheader" class="num">Board feet</th>
    </tr></thead>
    <tbody role="rowgroup">${areas.map(a => `<tr role="row">
      <td role="cell" class="cell-strong">${esc(a.name || 'Unnamed surface')}</td>
      ${cell('Material', a.material || '—', false)}
      ${cell('Thickness', a.thickness_in === null ? '—' : `${amount(a.thickness_in)} in`)}
      ${cell('Net sq ft', amount(a.net_sqft))}
      ${recorded ? cell('Area as recorded, sq ft', amount(a.recorded_sqft)) : ''}
      ${cell('Board feet', amount(a.board_feet))}
    </tr>`).join('')}</tbody>
  </table></div>`;
}

/* An estimate without line items that carries measured surfaces. "Not priced yet" is said only when that is known:
   it is a draft, no amount is recorded in any form, and every line item was loaded. */
function quantitiesBlock(q, data) {
  const areas = Array.isArray(q.areas) ? q.areas : [];
  const unread = q.areas_unread || 0;
  if (!areas.length && !unread) return { html: '', unpriced: false };
  const unpriced = q.status === 'draft' && q.amount_recorded === false && !data.line_items_truncated;
  const missing = !unread ? ''
    : !areas.length ? 'The measured surfaces on this estimate could not be read.'
    : unread === 1 ? '1 more surface could not be read and is not in this list.'
    : `${unread} more surfaces could not be read and are not in this list.`;
  const html = `<div data-quote-areas>${block({
    title: unpriced ? 'Quantities, not priced yet' : 'Quantities',
    icon: 'square_foot',
    flush: true,
    body: `${missing ? note(missing, 'warn') : ''}${areas.length ? areasTable(areas) : ''}`
  })}</div>`;
  return { html, unpriced };
}

function truncationNotice(data) {
  if (!data || typeof data !== 'object') return '';
  const parts = [];
  if (data.estimates_truncated) {
    const loaded = Number.isFinite(data.estimates_loaded)
      ? data.estimates_loaded
      : (Array.isArray(data.quotes) ? data.quotes.length : 0);
    const ofTotal = Number.isFinite(data.estimates_total) ? ` of ${data.estimates_total}` : '';
    parts.push(`Showing first ${loaded}${ofTotal} quotes`);
  }
  if (data.line_items_truncated) {
    const loaded = Number.isFinite(data.line_items_loaded) ? data.line_items_loaded : 500;
    const ofTotal = Number.isFinite(data.line_items_total) ? ` of ${data.line_items_total}` : '';
    parts.push(`Showing first ${loaded}${ofTotal} estimate line items — some quotes may have additional line items not loaded yet`);
  }
  if (!parts.length) return '';
  return `<div data-quotes-truncated="true">${note(`${parts.join('. ')}.`, 'warn')}</div>`;
}

function emptyQuotesState() {
  return empty({
    icon: 'request_quote',
    title: 'No quotes or estimates yet',
    note: 'Quotes and estimates you or your agent create will appear here with line items, totals, and status.'
  });
}

function quotesErrorOrEmpty(res) {
  if (!res || !res.ok) {
    if (res && (res.kind === 'not_connected' || res.status === 404)) {
      return emptyQuotesState();
    }
    return liveBody(res, () => '', { what: 'your quotes and estimates', icon: 'request_quote' });
  }
  return '';
}

export async function index({ api }) {
  const res = await api.get('estimates.list');
  const head = pageHead({
    eyebrow: 'Quotes & estimates',
    title: 'Quotes & estimates',
    sub: 'Every estimate you have drafted, sent, or won — open any quote to review its line items.',
    actions: [
      { label: 'New quote', kind: 'primary', icon: 'add', create: 'quote' },
      { label: 'Jobs & quotes', icon: 'construction', href: '#/customers/jobs' },
      { label: 'Customers', icon: 'groups', href: '#/customers' }
    ]
  });

  if (!res || !res.ok) {
    return `${head}<div data-quotes-view="list">${block({ body: quotesErrorOrEmpty(res) })}</div>`;
  }

  const d = res.data || {};
  const quotes = Array.isArray(d.quotes) ? d.quotes : [];
  const counts = d.counts || {};
  const banner = sampleBanner(api, d);

  if (!quotes.length) {
    return `${head}
    ${banner}
    <div data-quotes-view="list" data-quotes-empty="true">
      ${tiles([
        api.unknownMetric('Open quotes', { note: 'No quotes or estimates yet' }, { icon: 'request_quote' }),
        api.unknownMetric('Accepted value', { note: 'No accepted quotes yet' }, { icon: 'check_circle' }),
        api.unknownMetric('Drafts', { note: 'No drafts on file yet' }, { icon: 'edit_note' }),
        api.unknownMetric('Total quotes', { note: 'No quotes or estimates yet' }, { icon: 'description' })
      ])}
      ${block({ title: 'All quotes & estimates', icon: 'request_quote', body: emptyQuotesState() })}
    </div>`;
  }

  const openCount = Number.isFinite(counts.open)
    ? counts.open
    : quotes.filter(q => q.is_open).length;
  const draftCount = Number.isFinite(counts.draft)
    ? counts.draft
    : quotes.filter(q => statusBucket(q.status) === 'draft').length;
  const sentCount = quotes.filter(q => statusBucket(q.status) === 'sent').length;
  const acceptedCount = Number.isFinite(counts.accepted)
    ? counts.accepted
    : quotes.filter(q => statusBucket(q.status) === 'accepted').length;
  const declinedCount = quotes.filter(q => statusBucket(q.status) === 'declined').length;
  const expiredCount = quotes.filter(q => statusBucket(q.status) === 'expired').length;

  const tileList = [
    quotes.some(q => q.is_open && q.amount_bad)
      ? api.unknownMetric('Open quotes', { note: `${openCount} sent or issued. ${checkAmounts(quotes.filter(q => q.is_open && q.amount_bad).length)}` }, { icon: 'request_quote' })
    : openCount > 0 || d.open_value !== null
      ? api.metric({
          value: d.open_value !== null && d.open_value !== undefined ? d.open_value : openCount,
          display: d.open_value !== null && d.open_value !== undefined ? usd(d.open_value) : String(openCount),
          state: 'ok',
          icon: 'request_quote',
          label: 'Open quotes',
          note: `${openCount} quote${openCount === 1 ? '' : 's'} sent or issued${expiredCount ? ` · ${expiredCount} expired, follow up` : ''}`
        })
      : api.unknownMetric('Open quotes', { note: expiredCount ? `No open quotes. ${expiredCount} expired, follow up` : 'No open quotes right now' }, { icon: 'request_quote' }),
    quotes.some(q => q.status === 'accepted' && q.amount_bad)
      ? api.unknownMetric('Accepted value', { note: checkAmounts(quotes.filter(q => q.status === 'accepted' && q.amount_bad).length) }, { icon: 'check_circle' })
    : acceptedCount > 0 && d.accepted_value !== null && d.accepted_value !== undefined
      ? api.metric({
          value: d.accepted_value,
          display: usd(d.accepted_value),
          state: 'ok',
          icon: 'check_circle',
          label: 'Accepted value',
          note: `${acceptedCount} accepted quote${acceptedCount === 1 ? '' : 's'}`
        })
      : api.unknownMetric('Accepted value', { note: acceptedCount > 0 ? `${acceptedCount} accepted (total not recorded)` : 'No accepted quotes yet' }, { icon: 'check_circle' }),
    api.metric({
      value: draftCount,
      display: String(draftCount),
      state: draftCount > 0 ? 'warn' : 'ok',
      icon: 'edit_note',
      label: 'Drafts',
      note: draftCount > 0 ? 'Waiting to be sent' : 'No unsent drafts'
    }),
    api.metric({
      value: quotes.length,
      display: String(quotes.length),
      state: 'ok',
      icon: 'description',
      label: d.estimates_truncated ? 'Quotes shown' : 'Total quotes',
      note: `${acceptedCount} accepted · ${declinedCount} declined`
    })
  ];

  const filterItems = [
    { label: 'All', val: 'all', count: quotes.length },
    { label: 'Sent', val: 'sent', count: sentCount },
    { label: 'Draft', val: 'draft', count: draftCount },
    { label: 'Accepted', val: 'accepted', count: acceptedCount },
    { label: 'Declined', val: 'declined', count: declinedCount },
    { label: 'Expired', val: 'expired', count: expiredCount }
  ];

  const rowsHtml = quotes.map(q => {
    const bucket = statusBucket(q.status);
    const href = `#/quotes/${encodeURIComponent(q.id)}`;
    const lineCount = Array.isArray(q.line_items) ? q.line_items.length : 0;
    const searchBlob = `${q.number || ''} ${q.title || ''} ${q.customer || ''} ${q.status_label || q.status || ''}`.toLowerCase();
    return `<tr data-quote-status="${esc(bucket)}" data-quote-search="${esc(searchBlob)}">
      <td class="cell-strong tc-what">
        <a class="quote-link" href="${esc(href)}">${esc(q.title || 'Untitled quote')}</a>
        ${q.number ? `<div class="cell-mute" style="font-size:12px;margin-top:2px">${esc(q.number)}</div>` : ''}
      </td>
      <td class="${q.customer && q.customer !== '—' ? 'tc-who' : 'tc-none'}">${esc(q.customer || '—')}</td>
      <td class="num cell-mute ${lineCount ? 'tc-meta' : 'tc-none'}" data-label="Line items">${lineCount ? `${lineCount} item${lineCount === 1 ? '' : 's'}` : '—'}</td>
      <td class="num cell-strong tc-money">${esc(q.amount_bad ? 'Check' : usd(q.total))}</td>
      <td class="tc-state">${quoteStatusPill(q.status, q.status_label)}</td>
      <td class="cell-mute tc-meta" data-label="${q.valid_until && q.valid_until !== '—' ? 'Valid until' : 'Updated'}">${esc(q.valid_until && q.valid_until !== '—' ? q.valid_until : (q.when || '—'))}</td>
      <td class="num tc-act"><a class="btn btn--ghost btn--sm quote-open-btn" href="${esc(href)}">View</a></td>
    </tr>`;
  }).join('');

  return `${head}
  ${banner}
  ${truncationNotice(d)}
  <div data-quotes-view="list">
    ${tiles(tileList)}
    <div class="content-toolbar">
      ${filterbar(filterItems, 0, { group: 'quotes' })}
      <label class="content-search">
        ${icon('search')}
        <input type="search" data-quotes-search placeholder="Search quotes or customers…" aria-label="Search quotes and estimates">
      </label>
    </div>
    ${block({
      title: 'All quotes & estimates',
      icon: 'request_quote',
      flush: true,
      body: `<div class="tablewrap"><table id="quotesTable" class="cards">
        <thead><tr>
          <th>Quote</th>
          <th>Customer</th>
          <th class="num">Line items</th>
          <th class="num">Total</th>
          <th>Status</th>
          <th>Valid until / Updated</th>
          <th class="num">Details</th>
        </tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table></div>`
    })}
  </div>`;
}

export async function detail({ api, page, params } = {}) {
  const targetId = String((params && params.id) || (page && page.quoteId) || '').trim();
  const res = await api.get('estimates.list');

  if (!res || !res.ok) {
    return `${pageHead({
      eyebrow: 'Quotes & estimates',
      title: 'Quote detail',
      actions: [{ label: 'All quotes', icon: 'arrow_back', href: '#/quotes' }]
    })}
    <div data-quotes-view="detail">${block({ body: quotesErrorOrEmpty(res) })}</div>`;
  }

  const d = res.data || {};
  const banner = sampleBanner(api, d);
  const quotes = Array.isArray(d.quotes) ? d.quotes : [];
  const q = quotes.find(item => String(item.id) === targetId);

  if (!q) {
    return `${pageHead({
      eyebrow: 'Quotes & estimates',
      title: 'Quote not found',
      sub: 'This quote could not be found in your current records.',
      actions: [{ label: 'All quotes', kind: 'primary', icon: 'arrow_back', href: '#/quotes' }]
    })}
    ${banner}
    <div data-quotes-view="detail" data-quote-missing="true">
      ${block({ body: empty({
        icon: 'request_quote',
        title: 'Quote not found',
        note: 'It may have been archived or belongs to a different record. Return to Quotes & estimates to see all active quotes.'
      }) })}
    </div>`;
  }

  const lineItems = Array.isArray(q.line_items) ? q.line_items : [];
  const subParts = [
    q.customer && q.customer !== '—' ? q.customer : null,
    q.number || null,
    q.status_label || null
  ].filter(Boolean);

  const summaryTiles = [
    q.total !== null && q.total !== undefined
      ? api.metric({ value: q.total, display: usd(q.total), state: 'ok', icon: 'payments', label: 'Total', note: q.frozen === true ? 'Issued (frozen)' : 'Quote total' })
      : api.unknownMetric('Total', { note: q.amount_bad ? checkAmounts(1) : 'Total not recorded' }, { icon: 'payments' }),
    q.subtotal !== null && q.subtotal !== undefined
      ? api.metric({ value: q.subtotal, display: usd(q.subtotal), state: 'ok', icon: 'calculate', label: 'Subtotal', note: `${lineItems.length} line item${lineItems.length === 1 ? '' : 's'}` })
      : api.unknownMetric('Subtotal', { note: 'Subtotal not recorded' }, { icon: 'calculate' }),
    q.tax !== null && q.tax !== undefined
      ? api.metric({ value: q.tax, display: usd(q.tax), state: 'ok', icon: 'receipt_long', label: 'Tax', note: 'Recorded tax' })
      : api.unknownMetric('Tax', { note: 'Tax not recorded' }, { icon: 'receipt_long' }),
    q.valid_until && q.valid_until !== '—'
      ? api.metric({ value: q.valid_until, display: q.valid_until, state: 'ok', icon: 'event', label: 'Valid until', note: q.when && q.when !== '—' ? `Updated ${q.when}` : 'Expiry date' })
      : api.unknownMetric('Valid until', { note: q.when && q.when !== '—' ? `Updated ${q.when}` : 'No expiry date set' }, { icon: 'event' })
  ];

  const lineItemsBody = lineItems.length
    ? `${table({
        cols: [
          { label: 'Description', key: 'description', strong: true },
          { label: 'Qty', num: true, get: r => (r.qty === null || r.qty === undefined ? '—' : `${r.qty}${r.unit ? ` ${r.unit}` : ''}`) },
          { label: 'Unit price', num: true, get: r => usd(r.rate) },
          { label: 'Amount', num: true, strong: true, get: r => usd(r.amount) }
        ],
        rows: lineItems
      })}
      <div class="quote-totals" data-quote-totals>
        <div class="quote-totals__row"><span>Subtotal</span><strong>${esc(usd(q.subtotal))}</strong></div>
        <div class="quote-totals__row"><span>Tax</span><strong>${esc(usd(q.tax))}</strong></div>
        <div class="quote-totals__row quote-totals__row--grand"><span>Total</span><strong>${esc(q.amount_bad ? 'Check' : usd(q.total))}</strong></div>
      </div>`
    : empty({
        icon: 'receipt_long',
        title: 'No line items recorded',
        note: 'Line items attached to this estimate will appear here.'
      });

  const quantities = lineItems.length ? { html: '', unpriced: false } : quantitiesBlock(q, d);

  const metaRows = [
    { icon: 'person', title: 'Customer', meta: q.customer || '—', side: quoteStatusPill(q.status, q.status_label) },
    ...(q.number ? [{ icon: 'tag', title: 'Quote version', meta: q.number }] : []),
    ...(q.sent_at ? [{ icon: 'send', title: 'Sent', meta: q.sent_at }] : []),
    ...(q.accepted_at ? [{ icon: 'check_circle', title: 'Accepted', meta: q.accepted_at }] : []),
    ...(q.valid_until && q.valid_until !== '—' ? [{ icon: 'event', title: 'Valid until', meta: q.valid_until }] : []),
    ...(q.when && q.when !== '—' ? [{ icon: 'schedule', title: 'Last updated', meta: q.when }] : [])
  ];

  const actions = api && api.isLive ? quoteActions(q) : '';

  return `${pageHead({
    eyebrow: 'Quotes & estimates',
    title: q.title || 'Quote detail',
    sub: subParts.join(' · ') || 'Estimate details and line items.',
    actions: [
      { label: 'All quotes', icon: 'arrow_back', href: '#/quotes' },
      { label: 'Jobs & quotes', icon: 'construction', href: '#/customers/jobs' }
    ]
  })}
  ${banner}
  ${truncationNotice(d)}
  <div data-quotes-view="detail" data-quote-id="${esc(q.id)}">
    ${actions ? block({ title: q.status === 'expired' ? 'Expired. Did you follow up?' : 'What happened with this quote?', icon: 'task_alt', body: actions }) : ''}
    ${tiles(summaryTiles)}
    ${quantities.html}
    ${!quantities.unpriced ? `<div data-quote-line-items>
      ${block({
        title: `Line items (${lineItems.length})`,
        icon: 'receipt_long',
        flush: lineItems.length > 0,
        body: lineItemsBody
      })}
    </div>` : ''}
    ${block({ title: 'Quote details', icon: 'info', flush: true, body: rows(metaRows) })}
    ${q.notes ? block({ title: 'Notes', icon: 'notes', body: openText(q.notes) }) : ''}
  </div>`;
}

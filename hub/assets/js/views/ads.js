/* ADVERTISING — the Ads Hub, ported from Mr Glass's structure onto the common backend (2026-11-30).
   Two kinds of page:
     MEASURED  Overview, Leads & spend, Search terms: numbers from the platform ads store (the hub summary's `ads`
               section says whether this business has an ad account at all). Never a zero for "not measured".
     BOARD     Requests, Updates, Test board, Go live: the business's own ads work records (pack:ads), each with an
               open text body an agent can write freely. Shown as written, never parsed for numbers.
   Nothing here names a business, a currency, a city or a threshold: all of it is read from the business's own ads
   settings record (ads_config) or from the store. A page with nothing behind it says so in plain words. */

import { pageHead, tiles, block, notConnected, empty, note, pill, table, progress, grid,
         gauge, donut, spark, hbar, lineChart, phonePreview, openText, outcomeButtons, esc, icon } from '../ui.js';
import { when } from '../adapters.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';

const isNum = v => typeof v === 'number' && Number.isFinite(v);

/* ---------- formatting: currency and locale come from the business's settings, never from this file ---------- */
function fmt(cfg) {
  const loc = cfg && cfg.locale ? cfg.locale : undefined;
  const cur = cfg && cfg.currency ? cfg.currency : null;
  const safe = (fn, fallback) => { try { return fn(); } catch (_) { return fallback(); } };
  return {
    money: v => !isNum(v) ? '—' : safe(
      () => new Intl.NumberFormat(loc, cur ? { style: 'currency', currency: cur } : { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v),
      () => v.toFixed(2)),
    int: v => !isNum(v) ? '—' : safe(() => new Intl.NumberFormat(loc, { maximumFractionDigits: 0 }).format(v), () => String(Math.round(v))),
    pct: v => !isNum(v) ? '—' : `${(v * 100).toFixed(1)}%`,
    moneyNoteless: !cur
  };
}
const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const dayLabel = iso => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || '')); return m ? `${MONTH_SHORT[+m[2] - 1]} ${+m[3]}` : '—'; };
const humanize = s => String(s || '').replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
const div = (a, b) => (isNum(a) && isNum(b) && b > 0 ? a / b : null);

/* status word -> chip colour. Words are the record's own; only the colour is decided here. */
function chipKind(status) {
  const s = String(status || '').toLowerCase();
  if (['done', 'decided', 'ok', 'live', 'enabled', 'complete'].includes(s)) return 'ok';
  if (['blocked', 'stopped', 'not_doing', 'bad', 'failed', 'removed', 'paused'].includes(s)) return s === 'paused' ? 'warn' : 'bad';
  if (s.startsWith('waiting') || ['warn', 'queued', 'open'].includes(s)) return 'warn';
  if (['in_progress', 'running'].includes(s)) return 'blue';
  return 'neutral';
}
const statusPill = (cfg, set, status) => {
  const word = cfg?.status_sets?.[set]?.[status]?.label;
  return pill(typeof word === 'string' && word ? word : humanize(status), chipKind(status));
};

/* ---------- state gate for the MEASURED pages ---------- */
async function loadSummary(api) {
  const sum = await api.get('hub.summary');
  const ads = sum.ok ? sum.data.sections.ads || null : null;
  // Avoid fetching pack:ads ads_config (404) when the hub summary already says Ads is not connected or enabled.
  const needCfg = ads && (ads.state === 'live' || ads.work !== null);
  const cfgRes = needCfg ? await api.get('ads.config') : { ok: false };
  const cfg = cfgRes.ok ? cfgRes.data : { exists: false, gauges: [], platforms: [], stop_lines: {}, status_sets: {} };
  return { sum, cfg, ads };
}

/** A block of HTML when the ad numbers cannot be shown, or null when they are live.
    When live and not connected, renders the shared two-state Google Ads Connector Card (no silent blanks,
    no false-LIVE website-leads fallback). */
async function gateSection(api, sum, ads) {
  if (!sum.ok) {
    if (sum.kind === 'not_connected') return block({ body: notConnected('Advertising numbers', 'This demo workspace has no ad account behind it.') });
    return block({ body: empty({ icon: 'cloud_off', title: "Can't show your ad numbers right now",
      note: sum.error ? `Reason: ${sum.error}. Nothing is lost, try again in a minute.` : 'Nothing is lost, try again in a minute.' }) });
  }
  if (!ads) return block({ body: notConnected('Advertising', 'This server does not report ad numbers yet.') });
  if (ads.state === 'live') return null;
  if (ads.state === 'empty' || ads.state === 'not_built') {
    if (api.isLive) {
      const connRes = await api.connectorStates();
      return connectorCard('google_ads', resolveConnectorState(connRes, 'google_ads', true));
    }
    return block({ body: empty({ icon: 'power_off', title: ads.reason || 'No ad account is connected to this business yet',
      note: 'When an ad account is connected, spend, clicks and results appear here by themselves. Nothing is guessed in the meantime.' }) });
  }
  if (ads.state === 'sandbox') return block({ body: empty({ icon: 'science', title: 'Ad numbers are not shown in a test workspace', note: ads.reason }) });
  return block({ body: empty({ icon: 'cloud_off', title: "Can't show your ad numbers right now", note: ads.reason || 'Nothing is lost, try again in a minute.' }) });
}

const platformLabel = cfg => cfg.platform_label || 'Advertising';
const freshness = (ads, f) => {
  const c = ads.counts || {};
  const win = c.window_from && c.window_to ? `${dayLabel(c.window_from)} to ${dayLabel(c.window_to)}` : null;
  const pulled = ads.last_activity ? `pulled ${when(ads.last_activity)}` : 'pull time unknown';
  const warn = ads.verdict === 'warn' || ads.verdict === 'bad';
  return note(`${win ? `Numbers for ${win}, ` : ''}${pulled}.${ads.verdict !== 'ok' && ads.reason ? ` ${ads.reason}.` : ''}`, warn ? 'warn' : '');
};
const currencyNote = f => f.moneyNoteless ? note('The currency is not set in your ad settings, so amounts show as plain numbers.') : '';

/* ---------- gauges: what each one reads is declared in the business's settings (ads_config.gauges) ---------- */
const FEEDS = {
  cost_per_conversion: c => div(c.spend, c.conversions), cpl: c => div(c.spend, c.conversions),
  cpc: c => div(c.spend, c.clicks), ctr: c => div(c.clicks, c.impressions), conversion_rate: c => div(c.conversions, c.clicks)
};
const FEED_KIND = { cost_per_conversion: 'money', cpl: 'money', cpc: 'money', ctr: 'pct', conversion_rate: 'pct' };
function gaugesHtml(cfg, c, f) {
  const declared = cfg.gauges && cfg.gauges.length ? cfg.gauges
    : [{ key: 'cost_per_conversion', label: 'Cost per conversion', feed: 'cost_per_conversion', direction: 'below', stop_line: null, max: null }];
  return `<div class="gaugegrid">${declared.map(g => {
    const feed = FEEDS[g.feed || g.key];
    const kind = g.format || FEED_KIND[g.feed || g.key] || 'int';
    const show = kind === 'money' ? f.money : kind === 'pct' ? f.pct : f.int;
    if (!feed) return gauge({ label: g.label, value: null, note: 'This gauge reads a figure that is not measured here yet' });
    const value = feed(c);
    const max = isNum(g.max) ? g.max : (isNum(g.stop_line) ? g.stop_line * 2 : null);
    return gauge({ label: g.label, value, display: show(value), max, stopLine: g.stop_line, stopDisplay: isNum(g.stop_line) ? show(g.stop_line) : null,
      direction: g.direction, note: value === null ? 'No conversions measured yet, so no cost per conversion' : g.action_text });
  }).join('')}</div>`;
}

/* ---------- OVERVIEW ---------- */
export async function overview({ api }) {
  const { sum, cfg, ads } = await loadSummary(api);
  const head = pageHead({ eyebrow: platformLabel(cfg), title: cfg.hub_title || 'Paid ads',
    sub: 'What you are spending on ads and what it is bringing in.' });
  const gate = await gateSection(api, sum, ads);
  const work = ads && ads.work ? workStrip(ads.work) : '';
  if (gate) return `${head}${gate}${work}`;

  const f = fmt(cfg);
  const [res, adtext] = await Promise.all([api.get('ads.results'), api.get('ads.adtext')]);
  const c = ads.counts || {};
  // Totals the server summed over the WHOLE window (counts.spend etc. are absent when it could not).
  const t = { spend: isNum(c.spend) ? c.spend : null, clicks: isNum(c.clicks) ? c.clicks : null,
    impressions: isNum(c.impressions) ? c.impressions : null, conversions: isNum(c.conversions_google) ? c.conversions_google : null };
  const why = 'Not measured for this period';
  const metric = (label, value, display, icn, extra = {}) => isNum(value)
    ? api.metric({ value, display, label, icon: icn, ...extra })
    : api.unknownMetric(label, { note: why }, { icon: icn });
  const cpc = div(t.spend, t.conversions);
  const r = res.ok ? res.data : null;
  return `${head}${freshness(ads, f)}${currencyNote(f)}
  ${tiles([
    metric('Ad spend', t.spend, f.money(t.spend), 'payments'),
    metric('Clicks', t.clicks, f.int(t.clicks), 'ads_click'),
    metric('Conversions Google counted', t.conversions, f.int(t.conversions), 'call', { note: 'Google-counted, not booked jobs' }),
    metric('Cost per conversion', cpc, f.money(cpc), 'request_quote'),
    metric('Campaigns running', c.campaigns_enabled, f.int(c.campaigns_enabled), 'campaign', { note: isNum(c.campaigns) ? `of ${c.campaigns}` : undefined })
  ])}
  ${block({ title: 'Gauges', icon: 'speed', body: gaugesHtml(cfg, t, f) })}
  ${grid(`
    ${block({ title: 'Spend by day', icon: 'show_chart', body: r ? (r.complete
      ? lineChart({ series: [{ name: 'Spend', points: r.daily.map(d => ({ x: dayLabel(d.date), y: d.spend })) }], yFormat: f.money })
      : note('Only part of the daily numbers could be read, so no chart is drawn from them.', 'warn'))
      : empty({ icon: 'cloud_off', title: "Can't show the daily chart right now" }) })}
    ${block({ title: 'Where the money goes', icon: 'donut_large', body: r && r.complete
      ? donut({ parts: r.campaigns.map(x => ({ label: x.name, value: x.spend, display: f.money(x.spend) })), centerLabel: 'spend', centerValue: f.money(t.spend) })
      : empty({ icon: 'donut_large', title: 'Spend by campaign is not available yet' }) })}`, '2')}
  ${block({ title: 'How your ad looks', icon: 'smartphone', body: adtext.ok && adtext.data.ads.length
    ? phonePreview({ headlines: adtext.data.ads[0].headlines, descriptions: adtext.data.ads[0].descriptions, url: adtext.data.ads[0].final_url })
    : empty({ icon: 'smartphone', title: 'No ad text on file yet' }) })}
  ${work}`;
}

function workStrip(w) {
  if (w.unknown) return block({ title: 'Your ads work', icon: 'checklist', body: note('The records behind this could not be counted right now.') });
  const t = (label, v, href, icn) => ({ label, display: isNum(v) ? String(v) : '—', value: isNum(v) ? v : null, state: isNum(v) ? 'ok' : 'unknown',
    icon: icn, link: { href, label: 'Open' }, note: isNum(v) ? undefined : 'Not counted' });
  return block({ title: 'Your ads work', icon: 'checklist', body: tiles([
    t('Requests', w.owner_requests, '#/ads/requests', 'inbox'), t('Open updates', w.updates_open, '#/ads/updates', 'campaign'),
    t('Tests', w.tests, '#/ads/tests', 'science'), t('Go-live steps done', w.go_live_done, '#/ads/golive', 'flag')]) });
}

/* ---------- LEADS & SPEND ---------- */
export async function results({ api }) {
  const { sum, cfg, ads } = await loadSummary(api);
  const head = pageHead({ eyebrow: platformLabel(cfg), title: 'Leads & spend',
    sub: 'Each campaign, what it cost and what came back. Then tell us what happened to your leads.' });
  const gate = await gateSection(api, sum, ads);
  // Do NOT fetch or render website contact-form leads when Google Ads is not connected (fixes false-LIVE on non-ads tenants).
  if (gate) {
    return `${head}${gate}${note('Website contact-form enquiries live under Customers > Leads.')}`;
  }

  const f = fmt(cfg);
  const [res, leadsBlock] = await Promise.all([api.get('ads.results'), recentLeads(api)]);
  if (!res.ok) return `${head}${block({ body: empty({ icon: 'cloud_off', title: "Can't show campaign numbers right now",
    note: res.error ? `Reason: ${res.error}.` : '' }) })}${leadsBlock}`;
  const r = res.data;
  const whole = r.complete;
  const rows = r.campaigns.map(x => ({ ...x, cpc: div(x.spend, x.conversions) }));
  return `${head}${freshness(ads, f)}${currencyNote(f)}
  ${whole ? '' : note('Only part of the numbers could be read, so totals are not shown as the whole picture.', 'warn')}
  ${block({ title: 'Campaigns', icon: 'campaign', flush: true, body: table({
    cols: [
      { label: 'Campaign', key: 'name', strong: true },
      { label: 'Status', html: true, get: x => statusPill(cfg, 'campaign', x.status) },
      { label: 'Spend', num: true, get: x => f.money(x.spend) },
      { label: 'Clicks', num: true, get: x => f.int(x.clicks) },
      { label: 'Conversions', num: true, get: x => f.int(x.conversions) },
      { label: 'Per conversion', num: true, get: x => f.money(x.cpc) }
    ], rows, empty: { icon: 'campaign', title: 'No campaigns recorded yet' } }) })}
  ${grid(`
    ${block({ title: 'Spend by campaign', icon: 'bar_chart', body: hbar(rows.map(x => ({ label: x.name, value: x.spend, display: f.money(x.spend) })), { empty: 'No campaigns yet' }) })}
    ${block({ title: 'Last days', icon: 'calendar_view_day', flush: true, body: table({
      cols: [{ label: 'Day', get: d => dayLabel(d.date), strong: true }, { label: 'Spend', num: true, get: d => f.money(d.spend) },
        { label: 'Clicks', num: true, get: d => f.int(d.clicks) }, { label: 'Conversions', num: true, get: d => f.int(d.conversions) }],
      rows: r.daily.slice(-14).reverse(), empty: { icon: 'calendar_view_day', title: 'No days measured yet' } }) })}`, '2')}
  ${block({ title: 'Trend', icon: 'trending_up', body: `<div class="muted" style="display:flex;gap:16px;flex-wrap:wrap;align-items:center">
    <span>Spend ${spark(r.daily.map(d => d.spend), { label: 'Spend by day' })}</span>
    <span>Clicks ${spark(r.daily.map(d => d.clicks), { label: 'Clicks by day' })}</span>
    <span>Conversions ${spark(r.daily.map(d => d.conversions), { label: 'Conversions by day' })}</span></div>` })}
  ${leadsBlock}`;
}

/** Latest leads with the Booked / Junk / No answer buttons (same list as Customers > Leads). */
async function recentLeads(api) {
  const res = await api.get('leads.list');
  if (!res.ok || !res.data.leads.length) {
    return block({ title: 'Your latest leads', icon: 'contact_phone', body: empty({ icon: 'contact_phone', title: res.ok ? 'No leads yet' : "Can't show leads right now" }) });
  }
  return block({ title: 'Your latest leads: what happened?', icon: 'contact_phone', flush: true, body: table({
    cols: [{ label: 'Name', key: 'name', strong: true }, { label: 'When', key: 'when', mute: true },
      { label: 'What happened', html: true, get: l => outcomeButtons(l) }],
    rows: res.data.leads.slice(0, 10) }) });
}

/* ---------- SEARCH TERMS ---------- */
export async function terms({ api }) {
  const { sum, cfg, ads } = await loadSummary(api);
  const head = pageHead({ eyebrow: platformLabel(cfg), title: 'Search terms',
    sub: 'What people typed before they saw or clicked your ad.' });
  const gate = await gateSection(api, sum, ads);
  if (gate) return `${head}${gate}`;
  const f = fmt(cfg);
  const res = await api.get('ads.terms');
  if (!res.ok) return `${head}${block({ body: empty({ icon: 'cloud_off', title: "Can't show search terms right now", note: res.error ? `Reason: ${res.error}.` : '' }) })}`;
  const d = res.data;
  if (!d.rows) return `${head}${freshness(ads, f)}${block({ body: empty({ icon: 'search', title: 'No search terms recorded yet',
    note: 'They appear after the ad account reports them. Nothing is estimated in the meantime.' }) })}`;
  return `${head}${freshness(ads, f)}${currencyNote(f)}
  ${d.complete ? '' : note('Only part of the search terms could be read.', 'warn')}
  ${d.remainder ? note(`Google does not name every search. The ones it hides cost ${f.money(d.remainder.spend)} and brought ${f.int(d.remainder.clicks)} clicks.`) : ''}
  ${block({ title: 'Top terms by spend', icon: 'bar_chart', body: hbar(d.terms.slice(0, 10).map(x => ({ label: x.term, value: x.spend, display: f.money(x.spend) })), { empty: 'No named terms yet' }) })}
  ${block({ title: 'All terms', icon: 'search', flush: true, body: table({
    cols: [{ label: 'Search term', key: 'term', strong: true }, { label: 'Spend', num: true, get: x => f.money(x.spend) },
      { label: 'Clicks', num: true, get: x => f.int(x.clicks) }, { label: 'Conversions', num: true, get: x => f.int(x.conversions) }],
    rows: d.terms, empty: { icon: 'search', title: 'No named terms yet' } }) })}`;
}

/* ---------- BOARD pages (the business's own ads work records) ---------- */
const NOT_ON = 'Track ad requests, campaign updates, experiments, and go-live steps together with your assistant. Tap below to ask your assistant to turn on the Ads hub — nothing switches on automatically.';

export function adsPackSwitchOnCard(viewKey = 'ads.requests') {
  return `<section class="card cc" data-pack-gate="ads" data-state="pack_off">
    <div class="cc__head">${icon('campaign')}<div class="cc__title">Turn on the Ads hub</div><span class="chip chip--warn">Not switched on</span></div>
    <div class="cc__unlocks">${esc(NOT_ON)}</div>
    <div class="cc__actions">
      <button type="button" class="btn btn--primary" data-pack-request="ads" data-pack-view="${esc(viewKey)}">Turn on the Ads hub</button>
      <span class="cc__msg" role="status"></span>
    </div>
  </section>`;
}

/** Load a record list; returns {html, rawCard} when the page cannot show records, else {cfg, data}. */
async function loadRecords(api, key) {
  const [res, cfgRes] = await Promise.all([api.get(key), api.get('ads.config')]);
  const cfg = cfgRes.ok ? cfgRes.data : { status_sets: {}, platforms: [], gauges: [] };
  if (!res.ok) {
    if (res.kind === 'not_connected') return { html: notConnected('Advertising work', 'This demo workspace has no ad work behind it.'), cfg };
    const packOff = res.status === 404 || (res.status === 400 && !cfgRes.ok && cfgRes.status === 404);
    if (packOff) return { html: adsPackSwitchOnCard(key), rawCard: true, cfg };
    return { html: empty({ icon: 'cloud_off', title: "Can't show this right now", note: res.error ? `Reason: ${res.error}. Nothing is lost, try again in a minute.` : 'Nothing is lost, try again in a minute.' }), cfg };
  }
  return { cfg, data: res.data };
}
const moreNote = d => d.more ? note('There are more than this page shows.', 'warn') : '';
const when2 = rec => rec.d.happened_at || rec.created_at;
function detailsHtml(obj) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return '';
  const items = Object.entries(obj).filter(([, v]) => ['string', 'number', 'boolean'].includes(typeof v) && String(v).trim() !== '').slice(0, 12);
  if (!items.length) return '';
  return `<div class="adsrec__meta">${items.map(([k, v]) => `<div><strong>${esc(humanize(k))}:</strong> ${esc(String(v))}</div>`).join('')}</div>`;
}
const recTitle = (rec, ...keys) => { for (const k of keys) if (typeof rec.d[k] === 'string' && rec.d[k].trim()) return rec.d[k]; return 'Untitled'; };

export async function requests({ api }) {
  const { html, rawCard, cfg, data } = await loadRecords(api, 'ads.requests');
  const head = pageHead({ eyebrow: 'Advertising', title: 'Requests', sub: 'What you asked for, and where each one stands, in your own words.' });
  if (html) return `${head}${rawCard ? html : block({ body: html })}`;
  const recs = data.records.filter(r => r.d.ads_internal !== true);
  const isOpen = r => ['open', 'waiting_on_admin', 'waiting_on_owner', 'in_progress'].includes(r.d.status);
  const one = r => `<div class="adsrec">
    <div class="adsrec__head"><div class="adsrec__title">${esc(recTitle(r, 'ads_owner_title', 'title'))}</div>${statusPill(cfg, 'request', r.d.status)}</div>
    <div class="adsrec__meta">${esc(when(r.d.ads_last || r.updated_at))}</div>
    ${r.d.ads_stands ? `<div class="opentext">${esc(r.d.ads_stands)}</div>` : ''}
    ${Array.isArray(r.d.ads_quotes) ? r.d.ads_quotes.filter(q => q && q.text).map(q => `<div class="adsrec__quote">${esc(q.text)}${q.channel ? ` <span class="muted">(${esc(q.channel)})</span>` : ''}</div>`).join('') : ''}
    ${r.d.ads_owner_note ? `<div class="opentext">${esc(r.d.ads_owner_note)}</div>` : ''}${openText(r.d.notes)}${detailsHtml(r.d.ads_details)}</div>`;
  const open = recs.filter(isOpen), closed = recs.filter(r => !isOpen(r));
  return `${head}${moreNote(data)}
  ${block({ title: `Open (${open.length})`, icon: 'inbox', body: open.length ? open.map(one).join('') : empty({ icon: 'inbox', title: 'Nothing open', note: 'Anything you ask for shows up here with where it stands.' }) })}
  ${closed.length ? block({ title: `Closed (${closed.length})`, icon: 'task_alt', body: closed.map(one).join('') }) : ''}`;
}

export async function updates({ api }) {
  const { html, rawCard, cfg, data } = await loadRecords(api, 'ads.updates');
  const head = pageHead({ eyebrow: 'Advertising', title: 'Updates', sub: 'What changed in your ads, and anything that needs a look.' });
  if (html) return `${head}${rawCard ? html : block({ body: html })}`;
  const closed = new Set(data.records.map(r => r.d.closes_id).filter(Boolean));
  const recs = data.records.slice().sort((a, b) => String(when2(b)).localeCompare(String(when2(a))));
  const one = r => {
    const settled = closed.has(r.id), open = r.d.open === true && !settled;
    const sev = ['info', 'warn', 'bad'].includes(r.d.severity) ? (r.d.severity === 'info' ? 'neutral' : r.d.severity) : null;
    return `<div class="adsrec"><div class="adsrec__head"><div class="adsrec__title">${esc(recTitle(r, 'title'))}</div>
      ${r.d.kind ? pill(humanize(r.d.kind), 'neutral') : ''}${sev && sev !== 'neutral' ? pill(humanize(r.d.severity), sev) : ''}
      ${open ? pill('Open', 'warn') : settled ? pill('Settled', 'ok') : ''}</div>
      <div class="adsrec__meta">${esc(when(when2(r)))}</div>${openText(r.d.body)}${detailsHtml(r.d.details)}</div>`;
  };
  const nOpen = recs.filter(r => r.d.open === true && !closed.has(r.id)).length;
  return `${head}${moreNote(data)}${nOpen ? note(`${nOpen} open ${nOpen === 1 ? 'item needs' : 'items need'} a look.`, 'warn') : ''}
  ${block({ title: 'Feed', icon: 'campaign', body: recs.length ? recs.map(one).join('') : empty({ icon: 'campaign', title: 'No updates yet', note: 'Your agent adds one each time something changes.' }) })}`;
}

export async function tests({ api }) {
  const { html, rawCard, cfg, data } = await loadRecords(api, 'ads.tests');
  const head = pageHead({ eyebrow: 'Advertising', title: 'Test board', sub: 'Ideas being tried, what each one is asking, and what was decided.' });
  if (html) return `${head}${rawCard ? html : block({ body: html })}`;
  const order = ['running', 'queued', 'paused', 'decided', 'stopped'];
  const groups = order.map(s => [s, data.records.filter(r => r.d.status === s)]).concat([['other', data.records.filter(r => !order.includes(r.d.status))]]).filter(([, l]) => l.length);
  const res = r => Array.isArray(r.d.results) ? r.d.results.filter(x => x && (x.period || x.measured)).map(x =>
    `<div class="adsrec__meta"><strong>${esc(x.period || 'Result')}:</strong> ${esc(x.measured && typeof x.measured === 'object' ? Object.entries(x.measured).map(([k, v]) => `${humanize(k)} ${v}`).join(', ') : '')}${x.source_ref ? ` (${esc(x.source_ref)})` : ''}</div>`).join('') : '';
  const one = r => `<div class="adsrec"><div class="adsrec__head"><div class="adsrec__title">${esc(recTitle(r, 'name'))}</div>
    ${statusPill(cfg, 'experiment', r.d.status)}${r.d.lane ? pill(humanize(r.d.lane), 'neutral') : ''}</div>
    ${r.d.question ? `<div class="opentext">${esc(r.d.question)}</div>` : ''}
    ${r.d.metric || r.d.start ? `<div class="adsrec__meta">${r.d.metric ? `Measured by: ${esc(r.d.metric)}` : ''}${r.d.metric && r.d.start ? ' · ' : ''}${r.d.start ? `Starts: ${esc(r.d.start)}` : ''}</div>` : ''}
    ${r.d.owner_idea ? `<div class="adsrec__quote">${esc(r.d.owner_idea)}</div>` : ''}
    ${r.d.decision ? `<div class="opentext"><strong>Decision:</strong> ${esc(r.d.decision)}</div>` : ''}${res(r)}${openText(r.d.body)}${detailsHtml(r.d.details)}</div>`;
  return `${head}${moreNote(data)}
  ${groups.length ? groups.map(([s, l]) => block({ title: `${humanize(s)} (${l.length})`, icon: 'science', body: l.map(one).join('') })).join('')
    : block({ body: empty({ icon: 'science', title: 'No tests yet', note: 'When your agent lines up an idea to try, it appears here.' }) })}`;
}

export async function golive({ api }) {
  const { html, rawCard, cfg, data } = await loadRecords(api, 'ads.golive');
  const head = pageHead({ eyebrow: 'Advertising', title: 'Go live', sub: 'The steps before your ads switch on, who does each, and where each one is.' });
  if (html) return `${head}${rawCard ? html : block({ body: html })}`;
  const recs = data.records.slice().sort((a, b) => (isNum(a.d.n) ? a.d.n : 1e9) - (isNum(b.d.n) ? b.d.n : 1e9));
  const done = recs.filter(r => r.d.status === 'done').length;
  const one = (r, i) => `<div class="adsrec"><div class="adsrec__head"><div class="adsrec__title">${isNum(r.d.n) ? `${r.d.n}. ` : `${i + 1}. `}${esc(recTitle(r, 'title'))}</div>
    ${statusPill(cfg, 'go_live', r.d.status)}${r.d.gate ? pill('Nothing moves until this is done', 'warn') : ''}</div>
    ${Array.isArray(r.d.who) && r.d.who.length ? `<div class="adsrec__meta">Who: ${esc(r.d.who.join(', '))}</div>` : ''}
    ${r.d.why ? `<div class="opentext">${esc(r.d.why)}</div>` : ''}${r.d.say ? `<div class="adsrec__quote">${esc(r.d.say)}</div>` : ''}
    ${r.d.status_note ? `<div class="opentext">${esc(r.d.status_note)}</div>` : ''}${r.d.done_note ? `<div class="opentext">${esc(r.d.done_note)}</div>` : ''}
    ${openText(r.d.body)}${detailsHtml(r.d.details)}</div>`;
  return `${head}${moreNote(data)}
  ${recs.length ? block({ body: progress(100 * done / recs.length, `${done} of ${recs.length} steps done`, '') }) : ''}
  ${block({ title: 'Steps', icon: 'flag', body: recs.length ? recs.map(one).join('') : empty({ icon: 'flag', title: 'No steps yet', note: 'Your agent lists them here when your ads are being set up.' }) })}`;
}

/* ---------- Meta platforms: server-measured Meta Ads connector card (Mike 12-11 / host 481) ---------- */
async function metaPage(api, what) {
  const [cfgRes, connRes] = await Promise.all([
    api.get('ads.config'),
    api && api.isLive && typeof api.connectorStates === 'function'
      ? api.connectorStates()
      : Promise.resolve({ ok: true, byId: { meta_ads: { id: 'meta_ads', connected: false } } })
  ]);
  const cfg = cfgRes.ok ? cfgRes.data : { platforms: [] };
  return `${pageHead({ eyebrow: platformLabel(cfg), title: what, sub: `${what} ad campaigns, spend and results.` })}
  ${connectorCard('meta_ads', resolveConnectorState(connRes, 'meta_ads', false))}`;
}
export const facebook = ({ api }) => metaPage(api, 'Facebook');
export const instagram = ({ api }) => metaPage(api, 'Instagram');

/* shared with the insight pages (views/ads-insights.js): the same gate, formatting and freshness lines */
export const shared = { loadSummary, gateSection, fmt, freshness, currencyNote, platformLabel, dayLabel, humanize, div, isNum, statusPill };

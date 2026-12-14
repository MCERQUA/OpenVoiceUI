/* ADVERTISING, insight pages (phase A, 2026-12-14): Funnel & share, When & where, Bid ladder, Ads & quality,
   Keywords, Tracking. All MEASURED from the platform ads store through the existing adapters; same gate as the
   Overview (no ad account = the connector card, never a blank). Nothing here names a business, a currency or a
   city. A figure the store does not hold is shown as "—" with the reason, never as zero. */

import { pageHead, tiles, block, empty, note, pill, table, hbar, lineChart } from '../ui.js';
import { shared } from './ads.js';

const { loadSummary, gateSection, fmt, freshness, currencyNote, platformLabel, dayLabel, humanize, div, isNum, statusPill } = shared;

const cantShow = (what, res) => block({ body: empty({ icon: 'cloud_off', title: `Can't show ${what} right now`,
  note: res && res.error ? `Reason: ${res.error}. Nothing is lost, try again in a minute.` : 'Nothing is lost, try again in a minute.' }) });
const noneYet = (icon, title, noteText) => block({ body: empty({ icon, title, note: noteText }) });
const partial = d => (d.complete ? '' : note('Only part of the rows could be read, so these are not shown as the whole picture.', 'warn'));
const pctOf = v => (isNum(v) ? `${(v * 100).toFixed(1)}%` : '—');

/** Common opening: heading, summary gate, formatting. Returns {early} (html to return as is) or the pieces. */
async function open(api, title, sub) {
  const { sum, cfg, ads } = await loadSummary(api);
  const head = pageHead({ eyebrow: platformLabel(cfg), title, sub });
  const gate = await gateSection(api, sum, ads);
  if (gate) return { early: `${head}${gate}` };
  return { head, cfg, ads, f: fmt(cfg) };
}

/* ---------- FUNNEL & SHARE ---------- */
export async function funnel({ api }) {
  const o = await open(api, 'Funnel & share', 'How many people saw your ads, clicked, and called or asked, and how much of the searches you could have shown up for you did.');
  if (o.early) return o.early;
  const { head, ads, f } = o;
  const [res, sh] = await Promise.all([api.get('ads.results'), api.get('ads.share')]);
  const names = new Map(res.ok ? res.data.campaigns.map(c => [c.id, c.name]) : []);
  let funnelHtml;
  if (!res.ok) funnelHtml = cantShow('the funnel', res);
  else {
    const t = res.data.totals;
    const steps = [['Saw your ad', t.impressions], ['Clicked', t.clicks], ['Google counted a conversion', t.conversions]];
    funnelHtml = `${tiles([
      ...steps.map(([label, v]) => isNum(v) ? { label, display: f.int(v), value: v, state: 'ok' } : { label, display: '—', value: null, state: 'unknown', note: 'Not measured for this period' }),
      { label: 'Click rate', display: pctOf(div(t.clicks, t.impressions)), value: div(t.clicks, t.impressions), state: isNum(div(t.clicks, t.impressions)) ? 'ok' : 'unknown' },
      { label: 'Clicks that converted', display: pctOf(div(t.conversions, t.clicks)), value: div(t.conversions, t.clicks), state: isNum(div(t.conversions, t.clicks)) ? 'ok' : 'unknown' }
    ])}
    ${block({ title: 'The funnel', icon: 'filter_alt', body: hbar(steps.map(([label, v]) => ({ label, value: v, display: f.int(v) })), { empty: 'No traffic measured yet' }) })}`;
  }
  let shareHtml;
  if (!sh.ok) shareHtml = cantShow('your search share', sh);
  else if (!sh.data.rows) shareHtml = noneYet('percent', 'No search share recorded yet', 'Google reports it for search campaigns after they have run. Nothing is estimated in the meantime.');
  else {
    const s = sh.data, a = s.overall;
    shareHtml = `${partial(s)}${note('Search share is the part of the searches you were eligible for where your ad actually showed. Google leaves some days blank; those days are left out of the averages, not counted as zero.')}
    ${tiles([
      { label: 'Searches you showed up for', display: pctOf(a.share), value: a.share, state: isNum(a.share) ? 'ok' : 'unknown' },
      { label: 'Showed at the very top', display: pctOf(a.abs_top), value: a.abs_top, state: isNum(a.abs_top) ? 'ok' : 'unknown' },
      { label: 'Missed: budget ran out', display: pctOf(a.lost_budget), value: a.lost_budget, state: isNum(a.lost_budget) ? 'ok' : 'unknown' },
      { label: 'Missed: ranked too low', display: pctOf(a.lost_rank), value: a.lost_rank, state: isNum(a.lost_rank) ? 'ok' : 'unknown' }
    ])}
    ${block({ title: 'Search share by day', icon: 'show_chart', body: s.daily.some(d => isNum(d.share))
      ? lineChart({ series: [{ name: 'Showed up', points: s.daily.map(d => ({ x: dayLabel(d.date), y: d.share })) },
          { name: 'Missed: budget', points: s.daily.map(d => ({ x: dayLabel(d.date), y: d.lost_budget })) },
          { name: 'Missed: rank', points: s.daily.map(d => ({ x: dayLabel(d.date), y: d.lost_rank })) }], yFormat: pctOf })
      : empty({ icon: 'show_chart', title: 'No daily share to draw yet' }) })}
    ${block({ title: 'By campaign', icon: 'campaign', flush: true, body: table({
      cols: [{ label: 'Campaign', get: c => names.get(c.id) || `Campaign ${c.id}`, strong: true }, { label: 'Showed up', num: true, get: c => pctOf(c.share) },
        { label: 'Missed: budget', num: true, get: c => pctOf(c.lost_budget) }, { label: 'Missed: rank', num: true, get: c => pctOf(c.lost_rank) }],
      rows: s.campaigns, empty: { icon: 'campaign', title: 'No campaigns yet' } }) })}`;
  }
  return `${head}${freshness(ads, f)}${funnelHtml}${shareHtml}`;
}

/* ---------- WHEN & WHERE ---------- */
const DOW = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY', 'SUNDAY'];
const hourLabel = h => { const n = Number(h); return Number.isInteger(n) && n >= 0 && n < 24 ? `${n % 12 === 0 ? 12 : n % 12} ${n < 12 ? 'am' : 'pm'}` : String(h); };
export async function whenWhere({ api }) {
  const o = await open(api, 'When & where', 'Which hours, days, devices and places your ads spent money in and brought results from.');
  if (o.early) return o.early;
  const { head, ads, f } = o;
  const res = await api.get('ads.segments');
  if (!res.ok) return `${head}${cantShow('when and where your ads ran', res)}`;
  const d = res.data;
  if (!d.rows) return `${head}${noneYet('schedule', 'No hour, day, device or place numbers yet', 'They appear after the ad account reports them. Nothing is estimated in the meantime.')}`;
  const sec = (key, title, icn, label, order) => {
    let rows = (d.segments[key] || []).slice();
    rows = order ? rows.sort((a, b) => order(a) - order(b)) : rows.sort((a, b) => (b.spend ?? -1) - (a.spend ?? -1) || (b.clicks ?? -1) - (a.clicks ?? -1));
    if (!order) rows = rows.slice(0, 15);
    if (!rows.length) return block({ title, icon: icn, body: empty({ icon: icn, title: `No ${title.toLowerCase()} numbers yet` }) });
    return block({ title, icon: icn, body: `${hbar(rows.map(r => ({ label: label(r), value: r.spend, display: f.money(r.spend) })), { empty: 'Nothing yet' })}
      ${table({ cols: [{ label: title.replace(/^By /, ''), get: label, strong: true }, { label: 'Spend', num: true, get: r => f.money(r.spend) },
        { label: 'Clicks', num: true, get: r => f.int(r.clicks) }, { label: 'Conversions', num: true, get: r => f.int(r.conversions) }], rows })}` });
  };
  return `${head}${freshness(ads, f)}${currencyNote(f)}${partial(d)}
  ${sec('day_of_week', 'By day of the week', 'calendar_view_week', r => humanize(r.value.toLowerCase()), r => { const i = DOW.indexOf(r.value); return i < 0 ? 99 : i; })}
  ${sec('hour', 'By hour', 'schedule', r => hourLabel(r.value), r => { const n = Number(r.value); return Number.isFinite(n) ? n : 99; })}
  ${sec('device', 'By device', 'devices', r => humanize(r.value.toLowerCase()))}
  ${sec('geo_city', 'By city (top 15 by spend)', 'location_on', r => (r.label ? r.label.split(',').slice(0, 2).join(', ') : `Place ${String(r.value).replace(/^.*\//, '')} (name not known)`))}`;
}

/* ---------- KEYWORDS ---------- */
async function loadKeywords(api, what) {
  const res = await api.get('ads.keywords');
  return res.ok ? { ok: true, d: res.data } : { ok: false, html: cantShow(what, res) };
}
export async function keywords({ api }) {
  const o = await open(api, 'Keywords', 'The searches your ads are set to show for, what each cost and how it did.');
  if (o.early) return o.early;
  const { head, ads, f } = o;
  const k = await loadKeywords(api, 'keywords');
  if (!k.ok) return `${head}${k.html}`;
  const all = k.d.keywords;
  if (!all.length) return `${head}${noneYet('key', 'No keywords recorded yet', 'They appear after the ad account reports them.')}`;
  const pos = all.filter(x => !x.negative), neg = all.filter(x => x.negative);
  const rows = pos.slice().sort((a, b) => (b.spend ?? -1) - (a.spend ?? -1) || (b.clicks ?? -1) - (a.clicks ?? -1) || (b.impressions ?? -1) - (a.impressions ?? -1));
  const live = pos.filter(x => x.status === 'ENABLED').length;
  return `${head}${freshness(ads, f)}${currencyNote(f)}${partial(k.d)}
  ${tiles([{ label: 'Keywords', display: f.int(pos.length), value: pos.length, state: 'ok' },
    { label: 'Switched on', display: f.int(live), value: live, state: 'ok' }, { label: 'Blocked words', display: f.int(neg.length), value: neg.length, state: 'ok' }])}
  ${block({ title: 'Top keywords by spend (last 30 days)', icon: 'bar_chart', body: hbar(rows.slice(0, 10).map(x => ({ label: x.text, value: x.spend, display: f.money(x.spend) })), { empty: 'No spend yet' }) })}
  ${block({ title: 'All keywords', icon: 'key', flush: true, body: table({
    cols: [{ label: 'Keyword', key: 'text', strong: true }, { label: 'Match', get: x => humanize(String(x.match || '').toLowerCase()) },
      { label: 'Status', html: true, get: x => statusPill(o.cfg, 'keyword', x.status) }, { label: 'Seen', num: true, get: x => f.int(x.impressions) },
      { label: 'Clicks', num: true, get: x => f.int(x.clicks) }, { label: 'Spend', num: true, get: x => f.money(x.spend) }],
    rows, empty: { icon: 'key', title: 'No keywords yet' } }) })}
  ${neg.length ? block({ title: `Blocked words (${neg.length})`, icon: 'block', body: `<div class="muted">${neg.slice(0, 60).map(x => pill(x.text, 'neutral')).join(' ')}</div>` }) : ''}`;
}

/* ---------- BID LADDER ---------- */
export async function bids({ api }) {
  const o = await open(api, 'Bid ladder', 'What you bid on each keyword, what it actually cost per click, and how Google scores it.');
  if (o.early) return o.early;
  const { head, ads, f } = o;
  const k = await loadKeywords(api, 'your bids');
  if (!k.ok) return `${head}${k.html}`;
  const rows = k.d.keywords.filter(x => !x.negative && x.status === 'ENABLED').map(x => ({ ...x, cpc: div(x.spend, x.clicks) }))
    .sort((a, b) => (b.bid ?? -1) - (a.bid ?? -1));
  if (!rows.length) return `${head}${noneYet('stacked_bar_chart', 'No live keywords with a bid yet', 'They appear after the ad account reports them.')}`;
  return `${head}${freshness(ads, f)}${currencyNote(f)}${partial(k.d)}
  ${note("Google's own first-page bid estimates are not read into this page yet, so you see your bid against what a click really cost, not against Google's suggestion.")}
  ${block({ title: 'Your bid, highest first', icon: 'stacked_bar_chart', body: hbar(rows.slice(0, 15).map(x => ({ label: x.text, value: x.bid, display: f.money(x.bid) })), { empty: 'No bids set' }) })}
  ${block({ title: 'Bid, real cost per click and score', icon: 'table_chart', flush: true, body: table({
    cols: [{ label: 'Keyword', key: 'text', strong: true }, { label: 'Your bid', num: true, get: x => f.money(x.bid) },
      { label: 'Paid per click', num: true, get: x => f.money(x.cpc) }, { label: 'Clicks', num: true, get: x => f.int(x.clicks) },
      { label: 'Quality score', num: true, get: x => (isNum(x.quality) ? `${x.quality}/10` : 'Not scored yet') }],
    rows, empty: { icon: 'stacked_bar_chart', title: 'No bids yet' } }) })}`;
}

/* ---------- ADS & QUALITY ---------- */
export async function adQuality({ api }) {
  const o = await open(api, 'Ads & quality', 'Whether Google has approved each ad, and how it scores your keywords.');
  if (o.early) return o.early;
  const { head, ads, f } = o;
  const [a, k] = await Promise.all([api.get('ads.adquality'), api.get('ads.keywords')]);
  const adsHtml = !a.ok ? cantShow('your ads', a) : !a.data.ads.length
    ? noneYet('ads_click', 'No ads recorded yet', 'They appear after the ad account reports them.')
    : block({ title: 'Your ads', icon: 'ads_click', flush: true, body: table({
      cols: [{ label: 'Ad', get: x => `Ad ${x.id.slice(-6)}`, strong: true }, { label: 'Type', get: x => humanize(String(x.type || '').toLowerCase()) },
        { label: 'Status', html: true, get: x => statusPill(o.cfg, 'ad', x.status) },
        { label: 'Google review', html: true, get: x => pill(humanize(String(x.approval || 'unknown').toLowerCase()), x.approval === 'APPROVED' ? 'ok' : (x.approval ? 'warn' : 'neutral')) },
        { label: 'Headlines', num: true, get: x => f.int(x.headlines) }, { label: 'Descriptions', num: true, get: x => f.int(x.descriptions) }],
      rows: a.data.ads }) });
  let qHtml;
  if (!k.ok) qHtml = cantShow('keyword scores', k);
  else {
    const live = k.data.keywords.filter(x => !x.negative && x.status === 'ENABLED');
    const scored = live.filter(x => isNum(x.quality));
    if (!live.length) qHtml = noneYet('grade', 'No live keywords to score yet');
    else {
      const bands = [['Low (1 to 4)', x => x.quality <= 4], ['Middle (5 to 7)', x => x.quality >= 5 && x.quality <= 7], ['Good (8 to 10)', x => x.quality >= 8]];
      const low = scored.filter(x => x.quality <= 4).sort((x, y) => (y.spend ?? 0) - (x.spend ?? 0)).slice(0, 10);
      qHtml = `${note(`Google has scored ${scored.length} of ${live.length} live keywords. It scores a keyword only after enough people have searched it, so the rest are left unscored, not scored zero.`)}
      ${block({ title: 'Keyword scores', icon: 'grade', body: hbar([...bands.map(([label, fn]) => ({ label, value: scored.filter(fn).length, display: String(scored.filter(fn).length) })),
        { label: 'Not scored yet', value: live.length - scored.length, display: String(live.length - scored.length) }], { empty: 'Nothing yet' }) })}
      ${low.length ? block({ title: 'Lowest scores that spent money', icon: 'trending_down', flush: true, body: table({
        cols: [{ label: 'Keyword', key: 'text', strong: true }, { label: 'Score', num: true, get: x => `${x.quality}/10` }, { label: 'Spend', num: true, get: x => f.money(x.spend) }], rows: low }) }) : ''}`;
    }
  }
  return `${head}${freshness(ads, f)}${currencyNote(f)}${adsHtml}${qHtml}`;
}

/* ---------- TRACKING ---------- */
export async function tracking({ api }) {
  const o = await open(api, 'Tracking', 'What your ads count as a result: each action, whether it counts toward your numbers, and when it last fired.');
  if (o.early) return o.early;
  const { head, ads, f } = o;
  const res = await api.get('ads.tracking');
  if (!res.ok) return `${head}${cantShow('your conversion tracking', res)}`;
  const d = res.data;
  if (!d.actions.length) return `${head}${noneYet('track_changes', 'No conversion actions recorded yet', 'If your ads track calls or forms, they appear here once the ad account reports them.')}`;
  const win = d.window ? `${dayLabel(d.window.from)} to ${dayLabel(d.window.to)}` : 'the last 30 days';
  return `${head}${freshness(ads, f)}${partial(d)}
  ${note(`Counts are for ${win}. "Counts toward results" means Google uses it for your conversion numbers and bidding.`)}
  ${block({ title: 'Conversion actions', icon: 'track_changes', flush: true, body: table({
    cols: [{ label: 'Action', key: 'name', strong: true }, { label: 'Status', html: true, get: x => statusPill(o.cfg, 'conversion', x.status) },
      { label: 'Counts toward results', html: true, get: x => pill(x.primary ? 'Yes' : 'No', x.primary ? 'ok' : 'neutral') },
      { label: 'Type', get: x => humanize(String(x.category || '').toLowerCase()) }, { label: 'Counted', num: true, get: x => f.int(x.conversions) },
      { label: 'Last fired', get: x => (x.last_conversion ? dayLabel(x.last_conversion) : 'Never recorded') }],
    rows: d.actions, empty: { icon: 'track_changes', title: 'No actions yet' } }) })}`;
}

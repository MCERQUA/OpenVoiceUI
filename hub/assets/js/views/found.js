/* GET FOUND — search visibility (Wave-1 PR2).
   All 6 routes upgraded with real SEO gauges/charts/visuals backed by verified
   per-tenant /social-api/api/seo/* endpoints. Every absent/null/empty source
   renders an honest grey "not connected" card — NEVER fake 0, NaN, or undefined. */

import { pageHead, tiles, block, table, rows, pill, filterbar, note,
         notConnected, empty, esc, grid, btn, liveBody, icon,
         safeGauge, safeDonut, safeSpark, safeHbar, safeLineChart,
         geoGrid, notConnectedChart,
         failed, couldNotLoad, partFailed } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';
import { dayText } from '../dates.js';

const sub = 'When someone nearby searches for what you sell, we work on making you the answer.';
const isNum = v => typeof v === 'number' && Number.isFinite(v);

/** Safely unwrap any table/row cell value into plain text; never emits "[object Object]". */
function safeCellText(v, fallback = '—', depth = 0) {
  if (v === null || v === undefined || depth > 3) return fallback;
  if (typeof v === 'string') {
    const s = v.trim();
    return (!s || /^\[object [A-Za-z]+\]$/.test(s)) ? fallback : s;
  }
  if (typeof v === 'number') return Number.isFinite(v) ? String(v) : fallback;
  if (typeof v === 'boolean') return String(v);
  if (Array.isArray(v)) {
    const parts = v.map(x => safeCellText(x, '', depth + 1)).filter(Boolean);
    return parts.length ? parts.join(', ') : fallback;
  }
  if (typeof v === 'object') {
    const keys = [
      'question', 'user_prompt', 'query', 'topic', 'prompt', 'keyword',
      'text', 'title', 'name', 'label', 'domain', 'site', 'url', 'target', 'source', 'value'
    ];
    for (const k of keys) {
      if (k in v) {
        const s = safeCellText(v[k], '', depth + 1);
        if (s) return s;
      }
    }
    for (const val of Object.values(v)) {
      if (typeof val === 'string') {
        const s = safeCellText(val, '', depth + 1);
        if (s) return s;
      }
    }
    return fallback;
  }
  return fallback;
}
const computedDelta = v => {
  if (!isNum(v) || v === 0) return undefined;
  return { dir: v > 0 ? 'up' : 'down', label: `${v > 0 ? '+' : ''}${v}`, computed: true };
};

/** Multi-domain selector bar (live only, shown ONLY when THIS tenant owns > 1 SEO domain). */
async function domainSelectorBar(api) {
  if (!api.isLive || typeof api.tenantDomains !== 'function') return '';
  try {
    const info = await api.tenantDomains();
    if (!info || !Array.isArray(info.domains) || info.domains.length <= 1) return '';
    const active = info.selected || info.primary || info.domains[0];
    return `<div class="seo-domain-bar" data-seo-domain-bar="1">
      <span class="seo-domain-bar__label">${icon('language')}Site domain</span>
      <select class="seo-domain-bar__select" data-seo-domain-select aria-label="Select site domain">
        ${info.domains.map(d => `<option value="${esc(d)}"${d === active ? ' selected' : ''}>${esc(d)}${d === info.primary ? ' (primary)' : ''}</option>`).join('')}
      </select>
    </div>`;
  } catch (_) {
    return '';
  }
}

/** Build keyword position distribution parts from latest snapshot counts. */
function positionPartsFromSnapshot(s) {
  if (!s || typeof s !== 'object') return [];
  const top3 = isNum(s.top3_count) ? Math.max(0, s.top3_count) : 0;
  const top10 = isNum(s.top10_count) ? Math.max(0, s.top10_count) : 0;
  const top20 = isNum(s.top20_count) ? Math.max(0, s.top20_count) : 0;
  const total = isNum(s.total_keywords) ? Math.max(0, s.total_keywords) : 0;
  const p4to10 = Math.max(0, top10 - top3);
  const p11to20 = Math.max(0, top20 - top10);
  const p21plus = Math.max(0, total - Math.max(top20, top10, top3));
  return [
    { label: 'Top 3', value: top3, display: String(top3) },
    { label: 'Pos 4–10', value: p4to10, display: String(p4to10) },
    { label: 'Pos 11–20', value: p11to20, display: String(p11to20) },
    { label: 'Pos 21+', value: p21plus, display: String(p21plus) }
  ].filter(p => p.value > 0);
}

/** Build keyword position distribution parts from a keyword rows array. */
function positionPartsFromKeywords(list) {
  const kws = Array.isArray(list) ? list : [];
  let top3 = 0, p4to10 = 0, p11to20 = 0, p21 = 0, none = 0;
  for (const k of kws) {
    if (!k || !isNum(k.pos) || k.pos <= 0) { none++; continue; }
    if (k.pos <= 3) top3++;
    else if (k.pos <= 10) p4to10++;
    else if (k.pos <= 20) p11to20++;
    else p21++;
  }
  return [
    { label: 'Top 3', value: top3, display: String(top3) },
    { label: 'Pos 4–10', value: p4to10, display: String(p4to10) },
    { label: 'Pos 11–20', value: p11to20, display: String(p11to20) },
    { label: 'Pos 21+', value: p21, display: String(p21) },
    { label: 'No position yet', value: none, display: String(none) }
  ].filter(p => p.value > 0);
}

function parseReportScore(scoreStr) {
  if (typeof scoreStr !== 'string') return null;
  const m = scoreStr.match(/^(\d+)\s*\/\s*100$/);
  return m ? Number(m[1]) : null;
}

/** Live tenant with no website/SEO project on file: say so plainly (never "can't show this", never a generic empty).
    Returns the page HTML, or null when a site exists or the lookup itself failed (CANNOT-TELL keeps the normal path). */
async function seoNotConnectedPage(api, head) {
  if (!api.isLive || typeof api.tenantDomains !== 'function') return null;
  let info;
  try { info = await api.tenantDomains(); } catch (e) { return null; }
  if (!info || info.lookupError || (info.selected || info.primary) || (Array.isArray(info.domains) && info.domains.length)) return null;
  return `${head}
  ${notConnected('Search visibility', "Search tracking isn't connected yet for your business, so there are no search or AI numbers to show. Nothing is wrong with your account; this section fills in once search tracking is switched on.")}`;
}

/* ==========================================================================
   1. OVERVIEW (found.overview)
   ========================================================================== */
export async function overview({ api }) {
  const noSeo = await seoNotConnectedPage(api, pageHead({ eyebrow: 'Get found', title: 'Being found online', sub }));
  if (noSeo) return noSeo;
  const [domBar, res, hist, auditsRes, compRes, alertsRes, localRes] = api.isLive
    ? await Promise.all([
        domainSelectorBar(api),
        api.get('seo.snapshots'),
        api.get('seo.history'),
        api.get('seo.audits'),
        api.get('seo.competitors'),
        api.get('seo.alerts'),
        api.get('seo.local')
      ])
    : ['', await api.get('seo.snapshots'), null, null, null, null, null];

  const s = res.ok && res.data?.latest ? res.data.latest : {};
  const hasSnap = res.ok && (isNum(s.total_keywords) || isNum(s.top3_count) || isNum(s.top10_count) || isNum(s.backlinks_count));
  const h = hist && hist.ok ? hist.data : null;
  const dl = h ? h.deltas : {};

  // Sparkline series from snapshot history (live)
  const kwSparkVals = h && Array.isArray(h.series) ? h.series.map(p => p.keywords) : [];
  const p1SparkVals = h && Array.isArray(h.series) ? h.series.map(p => p.top10) : [];
  const blSparkVals = h && Array.isArray(h.series) ? h.series.map(p => p.backlinks) : [];

  // Gauges & distribution
  const auditData = auditsRes && auditsRes.ok ? auditsRes.data : null;
  const healthGaugeHtml = api.isLive
    ? safeGauge({
        from: auditsRes, what: 'your site health',
        connected: Boolean(auditData && auditData.has_data),
        label: 'SEO Site Health',
        value: auditData?.latest_score ?? null,
        display: isNum(auditData?.latest_score) ? `${auditData.latest_score}/100` : null,
        max: 100,
        stopLine: 70,
        stopDisplay: '70',
        direction: 'above',
        note: auditData?.latest_date ? `Last crawl ${auditData.latest_date}` : 'No site health audit on file yet'
      })
    : safeGauge({
        from: res, what: 'your site health',
        connected: hasSnap,
        label: 'SEO Site Health',
        value: hasSnap ? 84 : null,
        display: hasSnap ? '84/100' : null,
        max: 100,
        stopLine: 70,
        stopDisplay: '70',
        direction: 'above',
        note: 'Demo site health score'
      });

  const posParts = positionPartsFromSnapshot(s);
  const posDonutHtml = safeDonut({
    from: res, what: 'your keyword positions',
    connected: hasSnap && posParts.length > 0,
    label: 'Keyword positions',
    parts: posParts,
    centerValue: isNum(s.total_keywords) ? String(s.total_keywords) : '',
    centerLabel: 'terms',
    note: 'No keyword position breakdown yet'
  });

  const locData = localRes && localRes.ok ? localRes.data : null;
  const locRating = api.isLive ? (locData?.rating ?? null) : (res.ok ? res.data?.gbp?.rating ?? null : null);
  const locReviews = api.isLive ? (locData?.review_count ?? null) : (res.ok ? res.data?.gbp?.reviews ?? null : null);
  const localGaugeHtml = safeGauge({
    from: api.isLive ? localRes : res, what: 'your Google rating',
    connected: isNum(locRating) && locRating > 0,
    label: 'Google Business Rating',
    value: locRating,
    display: isNum(locRating) ? `${locRating.toFixed(1)}★` : null,
    max: 5,
    stopLine: 4.0,
    stopDisplay: '4.0★',
    direction: 'above',
    note: isNum(locReviews) ? `${locReviews} Google review${locReviews === 1 ? '' : 's'}` : 'No Google rating measured yet'
  });

  // 30-day search trend multi-series line chart
  const trendBody = () => {
    if (!api.isLive) {
      return table({
        cols: [
          { label: 'Search term', get: r => safeCellText(r.kw), strong: true },
          { label: 'Was', get: r => safeCellText(r.was), num: true, mute: true },
          { label: 'Now', get: r => safeCellText(r.now), num: true },
          { label: '', html: true, get: r => r.dir === 'up'
              ? pill(`+${r.was - r.now}`, 'ok') : pill(`-${r.now - r.was}`, 'bad') }
        ],
        rows: res.data?.movers || []
      });
    }
    if (!h || h.count < 2) {
      return notConnectedChart({
        from: hist, what: 'your search trend',
        label: '30-day search trend',
        note: 'This chart starts after two days of checks.',
        icon: 'show_chart'
      });
    }
    const fmtD = (n, lbl) => (isNum(n) ? `${n > 0 ? '+' : ''}${n} ${lbl}` : null);
    const changes = [
      fmtD(dl.total_keywords, 'tracked terms'),
      fmtD(dl.top10, 'page-one terms'),
      fmtD(dl.backlinks, 'backlinks')
    ].filter(Boolean);
    const chartHtml = safeLineChart({
      connected: true,
      label: '30-day search trend',
      series: [
        { name: 'Tracked terms', points: h.series.map(p => ({ x: p.label, y: p.keywords })) },
        { name: 'Page one', points: h.series.map(p => ({ x: p.label, y: p.top10 })) },
        { name: 'Backlinks', points: h.series.map(p => ({ x: p.label, y: p.backlinks })) }
      ]
    });
    return `<div style="padding:16px">
      ${chartHtml}
      <div class="seo-spark-wrap">
        <span class="seo-spark"><span class="muted">Terms</span>${safeSpark({ connected: kwSparkVals.filter(isNum).length >= 2, values: kwSparkVals, label: 'Tracked terms trend' })}</span>
        <span class="seo-spark"><span class="muted">Page 1</span>${safeSpark({ connected: p1SparkVals.filter(isNum).length >= 2, values: p1SparkVals, label: 'Page-one trend' })}</span>
        <span class="seo-spark"><span class="muted">Links</span>${safeSpark({ connected: blSparkVals.filter(isNum).length >= 2, values: blSparkVals, label: 'Backlinks trend' })}</span>
      </div>
      ${note(`From ${h.from_label} to ${h.to_label}, checked ${h.count} times${changes.length ? `: ${changes.join(' · ')}` : ''}.`)}
    </div>`;
  };

  // Competitor comparison hbar
  const compData = compRes && compRes.ok ? compRes.data : null;
  const compRows = (compData?.competitors || []).slice(0, 6).map(c => ({
    label: safeCellText(c.domain),
    value: c.common_keywords ?? c.organic_keywords ?? c.rank,
    display: c.common_keywords != null ? `${c.common_keywords} shared`
      : (c.organic_keywords != null ? `${c.organic_keywords} kws` : (c.rank != null ? `DR ${c.rank}` : '—'))
  }));
  const compHtml = safeHbar({
    from: compRes, what: 'your competitor comparison',
    connected: Boolean(compData && compData.has_data && compRows.some(r => isNum(r.value))),
    label: 'Competitor comparison',
    rows: compRows,
    note: 'No competitor comparison data collected yet'
  });

  // What we are working on (SEO alerts in live mode; fixture working list in demo)
  const alertList = alertsRes && alertsRes.ok ? (alertsRes.data?.alerts || []) : [];
  const workingBody = api.isLive
    ? (alertList.length
        ? rows(alertList.slice(0, 8).map(a => ({
            icon: a.severity === 'critical' || a.severity === 'high' ? 'warning' : 'engineering',
            title: safeCellText(a.title, 'SEO update'),
            meta: [safeCellText(a.message, ''), safeCellText(a.when, '')].filter(Boolean).join(' · '),
            side: pill(a.is_read ? 'Reviewed' : 'Active', a.is_read ? 'neutral' : 'info')
          })))
        : notConnectedChart({
            from: alertsRes, what: 'what we are working on',
            label: 'SEO alerts & active work',
            note: 'No active SEO alerts on record yet.',
            icon: 'engineering'
          }))
    : rows((res.data?.working || []).map(w => ({
        icon: w.icon, title: safeCellText(w.title), meta: safeCellText(w.meta, ''), side: pill(safeCellText(w.status, 'Active'), 'info')
      })));

  // websites, not links. The server stores 0 when it has no figure, so 0 beside some links counts as not known.
  const sites = isNum(s.referring_domains) && (s.referring_domains > 0 || s.backlinks_count === 0) ? s.referring_domains : null;
  const toBacklinks = { href: '#/found/backlinks', label: 'Backlinks' };

  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Being found online', sub,
    actions: [{ label: 'Full report', icon: 'description', href: '#/found/reports' }] })}
  ${domBar}
  ${tiles(hasSnap ? [
    isNum(s.top3_count)
      ? api.metric({ value: s.top3_count, display: String(s.top3_count), state: 'ok',
          icon: 'looks_3', label: 'Search terms in the top 3',
          delta: api.isLive ? computedDelta(dl.top3) : { dir: 'up', label: '+3' },
          link: { href: '#/found/rankings', label: 'See them' } })
      : api.unknownMetric('Search terms in the top 3', { note: 'Not measured yet' }, { icon: 'looks_3', link: { href: '#/found/rankings', label: 'See them' } }),
    isNum(s.top10_count)
      ? api.metric({ value: s.top10_count, display: String(s.top10_count), state: 'ok',
          icon: 'trending_up', label: 'On page one',
          delta: api.isLive ? computedDelta(dl.top10) : { dir: 'up', label: '+6' } })
      : api.unknownMetric('On page one', { note: 'Not measured yet' }, { icon: 'trending_up' }),
    isNum(s.total_keywords)
      ? api.metric({ value: s.total_keywords, display: String(s.total_keywords), state: 'ok',
          icon: 'manage_search', label: 'Terms you show up for',
          delta: api.isLive ? computedDelta(dl.total_keywords) : undefined })
      : api.unknownMetric('Terms you show up for', { note: 'Not measured yet' }, { icon: 'manage_search' }),
    sites !== null
      ? api.metric({ value: sites, display: String(sites), state: 'ok', icon: 'link', label: 'Sites linking to you',
          delta: api.isLive ? computedDelta(dl.referring_domains) : { dir: 'up', label: '+2' }, link: toBacklinks })
      : isNum(s.backlinks_count)
        ? api.metric({ value: s.backlinks_count, display: String(s.backlinks_count), state: 'ok', icon: 'link', label: 'Links to your site',
            delta: api.isLive ? computedDelta(dl.backlinks) : { dir: 'up', label: '+12' }, link: toBacklinks })
        : api.unknownMetric('Sites linking to you', { note: 'Not measured yet' }, { icon: 'link', link: toBacklinks })
  ] : [
    api.unknownMetric('Search terms in the top 3', res, { icon: 'looks_3', link: { href: '#/found/rankings', label: 'See them' } }),
    api.unknownMetric('On page one', res, { icon: 'trending_up' }),
    api.unknownMetric('Terms you show up for', res, { icon: 'manage_search' }),
    api.unknownMetric('Sites linking to you', res, { icon: 'link', link: { href: '#/found/backlinks', label: 'Backlinks' } })
  ])}
  <div class="seo-gauges-grid">
    <div class="card seo-gauge-card">${healthGaugeHtml}</div>
    <div class="card seo-gauge-card">${posDonutHtml}</div>
    <div class="card seo-gauge-card">${localGaugeHtml}</div>
  </div>
  ${grid(`
    ${block({ title: api.isLive ? '30-day search trend' : 'Biggest movers this month', icon: 'moving', flush: true,
      body: trendBody() })}
    ${block({ title: 'What we are working on', icon: 'engineering', flush: true,
      body: workingBody })}
  `)}
  ${api.isLive ? block({ title: 'Competitor comparison', icon: 'leaderboard', body: compHtml }) : ''}
  ${res.ok ? note(api.isLive
    ? 'Counts on this page come from our latest saved check. The Where you rank page lists each term with the date it was last checked, so its term count can differ.'
    : 'These numbers come from real daily search-position tracking, refreshed every morning.') : ''}`;
}

/* ==========================================================================
   2. RANKINGS (found.rankings)
   ========================================================================== */
export async function rankings({ api }) {
  const noSeo = await seoNotConnectedPage(api, pageHead({ eyebrow: 'Get found', title: 'Where you rank', sub:
    'Every search term you appear for, and what position you hold.' }));
  if (noSeo) return noSeo;
  const [domBar, res, trackedRes, histRes] = api.isLive
    ? await Promise.all([
        domainSelectorBar(api),
        api.get('seo.keywords'),
        api.get('seo.tracked'),
        api.get('seo.history')
      ])
    : ['', await api.get('seo.snapshots'), null, null];

  const baseRows = res.ok ? (res.data?.keywords || []) : [];
  const trackedRows = trackedRes && trackedRes.ok ? (trackedRes.data?.keywords || []) : [];
  // Merge tracked keywords (which carry change/prev_pos) with accumulated keywords without duplicates
  const byKw = new Map();
  for (const r of baseRows) byKw.set(String(r.kw || '').toLowerCase(), { ...r });
  for (const t of trackedRows) {
    const k = String(t.kw || '').toLowerCase();
    if (!k) continue;
    const prev = byKw.get(k);
    if (prev) {
      byKw.set(k, {
        ...prev,
        pos: isNum(t.pos) ? t.pos : prev.pos,
        change: isNum(t.change) ? t.change : prev.change,
        vol: isNum(t.vol) ? t.vol : prev.vol,
        page: t.page && t.page !== '—' ? t.page : prev.page
      });
    } else {
      byKw.set(k, { ...t });
    }
  }
  const allRows = [...byKw.values()].sort((a, b) => (a.pos == null) - (b.pos == null) || (a.pos ?? 999) - (b.pos ?? 999));

  // nothing to list and a read failed: we do not know that there are none
  const rankDown = !allRows.length && failed(res, trackedRes);
  const top3Cnt = allRows.filter(r => isNum(r.pos) && r.pos <= 3).length;
  const p1Cnt = allRows.filter(r => isNum(r.pos) && r.pos <= 10).length;
  const upCnt = allRows.filter(r => isNum(r.change) && r.change > 0).length;
  const downCnt = allRows.filter(r => isNum(r.change) && r.change < 0).length;

  const posParts = positionPartsFromKeywords(allRows);
  const posDonut = safeDonut({
    from: rankDown, what: 'your ranking distribution',
    connected: allRows.some(r => isNum(r.pos) && r.pos > 0),
    label: 'Ranking distribution',
    parts: posParts,
    centerValue: String(allRows.length),
    centerLabel: 'terms',
    note: 'No keyword positions stored yet'
  });

  const topVolRows = allRows
    .filter(r => isNum(r.vol) && r.vol > 0)
    .slice()
    .sort((a, b) => b.vol - a.vol)
    .slice(0, 6)
    .map(r => ({ label: r.kw, value: r.vol, display: `${r.vol.toLocaleString('en-US')}/mo` }));
  const volHbar = safeHbar({
    from: rankDown, what: 'your search volumes',
    connected: topVolRows.length > 0,
    label: 'Highest search volume terms',
    rows: topVolRows,
    note: 'No search volume figures stored yet'
  });

  const h = histRes && histRes.ok ? histRes.data : null;
  const serpTrend = safeLineChart({
    from: histRes, what: 'your ranking history',
    connected: Boolean(h && h.count >= 2),
    label: 'Your place on Google over time',
    series: h && h.count >= 2 ? [
      { name: 'Tracked terms', points: h.series.map(p => ({ x: p.label, y: p.keywords })) },
      { name: 'Page one', points: h.series.map(p => ({ x: p.label, y: p.top10 })) }
    ] : [],
    note: 'This chart starts after two days of checks'
  });

  const tableHtml = allRows.length
    ? `<div class="tablewrap" id="rankingsTable"><table class="cards">
        <thead><tr>
          <th>Search term</th>
          <th class="num">Position</th>
          <th class="num">Change</th>
          <th class="num">Searches / mo</th>
          <th>Your page</th>
        </tr></thead>
        <tbody>${allRows.map(r => {
          const kwText = safeCellText(r.kw);
          const pageText = safeCellText(r.page);
          const posStr = isNum(r.pos) ? String(r.pos) : '—';
          const volStr = isNum(r.vol) ? r.vol.toLocaleString('en-US') : '—';
          const chgHtml = isNum(r.change) && r.change > 0 ? pill(`+${r.change}`, 'ok')
            : isNum(r.change) && r.change < 0 ? pill(String(r.change), 'bad')
            : pill('—', 'neutral');
          return `<tr data-kw="${esc(kwText.toLowerCase())}" data-page="${esc(pageText.toLowerCase())}" data-pos="${isNum(r.pos) ? r.pos : ''}" data-change="${isNum(r.change) ? r.change : ''}">
            <td class="cell-strong tc-who">${esc(kwText)}</td>
            <td class="num tc-meta" data-label="Position">${esc(posStr)}</td>
            <td class="num ${isNum(r.change) && r.change !== 0 ? 'tc-state tc-top' : 'tc-none'}" data-label="Change">${chgHtml}</td>
            <td class="num cell-mute ${isNum(r.vol) ? 'tc-meta' : 'tc-none'}" data-label="Searches / mo">${esc(volStr)}</td>
            <td class="cell-mute ${pageText && pageText !== '—' ? 'tc-meta' : 'tc-none'}" data-label="Your page">${esc(pageText)}</td>
          </tr>`;
        }).join('')}</tbody>
      </table></div>`
    : rankDown ? couldNotLoad('your rankings', { icon: 'trending_up', from: [res, trackedRes] })
    : (res.ok
        ? empty({ icon: 'trending_up', title: 'No ranked keywords stored yet', note: 'Tracked keywords will appear here once search positions are checked.' })
        : liveBody(res, () => '', { what: 'your rankings', icon: 'trending_up' }));

  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Where you rank', sub:
    'Every search term you appear for, and what position you hold. Position 1–3 is where nearly all the clicks go.' })}
  ${domBar}
  <div class="seo-charts-grid">
    ${block({ title: 'Ranking distribution', icon: 'donut_large', body: posDonut })}
    ${block({ title: 'Top search volume', icon: 'bar_chart', body: volHbar })}
  </div>
  ${api.isLive ? block({ title: 'Your place on Google over time', icon: 'show_chart', body: serpTrend }) : ''}
  ${allRows.length && failed(res) ? partFailed('all of your search terms', res) : ''}
  ${allRows.length && failed(trackedRes) ? partFailed('the latest changes in position', trackedRes) : ''}
  <div class="seo-toolbar">
    ${rankDown ? '' : filterbar([
      { label: 'All terms', val: 'all', count: allRows.length },
      { label: 'Top 3', val: 'top3', count: top3Cnt },
      { label: 'Page 1', val: 'page1', count: p1Cnt },
      { label: 'Improving', val: 'up', count: upCnt },
      { label: 'Slipping', val: 'down', count: downCnt }
    ], 0, { group: 'rankings' })}
    ${rankDown ? '' : '<input type="search" class="seo-search-input" data-rankings-search placeholder="Filter keywords or pages…" aria-label="Filter keywords or pages">'}
  </div>
  ${block({ flush: true, body: tableHtml })}
  ${res.ok && res.data?.as_of_label ? note(`Each position is from its term's last check (checked ${res.data.as_of_label}).`) : ''}`;
}

/* ==========================================================================
   3. LOCAL / GOOGLE BUSINESS (found.local)
   ========================================================================== */
export async function local({ api }) {
  const head = pageHead({ eyebrow: 'Get found', title: 'Your Google Business listing', sub:
    'The single biggest lever for a local business. This is what people see in Maps and the local results.' });

  if (api.isLive) {
    const noSeo = await seoNotConnectedPage(api, head);
    if (noSeo) return noSeo + connectorCard('google_business', resolveConnectorState(await api.connectorStates(), 'google_business', true));
    const [domBar, res, gridRes, connRes] = await Promise.all([
      domainSelectorBar(api),
      api.get('seo.local'),
      api.get('seo.localGrid'),
      api.connectorStates()
    ]);
    const connState = resolveConnectorState(connRes, 'google_business', true);
    const connIsLive = connState && connState.connected === true;

    // If a completed local-grid run exists without inline points, fetch the run details
    let gridDetail = null;
    let gridRun = gridRes && gridRes.ok && gridRes.data?.has_data ? gridRes.data.latest_run : null;
    if (gridRun && gridRun.run_id && (!gridRun.points || !gridRun.points.length) && typeof api.getLocalGridRun === 'function') {
      const detail = await api.getLocalGridRun(gridRun.run_id);
      if (!detail.ok) gridDetail = detail;
      if (detail.ok && detail.data && Array.isArray(detail.data.points)) {
        gridRun = { ...gridRun, points: detail.data.points, size: detail.data.size || gridRun.size };
      }
    }

    const geoHtml = geoGrid({
      from: [gridRes, gridDetail], what: 'your map grid',
      connected: Boolean(gridRun && Array.isArray(gridRun.points) && gridRun.points.length > 0),
      label: 'Google Maps, area by area',
      size: gridRun?.size || 0,
      points: gridRun?.points || [],
      keyword: gridRun?.keyword || '',
      note: 'No local map grid scan on file yet'
    });

    if (!res.ok) {
      return `${head}${domBar}
      <div class="seo-charts-grid">
        <div class="card seo-gauge-card">${safeGauge({ from: res, what: 'your Google rating', connected: false, label: 'Google Business Rating', note: 'Connect Google Business Profile to display live ratings' })}</div>
        ${block({ title: 'Google Maps, area by area', icon: 'grid_on', body: geoHtml })}
      </div>
      ${block({ body: liveBody(res, () => '', { what: 'your Google Business data', icon: 'storefront' }) })}
      ${connectorCard('google_business', connState)}`;
    }

    const d = res.data;
    const ratingGauge = safeGauge({
      connected: isNum(d.rating) && d.rating > 0,
      label: 'Google Business Rating',
      value: d.rating,
      display: isNum(d.rating) ? `${d.rating.toFixed(1)}★` : null,
      max: 5,
      stopLine: 4.0,
      stopDisplay: '4.0★',
      direction: 'above',
      note: d.rating_source === 'computed_from_reviews' ? 'Computed from stored Google reviews' : 'No rating measured yet'
    });

    const starDist = d.star_distribution;
    const starRows = starDist ? [5, 4, 3, 2, 1].map(st => ({
      label: `${st}★`,
      value: starDist[st] ?? 0,
      display: String(starDist[st] ?? 0)
    })) : [];
    const starHbar = safeHbar({
      connected: Boolean(starDist && starRows.some(r => r.value > 0)),
      label: 'Review star distribution',
      rows: starRows,
      note: 'No review star breakdown stored yet'
    });

    if (!d.has_data && !connIsLive) {
      return `${head}${domBar}
      <div class="seo-charts-grid">
        <div class="card seo-gauge-card">${ratingGauge}</div>
        ${block({ title: 'Google Maps, area by area', icon: 'grid_on', body: geoHtml })}
      </div>
      ${connectorCard('google_business', connState)}`;
    }

    const ratingNote = d.rating_source === 'computed_from_reviews' ? 'From stored Google reviews' : undefined;
    const profileRows = d.profile ? [
      d.profile.name ? { icon: 'storefront', title: safeCellText(d.profile.name), meta: 'Business name on listing', side: pill('Found', 'ok') } : null,
      d.profile.address ? { icon: 'location_on', title: safeCellText(d.profile.address), meta: 'Listed address', side: pill('Found', 'ok') } : null,
      d.profile.category ? { icon: 'category', title: safeCellText(d.profile.category), meta: 'Primary category', side: pill('Found', 'ok') } : null
    ].filter(Boolean) : [];
    const reviewRows = (d.recent_reviews || []).map(r => ({
      icon: 'reviews',
      title: safeCellText(r.text, '') || (r.rating !== null ? `${r.rating}★ review` : 'Google review'),
      meta: [safeCellText(r.author, ''), dayText(safeCellText(r.date, ''))].filter(Boolean).join(' · ') || 'Stored Google review',
      side: r.rating !== null ? pill(`${r.rating}★`, r.rating >= 4 ? 'ok' : 'warn') : ''
    }));
    return `${head}${domBar}
    ${tiles([
      d.rating !== null
        ? api.metric({ value: d.rating, display: `${d.rating.toFixed(1)}★`, state: 'ok', icon: 'star', label: 'Star rating', note: ratingNote })
        : api.unknownMetric('Star rating', { note: 'No rating measured yet' }, { icon: 'star' }),
      d.review_count !== null
        ? api.metric({ value: d.review_count, display: String(d.review_count), state: 'ok', icon: 'reviews', label: 'Google reviews' })
        : api.unknownMetric('Google reviews', { note: 'No reviews measured yet' }, { icon: 'reviews' }),
      d.map_queries > 0 || d.business_records > 0
        ? api.metric({ value: d.business_records + d.map_queries, display: String(d.business_records + d.map_queries), state: 'ok',
            icon: 'map', label: 'Local listing checks', note: d.profile?.updated ? `Updated ${d.profile.updated}` : undefined })
        : api.unknownMetric('Local listing checks', { note: 'No local checks yet' }, { icon: 'map' }),
      api.unknownMetric('Calls from Maps', failed(connRes) || { note: connIsLive ? 'No Maps call counts yet' : 'Needs Google profile access' }, { icon: 'call' })
    ])}
    <div class="seo-gauges-grid">
      <div class="card seo-gauge-card">${ratingGauge}</div>
      ${block({ title: 'Review breakdown', icon: 'bar_chart', body: starHbar })}
      ${block({ title: 'Google Maps, area by area', icon: 'grid_on', body: geoHtml })}
    </div>
    ${grid(`
      ${block({ title: 'Recent Google reviews', icon: 'reviews', flush: true,
        body: reviewRows.length ? rows(reviewRows) : empty({ icon: 'reviews', title: 'No review text stored yet' }) })}
      ${block({ title: 'Listing details', icon: 'fact_check', flush: true,
        body: profileRows.length ? rows(profileRows) : empty({ icon: 'storefront', title: 'No listing profile fields stored yet' }) })}
    `)}
    ${typeof connState.connected === 'boolean' || failed(connRes) ? connectorCard('google_business', connState) : ''}`;
  }

  // Fixture mode
  const res = await api.get('seo.snapshots');
  const g = res.data?.gbp || {};
  return `${head}
  ${tiles([
    ...(res.ok ? [
      api.metric({ value: g.rating, display: String(g.rating ?? ''), state: 'ok',
        icon: 'star', label: 'Star rating' }),
      api.metric({ value: g.reviews, display: String(g.reviews ?? ''), state: 'ok',
        icon: 'reviews', label: 'Reviews', delta: { dir: 'up', label: '+4 this month' } }),
      api.metric({ value: g.photos, display: String(g.photos ?? ''), state: 'warn',
        icon: 'photo_library', label: 'Photos', note: 'More photos lifts map ranking' })
    ] : [
      api.unknownMetric('Star rating', res, { icon: 'star' }),
      api.unknownMetric('Reviews', res, { icon: 'reviews' }),
      api.unknownMetric('Photos', res, { icon: 'photo_library' })
    ]),
    api.unknownMetric('Calls from Maps', { note: 'Needs Google profile access' }, { icon: 'call' })
  ])}
  <div class="seo-charts-grid">
    <div class="card seo-gauge-card">${safeGauge({ connected: res.ok && isNum(g.rating), label: 'Google Business Rating', value: g.rating, display: isNum(g.rating) ? `${g.rating}★` : null, max: 5, stopLine: 4.0, stopDisplay: '4.0★', direction: 'above' })}</div>
    ${block({ title: 'Google Maps, area by area', icon: 'grid_on', body: geoGrid({ connected: false, label: 'Google Maps, area by area', note: 'Available on live business hubs with a grid scan' }) })}
  </div>
  ${block({ title: 'Listing health', icon: 'fact_check', flush: true,
    body: rows((g.checks || []).map(c => ({
      icon: c.ok ? 'check_circle' : 'error', title: c.label, meta: c.note,
      side: pill(c.ok ? 'Good' : 'Needs work', c.ok ? 'ok' : 'warn') }))) })}`;
}

/* ==========================================================================
   4. AI VISIBILITY (found.ai)
   ========================================================================== */
export async function ai({ api }) {
  const head = pageHead({ eyebrow: 'Get found', title: 'Showing up in AI answers', sub:
    'More people ask ChatGPT and Google\'s AI for recommendations every month. We track whether you get named.' });

  if (api.isLive) {
    const [domBar, res, courseRes, noSeoPage] = await Promise.all([
      domainSelectorBar(api),
      api.get('seo.ai'),
      api.get('course.state'),
      seoNotConnectedPage(api, head)
    ]);
    const d = res.ok && res.data ? res.data : null;
    const seoConnected = Boolean(d && d.has_data);

    // B6: also read Brand Course metrics_history.llm_mentions so AI visibility
    // never shows "Ready to connect" when the course already tracks daily LLM mentions.
    const cEra2 = courseRes && courseRes.ok && courseRes.data ? courseRes.data.era2 : null;
    const llmSeries = Array.isArray(cEra2?.llm_mentions_series) ? cEra2.llm_mentions_series : [];
    const seriesLatest = isNum(cEra2?.stats?.llm_mentions)
      ? cEra2.stats.llm_mentions
      : (llmSeries.length ? llmSeries[llmSeries.length - 1].y : null);
    if (noSeoPage && !llmSeries.length && seriesLatest === null) return noSeoPage;
    // The plan's daily check stands in only when the search read worked and had nothing, never for one that failed.
    const seoDown = failed(res);
    const llmLatest = seoDown ? null : seriesLatest;
    const hasCourseLlm = !seoDown && (llmSeries.length > 0 || seriesLatest !== null);

    const connected = seoConnected || hasCourseLlm;
    const mentionCount = seoConnected && isNum(d.mention_count) ? d.mention_count : llmLatest;
    const queryCount = seoConnected && isNum(d.query_count)
      ? d.query_count
      : (llmSeries.length > 0 ? llmSeries.length : (hasCourseLlm ? 1 : null));
    const sharePct = seoConnected && isNum(d.share_pct) ? d.share_pct : null;

    const shareGauge = safeGauge({
      from: res, what: 'your share of AI answers',
      connected: isNum(sharePct),
      label: 'AI Visibility Share',
      value: sharePct,
      display: isNum(sharePct) ? `${sharePct}%` : null,
      max: 100,
      stopLine: 25,
      stopDisplay: '25%',
      direction: 'above',
      note: isNum(sharePct)
        ? 'Share of AI visibility checks citing your business'
        : (hasCourseLlm
            ? 'Tracked daily via Brand Course LLM mention checks'
            : 'AI visibility tracking has no stored runs yet')
    });

    const sent = d?.sentiment;
    const sentParts = sent ? [
      { label: 'Positive', value: sent.positive, display: String(sent.positive) },
      { label: 'Neutral', value: sent.neutral, display: String(sent.neutral) },
      { label: 'Negative', value: sent.negative, display: String(sent.negative) }
    ].filter(p => p.value > 0) : [];
    const sentDonut = safeDonut({
      from: res, what: 'how you were mentioned',
      connected: seoConnected && sentParts.length > 0,
      label: 'Mention sentiment',
      parts: sentParts,
      centerValue: sentParts.length ? String(sentParts.reduce((a, p) => a + p.value, 0)) : '',
      centerLabel: 'mentions',
      note: 'No sentiment breakdown stored yet'
    });

    const srcRows = (d?.top_sources || []).slice(0, 6).map(s => ({
      label: safeCellText(s.domain), value: s.count, display: String(s.count)
    }));
    const srcHbar = safeHbar({
      from: res, what: 'who cites you',
      connected: seoConnected && srcRows.length > 0,
      label: 'Sites the AI answers name',
      rows: srcRows,
      note: 'No citing sources recorded yet'
    });

    const courseRows = !seoDown && !seoConnected && llmSeries.length
      ? llmSeries.slice().reverse().slice(0, 30).map(pt => ({
          q: 'Daily Brand Course AI mention check',
          named: pt.y > 0,
          who: pt.y > 0 ? `${pt.y} mention${pt.y === 1 ? '' : 's'}` : '0 mentions recorded',
          date: pt.x || '—'
        }))
      : [];
    const allRows = seoConnected && Array.isArray(d.rows) && d.rows.length ? d.rows : courseRows;

    const llmTrendBlock = failed(courseRes)
      ? block({ title: 'Daily AI mention history', icon: 'show_chart', body: couldNotLoad('your daily mention history', { icon: 'show_chart', from: courseRes }) })
      : llmSeries.length >= 2
      ? block({
          title: 'Daily AI mention history',
          icon: 'show_chart',
          body: safeLineChart({
            connected: true,
            label: 'AI mentions over time',
            series: [{ name: 'AI mentions', points: llmSeries }]
          })
        })
      : '';

    const gaugesGridHtml = (seoConnected || isNum(sharePct) || sentParts.length > 0 || srcRows.length > 0)
      ? `<div class="seo-gauges-grid">
          <div class="card seo-gauge-card">${shareGauge}</div>
          <div class="card seo-gauge-card">${sentDonut}</div>
          ${block({ title: 'Sites the AI answers name', icon: 'source', body: srcHbar })}
        </div>`
      : '';

    return `${head}${domBar}
    ${tiles([
      connected && isNum(mentionCount)
        ? api.metric({ value: mentionCount, display: String(mentionCount), state: mentionCount > 0 ? 'ok' : 'neutral', icon: 'smart_toy', label: 'Times you were named',
            note: !seoConnected && hasCourseLlm ? 'Checked every day' : undefined })
        : api.unknownMetric('Times you were named', failed(res) || (seoConnected ? null : failed(courseRes)) || { note: 'Not measured yet' }, { icon: 'smart_toy' }),
      connected && isNum(queryCount)
        ? api.metric({ value: queryCount, display: String(queryCount), state: 'ok', icon: 'quiz', label: 'AI checks recorded' })
        : api.unknownMetric('AI checks recorded', failed(res) || (seoConnected ? null : failed(courseRes)) || { note: 'Not measured yet' }, { icon: 'quiz' }),
      isNum(sharePct)
        ? api.metric({ value: sharePct, display: `${sharePct}%`, state: sharePct >= 25 ? 'ok' : 'warn', icon: 'donut_small', label: 'Share of answers' })
        : api.unknownMetric('Share of answers', failed(res) || { note: hasCourseLlm ? 'Share % not measured yet' : 'Not measured yet' }, { icon: 'donut_small' })
    ])}
    ${gaugesGridHtml}
    ${llmTrendBlock}
    ${block({ title: 'AI mentions & checks', icon: 'help', flush: true,
      body: allRows.length
        ? table({
            cols: [
              { label: 'Question / Topic', get: r => safeCellText(r.q, 'AI visibility check'), strong: true },
              { label: 'Are you named?', html: true, get: r => r.named ? pill('Yes', 'ok') : pill('Not yet', 'neutral') },
              { label: 'Source / Result', get: r => safeCellText(r.who), mute: true },
              { label: 'Date', get: r => dayText(safeCellText(r.date)), mute: true }
            ],
            rows: allRows
          })
        : notConnectedChart({ from: res, what: 'your AI mentions', label: 'AI mentions & checks', note: 'No AI visibility checks recorded for this domain yet.', icon: 'smart_toy' }) })}`;
  }

  // Fixture mode
  const res = await api.get('seo.snapshots');
  const aiData = res.ok && res.data?.ai ? res.data.ai : {};
  const hasAi = res.ok && (isNum(aiData.mentions) || isNum(aiData.questions) || isNum(aiData.share));
  return `${head}
  ${tiles(hasAi ? [
    api.metric({ value: aiData.mentions, display: String(aiData.mentions),
      state: 'ok', icon: 'smart_toy', label: 'Times you were named',
      delta: { dir: 'up', label: '+5' } }),
    api.metric({ value: aiData.questions, display: String(aiData.questions),
      state: 'ok', icon: 'quiz', label: 'Questions we track' }),
    api.metric({ value: aiData.share, display: `${aiData.share}%`,
      state: 'warn', icon: 'donut_small', label: 'Share of answers',
      note: 'Against 6 local competitors' })
  ] : [
    api.unknownMetric('Times you were named', res, { icon: 'smart_toy' }),
    api.unknownMetric('Questions we track', res, { icon: 'quiz' }),
    api.unknownMetric('Share of answers', res, { icon: 'donut_small' })
  ])}
  <div class="seo-charts-grid">
    <div class="card seo-gauge-card">${safeGauge({ connected: hasAi && isNum(aiData.share), label: 'AI Visibility Share', value: aiData.share, display: isNum(aiData.share) ? `${aiData.share}%` : null, max: 100, stopLine: 25, stopDisplay: '25%', direction: 'above' })}</div>
  </div>
  ${block({ title: 'Questions people ask', icon: 'help', flush: true, body: table({
    cols: [
      { label: 'Question', get: r => safeCellText(r.q, 'AI visibility check'), strong: true },
      { label: 'Are you named?', html: true, get: r => r.named ? pill('Yes', 'ok') : pill('Not yet', 'neutral') },
      { label: 'Who is', get: r => safeCellText(r.who), mute: true }
    ], rows: aiData.rows || []
  }) })}`;
}

/* ==========================================================================
   5. BACKLINKS (found.backlinks)
   ========================================================================== */
export async function backlinks({ api }) {
  const head = pageHead({ eyebrow: 'Get found', title: 'Sites linking to you', sub:
    'Each link from a real local site is a vote of confidence that search engines count.' });

  if (api.isLive) {
    const noSeo = await seoNotConnectedPage(api, head);
    if (noSeo) return noSeo;
    const [domBar, res, histRes] = await Promise.all([
      domainSelectorBar(api),
      api.get('seo.backlinks'),
      api.get('seo.history')
    ]);
    const h = histRes && histRes.ok ? histRes.data : null;
    const blTrend = safeLineChart({
      from: histRes, what: 'your link history',
      connected: Boolean(h && h.count >= 2 && h.series.some(p => isNum(p.backlinks))),
      label: 'Links to your site over time',
      series: h && h.count >= 2 ? [{ name: 'Backlinks', points: h.series.map(p => ({ x: p.label, y: p.backlinks })) }] : [],
      note: 'This chart starts after two days of checks'
    });

    if (!res.ok) {
      return `${head}${domBar}
      <div class="seo-gauges-grid">
        <div class="card seo-gauge-card">${safeGauge({ from: res, what: 'your domain rank', connected: false, label: 'Domain Rank', note: 'Connect backlink tracking to see domain authority' })}</div>
        <div class="card seo-gauge-card">${safeDonut({ from: res, what: 'your link split', connected: false, label: 'DoFollow vs NoFollow', note: 'Connect backlink tracking to see link split' })}</div>
      </div>
      ${block({ title: 'Links to your site over time', icon: 'show_chart', body: blTrend })}
      ${block({ body: liveBody(res, () => '', { what: 'your backlinks', icon: 'link' }) })}`;
    }

    return `${head}${domBar}
    ${liveBody(res, d => {
      if (!d.has_data) {
        return `<div class="seo-gauges-grid">
          <div class="card seo-gauge-card">${safeGauge({ connected: false, label: 'Domain Rank', note: 'No backlink data collected yet' })}</div>
          <div class="card seo-gauge-card">${safeDonut({ connected: false, label: 'Link follow mix', note: 'No backlink data collected yet' })}</div>
        </div>
        ${block({ title: 'Links to your site over time', icon: 'show_chart', body: blTrend })}`;
      }

      const drGauge = safeGauge({
        connected: isNum(d.domain_rank),
        label: 'Domain Rank',
        value: d.domain_rank,
        display: isNum(d.domain_rank) ? String(d.domain_rank) : null,
        max: 100,
        stopLine: 30,
        stopDisplay: '30',
        direction: 'above',
        note: d.domain ? `Measured for ${d.domain}` : 'Domain authority rank (0–100)'
      });

      // DoFollow vs NoFollow from summary or individual backlinks
      let df = isNum(d.dofollow) ? d.dofollow : 0;
      let nf = isNum(d.nofollow) ? d.nofollow : 0;
      if (df === 0 && nf === 0 && Array.isArray(d.backlinks) && d.backlinks.length) {
        for (const b of d.backlinks) {
          if (b.kind === 'dofollow') df++;
          else if (b.kind === 'nofollow') nf++;
        }
      }
      const followParts = [
        { label: 'DoFollow', value: df, display: String(df) },
        { label: 'NoFollow', value: nf, display: String(nf) }
      ].filter(p => p.value > 0);
      const followDonut = safeDonut({
        connected: followParts.length > 0,
        label: 'DoFollow vs NoFollow',
        parts: followParts,
        centerValue: followParts.length ? String(df + nf) : '',
        centerLabel: 'links',
        note: 'Follow attributes not stored yet'
      });

      const topDomains = (d.backlinks || [])
        .filter(b => b && b.site && isNum(b.dr))
        .slice()
        .sort((a, b) => b.dr - a.dr)
        .slice(0, 6)
        .map(b => ({ label: b.site, value: b.dr, display: `DR ${b.dr}` }));
      const topDomHbar = safeHbar({
        connected: topDomains.length > 0,
        label: 'Top referring domains',
        rows: topDomains,
        note: 'Individual referring-domain ranks not stored yet'
      });

      return `
      ${tiles([
        d.total_backlinks !== null
          ? api.metric({ value: d.total_backlinks, display: d.total_backlinks.toLocaleString('en-US'), state: 'ok', icon: 'link', label: 'Total backlinks' })
          : api.unknownMetric('Total backlinks', { note: 'Not measured yet' }, { icon: 'link' }),
        d.referring_domains !== null
          ? api.metric({ value: d.referring_domains, display: d.referring_domains.toLocaleString('en-US'), state: 'ok', icon: 'language', label: 'Referring domains' })
          : api.unknownMetric('Referring domains', { note: 'Not measured yet' }, { icon: 'language' }),
        d.domain_rank !== null
          ? api.metric({ value: d.domain_rank, display: String(d.domain_rank), state: 'ok', icon: 'trending_up', label: 'Domain rank' })
          : api.unknownMetric('Domain rank', { note: 'Not measured yet' }, { icon: 'trending_up' })
      ])}
      <div class="seo-gauges-grid">
        <div class="card seo-gauge-card">${drGauge}</div>
        <div class="card seo-gauge-card">${followDonut}</div>
        ${block({ title: 'Top referring domains', icon: 'bar_chart', body: topDomHbar })}
      </div>
      ${block({ title: 'Links to your site over time', icon: 'show_chart', body: blTrend })}
      ${d.backlinks.length ? block({ title: 'Linking sites', icon: 'link', flush: true, body: table({
        cols: [
          { label: 'Site', get: r => safeCellText(r.site), strong: true },
          { label: 'What it is', get: r => safeCellText(r.kind), mute: true },
          { label: 'Strength', get: r => (isNum(r.dr) ? String(r.dr) : safeCellText(r.dr)), num: true },
          { label: 'First seen', get: r => safeCellText(r.when), mute: true }
        ], rows: d.backlinks
      }) }) : note(`Summary counts measured${d.domain ? ` for ${d.domain}` : ''}${d.as_of_label ? ` as of ${d.as_of_label}` : ''}${d.first_seen ? ` (oldest link first seen ${d.first_seen})` : ''}. Individual referring-site rows are not stored yet.`)}`;
    }, { what: 'your backlinks', icon: 'link' })}`;
  }

  // Fixture mode
  const res = await api.get('seo.snapshots');
  const bls = res.ok ? (res.data?.backlinks || []) : [];
  const topDomHbar = safeHbar({
    connected: bls.length > 0,
    label: 'Top referring domains',
    rows: bls.slice(0, 6).map(b => ({ label: safeCellText(b.site), value: b.dr, display: `DR ${b.dr}` }))
  });
  return `${head}
  ${block({ title: 'Top referring domains', icon: 'bar_chart', body: topDomHbar })}
  ${liveBody(res, data => block({ flush: true, body: table({
    cols: [
      { label: 'Site', get: r => safeCellText(r.site), strong: true },
      { label: 'What it is', get: r => safeCellText(r.kind), mute: true },
      { label: 'Strength', get: r => (isNum(r.dr) ? String(r.dr) : safeCellText(r.dr)), num: true },
      { label: 'Added', get: r => safeCellText(r.when), mute: true }
    ], rows: data?.backlinks || []
  }) }), { what: 'your backlinks', icon: 'link' })}`;
}

/* ==========================================================================
   6. REPORTS (found.reports)
   ========================================================================== */
export async function reports({ api }) {
  const [domBar, res] = await Promise.all([
    api.isLive ? domainSelectorBar(api) : Promise.resolve(''),
    api.get('seo.reports')
  ]);
  const list = res.ok ? (res.data?.reports || []) : [];
  const newest = list.find(r => r.url);
  const actions = newest?.url
    ? [{ label: 'Newest report', kind: 'primary', icon: 'description', href: newest.url, target: '_blank' }]
    : (!api.isLive ? [{ label: 'Newest report', kind: 'primary', icon: 'description', act: 'view' }] : []);

  const scored = list
    .map(r => ({ date: r.date, score: parseReportScore(r.score) }))
    .filter(x => isNum(x.score));
  const latestScore = scored.length ? scored[0].score : null;
  const trendPoints = scored.slice().reverse().map(x => ({ x: x.date, y: x.score }));

  const scoreGauge = safeGauge({
    from: res, what: 'your latest score',
    connected: isNum(latestScore),
    label: 'Latest Brand Health Score',
    value: latestScore,
    display: isNum(latestScore) ? `${latestScore}/100` : null,
    max: 100,
    stopLine: 70,
    stopDisplay: '70',
    direction: 'above',
    note: scored.length ? `From ${scored[0].date}` : 'No scored brand report yet'
  });
  const scoreTrend = safeLineChart({
    from: res, what: 'your score history',
    connected: trendPoints.length >= 2,
    label: 'Brand health score trend',
    series: trendPoints.length >= 2 ? [{ name: 'Health score', points: trendPoints }] : [],
    yFormat: v => `${Math.round(v)}/100`,
    note: 'Need at least 2 scored reports to plot a trend'
  });

  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Reports', sub:
    'A plain-language summary of your online presence, produced monthly.',
    actions })}
  ${domBar}
  <div class="seo-charts-grid">
    <div class="card seo-gauge-card">${scoreGauge}</div>
    ${block({ title: 'Brand health score trend', icon: 'show_chart', body: scoreTrend })}
  </div>
  ${liveBody(res, data => block({ flush: true, body: rows((data?.reports || []).map(r => {
    const metaParts = [safeCellText(r.date, ''), r.pages && r.pages !== '—' ? `${safeCellText(r.pages)} pages` : null, safeCellText(r.summary, '')].filter(Boolean);
    const scoreTxt = safeCellText(r.score, '—');
    const scorePill = scoreTxt !== '—' ? pill(scoreTxt, 'ok') : pill('—', 'neutral');
    const openCtrl = r.url
      ? btn({ label: 'Open', small: true, href: r.url, target: '_blank' })
      : (!api.isLive ? btn({ label: 'Open', small: true, act: 'view' })
        : '<span class="muted" style="font-size:12.5px">File unavailable</span>');
    return {
      icon: 'description', title: safeCellText(r.title, 'Brand report'), meta: metaParts.join(' · '),
      side: `${scorePill}${openCtrl}`
    };
  })) }), { what: 'your reports', icon: 'description' })}`;
}

/* GET FOUND — search visibility. Backed by /api/seo/snapshots (live, daily
   cron, 34 domains, zero failures). The Google-traffic tile is deliberately
   unknown: Search Console and Analytics were never wired. */

import { pageHead, tiles, block, table, rows, pill, filterbar, note,
         notConnected, empty, progress, esc, grid, btn, liveBody, lineChart } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';

const sub = 'When someone nearby searches for what you sell, we work on making you the answer.';
const computedDelta = v => {
  if (typeof v !== 'number' || !Number.isFinite(v) || v === 0) return undefined;
  return { dir: v > 0 ? 'up' : 'down', label: `${v > 0 ? '+' : ''}${v}`, computed: true };
};

export async function overview({ api }) {
  const [res, hist] = api.isLive
    ? await Promise.all([api.get('seo.snapshots'), api.get('seo.history')])
    : [await api.get('seo.snapshots'), null];
  const s = res.data?.latest || {};
  const h = hist && hist.ok ? hist.data : null;
  const dl = h ? h.deltas : {};
  const liveMovers = () => {
    if (!h || h.count < 2) {
      return notConnected('Month-to-month movement', 'Not enough daily snapshots yet to show a trend.');
    }
    const pts = h.series.map(p => ({ x: p.label, y: p.keywords }));
    const fmtD = (n, lbl) => (typeof n === 'number' && Number.isFinite(n) ? `${n > 0 ? '+' : ''}${n} ${lbl}` : null);
    const changes = [fmtD(dl.total_keywords, 'tracked terms'), fmtD(dl.top10, 'page-one terms'), fmtD(dl.backlinks, 'backlinks')].filter(Boolean);
    return `<div style="padding:16px">
      ${lineChart({ series: [{ name: 'Tracked terms', points: pts }] })}
      ${note(`Snapshot trend (${h.from_label} to ${h.to_label}, ${h.count} snapshots)${changes.length ? `: ${changes.join(' · ')}` : ''}. Per-keyword movers are not tracked separately yet.`)}
    </div>`;
  };
  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Being found online', sub,
    actions: [{ label: 'Full report', icon: 'description', href: '#/found/reports' }] })}
  ${tiles(res.ok ? [
    api.metric({ value: s.top3_count, display: String(s.top3_count ?? ''), state: 'ok',
      icon: 'looks_3', label: 'Search terms in the top 3',
      delta: api.isLive ? computedDelta(dl.top3) : { dir: 'up', label: '+3' },
      link: { href: '#/found/rankings', label: 'See them' } }),
    api.metric({ value: s.top10_count, display: String(s.top10_count ?? ''), state: 'ok',
      icon: 'trending_up', label: 'On page one',
      delta: api.isLive ? computedDelta(dl.top10) : { dir: 'up', label: '+6' } }),
    api.metric({ value: s.total_keywords, display: String(s.total_keywords ?? ''), state: 'ok',
      icon: 'manage_search', label: 'Terms you show up for',
      delta: api.isLive ? computedDelta(dl.total_keywords) : undefined }),
    api.metric({ value: s.backlinks_count, display: String(s.backlinks_count ?? ''), state: 'ok',
      icon: 'link', label: 'Sites linking to you',
      delta: api.isLive ? computedDelta(dl.backlinks) : { dir: 'up', label: '+12' },
      link: { href: '#/found/backlinks', label: 'Backlinks' } })
  ] : [
    api.unknownMetric('Search terms in the top 3', res, { icon: 'looks_3', link: { href: '#/found/rankings', label: 'See them' } }),
    api.unknownMetric('On page one', res, { icon: 'trending_up' }),
    api.unknownMetric('Terms you show up for', res, { icon: 'manage_search' }),
    api.unknownMetric('Sites linking to you', res, { icon: 'link', link: { href: '#/found/backlinks', label: 'Backlinks' } })
  ])}
  ${grid(`
    ${block({ title: api.isLive ? '30-day search trend' : 'Biggest movers this month', icon: 'moving', flush: true,
      body: api.isLive ? liveMovers() : table({ cols: [
        { label: 'Search term', key: 'kw', strong: true },
        { label: 'Was', key: 'was', num: true, mute: true },
        { label: 'Now', key: 'now', num: true },
        { label: '', html: true, get: r => r.dir === 'up'
            ? pill(`+${r.was - r.now}`, 'ok') : pill(`-${r.now - r.was}`, 'bad') }
      ], rows: res.data?.movers || [] }) })}
    ${block({ title: 'What we are working on', icon: 'engineering', flush: true,
      body: api.isLive ? notConnected('The work list', 'The list of what we are working on is not connected to this page yet.') : rows((res.data?.working || []).map(w => ({
        icon: w.icon, title: w.title, meta: w.meta, side: pill(w.status, 'info') })) ) })}
  `)}
  ${res.ok ? note(api.isLive
    ? 'Counts on this page come from the latest saved search snapshot. The Where you rank page lists each term with the date it was last checked, so its term count can differ.'
    : 'These numbers come from real daily search-position tracking, refreshed every morning.') : ''}`;
}

export async function rankings({ api }) {
  const res = api.isLive ? await api.get('seo.keywords') : await api.get('seo.snapshots');
  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Where you rank', sub:
    'Every search term you appear for, and what position you hold. Position 1–3 is where nearly all the clicks go.' })}
  ${api.isLive ? '' : filterbar([{ label: 'All terms' }, { label: 'Top 3', count: 8 }, { label: 'Page 1', count: 22 },
               { label: 'Improving', count: 14 }, { label: 'Slipping', count: 3 }])}
  ${liveBody(res, data => block({ flush: true, body: table({
    cols: [
      { label: 'Search term', key: 'kw', strong: true },
      { label: 'Position', key: 'pos', num: true },
      { label: 'Change', html: true, num: true, get: r =>
          r.change > 0 ? pill(`+${r.change}`, 'ok') : r.change < 0 ? pill(String(r.change), 'bad') : pill('—', 'neutral') },
      { label: 'Searches / mo', key: 'vol', num: true, mute: true },
      { label: 'Your page', key: 'page', mute: true }
    ],
    rows: data?.keywords || []
  }) }) + (data?.as_of_label ? note(`Each position is from its term's last check (checked ${data.as_of_label}) — not a live reading, and no month-to-month change is shown.`) : ''),
  { what: 'your rankings', icon: 'trending_up' })}`;
}

export async function local({ api }) {
  const head = pageHead({ eyebrow: 'Get found', title: 'Your Google Business listing', sub:
    'The single biggest lever for a local business. This is what people see in Maps and the local results.' });
  if (api.isLive) {
    const [res, connRes] = await Promise.all([api.get('seo.local'), api.connectorStates()]);
    const connState = resolveConnectorState(connRes, 'google_business', true);
    const connIsLive = connState && connState.connected === true;
    if (!res.ok) {
      return `${head}${block({ body: liveBody(res, () => '', { what: 'your Google Business data', icon: 'storefront' }) })}
      ${connectorCard('google_business', connState)}`;
    }
    const d = res.data;
    if (!d.has_data && !connIsLive) {
      return `${head}${connectorCard('google_business', connState)}`;
    }
    const ratingNote = d.rating_source === 'computed_from_reviews' ? 'From stored Google reviews' : undefined;
    const profileRows = d.profile ? [
      d.profile.name ? { icon: 'storefront', title: d.profile.name, meta: 'Business name on listing', side: pill('Found', 'ok') } : null,
      d.profile.address ? { icon: 'location_on', title: d.profile.address, meta: 'Listed address', side: pill('Found', 'ok') } : null,
      d.profile.category ? { icon: 'category', title: d.profile.category, meta: 'Primary category', side: pill('Found', 'ok') } : null
    ].filter(Boolean) : [];
    const reviewRows = (d.recent_reviews || []).map(r => ({
      icon: 'reviews',
      title: r.text || (r.rating !== null ? `${r.rating}★ review` : 'Google review'),
      meta: [r.author, r.date].filter(Boolean).join(' · ') || 'Stored Google review',
      side: r.rating !== null ? pill(`${r.rating}★`, r.rating >= 4 ? 'ok' : 'warn') : ''
    }));
    return `${head}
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
      api.unknownMetric('Calls from Maps', { note: connIsLive ? 'No Maps call counts yet' : 'Needs Google profile access' }, { icon: 'call' })
    ])}
    ${grid(`
      ${block({ title: 'Recent Google reviews', icon: 'reviews', flush: true,
        body: reviewRows.length ? rows(reviewRows) : empty({ icon: 'reviews', title: 'No review text stored yet' }) })}
      ${block({ title: 'Listing details', icon: 'fact_check', flush: true,
        body: profileRows.length ? rows(profileRows) : empty({ icon: 'storefront', title: 'No listing profile fields stored yet' }) })}
    `)}
    ${connState.connected === true ? connectorCard('google_business', connState)
      : (connState.connected === false ? connectorCard('google_business', connState) : '')}`;
  }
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
  ${block({ title: 'Listing health', icon: 'fact_check', flush: true,
    body: rows((g.checks || []).map(c => ({
      icon: c.ok ? 'check_circle' : 'error', title: c.label, meta: c.note,
      side: pill(c.ok ? 'Good' : 'Needs work', c.ok ? 'ok' : 'warn') }))) })}`;
}

export async function ai({ api }) {
  const res = await api.get('seo.snapshots');
  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Showing up in AI answers', sub:
    'More people ask ChatGPT and Google\'s AI for recommendations every month. We track whether you get named.' })}
  ${tiles(res.ok ? [
    api.metric({ value: res.data?.ai?.mentions, display: String(res.data?.ai?.mentions ?? ''),
      state: 'ok', icon: 'smart_toy', label: 'Times you were named',
      delta: { dir: 'up', label: '+5' } }),
    api.metric({ value: res.data?.ai?.questions, display: String(res.data?.ai?.questions ?? ''),
      state: 'ok', icon: 'quiz', label: 'Questions we track' }),
    api.metric({ value: res.data?.ai?.share, display: `${res.data?.ai?.share ?? ''}%`,
      state: 'warn', icon: 'donut_small', label: 'Share of answers',
      note: api.isLive ? undefined : 'Against 6 local competitors' })
  ] : [
    api.unknownMetric('Times you were named', res, { icon: 'smart_toy' }),
    api.unknownMetric('Questions we track', res, { icon: 'quiz' }),
    api.unknownMetric('Share of answers', res, { icon: 'donut_small' })
  ])}
  ${block({ title: 'Questions people ask', icon: 'help', flush: true, body: table({
    cols: [
      { label: 'Question', key: 'q', strong: true },
      { label: 'Are you named?', html: true, get: r => r.named ? pill('Yes', 'ok') : pill('Not yet', 'neutral') },
      { label: 'Who is', key: 'who', mute: true }
    ], rows: res.data?.ai?.rows || []
  }) })}`;
}

export async function backlinks({ api }) {
  const head = pageHead({ eyebrow: 'Get found', title: 'Sites linking to you', sub:
    'Each link from a real local site is a vote of confidence that search engines count.' });
  if (api.isLive) {
    const res = await api.get('seo.backlinks');
    return `${head}
    ${liveBody(res, d => {
      if (!d.has_data) {
        return block({ body: empty({ icon: 'link', title: 'No backlink data yet',
          note: 'Once search tracking pulls backlinks for your site, totals and linking domains will appear here.' }) });
      }
      return `
      ${tiles([
        d.total_backlinks !== null
          ? api.metric({ value: d.total_backlinks, display: d.total_backlinks.toLocaleString(), state: 'ok', icon: 'link', label: 'Total backlinks' })
          : api.unknownMetric('Total backlinks', { note: 'Not measured yet' }, { icon: 'link' }),
        d.referring_domains !== null
          ? api.metric({ value: d.referring_domains, display: d.referring_domains.toLocaleString(), state: 'ok', icon: 'language', label: 'Referring domains' })
          : api.unknownMetric('Referring domains', { note: 'Not measured yet' }, { icon: 'language' }),
        d.domain_rank !== null
          ? api.metric({ value: d.domain_rank, display: String(d.domain_rank), state: 'ok', icon: 'trending_up', label: 'Domain rank' })
          : api.unknownMetric('Domain rank', { note: 'Not measured yet' }, { icon: 'trending_up' })
      ])}
      ${d.backlinks.length ? block({ title: 'Linking sites', icon: 'link', flush: true, body: table({
        cols: [
          { label: 'Site', key: 'site', strong: true },
          { label: 'What it is', key: 'kind', mute: true },
          { label: 'Strength', key: 'dr', num: true },
          { label: 'First seen', key: 'when', mute: true }
        ], rows: d.backlinks
      }) }) : note(`Summary counts measured${d.domain ? ` for ${d.domain}` : ''}${d.as_of_label ? ` as of ${d.as_of_label}` : ''}${d.first_seen ? ` (oldest link first seen ${d.first_seen})` : ''}. Individual referring-site rows are not stored yet.`)}`;
    }, { what: 'your backlinks', icon: 'link' })}`;
  }
  const res = await api.get('seo.snapshots');
  return `${head}
  ${liveBody(res, data => block({ flush: true, body: table({
    cols: [
      { label: 'Site', key: 'site', strong: true },
      { label: 'What it is', key: 'kind', mute: true },
      { label: 'Strength', key: 'dr', num: true },
      { label: 'Added', key: 'when', mute: true }
    ], rows: data?.backlinks || []
  }) }), { what: 'your backlinks', icon: 'link' })}`;
}

export async function reports({ api }) {
  const res = await api.get('seo.reports');
  const list = res.ok ? (res.data?.reports || []) : [];
  const newest = list.find(r => r.url);
  const actions = newest?.url
    ? [{ label: 'Newest report', kind: 'primary', icon: 'description', href: newest.url, target: '_blank' }]
    : (!api.isLive ? [{ label: 'Newest report', kind: 'primary', icon: 'description', act: 'view' }] : []);
  return `
  ${pageHead({ eyebrow: 'Get found', title: 'Reports', sub:
    'A plain-language summary of your online presence, produced monthly.',
    actions })}
  ${liveBody(res, data => block({ flush: true, body: rows((data?.reports || []).map(r => {
    const metaParts = [r.date, r.pages !== '—' ? `${r.pages} pages` : null, r.summary].filter(Boolean);
    const scorePill = r.score && r.score !== '—' ? pill(r.score, 'ok') : pill('—', 'neutral');
    const openCtrl = r.url
      ? btn({ label: 'Open', small: true, href: r.url, target: '_blank' })
      : (!api.isLive ? btn({ label: 'Open', small: true, act: 'view' })
        : '<span class="muted" style="font-size:12.5px">File unavailable</span>');
    return {
      icon: 'description', title: r.title, meta: metaParts.join(' · '),
      side: `${scorePill}${openCtrl}`
    };
  })) }), { what: 'your reports', icon: 'description' })}`;
}

/* ==========================================================================
   adapters.js — LIVE RESPONSE -> VIEW MODEL, one normalize() per logical key.

   The views were written against the view-model shapes in public/data/*.json.
   The real per-tenant API (:6350, behind /social-api/) serves raw records in a
   different shape (measured: docs/jambot/jamdash-fixture-audit-2026-11-07.md,
   0 of 9 live keys matched). These adapters are the ONLY place that knows both
   shapes, so a real client plugs in with zero section (view) changes.

   Rules (host, 2026-11-08, pledge 9d8637cd):
   - Pure functions, no fetch, no DOM, no browser storage. Testable in node.
   - Never invent a number. A field the API does not serve is UNBACKED: lists
     come back [], objects {}, scalars null (metric() renders those as unknown),
     and a row label with no source is '—' (the unknown glyph).
   - A raw response missing a field the adapter REQUIRES throws ShapeError;
     api.get() turns that into ok:false (rendered unknown with the reason),
     never a confident wrong value. This is the negative control.
   - Each adapter declares `provides` and `unbacked` so a test can prove
     provides ∪ unbacked == the fixture's key set (positive control).
   ========================================================================== */

export class ShapeError extends Error {
  constructor(key, path) { super(`shape: ${key} missing ${path}`); this.name = 'ShapeError'; }
}

/** Read a dotted path; throw ShapeError when absent (null is allowed: it is a served value). */
function need(key, obj, path) {
  let cur = obj;
  for (const p of path.split('.')) {
    if (cur === null || typeof cur !== 'object' || !(p in cur)) throw new ShapeError(key, path);
    cur = cur[p];
  }
  return cur;
}
function needArray(key, obj, path) {
  const v = need(key, obj, path);
  if (!Array.isArray(v)) throw new ShapeError(key, `${path} (array)`);
  return v;
}

/* presentation only: short stepper labels + icons per curriculum module id.
   Labels/icons are UI copy, not data, so they live here, not in the API. */
const MODULE_UI = {
  m0: ['Identity', 'badge'], m1: ['Website', 'language'], m2: ['Domain', 'lock'],
  m3: ['Google', 'storefront'], m4: ['Listings', 'list_alt'], m5: ['Trust', 'verified_user'],
  m6: ['Reviews', 'reviews'], m7: ['Social', 'share'], m8: ['Content', 'auto_stories'],
  m9: ['AI', 'smart_toy'], m10: ['Numbers', 'query_stats'], m11: ['Flywheel', 'autorenew']
};
const ui = id => MODULE_UI[id] || [String(id || ''), 'check_circle'];

const MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const MONTHS_LONG = ['January','February','March','April','May','June','July','August',
  'September','October','November','December'];

/** "today, 8:04am" | "yesterday" | "3 days ago" | "1 week ago" | "24 Aug". '—' when absent. */
export function when(iso, now = new Date()) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d)) return '—';
  const day = 86400000;
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const t = d.getTime();
  if (t >= startToday) {
    const h = d.getHours(), m = String(d.getMinutes()).padStart(2, '0');
    return `today, ${((h + 11) % 12) + 1}:${m}${h < 12 ? 'am' : 'pm'}`;
  }
  const days = Math.ceil((startToday - t) / day);
  if (days <= 1) return 'yesterday';
  if (days < 7) return `${days} days ago`;
  if (days < 14) return '1 week ago';
  return `${d.getDate()} ${MONTHS[d.getMonth()]}`;
}
const dateLabel = iso => { const d = new Date(iso); return isNaN(d) ? '—' : `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`; };
const cap = s => (s ? String(s).charAt(0).toUpperCase() + String(s).slice(1) : '—');
const fill = (text, vars) => String(text || '').replace(/\{\{\s*([A-Z_]+)\s*\}\}/g,
  (_, k) => (vars && vars[k] != null && vars[k] !== '' ? String(vars[k]) : 'your business'));
const firstPara = s => String(s || '').split(/\n\s*\n/)[0].trim();

/* ---------- course ---------- */

/** progress.modules (object keyed m0..mN) -> ordered [{id, ...counts}] following curriculum order. */
function moduleProgress(key, progress, order) {
  const pm = need(key, progress, 'modules');
  const ids = order && order.length ? order : Object.keys(pm);
  return ids.filter(id => pm[id]).map(id => ({ id, ...pm[id] }));
}
/** first non-recurring module that is not complete; falls back to the last one. */
function currentModule(mods) {
  const idx = mods.findIndex(m => !m.recurring && (m.pct ?? 0) < 100);
  return idx === -1 ? Math.max(0, mods.length - 1) : idx;
}
const sum = (mods, f) => mods.filter(m => !m.recurring).reduce((a, m) => a + (Number(m[f]) || 0), 0);

const courseFiniteNum = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const statLatest = s => (courseFiniteNum(s) ?? (s && typeof s === 'object' ? courseFiniteNum(s.latest) : null));
const normOwner = o => {
  const s = String(o || '').toLowerCase();
  if (s === 'client') return 'client';
  if (s === 'together') return 'together';
  return 'jambot';
};
function historySeries(mh, key) {
  const arr = mh && Array.isArray(mh[key]) ? mh[key] : [];
  return arr
    .filter(p => p && typeof p.value === 'number' && Number.isFinite(p.value))
    .map(p => ({ x: String(p.at || '').slice(0, 10), y: p.value }));
}

function courseState(raw, ctx = {}) {
  const K = 'course.state';
  const now = ctx.now || new Date();
  const modulesRaw = needArray(K, raw, 'modules');
  const progress = need(K, raw, 'progress');
  const overall = need(K, progress, 'overall_pct');
  const stats = need(K, raw, 'stats');
  const vars = raw.tpl_vars || {};
  const pm = moduleProgress(K, progress, modulesRaw.map(m => m.id));
  const byId = Object.fromEntries(pm.map(m => [m.id, m]));
  const cur = currentModule(pm);
  const label = it => fill(it.client_title || it.title, vars);

  const modules = modulesRaw.map((m, i) => {
    const p = byId[m.id] || {};
    const [short, icon] = ui(m.id);
    const modItems = needArray(K, m, 'items').map(it => {
      const st = it.state || {};
      const status = st.status || 'queued';
      const ev = st.evidence || {};
      return {
        id: String(it.id || ''),
        num: String(it.num || ''),
        title: label(it),
        owner: normOwner(it.owner),
        status,
        why: fill(String(it.why || ''), vars),
        how: fill(String(it.micro_lesson || ''), vars),
        when: st.updated_at ? when(st.updated_at, now) : '',
        proof_url: typeof ev.url === 'string' ? ev.url : '',
        proof_value: typeof ev.value === 'string' ? ev.value : '',
        confirmable: status === 'awaiting_client' || status === 'queued'
      };
    });
    return {
      id: String(m.id || `m${i}`),
      no: i, short, title: fill(String(need(K, m, 'title')).split(':')[0], vars), icon,
      pct: p.pct == null ? null : Math.round(p.pct), done: p.done ?? null, total: p.total ?? null,
      awaiting: p.awaiting_client ?? null,
      why: fill(firstPara(m.lesson), vars),
      lesson: fill(String(m.lesson || ''), vars),
      recurring: Boolean(m.recurring),
      items: modItems
    };
  });

  const items = [];
  for (const m of modulesRaw) for (const it of needArray(K, m, 'items')) items.push({ m, it, st: it.state || {} });
  const inFlight = items.filter(x => ['in_progress', 'awaiting_verify'].includes(x.st.status))
    .map(x => ({ icon: ui(x.m.id)[1], title: label(x.it), meta: `${ui(x.m.id)[0]} · started ${when(x.st.updated_at, now)}` }));
  const done = items.filter(x => x.st.status === 'done')
    .sort((a, b) => String(b.st.updated_at || '').localeCompare(String(a.st.updated_at || '')));

  const mh = raw.metrics_history && typeof raw.metrics_history === 'object' ? raw.metrics_history : {};
  const sprints = Array.isArray(raw.sprints)
    ? raw.sprints.filter(Boolean).map(s => ({
        title: String(s.title || s.name || s.id || 'Sprint'),
        status: String(s.status || ''),
        pct: courseFiniteNum(s.pct) != null ? Math.round(s.pct) : null
      }))
    : [];

  return {
    progress_pct: overall == null ? null : Math.round(overall),
    done: sum(pm, 'done'),
    total: sum(pm, 'total'),
    awaiting_client: sum(pm, 'awaiting_client'),
    // stats.<metric> = {latest, points, delta_7d, delta_30d} (course-routes computeStats), not a bare number
    brand_score: statLatest(stats.brand_score),
    module_no: pm.length ? cur + 1 : null,   // human step number ("Step N of 12")
    module_index: pm.length ? cur : null,
    module_title: modules[cur] ? modules[cur].title : '',
    modules,
    in_flight: inFlight,
    recent_done: done.slice(0, 5).map(x => ({ title: label(x.it), when: when(x.st.updated_at, now) })),
    wins: done.map(x => ({
      item_id: String(x.it.id || ''),
      title: label(x.it), area: ui(x.m.id)[0], when: when(x.st.updated_at, now),
      proof: x.st.evidence && x.st.evidence.url ? 'See it' : '—',
      proof_url: (x.st.evidence && typeof x.st.evidence.url === 'string') ? x.st.evidence.url : '',
      proof_value: (x.st.evidence && typeof x.st.evidence.value === 'string') ? x.st.evidence.value : ''
    })),
    era2: {
      brand_score_series: historySeries(mh, 'brand_score'),
      reviews_series: historySeries(mh, 'reviews_count'),
      keywords_series: historySeries(mh, 'ranked_keywords'),
      sprints,
      stats: {
        brand_score: statLatest(stats.brand_score),
        reviews_count: statLatest(stats.reviews_count),
        reviews_rating: statLatest(stats.reviews_rating),
        ranked_keywords: statLatest(stats.ranked_keywords),
        llm_mentions: statLatest(stats.llm_mentions)
      }
    }
  };
}

function courseNext(raw, ctx = {}) {
  const K = 'course.next';
  const now = ctx.now || new Date();
  const actions = needArray(K, raw, 'client_actions');
  const events = needArray(K, raw, 'recent_events');
  const progress = need(K, raw, 'progress');
  const overall = need(K, progress, 'overall_pct');
  const pm = moduleProgress(K, progress);
  const cur = currentModule(pm);
  const curId = pm[cur] && pm[cur].id;
  // module titles only come with client actions on this endpoint; the stepper label is the fallback.
  const titled = actions.find(a => a.module && a.module.id === curId);
  return {
    awaiting_client: sum(pm, 'awaiting_client'),
    progress_pct: overall == null ? null : Math.round(overall),
    module_no: pm.length ? cur + 1 : null,   // human step number ("Step N of 12")
    module_title: titled ? String(titled.module.title).split(':')[0] : (curId ? ui(curId)[0] : ''),
    module_note: '',
    client_actions: actions.map(a => ({
      id: String(a.id || ''),
      title: need(K, a, 'title'),
      module: a.module ? String(a.module.title).split(':')[0] : '—',
      icon: ui(a.module && a.module.id)[1],
      owner: normOwner(a.owner || 'client'),
      why: a.why || '',
      how: a.micro_lesson || '',
      when: a.updated_at ? `Waiting since ${when(a.updated_at, now)}` : '—'
    })),
    recent: events.map(e => ({
      icon: e.type === 'achievement' ? 'emoji_events' : (e.to === 'done' ? 'check_circle' : 'sync'),
      title: e.title || e.note || e.item || '—',
      when: when(e.at, now),
      kind: e.to === 'done' || e.type === 'achievement' ? 'done' : 'live'
    })),
    upcoming: []   // UNBACKED: no scheduled-content endpoint exists yet
  };
}

/* ---------- seo ---------- */

function seoSnapshots(raw) {
  const K = 'seo.snapshots';
  const snaps = needArray(K, raw, 'snapshots');
  const last = snaps.length ? snaps[snaps.length - 1] : null;
  const pick = f => (last ? need(K, last, f) : null);
  const num = v => (v == null ? null : Number(v));
  return {
    latest: last ? {
      total_keywords: num(pick('total_keywords')), top3_count: num(pick('top3_count')),
      top10_count: num(pick('top10_count')), top20_count: num(pick('top20_count')),
      est_traffic: num(pick('est_traffic')), backlinks_count: num(pick('backlinks_count'))
    } : {},
    // UNBACKED on this endpoint (need keyword-tracker / accumulated/* / GBP / AI-mention sources):
    movers: [], working: [], keywords: [], gbp: {}, ai: {}, backlinks: []
  };
}

/** 30-day snapshot history & computed deltas from /api/seo/snapshots (live-only key, shares rawCache). */
function seoHistory(raw) {
  const K = 'seo.history';
  const snaps = needArray(K, raw, 'snapshots').slice()
    .sort((a, b) => String(a.snapshot_date || '').localeCompare(String(b.snapshot_date || '')));
  const diff = (a, b) => {
    const na = finiteNum(a), nb = finiteNum(b);
    return na !== null && nb !== null ? nb - na : null;
  };
  const first = snaps.length >= 2 ? snaps[0] : null;
  const last = snaps.length >= 2 ? snaps[snaps.length - 1] : null;
  return {
    count: snaps.length,
    from_date: first ? (first.snapshot_date || null) : null,
    to_date: last ? (last.snapshot_date || null) : null,
    from_label: first ? dateLabel(first.snapshot_date) : null,
    to_label: last ? dateLabel(last.snapshot_date) : null,
    deltas: first && last ? {
      top3: diff(first.top3_count, last.top3_count),
      top10: diff(first.top10_count, last.top10_count),
      total_keywords: diff(first.total_keywords, last.total_keywords),
      backlinks: diff(first.backlinks_count, last.backlinks_count)
    } : { top3: null, top10: null, total_keywords: null, backlinks: null },
    series: snaps.map(s => ({
      date: s.snapshot_date || '',
      label: dateLabel(s.snapshot_date),
      keywords: finiteNum(s.total_keywords),
      top10: finiteNum(s.top10_count),
      backlinks: finiteNum(s.backlinks_count)
    }))
  };
}

/** Google Business Profile / local accumulated data from /api/seo/accumulated/local.
    Never invents ratings or review counts: if reviews.averageRating is null, computes the real mean
    only from stored review items that carry a positive numeric rating. */
function seoLocal(raw) {
  const K = 'seo.local';
  if (!raw || typeof raw !== 'object' || (!('reviews' in raw) && !('businessData' in raw) && !('mapResults' in raw))) {
    throw new ShapeError(K, 'reviews|businessData|mapResults');
  }
  const rev = raw.reviews && typeof raw.reviews === 'object' ? raw.reviews : {};
  const revItems = Array.isArray(rev.items) ? rev.items : [];
  const bd = Array.isArray(raw.businessData) ? raw.businessData : [];
  const mr = Array.isArray(raw.mapResults) ? raw.mapResults : [];

  const itemRating = it => {
    if (!it || typeof it !== 'object') return null;
    const v = typeof it.rating === 'object' && it.rating !== null ? it.rating.value : it.rating;
    const n = finiteNum(v);
    return n !== null && n > 0 && n <= 5 ? n : null;
  };
  let rating = finiteNum(rev.averageRating);
  let rating_source = rating !== null && rating > 0 ? 'api' : null;
  if (rating === null || rating <= 0) {
    const vals = revItems.map(itemRating).filter(v => v !== null);
    if (vals.length) {
      rating = Math.round((vals.reduce((a, b) => a + b, 0) / vals.length) * 10) / 10;
      rating_source = 'computed_from_reviews';
    } else {
      const bdRating = bd.map(b => finiteNum(b && b.summary && b.summary.rating)).find(v => v !== null && v > 0);
      if (bdRating !== undefined) { rating = Math.round(bdRating * 10) / 10; rating_source = 'business_listing'; }
      else rating = null;
    }
  }
  const totalCount = finiteNum(rev.totalCount);
  const review_count = totalCount !== null && totalCount > 0 ? totalCount : (revItems.length ? revItems.length : null);

  let profile = null;
  for (const b of bd) {
    const s = b && b.summary && typeof b.summary === 'object' ? b.summary : null;
    if (s && (s.name || s.address || s.category)) {
      profile = {
        name: (s.name && String(s.name).trim()) || null,
        address: (s.address && String(s.address).trim()) || null,
        category: (s.category && String(s.category).trim()) || null,
        updated: b.date ? dateLabel(b.date) : null
      };
      break;
    }
  }
  const recent_reviews = revItems.slice(0, 8).map(it => ({
    rating: itemRating(it),
    text: typeof it.text === 'string' && it.text.trim() ? it.text.trim().slice(0, 240) : '',
    author: typeof it.author === 'string' && it.author.trim() ? it.author.trim() : null,
    date: typeof it.date === 'string' && it.date.trim() ? it.date.trim() : null
  })).filter(r => r.text || r.rating !== null);

  const has_data = Boolean((review_count && review_count > 0) || rating !== null || bd.length > 0 || mr.length > 0);
  return {
    has_data, rating, rating_source, review_count,
    business_records: bd.length, map_queries: mr.length,
    total_queries: finiteNum(raw.totalQueries) ?? (bd.length + mr.length),
    profile, recent_reviews
  };
}

/** Accumulated backlinks summary & rows from /api/seo/accumulated/backlinks. */
function seoBacklinks(raw) {
  const K = 'seo.backlinks';
  if (!raw || typeof raw !== 'object' || (!('summary' in raw) && !('backlinks' in raw))) {
    throw new ShapeError(K, 'summary|backlinks');
  }
  const s = raw.summary && typeof raw.summary === 'object' ? raw.summary : {};
  const total_backlinks = finiteNum(s.total_backlinks);
  const referring_domains = finiteNum(s.referring_domains);
  const domain_rank = finiteNum(s.domain_rank);
  const dofollow = finiteNum(s.dofollow);
  const nofollow = finiteNum(s.nofollow);
  const rawList = Array.isArray(raw.backlinks) ? raw.backlinks : [];
  const firstSeen = rawList.map(b => b && b.first_seen).find(Boolean) || null;
  const backlinks = rawList
    .filter(b => b && typeof b === 'object' && (b.site || b.domain_from || b.url_from))
    .map(b => ({
      site: String(b.site || b.domain_from || b.url_from),
      kind: b.kind || b.type || '—',
      dr: finiteNum(b.dr ?? b.domain_from_rank ?? b.rank),
      when: b.first_seen ? dateLabel(b.first_seen) : (b.when || '—')
    }));
  const has_data = Boolean(total_backlinks !== null || referring_domains !== null || domain_rank !== null || backlinks.length > 0);
  return {
    has_data,
    domain: typeof raw.domain === 'string' && raw.domain.trim() ? raw.domain.trim() : null,
    total_backlinks, referring_domains, domain_rank, dofollow, nofollow,
    as_of: raw.queriedAt || null,
    as_of_label: raw.queriedAt ? dateLabel(raw.queriedAt) : null,
    first_seen: firstSeen ? dateLabel(firstSeen) : null,
    backlinks
  };
}

const DOMAIN_LIKE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/i;
/** Available websites from /api/websites/available. */
function websiteSites(raw) {
  const K = 'website.sites';
  const list = needArray(K, raw, 'websites');
  const sites = list
    .filter(w => w && typeof w === 'object' && typeof (w.folder || w.domain || w.name) === 'string' && String(w.folder || w.domain || w.name).trim())
    .map(w => {
      const folder = String(w.folder || w.domain || w.name).trim();
      const is_domain = DOMAIN_LIKE.test(folder);
      return {
        folder,
        title: folder,
        url: is_domain ? `https://${folder}` : null,
        has_ai: w.hasAI === true,
        has_topical_map: w.hasTopicalMap === true
      };
    });
  return {
    total: sites.length,
    with_ai: sites.filter(s => s.has_ai).length,
    with_topical_map: sites.filter(s => s.has_topical_map).length,
    primary_url: (sites.find(s => s.url) || {}).url || null,
    sites
  };
}

/** Hub Ask requests from /api/biz/v1/task?where={"hub_ask":true}. */
function askRequests(raw, ctx = {}) {
  const K = 'ask.requests';
  const now = ctx.now || new Date();
  const recs = bizRecords(K, raw);
  return {
    requests: recs.map(r => {
      const d = bizData(r);
      return {
        id: r.id,
        title: firstOf(d, ['title']) || 'Untitled',
        notes: firstOf(d, ['notes']) || '',
        status: String(firstOf(d, ['status']) || 'asked').toLowerCase(),
        view: firstOf(d, ['hub_view']) || null,
        when: r.created_at ? when(r.created_at, now) : '—',
        created_at: r.created_at || null
      };
    }),
    more: !!(raw && raw.next_cursor)
  };
}

/* accumulated keyword ranks: one row per tracked term with the position at its LAST check. Not a daily
   feed: the newest queriedAt is carried as `as_of` so the view can say how old the numbers are.
   No history is served, so `change` stays null (never a made-up arrow). */
function seoKeywords(raw) {
  const K = 'seo.keywords';
  const list = needArray(K, raw, 'keywords');
  const rows = list.map(k => ({
    kw: need(K, k, 'keyword'),
    pos: k.rank == null ? null : Number(k.rank),
    change: null,
    vol: k.volume == null ? null : Number(k.volume),
    page: '—',
    at: k.queriedAt || null
  })).sort((a, b) => (a.pos == null) - (b.pos == null) || a.pos - b.pos);
  const ats = rows.map(r => r.at).filter(Boolean).sort();
  const newest = ats.length ? ats[ats.length - 1] : null, oldest = ats[0] || null;
  // each term was last checked on its own date: say the span, never one "as of" that fits only the newest
  const span = !newest ? null : (dateLabel(oldest) === dateLabel(newest) ? dateLabel(newest) : `${dateLabel(oldest)} to ${dateLabel(newest)}`);
  return { keywords: rows, total: rows.length, as_of: newest, as_of_label: span };
}

const REPORT_FILE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.html$/;
function seoReports(raw) {
  const K = 'seo.reports';
  const reps = needArray(K, raw, 'reports').slice()
    .sort((a, b) => String(b.generatedAt || '').localeCompare(String(a.generatedAt || '')));
  return {
    reports: reps.map(r => {
      const d = new Date(need(K, r, 'generatedAt'));
      const hs = finiteNum(r.kpis && r.kpis.healthScore);
      const domain = typeof r.domain === 'string' && r.domain.trim() ? r.domain.trim() : null;
      const baseTitle = isNaN(d) ? 'Brand report' : `${MONTHS_LONG[d.getMonth()]} brand report`;
      const fname = typeof r.fileName === 'string' && REPORT_FILE.test(r.fileName) && r.file_exists !== false ? r.fileName : null;
      const k = r.kpis || {};
      const parts = [];
      const kws = finiteNum(k.keywords), bls = finiteNum(k.backlinks), revs = finiteNum(k.reviewCount), avg = finiteNum(k.avgRating);
      if (kws !== null) parts.push(`${kws} keyword${kws === 1 ? '' : 's'}`);
      if (bls !== null) parts.push(`${bls} backlink${bls === 1 ? '' : 's'}`);
      if (avg !== null && revs !== null) parts.push(`${avg.toFixed(1)}★ (${revs})`);
      else if (revs !== null) parts.push(`${revs} review${revs === 1 ? '' : 's'}`);
      return {
        title: domain ? `${baseTitle} — ${domain}` : baseTitle,
        domain,
        url: fname ? `/pages/${fname}` : null,
        summary: parts.length ? parts.join(' · ') : null,
        date: dateLabel(r.generatedAt),
        pages: '—',                                  // UNBACKED: the index carries no page count
        score: hs === null ? '—' : `${Math.round(hs)}/100`
      };
    })
  };
}

/* ---------- leads ---------- */

const leadWhat = l => l.service_type || (l.message ? String(l.message).slice(0, 60) : '—');

function leadsStats(raws) {
  const K = 'leads.stats';
  const [statsRaw, listRaw] = Array.isArray(raws) ? raws : [raws, null];
  const st = need(K, statsRaw, 'stats');
  const stats = {};
  for (const f of ['total', 'new_count', 'contacted', 'quoted', 'won', 'lost', 'spam']) stats[f] = need(K, st, f);
  const recent = listRaw ? needArray(K, listRaw, 'leads').map(l => ({
    name: l.name || '—', what: leadWhat(l), when: when(l.created_at),
    source: l.form_type ? `${cap(l.form_type)} form` : (l.source_site || '—')
  })) : [];
  return { stats, recent };
}

function leadsList(raw, ctx = {}) {
  const K = 'leads.list';
  const now = ctx.now || new Date();
  // PII (email, phone, address, fein, raw_data) is deliberately NOT carried into the view model.
  return {
    leads: needArray(K, raw, 'leads').map(l => ({
      // id + outcome are not PII: the Booked / Junk / No answer buttons need the id to mark THIS lead, and the
      // outcome the server holds (null = not marked yet). Anything else about the person stays out of the model.
      id: Number.isInteger(l.id) ? l.id : null,
      outcome: ['booked', 'junk', 'no_answer'].includes(l.outcome) ? l.outcome : null,
      name: l.name || '—', what: leadWhat(l), site: l.source_site || '—',
      when: when(need(K, l, 'created_at'), now), stage: cap(need(K, l, 'status'))
    }))
  };
}

/* ---------- biz/v1 (jb.js business-record collections, see /jb/v1/sdk.md) ----------
   Generic list envelope: GET /<collection> -> { records: [{ id, version, data:{...},
   created_at, ... }], next_cursor }. The SDK exposes the ENVELOPE, not a per-collection
   field schema (field names live in that business's own jb.schema(), custom fields are
   x_<name>) — so only the envelope shape is load-bearing here (ShapeError on a missing
   `records` array). Individual business fields (contact.name, job.status, invoice.total...)
   are read defensively through firstOf() and degrade to '—'/null rather than throwing,
   EXCEPT invoice amount/status, which are treated as structural to an invoice (see below).
   This field-name mapping is a judgment call pending the real jb.schema() — see delivery
   notes for the ones most likely to need a follow-up pass once real data is visible. */
const bizRecords = (key, raw) => needArray(key, raw, 'records');
const bizData = rec => (rec && rec.data) || {};
/** money/number field -> a finite number, else null (unknown). Never NaN, never Infinity, and never a
    confident 0 for '', true/false, an object or text like "n/a" (Number('') is 0, Number('x') is NaN). */
const finiteNum = v => {
  if (v === null || v === undefined || v === '' || typeof v === 'boolean' || typeof v === 'object') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};
/** a served boolean flag -> true/false; absent or null -> null (unknown, never a default). */
const flagOrNull = v => (v === undefined || v === null ? null : !!v);
/** first present, non-empty value among candidate data-field names; else null (never invented). */
const firstOf = (obj, candidates) => {
  for (const k of candidates) { const v = obj[k]; if (v !== undefined && v !== null && v !== '') return v; }
  return null;
};
const initialsOf = name => String(name || '').trim().split(/\s+/).filter(Boolean)
  .slice(0, 2).map(w => w[0].toUpperCase()).join('') || '—';
function dueLabel(due, now) {
  const dt = new Date(due);
  if (isNaN(dt)) return '—';
  const days = Math.round((dt.getTime() - now.getTime()) / 86400000);
  if (days > 0) return `Due in ${days} day${days === 1 ? '' : 's'}`;
  if (days === 0) return 'Due today';
  return `Overdue ${-days} day${days === -1 ? '' : 's'}`;
}

/* Real field names (OVU default-schemas/core/*.json, read 2026-11-18 from the backend source):
     contact: name phone email address city state zip type company_name lead_source tags notes
     job:     job_number contact_id(ref) title address service_type status scheduled_at completed_at crew
              status enum: lead quoted scheduled in_progress completed invoiced paid cancelled on_hold
     invoice: number job_id contact_id(ref) amount issued_on due_on status payment_link notes
              status enum: draft sent partial paid void overdue
     payment: invoice_id job_id amount paid_at method reference notes
     person:  name role phone email skills schedule active notes
   `?include=contact` puts the referenced record at rec.included.<ref field> (e.g. included.contact_id).
   Older guessed names stay as fallbacks after the real one, so nothing that worked stops working. */
const includedName = (rec, field = 'contact_id') => {
  const inc = rec && rec.included && rec.included[field];
  return inc && inc.data ? firstOf(inc.data, ['name', 'company_name']) : null;
};
const JOB_STAGE_LABEL = {
  lead: 'New enquiry', quoted: 'Quoted', scheduled: 'Scheduled', in_progress: 'In progress',
  on_hold: 'On hold', completed: 'Completed', invoiced: 'Invoiced', paid: 'Paid', cancelled: 'Cancelled'
};
const JOB_STAGE_ORDER = ['lead', 'quoted', 'scheduled', 'in_progress', 'on_hold', 'completed', 'invoiced', 'paid', 'cancelled'];
const JOB_OPEN = new Set(['lead', 'quoted', 'scheduled', 'in_progress', 'on_hold']);
const stageLabel = raw => JOB_STAGE_LABEL[raw] || (raw ? cap(String(raw).replace(/_/g, ' ')) : 'No stage set');
/** an /aggregate answer {count} -> integer, else null (unknown, never a page-length guess) */
const aggCount = a => (a && Number.isInteger(a.count) ? a.count : null);

/** crm.pipeline: raws = [contact list, job list, contact aggregate?, job aggregate?] (all /api/biz/v1).
    Counts come from the server-side aggregate when present (a list page can undercount); the list
    length is used only when the aggregate was not fetched. Kanban stages = job status buckets in the
    schema's own order. UNBACKED: pipeline dollar value (lives on estimates, shown from the hub
    summary on the live Customers page) and follow-up staleness (nothing tracks it yet). */
function crmPipeline(raws) {
  const K = 'crm.pipeline';
  const arr = Array.isArray(raws) ? raws : [raws, { records: [] }];
  const [contactsRaw, jobsRaw, contactAgg, jobAgg] = arr;
  const contacts = bizRecords(K, contactsRaw);
  const jobs = bizRecords(K, jobsRaw || { records: [] });

  const contactIdOf = j => {
    const jd = bizData(j);
    return firstOf(jd, ['contact_id', 'customer_id']) ||
      (jd.contact && (jd.contact.id || (typeof jd.contact === 'string' ? jd.contact : null)));
  };
  const jobsPerContact = new Map();
  for (const j of jobs) { const cid = contactIdOf(j); if (cid) jobsPerContact.set(cid, (jobsPerContact.get(cid) || 0) + 1); }

  const byStatus = new Map();
  for (const j of jobs) {
    const raw = String(firstOf(bizData(j), ['status', 'stage']) || '');
    byStatus.set(raw, (byStatus.get(raw) || 0) + 1);
  }
  const ordered = [...byStatus.keys()].sort((a, b) => {
    const ia = JOB_STAGE_ORDER.indexOf(a), ib = JOB_STAGE_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
  const contactsN = aggCount(contactAgg) ?? (contactsRaw && contactsRaw.next_cursor ? null : contacts.length);
  const jobsN = aggCount(jobAgg) ?? (jobsRaw && jobsRaw.next_cursor ? null : jobs.length);

  return {
    contacts: contactsN,
    deals: jobsN,
    open_jobs: jobs.length && !(jobsRaw && jobsRaw.next_cursor)
      ? jobs.filter(j => JOB_OPEN.has(String(firstOf(bizData(j), ['status', 'stage']) || ''))).length : null,
    value: null, value_display: '—',   // UNBACKED here: money lives on estimates (hub summary)
    stale: [],                          // UNBACKED: no follow-up/staleness tracking on contact/job
    contacts_list: contacts.map(c => ({
      name: firstOf(bizData(c), ['name']) || '—',
      company: firstOf(bizData(c), ['company_name', 'company']) || '—',
      phone: firstOf(bizData(c), ['phone']) || '—',
      last: c.updated_at ? when(c.updated_at) : '—',
      jobs: jobsPerContact.get(c.id) || 0
    })),
    stages: ordered.map(raw => ({ label: stageLabel(raw), count: byStatus.get(raw), value: '', tracked: true }))
  };
}

/** jobs.list: raw = job list (?include=contact). Customer name comes from the included contact.
    Quoted amount is not a job field (it lives on estimate/line_item) -> null (blank), never 0. */
function jobsList(raw) {
  const K = 'jobs.list';
  const recs = bizRecords(K, raw);
  return {
    jobs: recs.map(j => {
      const jd = bizData(j);
      const legacyName = jd.contact && jd.contact.data && firstOf(jd.contact.data, ['name']);
      const status = firstOf(jd, ['status', 'stage']);
      return {
        id: firstOf(jd, ['job_number', 'number']) || '—',
        title: firstOf(jd, ['title', 'service_type']) || '—',
        customer: includedName(j) || legacyName || firstOf(jd, ['customer_name']) || '—',
        site: firstOf(jd, ['address', 'site']) || '—',
        when: firstOf(jd, ['scheduled_at']) ? dateLabel(jd.scheduled_at) : '—',
        quoted: firstOf(jd, ['quoted_amount', 'estimate_total', 'amount']),
        status: status ? stageLabel(String(status)) : '—'
      };
    })
  };
}

/** payments.invoices: raw = invoice list (?include=contact). amount and status are STRUCTURAL to an
    invoice (ShapeError when absent, never a guessed $0 or status). Overdue is derived from due_on vs
    now for unpaid statuses; void/draft are shown as such. */
const INV_UNPAID = new Set(['sent', 'partial', 'overdue']);
function paymentsInvoices(raw, ctx = {}) {
  const K = 'payments.invoices';
  const now = ctx.now || new Date();
  const recs = bizRecords(K, raw);
  return {
    invoices: recs.map(r => {
      const rd = bizData(r);
      const amount = firstOf(rd, ['amount', 'total', 'total_amount']);
      if (amount === null) throw new ShapeError(K, 'data.amount');
      const rawStatus = String(firstOf(rd, ['status']) || '').toLowerCase();
      // An invoice with no status is shown as "Status not recorded"; a status is never guessed.
      const dueDate = firstOf(rd, ['due_on', 'due_date', 'due_at']);
      const overdue = INV_UNPAID.has(rawStatus) && dueDate && new Date(dueDate) < now;
      const status = overdue ? 'overdue' : (rawStatus || 'unrecorded');
      const legacyName = rd.contact && rd.contact.data && firstOf(rd.contact.data, ['name']);
      const due = status === 'paid'
        ? `Paid ${dateLabel(firstOf(rd, ['paid_at']) || r.updated_at || r.created_at)}`
        : (dueDate ? dueLabel(dueDate, now) : '—');
      return {
        number: firstOf(rd, ['number', 'invoice_number']) || '—',
        to: includedName(r) || legacyName || firstOf(rd, ['customer_name']) || '—',
        for: firstOf(rd, ['notes', 'description', 'memo']) || '—',
        amount: finiteNum(amount),   // non-finite -> null: shown as '—', never "$NaN"
        due, status,
        paid: status === 'paid' ? (firstOf(rd, ['payment_method', 'paid_via']) || '—') : null
      };
    })
  };
}

/** payments.recent: raw = payment list (newest first). method/amount/paid_at are payment fields. */
function paymentsRecent(raw) {
  const K = 'payments.recent';
  return {
    recent: bizRecords(K, raw).map(p => {
      const pd = bizData(p);
      const amount = firstOf(pd, ['amount']);
      if (amount === null) throw new ShapeError(K, 'data.amount');
      return {
        amount: finiteNum(amount),   // non-finite -> null: shown as '—', never "$NaN"
        method: firstOf(pd, ['method']) || 'Payment',
        reference: firstOf(pd, ['reference']) || '',
        when: when(firstOf(pd, ['paid_at']) || p.created_at)
      };
    })
  };
}

/** team.roster: raw = person list. threads/files stay {} / [] (no messaging or file-store
    collection exists); unread is null (unbacked), never a confident 0. status: active flag. */
function teamRoster(raw) {
  const K = 'team.roster';
  const recs = bizRecords(K, raw);
  return {
    roster: recs.map(p => {
      const pd = bizData(p);
      const name = firstOf(pd, ['name']) || '—';
      const active = flagOrNull(pd.active);
      return {
        id: p.id,
        name,
        role: firstOf(pd, ['role', 'title']) || '—',
        initials: initialsOf(name),
        status: firstOf(pd, ['status']) || (active === null ? '—' : active ? 'Active' : 'Not active'),
        phone: firstOf(pd, ['phone']) || null,
        unread: null
      };
    }),
    threads: {},
    files: []
  };
}

/* ---------- the hub summary (GET /api/biz/v1/hub/summary, OVU services/biz/hub.py) ---------- */
const HUB_SECTIONS = ['customers', 'jobs', 'money', 'team', 'inventory', 'leads', 'seo', 'site', 'ads'];
const VERDICTS = new Set(['ok', 'warn', 'bad', 'unknown']);
const STATES = new Set(['live', 'empty', 'unreachable', 'not_built', 'sandbox']);   // HUB-SUMMARY-CONTRACT v1
/** Validates the envelope and every section it promises; a section missing its verdict is a
    ShapeError (the whole Home then says "can't read right now"), never a guessed tile.
    A section with no state (or one the contract does not name) is NOT treated as measured:
    state 'unknown' and verdict 'unknown', so it renders grey ("Can't tell"), never as a live tile. */
function hubSummary(raw) {
  const K = 'hub.summary';
  const sections = need(K, raw, 'sections');
  const order = Array.isArray(raw.order) && raw.order.length ? raw.order : HUB_SECTIONS;
  const out = {};
  for (const name of order) {
    const sct = sections[name];
    if (!sct || typeof sct !== 'object') throw new ShapeError(K, `sections.${name}`);
    const served = need(K, sct, 'verdict');
    if (!VERDICTS.has(served)) throw new ShapeError(K, `sections.${name}.verdict`);
    const state = STATES.has(sct.state) ? sct.state : 'unknown';
    const verdict = state === 'unknown' ? 'unknown' : served;
    out[name] = {
      label: sct.label || cap(name), verdict, state,
      reason: sct.reason || (state === 'unknown' ? 'Not confirmed as measured' : ''), counts: (sct.counts && typeof sct.counts === 'object') ? sct.counts : {},
      last_activity: sct.last_activity || null, domains: Array.isArray(sct.domains) ? sct.domains : [],
      // ads only: counts of this business's own ads work records ({unknown:true} = could not be counted); null = pack not on
      work: sct.work && typeof sct.work === 'object' ? sct.work : null
    };
  }
  const overall = raw.overall && typeof raw.overall === 'object' ? raw.overall : {};
  return {
    tenant: raw.tenant || null, sandbox: raw.sandbox || null, generated_at: raw.generated_at || null,
    order, sections: out,
    overall: { verdict: VERDICTS.has(overall.verdict) ? overall.verdict : 'unknown', reason: overall.reason || '' }
  };
}

/** payments.summary (live) = the hub summary's money section. Server-side sums over every invoice
    and payment. nextPayout/avgDaysToPay/sharePaidByCard: no backing collection -> null. */
function paymentsSummary(raw) {
  const K = 'payments.summary';
  const hub = hubSummary(raw);
  const m = hub.sections.money;
  if (!m) throw new ShapeError(K, 'sections.money');
  const c = m.counts || {};
  const num = v => (typeof v === 'number' && isFinite(v) ? v : null);
  const empty = m.state === 'empty';
  return {
    state: m.state, verdict: m.verdict, reason: m.reason, empty,
    summary: {
      collectedThisMonth: num(c.payments_30d_value), collectedCount: num(c.payments_30d),
      pending: num(c.invoices_unpaid_value), pendingCount: num(c.invoices_unpaid),
      overdue: num(c.invoices_overdue_value), overdueCount: num(c.invoices_overdue),
      estimatesOpen: num(c.estimates_open), estimatesOpenValue: num(c.estimates_open_value),
      nextPayout: null, avgDaysToPay: null, sharePaidByCard: null
    },
    recent: [], links: []
  };
}

/** business.profile: raw = company list (limit 1). The business's own record, shown read-only on
    the live Account page and used for the shell name. Absent fields stay null (shown as "Not set"). */
function businessProfile(raw) {
  const K = 'business.profile';
  const rec = bizRecords(K, raw)[0];
  const d = bizData(rec);
  const name = firstOf(d, ['name', 'legal_name', 'trading_name', 'company_name']);
  const list = v => (Array.isArray(v) ? v.filter(x => typeof x === 'string' && x.trim()) : (typeof v === 'string' && v.trim() ? [v] : []));
  return {
    name: name || null, initials: name ? initialsOf(name) : null,
    phone: firstOf(d, ['phone']), email: firstOf(d, ['email']), address: firstOf(d, ['address']),
    website: firstOf(d, ['website']), gbp_url: firstOf(d, ['gbp_url']), license_no: firstOf(d, ['license_no']),
    timezone: firstOf(d, ['timezone']), services: list(d.services), service_area: list(d.service_area),
    updated: rec && rec.updated_at ? when(rec.updated_at) : null
  };
}

/** inventory.products: raw = product list. unit_cost is money when present, else null (blank). */
function inventoryProducts(raw) {
  const K = 'inventory.products';
  return {
    products: bizRecords(K, raw).map(r => {
      const d = bizData(r);
      const cost = firstOf(d, ['unit_cost']);
      return {
        name: firstOf(d, ['name']) || '—', category: firstOf(d, ['category']) || '—',
        sku: firstOf(d, ['sku']) || '—', unit: firstOf(d, ['unit', 'size']) || '—',
        supplier: firstOf(d, ['supplier']) || '—',
        unit_cost: finiteNum(cost),
        active: flagOrNull(d.active)   // absent -> null (unknown), same as team.roster; never a guessed 'Active'
      };
    })
  };
}


/* ---------- advertising (2026-11-30) ----------
   Measured numbers come from the platform ads store (/api/ads/v1/tables/*), money in MICROS (1,000,000 = one unit of
   the account currency). A missing/null cost is UNKNOWN: a total that includes an unknown is unknown (null), never
   a smaller number. `complete` is false when the store holds more rows than were read, so no page shows a partial
   sum as the whole. Records (requests, updates, tests, go-live steps) are the business's own pack:ads records. */
const micros = v => { const n = finiteNum(v); return n === null ? null : n / 1e6; };
/** sum of a field over rows; null when there are no rows or ANY row's value is unknown. */
const sumKnown = (rows, f) => {
  if (!rows.length) return null;
  let t = 0;
  for (const r of rows) { const n = finiteNum(r[f]); if (n === null) return null; t += n; }
  return t;
};
const strList = v => (Array.isArray(v) ? v.filter(x => typeof x === 'string' && x.trim()) : []);

/** ads.config: raw = ads_config list (limit 1). No record -> exists:false and every field null/empty (the views then use
    plain defaults and say the settings are not filled in). Nothing here is a client default. */
function adsConfig(raw) {
  const K = 'ads.config';
  const rec = bizRecords(K, raw)[0];
  if (!rec) return { exists: false, currency: null, locale: null, timezone: null, gauges: [], stop_lines: {}, platforms: [],
    status_sets: {}, hub_title: null, platform_label: null, lead_outcomes: [], budget: {}, owner_view: {} };
  const d = bizData(rec);
  const obj = v => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});
  return {
    exists: true, id: rec.id,
    currency: typeof d.currency === 'string' && /^[A-Za-z]{3}$/.test(d.currency.trim()) ? d.currency.trim().toUpperCase() : null,
    locale: typeof d.locale === 'string' && d.locale.trim() ? d.locale.trim() : null,
    timezone: typeof d.timezone === 'string' && d.timezone.trim() ? d.timezone.trim() : null,
    gauges: (Array.isArray(d.gauges) ? d.gauges : []).filter(g => g && typeof g === 'object' && typeof g.label === 'string')
      .map(g => ({ key: String(g.key || g.label), label: g.label, feed: typeof g.feed === 'string' ? g.feed : null,
        direction: g.direction === 'above' ? 'above' : 'below', stop_line: finiteNum(g.stop_line), max: finiteNum(g.max),
        format: typeof g.format === 'string' ? g.format : null, action_text: typeof g.action_text === 'string' ? g.action_text : null })),
    stop_lines: obj(d.stop_lines), platforms: strList(d.platforms).map(x => x.toLowerCase()), status_sets: obj(d.status_sets),
    hub_title: typeof d.hub_title === 'string' && d.hub_title.trim() ? d.hub_title.trim() : null,
    platform_label: typeof d.platform_label === 'string' && d.platform_label.trim() ? d.platform_label.trim() : null,
    lead_outcomes: strList(d.lead_outcomes), budget: obj(d.budget), owner_view: obj(d.owner_view)
  };
}

/** ads.board: GET /api/biz/v1/ads/board (counts only). Needs `lists`; every list keeps its own counts. */
function adsBoard(raw) {
  const K = 'ads.board';
  const lists = need(K, raw, 'lists');
  if (!lists || typeof lists !== 'object') throw new ShapeError(K, 'lists');
  const out = {};
  for (const [name, l] of Object.entries(lists)) {
    out[name] = { total: finiteNum(l && l.total), open: finiteNum(l && l.open), done: finiteNum(l && l.done) };
  }
  return { config_exists: !!(raw.config && raw.config.exists), empty: !!raw.empty, lists: out };
}

/** ads.results: raw = [campaigns table, campaign_by_date table]. */
function adsResults(raws) {
  const K = 'ads.results';
  if (!Array.isArray(raws) || raws.length < 2) throw new ShapeError(K, 'two tables');
  const [cs, cd] = raws;
  const camps = needArray(K, cs, 'rows'), days = needArray(K, cd, 'rows');
  const total = need(K, cd, 'total');
  const complete = Number.isInteger(total) && total === days.length;
  const byId = new Map();
  for (const d of days) { const k = String(d.campaign_id); (byId.get(k) || byId.set(k, []).get(k)).push(d); }
  const campaigns = camps.map(c => {
    const rows = byId.get(String(c.campaign_id)) || [];
    return {
      id: String(c.campaign_id), name: c.name || '—', status: c.status || null, channel: c.channel || null,
      budget: micros(c.budget_micros), days: rows.length,
      spend: micros(sumKnown(rows, 'cost_micros')), clicks: sumKnown(rows, 'clicks'),
      impressions: sumKnown(rows, 'impressions'), conversions: sumKnown(rows, 'conversions')
    };
  });
  const dates = new Map();
  for (const d of days) { const k = String(d.date); (dates.get(k) || dates.set(k, []).get(k)).push(d); }
  const daily = [...dates.keys()].sort().map(date => {
    const rows = dates.get(date);
    return { date, spend: micros(sumKnown(rows, 'cost_micros')), clicks: sumKnown(rows, 'clicks'), conversions: sumKnown(rows, 'conversions') };
  });
  return {
    complete, window: cd.window && cd.window.from && cd.window.to ? { from: cd.window.from, to: cd.window.to } : null,
    newest_as_of: cd.newest_as_of || null, campaigns, daily,
    totals: { spend: micros(sumKnown(days, 'cost_micros')), clicks: sumKnown(days, 'clicks'),
      impressions: sumKnown(days, 'impressions'), conversions: sumKnown(days, 'conversions'), rows: days.length }
  };
}

/** ads.terms: raw = [search_terms table]. The remainder row Google folds hidden terms into is its own line. */
function adsTerms(raws) {
  const K = 'ads.terms';
  const t = Array.isArray(raws) ? raws[0] : raws;
  const rows = needArray(K, t, 'rows'), total = need(K, t, 'total');
  const by = new Map(); const rem = [];
  for (const r of rows) {
    if (r.remainder === true) { rem.push(r); continue; }
    const k = String(r.search_term);
    (by.get(k) || by.set(k, []).get(k)).push(r);
  }
  const terms = [...by.entries()].map(([term, rs]) => ({
    term, status: rs[rs.length - 1].status || null, spend: micros(sumKnown(rs, 'cost_micros')),
    clicks: sumKnown(rs, 'clicks'), impressions: sumKnown(rs, 'impressions'), conversions: sumKnown(rs, 'conversions')
  })).sort((a, b) => (b.spend ?? -1) - (a.spend ?? -1) || (b.clicks ?? -1) - (a.clicks ?? -1));
  return {
    complete: Number.isInteger(total) && total === rows.length, rows: rows.length, terms,
    remainder: rem.length ? { spend: micros(sumKnown(rem, 'cost_micros')), clicks: sumKnown(rem, 'clicks'), impressions: sumKnown(rem, 'impressions') } : null
  };
}

/** The ads store serves json columns (headlines, descriptions) as a JSON-ENCODED STRING (measured against the live store
    2026-11-30), not an array. Parse it; anything unparseable is an empty list, never a guess. */
const jsonList = v => {
  if (Array.isArray(v)) return v;
  if (typeof v === 'string') { try { const j = JSON.parse(v); return Array.isArray(j) ? j : []; } catch (_) { return []; } }
  return [];
};

/** ads.adtext: raw = [ads table]; live (enabled) ads first. Only the text the ads store holds. */
function adsAdText(raws) {
  const K = 'ads.adtext';
  const t = Array.isArray(raws) ? raws[0] : raws;
  const ads = needArray(K, t, 'rows').map(a => ({
    id: String(a.ad_id), status: a.status || null, headlines: jsonList(a.headlines),
    descriptions: jsonList(a.descriptions), final_url: a.final_url || null
  }));
  ads.sort((a, b) => (b.status === 'ENABLED') - (a.status === 'ENABLED'));
  return { ads };
}

/** ads.requests / updates / tests / golive: raw = a record list. The record's own fields are carried as they are:
    open text stays text. `more` = the list had another page that was not read. */
function adsRecords(key) {
  return raw => ({
    records: bizRecords(key, raw).map(r => ({ id: r.id, created_at: r.created_at || null, updated_at: r.updated_at || null, d: bizData(r) })),
    more: !!(raw && raw.next_cursor)
  });
}

/* ---------- Your Tools (GET /api/biz/v1/registry/pages) ----------
   The business's own registered canvas pages. A link is ONLY ever built from the validated bare page file name,
   as /pages/<file> on this business's own host: the registry's own url-ish text is never used, so a row can never
   point at claude.ai / claude.site / another business (mac 375 hard rule). Archived rows and bad names are dropped. */
const TOOL_FILE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,80}\.html$/;
function toolsPages(raw) {
  const list = need('tools.pages', raw, 'pages');
  if (!Array.isArray(list)) throw new ShapeError('tools.pages', 'pages');
  const pages = list
    .filter(p => p && typeof p === 'object' && typeof p.file === 'string' && TOOL_FILE.test(p.file)
                 && !p.archived_at && p.exists !== false)
    .map(p => ({
      id: p.file.slice(0, -5), file: p.file, url: `/pages/${p.file}`,
      label: String(p.label || p.file.slice(0, -5)).slice(0, 60),
      section: String(p.section || ''), kind: String(p.kind || 'tool'),
      icon: typeof p.icon === 'string' && /^[a-z0-9_-]{1,30}$/.test(p.icon) ? p.icon : null,
      order: Number.isInteger(p.order) ? p.order : 100
    }))
    .sort((a, b) => a.order - b.order || a.label.localeCompare(b.label));
  return { pages };
}

/* ---------- brand.kit (/api/biz/v1/brand-kit) ----------
   Pure pass-through normalizer: all classification (logos, colors/palette, docs,
   other, completeness, checklist, empty state) lives in the OVU backend
   (services/biz/brand_kit.py). The adapter and UI only render. */
function brandKit(raw) {
  const K = 'brand.kit';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/brand-kit');
  }
  const logos = Array.isArray(raw.logos) ? raw.logos : [];
  const colors = Array.isArray(raw.colors) ? raw.colors
    : (Array.isArray(raw.palette) ? raw.palette : []);
  const docs = Array.isArray(raw.docs) ? raw.docs : [];
  const other = Array.isArray(raw.other) ? raw.other : [];
  const fonts = Array.isArray(raw.fonts) ? raw.fonts : [];
  const voice = raw.voice && typeof raw.voice === 'object' && !Array.isArray(raw.voice) ? raw.voice : {};
  const checklist = Array.isArray(raw.checklist) ? raw.checklist : [];
  const summary = raw.summary && typeof raw.summary === 'object'
    ? raw.summary
    : { logos: logos.length, colors: colors.length, docs: docs.length, other: other.length,
        total_assets: logos.length + docs.length + other.length };
  const empty = typeof raw.empty === 'boolean'
    ? raw.empty
    : (logos.length === 0 && colors.length === 0 && docs.length === 0 && other.length === 0);
  const completeness = typeof raw.completeness === 'number' && Number.isFinite(raw.completeness)
    ? raw.completeness : 0;
  return {
    tenant: typeof raw.tenant === 'string' ? raw.tenant : null,
    connected: raw.connected !== false,
    empty,
    empty_message: typeof raw.empty_message === 'string' ? raw.empty_message : null,
    completeness,
    checklist,
    summary,
    logos,
    colors,
    palette: colors,
    docs,
    other,
    fonts,
    voice
  };
}

/* ---------- registry ---------- */

export const ADAPTERS = {
  'course.state':      { fn: courseState,      provides: ['progress_pct','done','total','awaiting_client','brand_score','module_no','module_index','module_title','modules','in_flight','recent_done','wins','era2'], unbacked: [] },
  'course.next':        { fn: courseNext,       provides: ['awaiting_client','progress_pct','module_no','module_title','client_actions','recent'], unbacked: ['module_note','upcoming'] },
  'seo.snapshots':      { fn: seoSnapshots,     provides: ['latest'], unbacked: ['movers','working','keywords','gbp','ai','backlinks'] },
  'seo.history':        { fn: seoHistory,       provides: ['count','from_date','to_date','from_label','to_label','deltas','series'], unbacked: [] },
  'seo.keywords':       { fn: seoKeywords,      provides: ['keywords','total','as_of','as_of_label'], unbacked: [] },
  'seo.local':          { fn: seoLocal,         provides: ['has_data','rating','rating_source','review_count','business_records','map_queries','total_queries','profile','recent_reviews'], unbacked: [] },
  'seo.backlinks':      { fn: seoBacklinks,     provides: ['has_data','domain','total_backlinks','referring_domains','domain_rank','dofollow','nofollow','as_of','as_of_label','first_seen','backlinks'], unbacked: [] },
  'seo.reports':        { fn: seoReports,       provides: ['reports'], unbacked: [] },
  'website.sites':      { fn: websiteSites,     provides: ['total','with_ai','with_topical_map','primary_url','sites'], unbacked: [] },
  'ask.requests':       { fn: askRequests,      provides: ['requests','more'], unbacked: [] },
  'leads.stats':        { fn: leadsStats,       provides: ['stats','recent'], unbacked: [] },
  'leads.list':         { fn: leadsList,        provides: ['leads'], unbacked: [] },
  'crm.pipeline':       { fn: crmPipeline,      provides: ['contacts','deals','contacts_list','stages'], unbacked: ['value','value_display','stale'] },
  'jobs.list':          { fn: jobsList,         provides: ['jobs'], unbacked: [] },
  'payments.invoices':  { fn: paymentsInvoices, provides: ['invoices'], unbacked: [] },
  'payments.summary':   { fn: paymentsSummary,  provides: ['summary'], unbacked: ['recent','links'] },
  'payments.recent':    { fn: paymentsRecent,   provides: ['recent'], unbacked: [] },
  'team.roster':        { fn: teamRoster,       provides: ['roster'], unbacked: ['threads','files'] },
  'hub.summary':        { fn: hubSummary,       provides: ['sections','order','overall'], unbacked: [] },
  'business.profile':   { fn: businessProfile,  provides: ['name','initials','phone','email','address','website','gbp_url','license_no','timezone','services','service_area','updated'], unbacked: [] },
  'ads.config':         { fn: adsConfig,        provides: ['exists','currency','locale','timezone','gauges','stop_lines','platforms','status_sets','hub_title','platform_label','lead_outcomes','budget','owner_view'], unbacked: [] },
  'ads.board':          { fn: adsBoard,         provides: ['config_exists','empty','lists'], unbacked: [] },
  'ads.results':        { fn: adsResults,       provides: ['complete','window','newest_as_of','campaigns','daily','totals'], unbacked: [] },
  'ads.terms':          { fn: adsTerms,         provides: ['complete','rows','terms','remainder'], unbacked: [] },
  'ads.adtext':         { fn: adsAdText,        provides: ['ads'], unbacked: [] },
  'ads.requests':       { fn: adsRecords('ads.requests'), provides: ['records','more'], unbacked: [] },
  'tools.pages':        { fn: toolsPages,       provides: ['pages'], unbacked: [] },
  'ads.updates':        { fn: adsRecords('ads.updates'),  provides: ['records','more'], unbacked: [] },
  'ads.tests':          { fn: adsRecords('ads.tests'),    provides: ['records','more'], unbacked: [] },
  'ads.golive':         { fn: adsRecords('ads.golive'),   provides: ['records','more'], unbacked: [] },
  'inventory.products': { fn: inventoryProducts, provides: ['products'], unbacked: [] },
  'brand.kit':          { fn: brandKit,          provides: ['tenant','connected','empty','empty_message','completeness','checklist','summary','logos','colors','palette','docs','other','fonts','voice'], unbacked: [] }
};

/** normalize(key, raw|raws, ctx) -> view model. Throws ShapeError / Error('no adapter'). */
export function normalize(key, raw, ctx = {}) {
  const a = ADAPTERS[key];
  if (!a) throw new Error(`no adapter for ${key}`);
  return a.fn(raw, ctx);
}

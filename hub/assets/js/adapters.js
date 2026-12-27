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
import { clockTime } from './clock.js';

import { parseMoney, readAmount, CANCELLED, payWord } from './money.js';
import { MONTHS_LONG, localParts, dayKey, todayKey, daysBetween, dayLabel, monthKey,
  monthLabel, dayWords, waitedFor } from './dates.js';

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

/** The day as dates.js says it, with the time of day for today: "today, 8:04 AM" | "yesterday" | "3 days ago" |
    "Aug 24". '—' when absent. Days are the business's; a value with no time never gets one. */
export function when(iso, now = new Date()) {
  const p = iso ? localParts(iso) : null;
  const words = p ? dayWords(p.key, now) : '';
  if (words !== 'today' || p.h === null) return words || '—';
  return `today, ${clockTime(`${p.h}:${String(p.min).padStart(2, '0')}`).replace(' ', '\u00a0')}`;   // "1:01 AM" never breaks in two
}
const dateLabel = dayLabel;
const cap = s => (s ? String(s).charAt(0).toUpperCase() + String(s).slice(1) : '—');
const sourceName = s => (/^[a-z]+$/.test(s || '') ? cap(s) : s || '—');
/** Safely unwrap a string, JSON string, array, or object field into readable text (never "[object Object]"). */
function unwrapText(v, maxLen = 140, depth = 0) {
  if (v === null || v === undefined || depth > 3) return '';
  if (typeof v === 'string') {
    const raw = v.trim();
    if (!raw || /^\[object [A-Za-z]+\]$/.test(raw)) return '';
    if ((raw.startsWith('{') && raw.endsWith('}')) || (raw.startsWith('[') && raw.endsWith(']'))) {
      try {
        const nested = unwrapText(JSON.parse(raw), maxLen, depth + 1);
        if (nested) return nested;
      } catch (_) {}
    }
    const s = raw.replace(/^["'{\\]+|["'}\\]+$/g, '').replace(/^(?:domain|keyword|query|target)[\\"']+:[\\"'\s]*/i, '').trim();      // a cut-off {"domain":"...
    if (!s || /^\[object [A-Za-z]+\]$/.test(s)) return '';
    return maxLen && s.length > maxLen ? s.slice(0, maxLen) : s;
  }
  if (typeof v === 'number') return Number.isFinite(v) ? String(v) : '';
  if (typeof v === 'boolean') return '';
  if (Array.isArray(v)) {
    const joined = v.map(x => unwrapText(x, maxLen, depth + 1)).filter(Boolean).join(', ');
    return maxLen && joined.length > maxLen ? joined.slice(0, maxLen) : joined;
  }
  if (typeof v === 'object') {
    const keys = [
      'question', 'user_prompt', 'query', 'topic', 'prompt', 'keyword',
      'text', 'title', 'name', 'label', 'domain', 'site', 'url', 'target', 'snippet', 'source', 'value'
    ];
    for (const k of keys) {
      if (k in v) {
        const s = unwrapText(v[k], maxLen, depth + 1);
        if (s) return s;
      }
    }
    for (const val of Object.values(v)) {
      if (typeof val === 'string') {
        const s = unwrapText(val, maxLen, depth + 1);
        if (s) return s;
      }
    }
  }
  return '';
}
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

/* ---------- B13: foreign-domain course evidence guard ----------
   Never render a course evidence URL whose host is not in THIS tenant's own domains
   (or a known public directory/social platform where business listings legitimately live).
   Prevents stale cross-tenant evidence (e.g. another tenant's example.com refs)
   from ever rendering in any hub view. */
const KNOWN_EVIDENCE_PLATFORM_HOSTS = new Set([
  'google.com', 'g.page', 'maps.app.goo.gl', 'facebook.com', 'fb.com',
  'instagram.com', 'linkedin.com', 'yelp.com', 'bbb.org', 'youtube.com',
  'youtu.be', 'tiktok.com', 'x.com', 'twitter.com', 'nextdoor.com',
  'angi.com', 'homeadvisor.com', 'thumbtack.com', 'apple.com', 'bing.com',
  'bingplaces.com', 'yellowpages.com', 'trustpilot.com', 'houzz.com',
  'pinterest.com', 'mapquest.com', 'foursquare.com'
]);

function normHost(d) {
  return String(d || '').trim().toLowerCase().replace(/^https?:\/\//, '').split('/')[0].split(':')[0].replace(/^www\./, '');
}

function hostMatches(host, base) {
  return Boolean(host && base && (host === base || host.endsWith('.' + base)));
}

/** Pure guard: returns true iff `url` is safe to render as course evidence for this tenant. */
export function isAllowedCourseEvidenceUrl(url, allowedDomains = [], tenantSlug = '') {
  const u = String(url || '').trim();
  if (!u) return false;
  if (u.startsWith('/pages/') || u.startsWith('/uploads/') || u.startsWith('file:')) {
    return !u.includes('..');
  }
  if (!/^https?:\/\//i.test(u)) return false;
  let host;
  try {
    host = normHost(new URL(u).hostname);
  } catch (_) {
    return false;
  }
  if (!host) return false;
  const slug = String(tenantSlug || '').trim().toLowerCase();
  if (slug && host === `${slug}.jam-bot.com`) return true;
  for (const d of (Array.isArray(allowedDomains) ? allowedDomains : [])) {
    const clean = normHost(d);
    if (clean && hostMatches(host, clean)) return true;
  }
  for (const plat of KNOWN_EVIDENCE_PLATFORM_HOSTS) {
    if (hostMatches(host, plat)) return true;
  }
  return false;
}

function courseState(raw, ctx = {}) {
  const K = 'course.state';
  const now = ctx.now || new Date();
  const allowedDomains = Array.isArray(ctx.allowedDomains) ? ctx.allowedDomains : [];
  const tenantSlug = String(ctx.tenant || raw.tenant || '').trim().toLowerCase();
  const guardDomains = Boolean(ctx.enforceDomainGuard || Array.isArray(ctx.allowedDomains) || tenantSlug);
  const safeEvidenceUrl = u => {
    if (typeof u !== 'string') return '';
    const trimmed = u.trim();
    if (!trimmed) return '';
    if (!guardDomains) return trimmed;
    return isAllowedCourseEvidenceUrl(trimmed, allowedDomains, tenantSlug) ? trimmed : '';
  };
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
        proof_url: safeEvidenceUrl(ev.url),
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
    wins: done.map(x => {
      const safeUrl = safeEvidenceUrl(x.st.evidence && x.st.evidence.url);
      return {
        item_id: String(x.it.id || ''),
        title: label(x.it), area: ui(x.m.id)[0], when: when(x.st.updated_at, now),
        proof: safeUrl ? 'See it' : '—',
        proof_url: safeUrl,
        proof_value: (x.st.evidence && typeof x.st.evidence.value === 'string') ? x.st.evidence.value : ''
      };
    }),
    era2: {
      brand_score_series: historySeries(mh, 'brand_score'),
      reviews_series: historySeries(mh, 'reviews_count'),
      keywords_series: historySeries(mh, 'ranked_keywords'),
      llm_mentions_series: historySeries(mh, 'llm_mentions'),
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
      when: waitedFor(a.updated_at, now) ? `Waiting ${waitedFor(a.updated_at, now)}` : '—'
    })),
    recent: events.map(e => ({
      icon: e.type === 'achievement' ? 'emoji_events' : (e.to === 'done' ? 'check_circle' : 'sync'),
      title: e.title || e.note || e.item || '—',
      when: when(e.at, now),
      at: e.at || '',
      type: e.type || '',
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
      est_traffic: num(pick('est_traffic')), backlinks_count: num(pick('backlinks_count')),
      referring_domains: finiteNum(last.referring_domains)        // websites; a server without it leaves null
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
      backlinks: diff(first.backlinks_count, last.backlinks_count),
      referring_domains: diff(first.referring_domains, last.referring_domains)
    } : { top3: null, top10: null, total_keywords: null, backlinks: null, referring_domains: null },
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

  const rawStars = rev.starDistribution && typeof rev.starDistribution === 'object' ? rev.starDistribution : null;
  const star_distribution = rawStars ? {
    5: finiteNum(rawStars[5] ?? rawStars['5']) ?? 0,
    4: finiteNum(rawStars[4] ?? rawStars['4']) ?? 0,
    3: finiteNum(rawStars[3] ?? rawStars['3']) ?? 0,
    2: finiteNum(rawStars[2] ?? rawStars['2']) ?? 0,
    1: finiteNum(rawStars[1] ?? rawStars['1']) ?? 0
  } : null;
  const starTotal = star_distribution ? Object.values(star_distribution).reduce((a, b) => a + b, 0) : 0;
  const rawSent = rev.sentiment && typeof rev.sentiment === 'object' ? rev.sentiment : null;
  const sentiment = rawSent ? {
    positive: finiteNum(rawSent.positive) ?? 0,
    neutral: finiteNum(rawSent.neutral) ?? 0,
    negative: finiteNum(rawSent.negative) ?? 0
  } : null;

  const has_data = Boolean((review_count && review_count > 0) || rating !== null || bd.length > 0 || mr.length > 0);
  return {
    has_data, rating, rating_source, review_count,
    business_records: bd.length, map_queries: mr.length,
    total_queries: finiteNum(raw.totalQueries) ?? (bd.length + mr.length),
    star_distribution: starTotal > 0 ? star_distribution : null,
    sentiment,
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
      site: unwrapText(b.site || b.domain_from || b.url_from, 160) || '—',
      kind: unwrapText(b.kind || b.type, 60) || '—',
      dr: finiteNum(b.dr ?? b.domain_from_rank ?? b.rank),
      when: b.first_seen ? dateLabel(b.first_seen) : (unwrapText(b.when, 40) || '—')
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

/** Site health audits from /api/seo/accumulated/audits. */
function seoAudits(raw) {
  const K = 'seo.audits';
  const list = needArray(K, raw, 'audits');
  const series = list
    .filter(a => a && finiteNum(a.onpage_score) !== null)
    .map(a => ({ x: dateLabel(a.date), y: Math.round(finiteNum(a.onpage_score)) }));
  const latest = list.length ? list[list.length - 1] : null;
  const latest_score = latest ? finiteNum(latest.onpage_score) : null;
  return {
    has_data: latest_score !== null,
    count: list.length,
    latest_score: latest_score !== null ? Math.round(latest_score) : null,
    latest_pages: latest ? finiteNum(latest.total_pages) : null,
    latest_errors: latest ? finiteNum(latest.errors) : null,
    latest_warnings: latest ? finiteNum(latest.warnings) : null,
    latest_date: latest && latest.date ? dateLabel(latest.date) : null,
    series
  };
}

/** Competitor comparison from /api/seo/accumulated/competitors. */
function seoCompetitors(raw) {
  const K = 'seo.competitors';
  const list = needArray(K, raw, 'competitors');
  const competitors = list
    .filter(c => c && typeof c.domain === 'string' && c.domain.trim())
    .map(c => {
      const m = c.metrics && typeof c.metrics === 'object' ? c.metrics : {};
      return {
        domain: c.domain.trim(),
        organic_keywords: finiteNum(m.organic_keywords),
        organic_traffic: finiteNum(m.organic_traffic),
        common_keywords: finiteNum(m.common_keywords),
        rank: finiteNum(m.rank)
      };
    })
    .sort((a, b) => (b.common_keywords ?? b.organic_keywords ?? 0) - (a.common_keywords ?? a.organic_keywords ?? 0));
  return {
    has_data: competitors.length > 0,
    total: competitors.length,
    competitors
  };
}

/** SEO alerts / active work items from /api/seo/alerts. */
function seoAlerts(raw) {
  const K = 'seo.alerts';
  const list = needArray(K, raw, 'alerts');
  const alerts = list.filter(Boolean).map(a => ({
    id: a.id ?? null,
    title: String(a.title || a.alert_type || a.type || 'SEO update').trim(),
    message: String(a.message || a.description || '').trim(),
    severity: String(a.severity || 'info').toLowerCase(),
    domain: typeof a.domain === 'string' ? a.domain : null,
    when: a.created_at ? dateLabel(a.created_at) : '—',
    is_read: Boolean(a.is_read)
  }));
  return {
    count: alerts.length,
    unread_count: finiteNum(raw.unread_count) ?? alerts.filter(a => !a.is_read).length,
    alerts
  };
}

/** Tracked keywords from /api/seo/tracked-keywords. */
function seoTracked(raw) {
  const K = 'seo.tracked';
  const list = needArray(K, raw, 'keywords');
  const keywords = list
    .filter(k => k && typeof (k.keyword || k.kw) === 'string' && String(k.keyword || k.kw).trim())
    .map(k => {
      const pos = finiteNum(k.current_rank ?? k.rank ?? k.position);
      const prev = finiteNum(k.previous_rank ?? k.prev_rank);
      const change = pos !== null && prev !== null ? prev - pos : finiteNum(k.change);
      return {
        kw: String(k.keyword || k.kw).trim(),
        pos,
        prev_pos: prev,
        change,
        vol: finiteNum(k.search_volume ?? k.volume),
        page: typeof (k.target_url || k.url) === 'string' && (k.target_url || k.url).trim() ? String(k.target_url || k.url).trim() : '—',
        at: k.last_checked || k.updated_at || k.added_at || null
      };
    });
  return { total: keywords.length, keywords };
}

/** AI visibility & brand mentions from [content-monitor, history?tool=ai_visibility].
    Honest: returns has_data=false and share_pct=null whenever no real mentions/queries exist. */
function seoAi(raws) {
  const K = 'seo.ai';
  const [cmRaw, histRaw] = Array.isArray(raws) ? raws : [raws, null];
  if (!cmRaw || typeof cmRaw !== 'object') throw new ShapeError(K, 'content-monitor object');
  const cmMentions = Array.isArray(cmRaw.mentions) ? cmRaw.mentions : [];
  const histQueries = histRaw && Array.isArray(histRaw.queries) ? histRaw.queries : [];
  const rawSent = cmRaw.sentiment && typeof cmRaw.sentiment === 'object' ? cmRaw.sentiment : {};
  const sentiment = {
    positive: finiteNum(rawSent.positive) ?? 0,
    neutral: finiteNum(rawSent.neutral) ?? 0,
    negative: finiteNum(rawSent.negative) ?? 0
  };
  const totalSentiment = sentiment.positive + sentiment.neutral + sentiment.negative;
  const top_sources = (Array.isArray(cmRaw.topSources) ? cmRaw.topSources : [])
    .filter(s => s && typeof s.domain === 'string' && s.domain.trim() && finiteNum(s.count) !== null && s.count > 0)
    .map(s => ({ domain: s.domain.trim(), count: Math.round(finiteNum(s.count)) }));

  const rows = [];
  for (const m of cmMentions.slice(0, 50)) {
    if (!m || typeof m !== 'object') continue;
    rows.push({
      q: unwrapText(m.title, 140) || unwrapText(m.snippet, 140)
        || unwrapText(m.question ?? m.query ?? m.topic ?? m.prompt ?? m.text ?? m.name, 140)
        || 'Brand mention',
      named: true,
      who: unwrapText(m.source, 80) || 'AI / Web',
      platform: unwrapText(m.type, 40) || 'mention',
      date: m.date ? dateLabel(m.date) : '—'
    });
  }
  let aiHits = 0;
  let aiChecks = 0;
  for (const q of histQueries.slice(0, 50)) {
    if (!q || typeof q !== 'object') continue;
    const items = Array.isArray(q.items) ? q.items : [];
    const sum = q.summary && typeof q.summary === 'object' ? q.summary : {};
    const cnt = finiteNum(sum.total_count ?? sum.mentions_count ?? q.result_count) ?? items.length;
    aiChecks++;
    if (cnt > 0) aiHits++;
    const qp = q.query_params && typeof q.query_params === 'object' ? q.query_params : {};
    const qText = unwrapText(q.query_target, 120)
      || unwrapText(qp.user_prompt ?? qp.prompt ?? qp.question ?? qp.query ?? qp.topic ?? qp.keyword ?? qp.target, 120)
      || unwrapText(q.question ?? q.query ?? q.topic ?? q.prompt ?? q.text ?? q.title ?? q.name, 120);
    if (rows.length < 50 && (qText || q.query_target || items.length)) {
      rows.push({
        q: qText || 'AI visibility check',
        named: cnt > 0,
        who: cnt > 0 ? `${cnt} mention${cnt === 1 ? '' : 's'}` : 'Not cited yet',
        platform: 'ai_visibility',
        date: q.created_at ? dateLabel(q.created_at) : '—'
      });
    }
  }
  const mention_count = cmMentions.length > 0 ? cmMentions.length : (aiHits > 0 ? aiHits : null);
  const query_count = aiChecks > 0 ? aiChecks : (cmMentions.length > 0 ? cmMentions.length : null);
  const share_pct = aiChecks > 0 ? Math.round((aiHits / aiChecks) * 100) : null;
  const has_data = Boolean((mention_count !== null && mention_count > 0) || rows.length > 0 || top_sources.length > 0 || totalSentiment > 0);
  return {
    has_data,
    mention_count,
    query_count,
    share_pct,
    sentiment: totalSentiment > 0 ? sentiment : null,
    top_sources,
    rows
  };
}

/** Local map pack geo-grid runs from /api/seo/local-grid/runs. */
function seoLocalGrid(raw) {
  const K = 'seo.localGrid';
  const runs = needArray(K, raw, 'runs');
  const completed = runs.find(r => r && (r.status === 'completed' || r.status === 'done')) || runs[0] || null;
  return {
    enrolled: raw.enrolled !== false,
    has_data: Boolean(completed && completed.run_id),
    runs_count: runs.length,
    latest_run: completed ? {
      run_id: String(completed.run_id || ''),
      keyword: String(completed.keyword || ''),
      domain: typeof completed.domain === 'string' ? completed.domain : null,
      size: finiteNum(completed.size),
      spacing_mi: finiteNum(completed.spacing_mi),
      status: String(completed.status || ''),
      finished_at: completed.finished_at ? dateLabel(completed.finished_at) : null,
      summary: completed.summary && typeof completed.summary === 'object' ? completed.summary : null,
      points: Array.isArray(completed.points) ? completed.points : []
    } : null
  };
}

/* ---------- leads ---------- */

/** The read of the leads still at the stage "new", with their answers. Home, the menu badge and Customers ask for the same,
    so it is read once. */
export const NEW_LEADS = { status: 'new', limit: 500 };
/** New leads still waiting: the stage's count less those marked Booked, Junk or No answer (an answer leaves the stage as
    it is). counted = the stage's count (null = not known); newest = the read of NEW_LEADS.
    -> a number, or null when it cannot be told: no number is better than a wrong one. */
export function leadsWaiting(counted, newest) {
  if (!(counted > 0)) return counted;
  if (!newest?.ok) return null;
  const read = newest.data.recent || [], unanswered = read.filter(l => !l.outcome).length;
  return Math.max(counted - (read.length - unanswered), unanswered);
}

const leadWhat = l => l.service_type || (l.message ? String(l.message).slice(0, 60) : '—');

function leadsStats(raws) {
  const K = 'leads.stats';
  const [statsRaw, listRaw] = Array.isArray(raws) ? raws : [raws, null];
  const st = need(K, statsRaw, 'stats');
  const stats = {};
  for (const f of ['total', 'new_count', 'contacted', 'quoted', 'won', 'lost', 'spam']) stats[f] = need(K, st, f);
  const recent = listRaw ? needArray(K, listRaw, 'leads').map(l => ({
    name: l.name || '—', what: leadWhat(l), when: when(l.created_at),
    phone: l.phone || '',
    at: l.created_at || '',
    outcome: ['booked', 'junk', 'no_answer'].includes(l.outcome) ? l.outcome : null,
    source: l.form_type ? `${cap(l.form_type)} form` : sourceName(l.source_site)
  })) : [];
  return { stats, recent };
}

/* ---------- spam caught + Spam folder (Plan > Spam) ----------
   Website-form spam = the business's own leads whose status is "spam" (biz/v1 lead list, read through the lead system).
   The owner is looking at their OWN data behind their own login, so the folder carries what was caught (name, email, phone,
   message, form, site, date, reason). Nothing is invented: a missing field stays null and the view says "not given";
   the reason is only what the lead system stored (spam_reason), else null. Spam email / texts have no capture (unbacked). */
const MAX_FOLDER_TEXT = 4000;
function spamItem(r) {
  const d = (r && r.data) || {};
  const txt = v => (v === null || v === undefined || v === '' ? null : String(v).slice(0, MAX_FOLDER_TEXT));
  const id = String(r && r.id || '');
  return {
    id: /^[1-9]\d{0,17}$/.test(id) ? id : null,
    name: txt(d.name), email: txt(d.email), phone: txt(d.phone), message: txt(d.description), notes: txt(d.notes),
    site: txt(d.lead_source), form: txt(d.form_type), reason: txt(d.spam_reason),
    received_at: txt(d.received_at || r.created_at), when: when(d.received_at || r.created_at)
  };
}
function spamFolder(raw) {
  const K = 'spam.folder';
  const items = needArray(K, Array.isArray(raw) ? raw[0] : raw, 'records').map(spamItem);
  return { total: items.length, items };
}
function spamCaught(raw) {
  const K = 'spam.caught';
  const items = needArray(K, Array.isArray(raw) ? raw[0] : raw, 'records').map(spamItem);
  return { forms: { count: items.length, recent: items.slice(0, 5) } };
}
function spamCalls(raw) {
  const K = 'spam.calls';
  const c = need(K, raw, 'counts');
  for (const f of ['total', 'screened', 'kept', 'spam', 'sales', 'skipped_other']) {
    if (!Number.isFinite(c[f]) || c[f] < 0) throw new ShapeError(K, `counts.${f} (number)`);
  }
  const recent = needArray(K, raw, 'recent_spam').map(e => ({
    when: when(e.started), last4: /^\d{4}$/.test(String(e.caller_last4)) ? String(e.caller_last4) : '—',
    reason: e.reason === 'sales' ? 'Sales call' : 'Spam call', seconds: Number.isFinite(e.recording_s) ? e.recording_s : null
  }));
  return { counts: { total: c.total, screened: c.screened, kept: c.kept, spam: c.spam, sales: c.sales, skipped_other: c.skipped_other },
           screened: c.screened > 0, recent };
}

/* The town a lead gave: its own field, else the part before "ST 12345" of a comma-separated address. Else nothing. */
const leadTown = l => {
  const x = l.extra_fields || {};
  const own = String(l.city || x.city || x.town || '').trim();
  if (own) return own;
  const parts = String(l.address || '').split(',').map(p => p.trim()).filter(Boolean);
  if (parts.length > 2 && /^(usa?|united states|canada)$/i.test(parts[parts.length - 1])) parts.pop();
  if (parts.length > 1 && /^[A-Za-z]{2}\.?(\s+[A-Za-z0-9 -]{3,10})?$/.test(parts[parts.length - 1])) return parts[parts.length - 2];
  return parts.length === 2 && /^\d/.test(parts[0]) && !/\d/.test(parts[1]) ? parts[1] : '';   // "9 Some Lane, Town"
};

function leadsList(raw, ctx = {}) {
  const K = 'leads.list';
  const now = ctx.now || new Date();
  return {
    leads: needArray(K, raw, 'leads').map(l => ({
      // The outcome is what the server holds (null = not marked yet).
      id: Number.isInteger(l.id) ? l.id : null,
      outcome: ['booked', 'junk', 'no_answer'].includes(l.outcome) ? l.outcome : null,
      name: l.name || '—', what: leadWhat(l), site: sourceName(l.source_site),
      when: when(need(K, l, 'created_at'), now), stage: cap(need(K, l, 'status')),
      // The owner's own lead, behind the owner's sign-in: how to call back and what was asked. Shown only in the
      // tap-to-open panel and as tel: / sms: / mailto: links. fein, raw_data and the business figures stay out.
      phone: l.phone || '', email: l.email || '', address: l.address || '', town: leadTown(l),
      message: l.message || '', service: l.service_type || '', form: l.form_type || '',
      prefers: l.preferred_contact || '', company: l.business_name || l.company || '', at: l.created_at
    }))
  };
}

/* One page of leads with the server's own counts (all of this business's leads, whatever the page holds). */
function leadsPage(raw, ctx = {}) {
  const st = raw && typeof raw.stats === 'object' && raw.stats ? raw.stats : null;
  const n = v => (Number.isSafeInteger(v) && v >= 0 ? v : null);
  return {
    ...leadsList(raw, ctx),
    counts: st ? { total: n(st.total), new: n(st.new_count), contacted: n(st.contacted), quoted: n(st.quoted),
      won: n(st.won), spam: n(st.spam) } : null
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
/** A date-only value ("2026-12-19") is a calendar DAY in the business's own timezone, never midnight UTC. */
const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
export function parseDue(v) {
  const m = typeof v === 'string' ? DATE_ONLY.exec(v.trim()) : null;
  return { dt: m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : new Date(v), dateOnly: !!m };
}
/** Is this due value strictly in the past? A day with no time is past only after that day has ended. */
export function isPastDue(v, now) {
  const { dt, dateOnly } = parseDue(v);
  if (isNaN(dt)) return false;
  return dateOnly ? String(v).trim() < todayKey(now) : dt < now;
}
function dueLabel(due, now) {
  const key = dayKey(due);
  if (!key) return '—';
  const days = daysBetween(todayKey(now), key);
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
  lead: 'New inquiry', quoted: 'Quoted', scheduled: 'Scheduled', in_progress: 'In progress',
  on_hold: 'On hold', completed: 'Completed', invoiced: 'Invoiced', paid: 'Paid', cancelled: 'Cancelled'
};
const JOB_STAGE_ORDER = ['lead', 'quoted', 'scheduled', 'in_progress', 'on_hold', 'completed', 'invoiced', 'paid', 'cancelled'];
const JOB_OPEN = new Set(['lead', 'quoted', 'scheduled', 'in_progress', 'on_hold']);
/** "crew_lead" -> "Crew lead"; what a person typed stays as it is. */
const plainWords = v => (typeof v === 'string' && /^[a-z0-9]+(?:_[a-z0-9]+)+$/.test(v) ? cap(v.replace(/_/g, ' ')) : v);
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
    open_jobs: jobsRaw && !jobsRaw.next_cursor
      ? jobs.filter(j => JOB_OPEN.has(String(firstOf(bizData(j), ['status', 'stage']) || ''))).length : null,
    value: null, value_display: '—',   // UNBACKED here: money lives on estimates (hub summary)
    stale: [],                          // UNBACKED: no follow-up/staleness tracking on contact/job
    contacts_list: contacts.map(c => ({
      record_id: c.id ? String(c.id) : null,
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
      const quotedRaw = firstOf(jd, ['quoted_amount', 'estimate_total', 'amount']);
      const quoted = quotedRaw === null ? null : parseMoney(quotedRaw);
      return {
        record_id: j.id ? String(j.id) : null,
        id: firstOf(jd, ['job_number', 'number']) || '—',
        title: firstOf(jd, ['title', 'service_type']) || '—',
        customer: includedName(j) || legacyName || firstOf(jd, ['customer_name']) || '—',
        site: firstOf(jd, ['address', 'site']) || '—',
        when: firstOf(jd, ['scheduled_at']) ? dateLabel(jd.scheduled_at) : '—',
        quoted,
        ...(quotedRaw !== null && quoted === null ? { amount_bad: true } : {}),
        status: status ? stageLabel(String(status)) : '—'
      };
    })
  };
}

/** estimates.list: raw = [estimate list, line_item list] (or single estimate list).
    Accepts OVU { records: [{ id, data, included }] } AND flat { items: [...] } envelopes;
    throws ShapeError when neither records[] nor items[] is present. Empty list returns
    honest empty model (quotes: [], has_data: false, test_data: false) — never fake rows. */
const EST_STATUS_LABEL = {
  draft: 'Draft',
  issued: 'Issued',
  sent: 'Sent',
  accepted: 'Accepted',
  declined: 'Declined',
  superseded: 'Superseded',
  expired: 'Expired'
};
const EST_OPEN_STATUSES = new Set(['issued', 'sent']);
const ESTIMATE_PAGE_LIMIT = 200;
const ESTIMATE_LINE_ITEM_PAGE_LIMIT = 500;

function detectListCap(raw, rows, pageLimit) {
  const loaded = Array.isArray(rows) ? rows.length : 0;
  if (!raw || typeof raw !== 'object') {
    return { truncated: false, loaded, total: null, limit: pageLimit };
  }
  const nextCursor = raw.next_cursor;
  const hasNextCursor = nextCursor !== null && nextCursor !== undefined && String(nextCursor).trim() !== '';
  const hasMore = raw.has_more === true;
  const totalNum = finiteNum(firstOf(raw, ['total', 'total_count', 'count']));
  const totalExceeds = totalNum !== null && totalNum > loaded;
  const explicitLimit = finiteNum(raw.limit);
  const cap = explicitLimit !== null && explicitLimit > 0 ? explicitLimit : pageLimit;
  // A terminal store cursor proves an exact page or a fully collected list is complete.
  const atUnconfirmedCap = raw.next_cursor !== null && cap > 0 && loaded >= cap;
  const truncated = hasNextCursor || hasMore || totalExceeds || atUnconfirmedCap;
  return {
    truncated,
    loaded,
    total: totalExceeds ? totalNum : null,
    limit: cap
  };
}

function extractListRows(key, raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(key, 'root');
  if ('records' in raw) {
    if (!Array.isArray(raw.records)) throw new ShapeError(key, 'records (array)');
    return raw.records;
  }
  if ('items' in raw) {
    if (!Array.isArray(raw.items)) throw new ShapeError(key, 'items (array)');
    return raw.items;
  }
  throw new ShapeError(key, 'records|items');
}

function recordFields(rec) {
  if (rec && rec.data && typeof rec.data === 'object' && !Array.isArray(rec.data)) return rec.data;
  return (rec && typeof rec === 'object') ? rec : {};
}

function moneyField(obj, dollarKeys, centKeys) {
  const d = parseMoney(firstOf(obj, dollarKeys));
  if (d !== null) return Math.round(d * 100) / 100;
  const c = finiteNum(firstOf(obj, centKeys));
  if (c !== null) return Math.round(c) / 100;
  return null;
}

function normLineItem(rec, idx, fallbackEstimateId = null) {
  const d = recordFields(rec);
  const parentCol = d.parent_collection ? String(d.parent_collection).trim().toLowerCase() : null;
  const hasExplicitEstId = firstOf(d, ['estimate_id', 'quote_id']) !== null;
  if (parentCol && parentCol !== 'estimate' && !hasExplicitEstId) return null;
  const estId = firstOf(d, ['parent_id', 'estimate_id', 'quote_id']) || fallbackEstimateId;
  if (!estId) return null;
  const qty = finiteNum(firstOf(d, ['qty', 'quantity']));
  const rate = moneyField(d, ['rate', 'unit_price', 'price'], ['unit_price_cents', 'rate_cents', 'price_cents']);
  let amount = moneyField(d, ['amount', 'total', 'line_total'], ['amount_cents', 'total_cents', 'line_total_cents']);
  if (amount === null && qty !== null && rate !== null) {
    amount = Math.round(qty * rate * 100) / 100;
  }
  const order = finiteNum(firstOf(d, ['order', 'sort_order', 'position']));
  return {
    id: String((rec && rec.id) || d.id || `li-${idx + 1}`),
    estimate_id: String(estId),
    description: String(firstOf(d, ['description', 'name', 'title', 'label']) || 'Line item'),
    qty,
    unit: String(firstOf(d, ['unit']) || ''),
    rate,
    amount,
    order: order !== null ? order : idx + 1
  };
}

// The quote's own "good until" day. valid_until is the core field; the others are what older data used.
const EXPIRY_KEYS = ['valid_until', 'x_valid_until', 'expires_at', 'expiry_date'];

/** The finished surfaces of a takeoff, written on an estimate before anything is priced. A figure that is missing,
    blank or not a plain amount is null (shown as "—"), never 0. Imported estimates name the thickness `inches`; their
    `sqft` / `area_sqft` does not say whether openings are taken off, so it stays apart from the net area.
    unread = entries that say nothing at all, so that a shorter list is never shown without a word. */
function takeoffAreas(raw) {
  if (raw === null || raw === undefined) return { areas: [], unread: 0 };
  if (!Array.isArray(raw)) return { areas: [], unread: 1 };
  const word = v => (typeof v === 'string' || typeof v === 'number' ? String(v).trim() : '');
  const amount = v => {
    if (typeof v === 'string' ? !/^\s*\d+(\.\d+)?\s*$/.test(v) : typeof v !== 'number') return null;
    const n = Number(v);
    return Number.isFinite(n) && n >= 0 ? n + 0 : null;      // + 0: never "-0"
  };
  const areas = raw.map(a => {
    const d = a && typeof a === 'object' && !Array.isArray(a) ? a : {};
    const product = word(d.product) || word(d.material);
    const net = amount(d.net_sqft);
    return {
      name: word(d.name),
      material: product ? cap(product.replace(/_/g, ' ')) : '',
      thickness_in: amount(firstOf(d, ['thickness_in', 'inches'])),
      net_sqft: net,
      recorded_sqft: net === null ? amount(firstOf(d, ['area_sqft', 'sqft'])) : null,
      board_feet: amount(d.board_feet)
    };
  }).filter(a => a.name || a.material || a.net_sqft !== null || a.recorded_sqft !== null || a.board_feet !== null);
  return { areas, unread: raw.length - areas.length };
}

function estimatesList(raws, ctx = {}) {
  const K = 'estimates.list';
  const now = ctx.now || new Date();
  const [estRaw, lineRaw] = Array.isArray(raws) ? raws : [raws, null];
  const estRecs = extractListRows(`${K}:estimate`, estRaw);
  const lineRecs = lineRaw ? extractListRows(`${K}:line_item`, lineRaw) : [];
  const estCap = detectListCap(estRaw, estRecs, ESTIMATE_PAGE_LIMIT);
  const lineCap = detectListCap(lineRaw, lineRecs, ESTIMATE_LINE_ITEM_PAGE_LIMIT);

  const byEstimate = new Map();
  lineRecs.forEach((r, idx) => {
    const li = normLineItem(r, idx, null);
    if (!li) return;
    if (!byEstimate.has(li.estimate_id)) byEstimate.set(li.estimate_id, []);
    byEstimate.get(li.estimate_id).push(li);
  });
  for (const list of byEstimate.values()) {
    list.sort((a, b) => a.order - b.order);
  }

  const quotes = estRecs.map((rec, idx) => {
    const d = recordFields(rec);
    const id = String((rec && rec.id) || d.id || `est-${idx + 1}`);
    const number = String(firstOf(d, ['version_label', 'estimate_number', 'quote_number', 'number']) || '');
    const title = String(firstOf(d, ['title', 'name', 'subject']) || (number ? `Quote ${number}` : 'Untitled quote'));
    const legacyContact = d.contact && d.contact.data && firstOf(d.contact.data, ['name', 'company_name']);
    const customer = includedName(rec, 'contact_id')
      || legacyContact
      || firstOf(d, ['customer_name', 'client_name', 'contact_name'])
      || '—';
    const rawStatus = String(firstOf(d, ['status']) || '').trim().toLowerCase();
    const validRaw = firstOf(d, EXPIRY_KEYS);
    const validDay = validRaw ? dayKey(validRaw) : null;
    const marked = rawStatus === 'approved' ? 'accepted'
      : rawStatus === 'rejected' ? 'declined'
      : (rawStatus || 'unrecorded');
    // Sent or issued, and its own date is over: not open any more, listed as expired so it can be followed up.
    const status = EST_OPEN_STATUSES.has(marked) && validDay && validDay < todayKey(now) ? 'expired' : marked;
    const status_label = EST_STATUS_LABEL[status]
      || (status === 'unrecorded' ? 'Status not recorded' : cap(status.replace(/_/g, ' ')));
    const is_open = EST_OPEN_STATUSES.has(status);
    const subtotal = moneyField(d, ['subtotal'], ['subtotal_cents']);
    const tax = moneyField(d, ['tax', 'tax_amount'], ['tax_cents', 'tax_amount_cents']);
    const { value: total, bad } = readAmount(d, 'estimate');
    const sentRaw = firstOf(d, ['sent_at']);
    const acceptedRaw = firstOf(d, ['accepted_at']);
    const updatedRaw = (rec && rec.updated_at) || d.updated_at || (rec && rec.created_at) || d.created_at || null;

    const linkedItems = byEstimate.get(id) || [];
    const embeddedItems = !linkedItems.length && Array.isArray(d.lines)
      ? d.lines.map((l, i) => normLineItem(l, i, id)).filter(Boolean)
      : [];
    const line_items = (linkedItems.length ? linkedItems : embeddedItems).map(({ estimate_id, ...rest }) => rest);
    const takeoff = takeoffAreas(d.areas);

    return {
      id,
      number,
      title,
      customer,
      version: Number.isInteger(rec && rec.version) ? rec.version : null,
      job_id: firstOf(d, ['job_id']) ? String(firstOf(d, ['job_id'])) : null,
      status,
      status_label,
      is_open,
      subtotal,
      tax,
      total,
      ...(bad ? { amount_bad: true } : {}),
      valid_until: validRaw ? dayLabel(validRaw) : '—',
      valid_until_raw: validRaw ? String(validRaw) : null,
      sent_at: sentRaw ? dateLabel(sentRaw) : null,
      accepted_at: acceptedRaw ? dateLabel(acceptedRaw) : null,
      updated_at: updatedRaw ? String(updatedRaw) : null,
      when: updatedRaw ? when(updatedRaw, now) : '—',
      notes: typeof d.notes === 'string' ? d.notes.trim() : '',
      frozen: flagOrNull(d.frozen),
      line_items,
      areas: takeoff.areas,
      areas_unread: takeoff.unread,
      // an amount in any form, also one that cannot be read: then nobody may say that this is not priced
      amount_recorded: firstOf(d, ['total', 'total_amount', 'amount', 'subtotal', 'tax', 'tax_amount', 'total_cents', 'amount_cents', 'subtotal_cents', 'tax_cents', 'tax_amount_cents']) !== null
    };
  });

  const counts = {
    total: quotes.length,
    open: quotes.filter(q => q.is_open).length,
    draft: quotes.filter(q => q.status === 'draft').length,
    issued: quotes.filter(q => q.status === 'issued').length,
    sent: quotes.filter(q => q.status === 'sent').length,
    accepted: quotes.filter(q => q.status === 'accepted').length,
    declined: quotes.filter(q => q.status === 'declined').length,
    superseded: quotes.filter(q => q.status === 'superseded').length,
    expired: quotes.filter(q => q.status === 'expired').length
  };

  // one total that cannot be read and the group has no sum; a quote with no total is left out, as before
  const quoteSum = pick => {
    const group = quotes.filter(pick);
    const known = group.filter(q => q.total !== null);
    return group.some(q => q.amount_bad) || !known.length ? null : sumOf(known.map(q => q.total));
  };
  const expired_value = quoteSum(q => q.status === 'expired');
  const open_value = quoteSum(q => q.is_open);
  const accepted_value = quoteSum(q => q.status === 'accepted');
  const unreadable = quotes.filter(q => q.amount_bad).length;

  return {
    test_data: false,
    has_data: quotes.length > 0,
    counts,
    open_value,
    accepted_value,
    expired_value,
    ...(unreadable ? { unreadable } : {}),
    line_items_truncated: lineCap.truncated,
    line_items_loaded: lineCap.loaded,
    line_items_total: lineCap.total,
    estimates_truncated: estCap.truncated,
    estimates_loaded: estCap.loaded,
    estimates_total: estCap.total,
    quotes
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
      // One invoice without an amount must not blank the whole list: that row shows '—' for the amount (never $0).
      const amount = readAmount(rd, 'invoice');
      const rawStatus = String(firstOf(rd, ['status']) || '').toLowerCase();
      // An invoice with no status is shown as "Status not recorded"; a status is never guessed.
      const dueDate = firstOf(rd, ['due_on', 'due_date', 'due_at']);
      const overdue = INV_UNPAID.has(rawStatus) && dueDate && isPastDue(dueDate, now);
      const status = CANCELLED.has(rawStatus) ? 'void' : overdue ? 'overdue' : (rawStatus || 'unrecorded');
      const legacyName = rd.contact && rd.contact.data && firstOf(rd.contact.data, ['name']);
      const paidAt = firstOf(rd, ['paid_at']);
      const due = status === 'paid'
        ? (paidAt ? `Paid ${dateLabel(paidAt)}` : 'Paid')
        : (dueDate ? dueLabel(dueDate, now) : '—');
      return {
        id: r.id != null ? String(r.id) : '',
        version: Number.isInteger(r.version) ? r.version : null,
        contact_id: firstOf(rd, ['contact_id']) || null,
        job_id: firstOf(rd, ['job_id']) || null,
        stored_status: rawStatus,
        issued: Boolean(firstOf(rd, ['issued_on'])),
        record_id: r.id ? String(r.id) : null,
        number: firstOf(rd, ['number', 'invoice_number']) || '—',
        to: includedName(r) || legacyName || firstOf(rd, ['customer_name']) || '—',
        for: firstOf(rd, ['notes', 'description', 'memo']) || '—',
        amount: amount.value,   // nothing written -> null: shown as '—', never "$NaN"
        ...(amount.bad ? { amount_bad: true } : {}),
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
      const amount = readAmount(pd, 'payment');
      if (amount.value === null && !amount.bad) throw new ShapeError(K, 'data.amount');
      return {
        amount: amount.value,   // unreadable -> null and marked: shown as "Check amount"
        ...(amount.bad ? { amount_bad: true } : {}),
        method: payWord(firstOf(pd, ['method'])) || 'Payment',
        reference: firstOf(pd, ['reference']) || '',
        when: when(dayKey(firstOf(pd, ['paid_at']) || p.created_at))     // the day received, no made-up clock time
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
        role: plainWords(firstOf(pd, ['role', 'title'])) || '—',
        initials: initialsOf(name),
        status: plainWords(firstOf(pd, ['status'])) || (active === null ? '—' : active ? 'Active' : 'Not active'),
        phone: firstOf(pd, ['phone']) || null,
        unread: null
      };
    }),
    threads: {},
    files: []
  };
}

/* ---------- the hub summary (GET /api/biz/v1/hub/home, OVU services/biz/hub.py) ---------- */
const HUB_SECTIONS = ['customers', 'jobs', 'money', 'team', 'inventory', 'leads', 'seo', 'site', 'ads'];
const VERDICTS = new Set(['ok', 'warn', 'bad', 'unknown']);
const STATES = new Set(['live', 'empty', 'unreachable', 'not_built', 'sandbox']);   // HUB-SUMMARY-CONTRACT v1
/** Validates the envelope and every section it promises; a section missing its verdict is a
    ShapeError (the whole Home then says "can't read right now"), never a guessed tile.
    A section with no state (or one the contract does not name) is NOT treated as measured:
    state 'unknown' and verdict 'unknown', so it renders grey ("Can't tell"), never as a live tile. */
function hubSummary(raw, ctx = {}) {
  const K = 'hub.summary';
  const sections = need(K, raw, 'sections');
  const order = Array.isArray(raw.order) && raw.order.length ? raw.order
    : [...HUB_SECTIONS, ...['crm', 'course', 'social', 'support'].filter(name => sections[name])];
  const out = {};
  for (const name of order) {
    const sct = sections[name];
    if (!sct || typeof sct !== 'object') throw new ShapeError(K, `sections.${name}`);
    const served = need(K, sct, 'verdict');
    if (!VERDICTS.has(served)) throw new ShapeError(K, `sections.${name}.verdict`);
    const state = STATES.has(sct.state) ? sct.state : 'unknown';
    const verdict = state === 'unknown' ? 'unknown' : served;
    out[name] = {
      source: sct.source, stale: sct.stale === true,
      as_of: typeof sct.as_of === 'string' && Number.isFinite(Date.parse(sct.as_of)) ? sct.as_of : null,
      label: sct.label || cap(name), verdict, state,
      reason: sct.reason || (state === 'unknown' ? 'Not confirmed as measured' : ''), counts: (sct.counts && typeof sct.counts === 'object') ? sct.counts : {},
      last_activity: sct.last_activity || null, domains: Array.isArray(sct.domains) ? sct.domains : [],
      // ads only: counts of this business's own ads work records ({unknown:true} = could not be counted); null = pack not on
      work: sct.work && typeof sct.work === 'object' ? sct.work : null
    };
    if (name === 'course' && state === 'live' && sct.next) {
      try {
        // The Plan endpoint historically excludes recurring modules. Home's verified
        // total includes them, even when only the first two actions are in the preview.
        const next = courseNext(sct.next, ctx);
        const waiting = out[name].counts.awaiting_client;
        if (Number.isSafeInteger(waiting) && waiting >= 0) {
          out[name].next = { ...next, awaiting_client: waiting };
        }
      } catch {
        // A bad preview must not hide independent, verified company sections.
        out[name].next = null;
      }
    }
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
      pending: c.invoices_review > 0 ? null : num(c.invoices_unpaid_value), pendingCount: num(c.invoices_unpaid),
      overdue: c.invoices_review > 0 ? null : num(c.invoices_overdue_value), overdueCount: num(c.invoices_overdue),
      estimatesOpen: num(c.estimates_open), estimatesOpenValue: num(c.estimates_open_value),
      nextPayout: null, avgDaysToPay: null, sharePaidByCard: null,
      ...(c.amounts_review > 0 ? { unreadable: c.amounts_review } : {})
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
    zips: list(d.zips), hours: d.hours && typeof d.hours === 'object' && !Array.isArray(d.hours) ? d.hours : null,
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
        id: r.id || '',
        name: firstOf(d, ['name']) || '—', category: firstOf(d, ['category']) || '—',
        sku: firstOf(d, ['sku']) || '—', unit: firstOf(d, ['unit', 'size']) || '—',
        supplier: firstOf(d, ['supplier']) || '—',
        unit_cost: finiteNum(cost),
        active: flagOrNull(d.active)   // absent -> null (unknown), same as team.roster; never a guessed 'Active'
      };
    })
  };
}

/** inventory.stock: combine /api/biz/v1/product + /api/biz/v1/stock_move (read-only).
    Computes net on-hand strictly from recorded moves; products with zero moves keep on_hand=null (never a guessed 0). */
function inventoryStock(raws) {
  const K = 'inventory.stock';
  if (!Array.isArray(raws) || raws.length !== 2) throw new ShapeError(K, 'expected [product, stock_move] payloads');
  const prodRecs = bizRecords(`${K}:product`, raws[0]);
  const moveRecs = bizRecords(`${K}:stock_move`, raws[1]);

  const byProdId = new Map();
  const items = prodRecs.map(r => {
    const d = bizData(r);
    const reorder = finiteNum(firstOf(d, ['reorder_point', 'min_stock', 'low_stock_threshold']));
    const item = {
      id: String(r.id || ''),
      name: firstOf(d, ['name']) || '—',
      category: firstOf(d, ['category']) || '—',
      unit: firstOf(d, ['unit', 'size']) || '—',
      supplier: firstOf(d, ['supplier']) || '—',
      active: flagOrNull(d.active),
      reorder_point: reorder,
      on_hand: null,
      moves_count: 0,
      last_move_date: null,
      status: 'untracked'
    };
    if (item.id) byProdId.set(item.id, item);
    return item;
  });

  // What a move type does to the count. A COUNT / SET move states what is on the shelf (absolute), so it REPLACES
  // the running figure; it is never "adding 0". A type nobody recognises changes nothing and is counted, so the
  // product is never shown as tracked on the strength of a move we could not read.
  const IN_TYPES = new Set(['receive', 'in', 'return', 'restock', 'purchase', 'received']);
  const OUT_TYPES = new Set(['use', 'out', 'consume', 'issue', 'used', 'sale', 'sold']);
  // A correction carries its own signed quantity. Optional reverses_id only links the original move.
  const DELTA_TYPES = new Set(['adjust', 'adjustment', 'correction']);
  const SET_TYPES = new Set(['count', 'set', 'stocktake', 'physical_count', 'physical', 'recount', 'cycle_count',
    'inventory_count', 'opening', 'opening_balance', 'initial', 'import']);
  const norm = t => String(t || '').trim().toLowerCase().replace(/[\s-]+/g, '_');

  const recentMoves = [];
  const applied = [];
  moveRecs.forEach((r, order) => {
    const d = bizData(r);
    const pid = String(firstOf(d, ['product_id']) || '').trim();
    const rawType = norm(firstOf(d, ['type']));
    const qty = finiteNum(d.qty);
    const dt = String(firstOf(d, ['date']) || r.created_at || '').slice(0, 10) || '—';
    const reason = firstOf(d, ['reason', 'notes']) || '—';
    const prod = pid ? byProdId.get(pid) : null;
    if (prod && qty !== null) applied.push({ prod, rawType, qty, dt, at: String(r.created_at || ''), order });
    recentMoves.push({
      id: String(r.id || ''),
      date: dt,
      product_id: pid,
      product_name: prod ? prod.name : (pid || 'Unknown product'),
      type: rawType || 'move',
      qty,
      reason
    });
  });
  // The running figure is computed OLDEST FIRST (the list arrives newest first), so a count replaces what came before it.
  applied.sort((a, b) => (a.dt === b.dt ? 0 : (a.dt === '—' ? -1 : b.dt === '—' ? 1 : (a.dt < b.dt ? -1 : 1)))
    || (a.at < b.at ? -1 : a.at > b.at ? 1 : 0) || (b.order - a.order));
  for (const m of applied) {
    const prod = m.prod;
    if (SET_TYPES.has(m.rawType)) prod.on_hand = m.qty;
    else if (IN_TYPES.has(m.rawType)) prod.on_hand = (prod.on_hand === null ? 0 : prod.on_hand) + Math.abs(m.qty);
    else if (OUT_TYPES.has(m.rawType)) prod.on_hand = (prod.on_hand === null ? 0 : prod.on_hand) - Math.abs(m.qty);
    else if (DELTA_TYPES.has(m.rawType)) prod.on_hand = (prod.on_hand === null ? 0 : prod.on_hand) + m.qty;
    else { prod.unrecognized_moves = (prod.unrecognized_moves || 0) + 1; continue; }
    prod.moves_count += 1;
    if (m.dt !== '—' && (!prod.last_move_date || m.dt > prod.last_move_date)) prod.last_move_date = m.dt;
  }

  for (const it of items) {
    if (it.on_hand === null) {
      it.status = 'untracked';
    } else if (it.on_hand <= 0) {
      it.status = 'out';
    } else if (it.reorder_point !== null ? it.on_hand <= it.reorder_point : it.on_hand <= 2) {
      it.status = 'low';
    } else {
      it.status = 'ok';
    }
  }

  // Open-first: out of stock -> low -> ok -> untracked
  const rank = { out: 0, low: 1, ok: 2, untracked: 3 };
  items.sort((a, b) => (rank[a.status] - rank[b.status]) || a.name.localeCompare(b.name));
  const alerts = items.filter(it => it.status === 'out' || it.status === 'low');
  const trackedCount = items.filter(it => it.on_hand !== null).length;
  const lowCount = items.filter(it => it.status === 'low').length;
  const outCount = items.filter(it => it.status === 'out').length;
  recentMoves.sort((a, b) => String(b.date).localeCompare(String(a.date)));

  return {
    items,
    alerts,
    recentMoves: recentMoves.slice(0, 30),
    summary: {
      totalProducts: items.length,
      trackedCount,
      lowCount,
      outCount,
      alertCount: alerts.length,
      moveCount: moveRecs.length
    }
  };
}

/** schedule.items: combine /api/biz/v1/job (scheduled_at) + /api/biz/v1/event (date/time), read-only. */
function scheduleItems(raws) {
  const K = 'schedule.items';
  if (!Array.isArray(raws) || raws.length !== 2) throw new ShapeError(K, 'expected [job, event] payloads');
  const jobRecs = bizRecords(`${K}:job`, raws[0]);
  const eventRecs = bizRecords(`${K}:event`, raws[1]);
  const items = [];

  for (const r of jobRecs) {
    const d = bizData(r);
    const rawDt = String(firstOf(d, ['scheduled_at', 'scheduled_date', 'start_date']) || '').trim();
    const at = localParts(rawDt);
    if (!at) continue;
    const status = String(firstOf(d, ['status']) || '').trim().toLowerCase();
    const title = firstOf(d, ['title', 'job_number']) || 'Scheduled job';
    const crew = [firstOf(d, ['crew'])].flat().filter(Boolean).join(', ');
    const meta = [firstOf(d, ['service_type']), crew, status ? stageLabel(status) : null].filter(Boolean).join(' · ');
    items.push({
      id: `job:${r.id || ''}`,
      source: 'job',
      kind: status === 'completed' || status === 'done' ? 'done' : 'sched',
      title,
      date: at.key,
      time: at.h === null ? '' : `${String(at.h).padStart(2, '0')}:${String(at.min).padStart(2, '0')}`,
      type: 'Job',
      status: status || 'scheduled',
      meta
    });
  }

  for (const r of eventRecs) {
    const d = bizData(r);
    const rawDt = String(firstOf(d, ['date', 'scheduled_at']) || '').trim();
    const m = rawDt.match(/^(\d{4}-\d{2}-\d{2})/);
    if (!m) continue;
    const evType = String(firstOf(d, ['type']) || 'event').trim();
    const time = String(firstOf(d, ['time']) || '').trim();
    const dur = finiteNum(d.duration_min);
    const meta = [dur ? `${dur} min` : null, firstOf(d, ['notes'])].filter(Boolean).join(' · ');      // its kind has a column of its own
    items.push({
      id: `event:${r.id || ''}`,
      source: 'event',
      kind: evType === 'follow_up' ? 'pending' : 'sched',
      title: firstOf(d, ['title']) || 'Scheduled event',
      date: m[1],
      time,
      type: evType.replace(/_/g, ' '),
      status: 'scheduled',
      meta
    });
  }

  items.sort((a, b) => `${a.date} ${a.time}`.localeCompare(`${b.date} ${b.time}`));
  return {
    items,
    counts: {
      total: items.length,
      jobs: items.filter(i => i.source === 'job').length,
      events: items.filter(i => i.source === 'event').length
    }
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

/* ---------- Ads hub phase A (store-backed insight pages). Same rules: money in micros -> units, unknown stays null,
   `complete` false when the store holds more rows than were read. Nothing here names a business. ---------- */
const avgKnown = vals => { const v = vals.filter(x => finiteNum(x) !== null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };

/** ads.share: raw = [impression_share_by_date]. Campaign-level rows only (ad_group_id ''). Shares are 0..1; a share Google
    omits stays null and is left out of an average, never counted as zero. */
function adsShare(raws) {
  const K = 'ads.share';
  const t = Array.isArray(raws) ? raws[0] : raws;
  const rows = needArray(K, t, 'rows'), total = need(K, t, 'total');
  const camp = rows.filter(r => r.ad_group_id === '' || r.ad_group_id === null || r.ad_group_id === undefined);
  const pick = r => ({ share: finiteNum(r.search_impression_share), top: finiteNum(r.search_top_impression_share),
    abs_top: finiteNum(r.search_absolute_top_impression_share), lost_budget: finiteNum(r.search_budget_lost_impression_share),
    lost_rank: finiteNum(r.search_rank_lost_impression_share) });
  const agg = list => { const p = list.map(pick); return { share: avgKnown(p.map(x => x.share)), top: avgKnown(p.map(x => x.top)),
    abs_top: avgKnown(p.map(x => x.abs_top)), lost_budget: avgKnown(p.map(x => x.lost_budget)), lost_rank: avgKnown(p.map(x => x.lost_rank)) }; };
  const group = keyFn => { const m = new Map(); for (const r of camp) { const k = String(keyFn(r)); (m.get(k) || m.set(k, []).get(k)).push(r); } return m; };
  const daily = [...group(r => r.date).entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([date, l]) => ({ date, ...agg(l) }));
  const campaigns = [...group(r => r.campaign_id).entries()].map(([id, l]) => ({ id, days: l.length, ...agg(l) }));
  return { complete: Number.isInteger(total) && total === rows.length, rows: camp.length, daily, campaigns, overall: agg(camp),
    window: t.window && t.window.from && t.window.to ? { from: t.window.from, to: t.window.to } : null };
}

/** ads.segments: raw = [segment_by_date]. Grouped per segment kind (hour / day_of_week / device / geo_city). */
function adsSegments(raws) {
  const K = 'ads.segments';
  const t = Array.isArray(raws) ? raws[0] : raws;
  const rows = needArray(K, t, 'rows'), total = need(K, t, 'total');
  const by = {};
  for (const r of rows) {
    const seg = String(r.segment || ''); if (!seg) continue;
    const val = String(r.segment_value ?? '');
    const m = by[seg] || (by[seg] = new Map());
    (m.get(val) || m.set(val, { value: val, label: null, rows: [] }).get(val)).rows.push(r);
    if (seg === 'geo_city' && typeof r._geo_city_name === 'string' && r._geo_city_name.trim()) m.get(val).label = r._geo_city_name.trim();
  }
  const out = {};
  for (const [seg, m] of Object.entries(by)) {
    out[seg] = [...m.values()].map(g => ({ value: g.value, label: g.label, spend: micros(sumKnown(g.rows, 'cost_micros')),
      clicks: sumKnown(g.rows, 'clicks'), impressions: sumKnown(g.rows, 'impressions'), conversions: sumKnown(g.rows, 'conversions') }));
  }
  return { complete: Number.isInteger(total) && total === rows.length, rows: rows.length, segments: out };
}

/** ads.keywords: raw = [keywords state table] (impressions/clicks/cost are the store's trailing-30-day sums). */
function adsKeywords(raws) {
  const K = 'ads.keywords';
  const t = Array.isArray(raws) ? raws[0] : raws;
  const rows = needArray(K, t, 'rows'), total = need(K, t, 'total');
  const keywords = rows.map(r => ({ id: `${r.ad_group_id}~${r.criterion_id}`, text: String(r.text || '—'), match: r.match_type || null,
    status: r.status || null, negative: r.negative === true, group: r.ad_group_name || null, campaign_id: r.campaign_id == null ? null : String(r.campaign_id),
    impressions: finiteNum(r.impressions), clicks: finiteNum(r.clicks), spend: micros(r.cost_micros), bid: micros(r.cpc_bid_micros),
    quality: finiteNum(r.quality_score) }));
  return { complete: Number.isInteger(total) && total === rows.length, keywords };
}

/** ads.adquality: raw = [ads state table]. Review state of each ad, plus its text (JSON-encoded in the store). */
function adsAdQuality(raws) {
  const K = 'ads.adquality';
  const t = Array.isArray(raws) ? raws[0] : raws;
  const rows = needArray(K, t, 'rows');
  return { ads: rows.map(a => ({ id: String(a.ad_id), type: a.type || null, status: a.status || null, approval: a.approval_status || null,
    review: a.review_status || null, headlines: jsonList(a.headlines).length, descriptions: jsonList(a.descriptions).length, final_url: a.final_url || null })) };
}

/** ads.tracking: raw = [conversion_actions state table, conversion_by_date]. Counts per action over the window. */
function adsTracking(raws) {
  const K = 'ads.tracking';
  if (!Array.isArray(raws) || raws.length < 2) throw new ShapeError(K, 'two tables');
  const [acts, days] = raws;
  const arows = needArray(K, acts, 'rows'), drows = needArray(K, days, 'rows'), dtotal = need(K, days, 'total');
  const byAct = new Map();
  for (const d of drows) { const k = String(d.conversion_action_id); (byAct.get(k) || byAct.set(k, []).get(k)).push(d); }
  const actions = arows.map(a => { const l = byAct.get(String(a.conversion_action_id)) || [];
    return { id: String(a.conversion_action_id), name: a.name || '—', status: a.status || null, category: a.category || null, origin: a.origin || null,
      primary: a.primary === true, counting: a.counting_type || null, last_conversion: a.last_conversion_date || null,
      conversions: sumKnown(l, 'conversions'), all_conversions: sumKnown(l, '_all_conversions'), days: l.length }; });
  return { complete: Number.isInteger(dtotal) && dtotal === drows.length, window: days.window && days.window.from && days.window.to ? { from: days.window.from, to: days.window.to } : null, actions };
}

/** ads.requests / updates / tests / golive: raw = a record list. The record's own fields are carried as they are:
    open text stays text. `more` = the list had another page that was not read. */
function adsRecords(key) {
  return raw => ({
    records: bizRecords(key, raw).map(r => ({ id: r.id, created_at: r.created_at || null, updated_at: r.updated_at || null, d: bizData(r) })),
    more: !!(raw && raw.next_cursor)
  });
}

/* ---------- Your Tools (GET /api/biz/v1/tools/catalog & legacy /api/biz/v1/registry/pages) ----------
   The business's own canvas pages & tools. Every link is built ONLY from a validated bare .html file name
   as /pages/<file> on this business's own host (no external hosts, no path traversal, no javascript: URLs).
   Dot-filenames (e.g. report.v2.html) are allowed as long as they contain no '..' segment. */
const TOOL_FILE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,154}\.html$/;
const TOOL_SLUG = /^[A-Za-z0-9][A-Za-z0-9._-]{0,154}$/;
export const SCRATCH_CATEGORIES = new Set([
  'uncategorized', 'tasks', 'task', 'weather', 'scratch', 'scratchpad',
  'entertainment', 'misc', 'temp', 'tmp', 'notes', 'general', 'other'
]);

function isSafeToolFile(file) {
  return typeof file === 'string' && TOOL_FILE.test(file) && !file.includes('..');
}

function normalizeCategory(rawCat) {
  const s = String(rawCat || '').trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '');
  return s || 'uncategorized';
}

function humanizeCategory(cat) {
  const c = normalizeCategory(cat);
  const KNOWN = {
    estimators: 'Estimators',
    quoting: 'Quoting',
    quotes: 'Quotes',
    calculators: 'Calculators',
    operations: 'Operations',
    reports: 'Reports',
    dashboards: 'Dashboards',
    marketing: 'Marketing',
    sales: 'Sales',
    crm: 'Customers',
    jobs: 'Jobs',
    finance: 'Finances',
    checklists: 'Checklists',
    tools: 'Business Tools',
    uncategorized: 'Uncategorized',
    tasks: 'Tasks',
    weather: 'Weather',
    scratch: 'Scratch',
    scratchpad: 'Scratchpad',
    entertainment: 'Entertainment',
    notes: 'Notes',
    misc: 'Misc'
  };
  if (KNOWN[c]) return KNOWN[c];
  return c.split(/[-_]+/).filter(Boolean).map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ') || 'Uncategorized';
}

export function isScratchTool(tool) {
  if (!tool || typeof tool !== 'object') return true;
  const cat = normalizeCategory(tool.category || tool.section);
  return SCRATCH_CATEGORIES.has(cat);
}

/** Default view visibility rule: starred pages + named, categorized (non-scratch) pages ONLY.
    Scratch categories (uncategorized, tasks, weather, etc.) appear ONLY when searching or clicking "All". */
export function isDefaultVisibleTool(tool) {
  if (!tool || typeof tool !== 'object') return false;
  if (tool.starred === true) return true;
  if (isScratchTool(tool)) return false;
  const hasName = typeof tool.display_name === 'string' && tool.display_name.trim().length > 0;
  const hasExplicitName = tool.has_display_name !== false;
  return hasName && hasExplicitName;
}

function cleanToolEntry(p) {
  if (!p || typeof p !== 'object') return null;
  if (p.archived_at || p.archived === true || p.exists === false) return null;
  let file = typeof p.file === 'string' ? p.file.trim() : '';
  if (!file && typeof p.filename === 'string') file = p.filename.trim();
  if (!file && typeof p.slug === 'string' && TOOL_SLUG.test(p.slug.trim()) && !p.slug.includes('..')) {
    file = p.slug.trim().endsWith('.html') ? p.slug.trim() : `${p.slug.trim()}.html`;
  }
  if (!isSafeToolFile(file)) return null;
  const baseSlug = file.slice(0, -5);
  const rawSlug = typeof p.slug === 'string' ? p.slug.trim()
    : (typeof p.id === 'string' ? p.id.trim() : baseSlug);
  const slug = (TOOL_SLUG.test(rawSlug) && !rawSlug.includes('..')) ? rawSlug : baseSlug;
  const rawDisplay = typeof p.display_name === 'string' ? p.display_name.trim()
    : (typeof p.label === 'string' ? p.label.trim()
    : (typeof p.title === 'string' ? p.title.trim() : ''));
  const hasDisplayName = rawDisplay.length > 0;
  const displayName = (rawDisplay || baseSlug.replace(/[-_]+/g, ' ')).slice(0, 100);
  const category = normalizeCategory(p.category || p.section || 'uncategorized');
  const categoryLabel = humanizeCategory(category);
  const tags = Array.isArray(p.tags)
    ? p.tags.map(t => String(t ?? '').trim()).filter(Boolean).slice(0, 12)
    : [];
  const starred = p.starred === true;
  const isPublic = p.is_public === true;
  const isLocked = p.is_locked === true;
  const entry = {
    id: slug,
    slug,
    file,
    url: `/pages/${file}`,
    preview_url: `/pages/${file}?embed=1`,
    display_name: displayName,
    label: displayName.slice(0, 60),
    has_display_name: hasDisplayName,
    description: typeof p.description === 'string' ? p.description.trim().slice(0, 280) : '',
    category,
    category_label: categoryLabel,
    section: String(p.section || category || ''),
    kind: String(p.kind || 'tool'),
    tags,
    starred,
    is_public: isPublic,
    is_locked: isLocked,
    is_scratch: SCRATCH_CATEGORIES.has(category),
    modified: typeof p.modified === 'string' ? p.modified : (typeof p.updated_at === 'string' ? p.updated_at : null),
    created: typeof p.created === 'string' ? p.created : (typeof p.created_at === 'string' ? p.created_at : null),
    access_count: Number.isFinite(Number(p.access_count)) ? Math.max(0, Math.round(Number(p.access_count))) : null,
    icon: typeof p.icon === 'string' && /^[a-z0-9_-]{1,30}$/.test(p.icon) ? p.icon : null,
    order: Number.isInteger(p.order) ? p.order : 100
  };
  entry.default_visible = isDefaultVisibleTool(entry);
  return entry;
}

export function buildCatalogSummary(pages, { test_data = false, degraded = false, degraded_reason = null } = {}) {
  const list = Array.isArray(pages) ? pages.slice() : [];
  list.sort((a, b) =>
    Number(b.starred) - Number(a.starred)
    || Number(b.default_visible) - Number(a.default_visible)
    || a.order - b.order
    || a.display_name.localeCompare(b.display_name)
  );
  const catMap = new Map();
  let featured = 0, starred = 0, publicCount = 0, scratchCount = 0;
  for (const p of list) {
    if (p.default_visible) featured++;
    if (p.starred) starred++;
    if (p.is_public) publicCount++;
    if (p.is_scratch) scratchCount++;
    if (!p.is_scratch) {
      const prev = catMap.get(p.category) || { id: p.category, label: p.category_label, count: 0 };
      prev.count++;
      catMap.set(p.category, prev);
    }
  }
  const categories = [...catMap.values()].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  return {
    pages: list,
    categories,
    counts: {
      total: list.length,
      featured,
      starred,
      public_count: publicCount,
      scratch_count: scratchCount
    },
    test_data: Boolean(test_data),
    degraded: Boolean(degraded),
    degraded_reason: degraded_reason || null
  };
}

function toolsCatalog(raw) {
  const K = 'tools.catalog';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/tools/catalog');
  }
  const rawList = Array.isArray(raw.pages) ? raw.pages
    : (Array.isArray(raw.tools) ? raw.tools : null);
  if (!rawList) throw new ShapeError(K, 'pages');
  const seen = new Set();
  const pages = [];
  for (const item of rawList) {
    const clean = cleanToolEntry(item);
    if (!clean || seen.has(clean.slug)) continue;
    seen.add(clean.slug);
    pages.push(clean);
  }
  return buildCatalogSummary(pages, { test_data: raw.test_data === true });
}

function toolsPages(raw) {
  const list = need('tools.pages', raw, 'pages');
  if (!Array.isArray(list)) throw new ShapeError('tools.pages', 'pages');
  const pages = list
    .filter(p => p && typeof p === 'object' && isSafeToolFile(p.file)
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
const _INTERNAL_BACKUP_RE = /(?:\.original|\.bak(?:[-_.][a-z0-9]+)?|\.old(?:[-_.][a-z0-9]+)?|\.tmp|\.swp)$/i;
const _RAW_UUID_RE = /^[0-9a-f]{8}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{12}(?:[\s_-]+[0-9a-f]{6,12})?$/i;
const _RAW_HEX_RE = /^[0-9a-f]{16,64}$/i;
const _RAW_NUMERIC_OR_TS_RE = /^(?:\d+(?:[\s_t:-]+\d+)*(?:[\s_-]+[a-z])?|20\d{6}t\d{6}|(?:img|dsc|pxl|vid|mov)[\s_-]*\d+)$/i;
const _LEADING_UUID_RE = /^[0-9a-f]{8}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{12}[\s_-]*/i;
const _MEDIA_EXT_STRIP_RE = /\.(?:png|jpe?g|webp|gif|svg|avif|ico|heic|heif|mov|mp4|webm|m4v|avi|mkv|mp3|wav|m4a|pdf|docx?|txt|md|original)$/i;

export function isInternalBackupAsset(item) {
  if (!item || typeof item !== 'object') return false;
  const raw = String(item.filename || item.path || item.name || '').trim();
  return Boolean(raw && _INTERNAL_BACKUP_RE.test(raw));
}

export function isRawHashName(raw) {
  const s = String(raw || '').trim();
  if (!s) return true;
  const noExt = s.replace(_MEDIA_EXT_STRIP_RE, '').replace(_MEDIA_EXT_STRIP_RE, '').trim();
  if (!noExt) return true;
  const compact = noExt.replace(/[\s_-]+/g, '');
  if (_RAW_HEX_RE.test(compact)) return true;
  if (_RAW_UUID_RE.test(noExt)) return true;
  if (_RAW_NUMERIC_OR_TS_RE.test(noExt)) return true;
  const tokens = noExt.split(/[\s_-]+/).filter(Boolean);
  if (tokens.length >= 2) {
    const hexTokens = tokens.filter(t => /^[0-9a-f]{4,}$/i.test(t));
    const totalHexChars = hexTokens.reduce((sum, t) => sum + t.length, 0);
    if (hexTokens.length === tokens.length && totalHexChars >= 16) return true;
  }
  return false;
}

export function cleanMediaTitle(item, category = 'Media') {
  if (!item || typeof item !== 'object') return 'Uploaded file';
  const explicit = [item.display_name, item.title, item.label].find(
    v => typeof v === 'string' && v.trim() && !isRawHashName(v)
  );
  if (explicit) return explicit.trim();

  const rawSource = String(item.name || item.filename || '').trim();
  let cleaned = rawSource
    .replace(_MEDIA_EXT_STRIP_RE, '')
    .replace(_MEDIA_EXT_STRIP_RE, '')
    .replace(/__[0-9a-f]{6,12}$/i, '')
    .replace(/[\s_-]+[0-9a-f]{8}$/i, '')
    .replace(_LEADING_UUID_RE, '')
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();

  if (cleaned && !isRawHashName(cleaned)) {
    return cleaned;
  }

  const ext = String(item.ext || '').toLowerCase();
  const kind = String(item.kind || '').toLowerCase();
  const cat = String(category || '').toLowerCase();
  let baseLabel = 'Uploaded file';
  if (cat.includes('logo')) baseLabel = 'Brand logo';
  else if (kind === 'video' || /\.(?:mov|mp4|webm|m4v|avi|mkv)$/i.test(ext || rawSource)) baseLabel = 'Uploaded video';
  else if (kind === 'image' || /\.(?:png|jpe?g|webp|gif|svg|avif|heic|heif)$/i.test(ext || rawSource)) baseLabel = 'Uploaded photo';
  else if (kind === 'audio' || /\.(?:mp3|wav|ogg|m4a|flac)$/i.test(ext || rawSource)) baseLabel = 'Audio track';
  else if (cat.includes('doc') || kind === 'pdf' || ext === '.pdf') baseLabel = 'Uploaded document';

  const dt = item.modified_at || item.updated_at || item.created_at || null;
  const dl = dt ? dateLabel(dt) : null;
  return dl && dl !== '—' ? `${baseLabel} · ${dl}` : baseLabel;
}

export function prioritizeMediaAssets(list) {
  if (!Array.isArray(list)) return [];
  const named = [];
  const unnamed = [];
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const isNamed = typeof item.has_human_name === 'boolean'
      ? item.has_human_name
      : !isRawHashName(String(item.name || item.filename || '').replace(/__[0-9a-f]{6,12}(?=\.[^.]+$|$)/i, ''));
    if (isNamed) named.push(item);
    else unnamed.push(item);
  }
  return [...named, ...unnamed];
}

function decorateBrandBucket(arr, category) {
  const out = [];
  for (const rawItem of (Array.isArray(arr) ? arr : [])) {
    if (!rawItem || typeof rawItem !== 'object' || isInternalBackupAsset(rawItem)) continue;
    const display_name = cleanMediaTitle(rawItem, category);
    const has_human_name = typeof rawItem.has_human_name === 'boolean'
      ? rawItem.has_human_name
      : !isRawHashName(String(rawItem.name || rawItem.filename || '').replace(/__[0-9a-f]{6,12}(?=\.[^.]+$|$)/i, ''));
    out.push({ ...rawItem, display_name, has_human_name });
  }
  return prioritizeMediaAssets(out);
}

function brandKit(raw) {
  const K = 'brand.kit';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/brand-kit');
  }
  const logos = decorateBrandBucket(raw.logos, 'Logos');
  const colors = Array.isArray(raw.colors) ? raw.colors
    : (Array.isArray(raw.palette) ? raw.palette : []);
  const docs = decorateBrandBucket(raw.docs, 'Documents');
  const other = decorateBrandBucket(raw.other, 'Media');
  const fonts = Array.isArray(raw.fonts) ? raw.fonts : [];
  const voice = raw.voice && typeof raw.voice === 'object' && !Array.isArray(raw.voice) ? raw.voice : {};
  // the server writes "colour"; the dashboard is in American English
  const us = t => (typeof t === 'string' ? t.replace(/\b(c)olour/gi, '$1olor') : t);
  const checklist = (Array.isArray(raw.checklist) ? raw.checklist : []).map(c => ({ ...c, label: us(c?.label), note: us(c?.note) }));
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
    empty_message: typeof raw.empty_message === 'string' ? us(raw.empty_message) : null,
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

/* ---------- brand.vision (/api/biz/v1/brand/vision) ----------
   Read-only pass-through normalizer for Step 1 internal JamBot brand/vision/journey slice.
   All tenant isolation, verbatim verification, and section parsing happen server-side. */
function brandVision(raw) {
  const K = 'brand.vision';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/brand/vision');
  }
  if (raw.enabled === false) {
    return {
      schema: String(raw.schema || 'brand-vision/1'),
      payload_schema: String(raw.payload_schema || 'brand-vision/1'),
      tenant: typeof raw.tenant === 'string' ? raw.tenant : '',
      mode: typeof raw.mode === 'string' ? raw.mode : 'client',
      enabled: false,
      counts: {},
      watcher: {},
      overview: {},
      story: {},
      present_background: { background: [], present: [] },
      questions_tensions: { open_questions: [], contradictions: [] },
      evidence: [],
      sources: []
    };
  }
  if (raw.payload_schema !== 'brand-vision/1') {
    throw new ShapeError(K, `unexpected payload_schema: ${raw.payload_schema}`);
  }
  const obj = v => (v && typeof v === 'object' && !Array.isArray(v)) ? v : {};
  const arr = v => Array.isArray(v) ? v : [];
  return {
    schema: String(raw.schema || 'feed-inbound/1'),
    payload_schema: 'brand-vision/1',
    tenant: typeof raw.tenant === 'string' ? raw.tenant : '',
    scope: typeof raw.scope === 'string' ? raw.scope : '',
    mode: typeof raw.mode === 'string' ? raw.mode : 'internal',
    enabled: raw.enabled !== false,
    exported_at: typeof raw.exported_at === 'string' ? raw.exported_at : '',
    source_doc: typeof raw.source_doc === 'string' ? raw.source_doc : '',
    source_doc_sha256: typeof raw.source_doc_sha256 === 'string' ? raw.source_doc_sha256 : '',
    watcher: obj(raw.watcher),
    counts: obj(raw.counts),
    overview: obj(raw.overview),
    story: obj(raw.story),
    present_background: {
      background: arr(obj(raw.present_background).background),
      present: arr(obj(raw.present_background).present)
    },
    questions_tensions: {
      open_questions: arr(obj(raw.questions_tensions).open_questions),
      contradictions: arr(obj(raw.questions_tensions).contradictions)
    },
    evidence: arr(raw.evidence),
    sources: arr(raw.sources)
  };
}

/* ---------- Wave-1 PR3: Top-level Social Media (Clerk-auth /api/biz/v1/packs + /api/biz/v1/soc/*) ---------- */

function bizPacks(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError('biz.packs', 'root');
  const rawEnabled = Array.isArray(raw.enabled) ? raw.enabled
    : Array.isArray(raw.enabled_packs) ? raw.enabled_packs
    : Array.isArray(raw.packs) ? raw.packs
    : null;
  if (!rawEnabled) throw new ShapeError('biz.packs', 'enabled (array)');
  const enabled = rawEnabled
    .map(p => (typeof p === 'string' ? p : (p && typeof p.name === 'string' ? p.name : '')))
    .map(s => s.trim().toLowerCase())
    .filter(Boolean);
  const available = Array.isArray(raw.available)
    ? raw.available.map(p => (typeof p === 'string' ? p : (p && typeof p.name === 'string' ? p.name : ''))).filter(Boolean)
    : [];
  const social_enabled = enabled.includes('social');
  return { enabled, available, social_enabled };
}

const SOC_STAGE_LABELS = {
  awaiting_approval: 'Needs approval',
  changes_requested: 'Changes requested',
  approved: 'Approved',
  in_postiz: 'Scheduled',
  scheduled: 'Scheduled',
  published: 'Published',
  draft: 'Draft',
  revised: 'Revised',
  rejected: 'Rejected',
  withdrawn: 'Withdrawn',
  expired: 'Date passed (not posted)',
  failed: 'Problem'
};

function normPlatformName(p) {
  const s = String(p || '').trim().toLowerCase();
  if (!s) return 'Other';
  if (s === 'fb' || s === 'facebook') return 'Facebook';
  if (s === 'ig' || s === 'instagram') return 'Instagram';
  if (s === 'gbp' || s === 'google' || s === 'google_business') return 'Google Business';
  if (s === 'yt' || s === 'youtube') return 'YouTube';
  if (s === 'li' || s === 'linkedin') return 'LinkedIn';
  if (s === 'tt' || s === 'tiktok') return 'TikTok';
  return s.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}

function socPosts(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError('soc.posts', 'root');
  const list = Array.isArray(raw.posts) ? raw.posts
    : Array.isArray(raw.cards) ? raw.cards
    : Array.isArray(raw.items) ? raw.items
    : null;
  if (!list) throw new ShapeError('soc.posts', 'posts (array)');
  const rawCounts = (raw.counts && typeof raw.counts === 'object') ? raw.counts : {};
  const posts = list.filter(p => p && typeof p === 'object').map((p, idx) => {
    const id = p.id != null ? String(p.id) : `post-${idx + 1}`;
    const ver = (p.current_version && typeof p.current_version === 'object') ? p.current_version
      : (p.version && typeof p.version === 'object') ? p.version : null;
    const state = String(p.effective_state || p.state || p.status || 'draft').toLowerCase();
    const view = String(p.view || '').toLowerCase();
    const content = (p.content && typeof p.content === 'object') ? p.content : null;
    const platformsRaw = Array.isArray(p.platforms) ? p.platforms
      : (ver && Array.isArray(ver.platforms) ? ver.platforms : []);
    const platforms = platformsRaw.map(normPlatformName);
    const caption = typeof p.caption === 'string' ? p.caption
      : (content && typeof content.caption === 'string' ? content.caption
      : (ver && typeof ver.caption === 'string' ? ver.caption : ''));
    const per_platform = (content && content.per_platform && typeof content.per_platform === 'object' && !Array.isArray(content.per_platform))
      ? content.per_platform : {};
    const media = (content && Array.isArray(content.media) ? content.media : [])
      .map(m => ({ src: String((m && (m.src || m.url)) || ''), kind: m && m.kind === 'video' ? 'video' : 'image' }))
      .filter(m => /^\/(?!\/)[^\s"'<>\\]*$/.test(m.src));
    const title = typeof p.title === 'string' && p.title.trim()
      ? p.title.trim()
      : (caption ? caption.slice(0, 64) : `Post ${id}`);
    const scheduled_at = p.scheduled_at || null;
    const published_at = p.published_at || null;
    const updated_at = p.updated_at || p.created_at || null;
    // the server's post card carries the version as a NUMBER in current_version; an edit must send it back (409 otherwise)
    const verRaw = p.version_num ?? (typeof p.current_version === 'number' ? p.current_version : undefined) ?? p.version;
    const version_num = Number.isFinite(Number(verRaw)) && Number(verRaw) > 0 ? Number(verRaw) : 1;
    const engagement = (p.metrics && typeof p.metrics === 'object') ? p.metrics
      : (p.analytics && typeof p.analytics === 'object') ? p.analytics : null;
    const reach = engagement && Number.isFinite(Number(engagement.reach ?? engagement.impressions))
      ? Number(engagement.reach ?? engagement.impressions) : null;
    const likes = engagement && Number.isFinite(Number(engagement.likes ?? engagement.reactions))
      ? Number(engagement.likes ?? engagement.reactions) : null;
    const comments = engagement && Number.isFinite(Number(engagement.comments))
      ? Number(engagement.comments) : null;
    return {
      id, title, caption, state, view, per_platform, media,
      platforms_raw: platformsRaw.map(x => String(x || '').toLowerCase()),
      post_by: p.post_by || null,
      stage_label: SOC_STAGE_LABELS[state] || state.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()),
      platforms,
      platforms_display: platforms.length ? platforms.join(', ') : '—',
      scheduled_at, published_at, updated_at,
      when_label: when(scheduled_at || published_at || updated_at),
      tz: typeof p.tz === 'string' ? p.tz : null,
      version: version_num,
      reach, likes, comments,
      needs_approval: view === 'needs_me' || view === 'needs_you' || state === 'awaiting_approval',
      is_scheduled: state === 'scheduled' || state === 'in_postiz' || view === 'scheduled',
      is_published: state === 'published' || view === 'published',
      is_approved: state === 'approved' || view === 'approved'
    };
  });

  const numOr = (v, fallback) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : fallback);
  const needs_me = numOr(rawCounts.needs_me ?? rawCounts.needs_you, posts.filter(p => p.needs_approval).length);
  const waiting = numOr(rawCounts.waiting, posts.filter(p => p.view === 'waiting').length);
  const counts = {
    needs_me,
    waiting,
    // Each awaiting_approval post is placed in EITHER needs_me (owner) OR waiting (team/agent) by social.py, never both.
    awaiting_approval: numOr(rawCounts.awaiting_approval, needs_me + waiting),
    changes: numOr(rawCounts.changes, posts.filter(p => p.state === 'changes_requested').length),
    approved: numOr(rawCounts.approved, posts.filter(p => p.is_approved).length),
    scheduled: numOr(rawCounts.scheduled, posts.filter(p => p.is_scheduled).length),
    published: numOr(rawCounts.published, posts.filter(p => p.is_published).length),
    drafts: numOr(rawCounts.drafts, posts.filter(p => p.state === 'draft').length),
    problems: numOr(rawCounts.problems, posts.filter(p => p.state === 'failed' || p.state === 'expired').length),
    closed: numOr(rawCounts.closed, posts.filter(p => p.state === 'rejected' || p.state === 'withdrawn').length),
    all: numOr(rawCounts.all, posts.length)
  };

  const platMap = new Map();
  for (const p of posts) {
    for (const pl of p.platforms) platMap.set(pl, (platMap.get(pl) || 0) + 1);
  }
  const platforms = [...platMap.entries()]
    .map(([platform, count]) => ({ platform, count }))
    .sort((a, b) => b.count - a.count);

  const dayMap = new Map();
  for (const p of posts) {
    const iso = p.scheduled_at || p.published_at || p.updated_at;
    const day = typeof iso === 'string' && /^\d{4}-\d{2}-\d{2}/.test(iso) ? iso.slice(0, 10) : null;
    if (day) dayMap.set(day, (dayMap.get(day) || 0) + 1);
  }
  const series = [...dayMap.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([day, count]) => ({ day, count }));

  const readyCount = counts.approved + counts.scheduled + counts.published;
  const activeCount = readyCount + counts.needs_me + counts.waiting + counts.changes;
  const approval_rate_pct = activeCount > 0 ? Math.round((readyCount / activeCount) * 100) : null;
  const scheduled_share_pct = counts.all > 0 ? Math.round(((counts.scheduled + counts.published) / counts.all) * 100) : null;

  const role = raw.you && typeof raw.you.role === 'string' ? raw.you.role : null;
  return {
    posts,
    counts,
    role,
    total: posts.length,
    has_data: posts.length > 0,
    platforms,
    series,
    approval_rate_pct,
    scheduled_share_pct
  };
}

function socCalendar(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError('soc.calendar', 'root');
  const items = [];
  const pushItem = (p, dayFallback) => {
    if (!p || typeof p !== 'object') return;
    const state = String(p.state || p.status || 'scheduled').toLowerCase();
    const scheduled_at = p.scheduled_at || dayFallback || null;
    const day = typeof scheduled_at === 'string' && /^\d{4}-\d{2}-\d{2}/.test(scheduled_at)
      ? scheduled_at.slice(0, 10) : (dayFallback || '—');
    const platforms = Array.isArray(p.platforms) ? p.platforms.map(normPlatformName) : [];
    items.push({
      id: p.id != null ? String(p.id) : `cal-${items.length + 1}`,
      day,
      title: typeof p.title === 'string' && p.title.trim() ? p.title.trim() : 'Untitled post',
      state,
      stage_label: SOC_STAGE_LABELS[state] || state.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()),
      platforms,
      platforms_display: platforms.length ? platforms.join(', ') : '—',
      scheduled_at,
      when_label: when(scheduled_at),
      tz: typeof p.tz === 'string' ? p.tz : null
    });
  };
  if (Array.isArray(raw.items)) {
    for (const p of raw.items) pushItem(p, null);
  } else if (Array.isArray(raw.posts)) {
    for (const p of raw.posts) pushItem(p, null);
  } else if (raw.days && typeof raw.days === 'object') {
    if (Array.isArray(raw.days)) {
      for (const d of raw.days) {
        if (d && Array.isArray(d.posts)) for (const p of d.posts) pushItem(p, d.date || d.day || null);
      }
    } else {
      for (const [day, list] of Object.entries(raw.days)) {
        if (Array.isArray(list)) for (const p of list) pushItem(p, day);
      }
    }
  } else {
    throw new ShapeError('soc.calendar', 'days|items|posts');
  }
  items.sort((a, b) => String(a.day).localeCompare(String(b.day)));
  const postiz_connected = raw.postiz_status === 'connected' || raw.postiz_connected === true;
  return {
    items,
    postiz_connected,
    has_data: items.length > 0,
    scheduled_count: items.length
  };
}

function socIntegrations(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError('soc.integrations', 'root');
  const rawStatus = typeof raw.status === 'string' ? raw.status : (typeof raw.state === 'string' ? raw.state : null);
  const status = rawStatus ? rawStatus.toLowerCase() : null;
  const list = Array.isArray(raw.integrations) ? raw.integrations
    : Array.isArray(raw.accounts) ? raw.accounts
    : Array.isArray(raw.channels) ? raw.channels
    : [];
  const accounts = list.filter(a => a && typeof a === 'object').map((a, idx) => {
    const platform = normPlatformName(a.platform || a.provider || a.type || 'Other');
    const name = typeof a.name === 'string' && a.name.trim() ? a.name.trim()
      : (typeof a.handle === 'string' && a.handle.trim() ? a.handle.trim() : `${platform} account ${idx + 1}`);
    const handle = typeof a.handle === 'string' ? a.handle : (typeof a.username === 'string' ? a.username : '—');
    const acctStatus = String(a.status || (a.disabled ? 'disconnected' : 'connected')).toLowerCase();
    return {
      id: a.id != null ? String(a.id) : `acct-${idx + 1}`,
      platform,
      name,
      handle,
      status: acctStatus,
      connected: acctStatus === 'connected' || acctStatus === 'active' || acctStatus === 'ok',
      synced_label: when(a.synced_at || a.updated_at || null)
    };
  });
  const connected = status === 'not_connected' ? false : (raw.connected === true || accounts.length > 0);
  return {
    connected,
    status: status || (connected ? 'connected' : 'not_connected'),
    accounts,
    has_data: accounts.length > 0
  };
}

function socSettings(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError('soc.settings', 'root');
  const s = (raw.settings && typeof raw.settings === 'object') ? raw.settings : raw;
  return {
    exists: raw.exists !== false,
    paused: Boolean(s.paused),
    publisher_mode: typeof s.publisher_mode === 'string' ? s.publisher_mode : 'off',
    approval_authority: typeof s.approval_authority === 'string' ? s.approval_authority : 'owner_only',
    approvers_rule: typeof s.approvers_rule === 'string' ? s.approvers_rule : 'any',
    undo_window_min: Number.isFinite(Number(s.undo_window_min)) ? Number(s.undo_window_min) : null,
    overview_simple: s.overview_simple === true
  };
}

/* ---------- Wave-1 PR4: Website Content (/social-api/api/website-content/:domainFolder/*) ---------- */

const ARTICLE_STAGE_LABELS = {
  completed: 'Completed',
  complete: 'Completed',
  published: 'Completed',
  done: 'Completed',
  live: 'Completed',
  draft: 'Draft',
  in_progress: 'Draft',
  writing: 'Draft',
  review: 'Draft',
  research: 'Research',
  planned: 'Research',
  queued: 'Research',
  outline: 'Research'
};

function normArticleBucket(status) {
  const s = String(status || '').trim().toLowerCase();
  if (['completed', 'complete', 'published', 'done', 'live'].includes(s)) return 'completed';
  if (['research', 'planned', 'queued', 'outline', 'brief'].includes(s)) return 'research';
  return 'draft';
}

function contentArticles(raw) {
  const K = 'content.articles';
  if (!raw || (typeof raw !== 'object')) throw new ShapeError(K, 'root');
  const list = Array.isArray(raw) ? raw
    : Array.isArray(raw.articles) ? raw.articles
    : Array.isArray(raw.items) ? raw.items
    : null;
  if (!list) throw new ShapeError(K, 'articles (array)');
  const articles = list.filter(a => a && typeof a === 'object').map((a, idx) => {
    const slug = String(a.slug || a.id || a.filename || `article-${idx + 1}`).replace(/\.md$/i, '');
    const title = String(a.title || a.headline || slug.replace(/[-_]+/g, ' ')).trim() || `Article ${idx + 1}`;
    const rawStatus = String(a.status || a.stage || (a.published ? 'completed' : 'draft')).toLowerCase();
    const bucket = normArticleBucket(rawStatus);
    const stage_label = ARTICLE_STAGE_LABELS[rawStatus] || (bucket === 'completed' ? 'Completed' : bucket === 'research' ? 'Research' : 'Draft');
    const words = finiteNum(a.word_count ?? a.wordCount ?? a.words);
    const updated = a.updated_at || a.updatedAt || a.published_at || a.publishedAt || a.created_at || a.date || null;
    return {
      slug,
      title,
      status: rawStatus,
      bucket,
      stage_label,
      category: String(a.category || a.topic || a.cluster || '—'),
      word_count: words,
      updated_at: updated,
      updated_label: updated ? dateLabel(updated) : '—',
      qc_passed: typeof a.qc_passed === 'boolean' ? a.qc_passed : (typeof a.qcPassed === 'boolean' ? a.qcPassed : null),
      url: typeof a.url === 'string' && /^https?:\/\//i.test(a.url) ? a.url : null
    };
  });
  const counts = {
    total: articles.length,
    completed: articles.filter(a => a.bucket === 'completed').length,
    draft: articles.filter(a => a.bucket === 'draft').length,
    research: articles.filter(a => a.bucket === 'research').length
  };
  const completion_pct = counts.total > 0 ? Math.round((counts.completed / counts.total) * 100) : null;
  const stages = [
    { label: 'Completed', count: counts.completed },
    { label: 'Draft', count: counts.draft },
    { label: 'Research', count: counts.research }
  ].filter(s => s.count > 0);
  return {
    domain: typeof raw.domain === 'string' ? raw.domain : (typeof raw.domainFolder === 'string' ? raw.domainFolder : null),
    articles,
    counts,
    completion_pct,
    stages,
    has_data: articles.length > 0
  };
}

function contentQc(raw) {
  const K = 'content.qc';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(K, 'root');
  const summary = (raw.summary && typeof raw.summary === 'object') ? raw.summary : raw;
  const total = finiteNum(summary.totalArticles ?? summary.total ?? summary.articles_total ?? raw.total);
  const complete = finiteNum(summary.complete ?? summary.passed ?? summary.completed ?? raw.complete ?? raw.passed);
  let score_pct = finiteNum(summary.score_pct ?? summary.pass_rate ?? summary.completion_pct ?? raw.score_pct);
  if (score_pct === null && total !== null && total > 0 && complete !== null) {
    score_pct = Math.round((complete / total) * 100);
  }
  const items = Array.isArray(raw.articles) ? raw.articles : (Array.isArray(raw.items) ? raw.items : []);
  return {
    total,
    complete,
    score_pct,
    has_data: (total !== null && total > 0) || score_pct !== null || items.length > 0,
    items
  };
}

function contentCalendar(raws) {
  const K = 'content.calendar';
  const [autoRaw, sessRaw] = Array.isArray(raws) ? raws : [raws, null];
  const items = [];
  if (autoRaw && typeof autoRaw === 'object') {
    const jobs = Array.isArray(autoRaw.jobs) ? autoRaw.jobs
      : Array.isArray(autoRaw.schedules) ? autoRaw.schedules
      : Array.isArray(autoRaw.items) ? autoRaw.items
      : [];
    for (const j of jobs) {
      if (!j || typeof j !== 'object') continue;
      const dt = j.next_run || j.nextRun || j.scheduled_at || j.date || null;
      items.push({
        id: String(j.id || `auto-${items.length + 1}`),
        title: String(j.title || j.topic || j.name || 'Next article'),
        channel: 'Website',
        kind: 'sched',
        stage_label: String(j.status || 'Scheduled'),
        date: typeof dt === 'string' && /^\d{4}-\d{2}-\d{2}/.test(dt) ? dt.slice(0, 10) : null,
        when_label: dt ? when(dt) : '—'
      });
    }
    if (!jobs.length && autoRaw.enabled && autoRaw.nextRun) {
      items.push({
        id: 'auto-next',
        title: [autoRaw.cadence, autoRaw.schedule].filter(x => /^[a-z][a-z ]+$/i.test(x || '')).slice(0, 1)
          .map(x => `Next article (${x.toLowerCase()})`)[0] || 'Next article',
        channel: 'Website',
        kind: 'sched',
        stage_label: 'Scheduled',
        date: /^\d{4}-\d{2}-\d{2}/.test(String(autoRaw.nextRun)) ? String(autoRaw.nextRun).slice(0, 10) : null,
        when_label: when(autoRaw.nextRun)
      });
    }
  }
  if (sessRaw && typeof sessRaw === 'object') {
    const sessions = Array.isArray(sessRaw.sessions) ? sessRaw.sessions
      : Array.isArray(sessRaw.items) ? sessRaw.items
      : [];
    for (const s of sessions.slice(0, 30)) {
      if (!s || typeof s !== 'object') continue;
      const dt = s.created_at || s.createdAt || s.updated_at || s.date || null;
      items.push({
        id: String(s.id || `sess-${items.length + 1}`),
        title: String(s.title || s.topic || s.keyword || 'Content session'),
        channel: 'Website',
        kind: String(s.status || '').toLowerCase() === 'completed' ? 'done' : 'draft',
        stage_label: String(s.status || 'Draft'),
        date: typeof dt === 'string' && /^\d{4}-\d{2}-\d{2}/.test(dt) ? dt.slice(0, 10) : null,
        when_label: dt ? when(dt) : '—'
      });
    }
  }
  items.sort((a, b) => String(b.date || '').localeCompare(String(a.date || '')));
  return { items, has_data: items.length > 0 };
}

/* ---------- Finances (payment + cost_entry + invoice) & Staff Schedule (time_entry) ---------- */

/* what is still owed, per invoice, worked out by the server (GET /money/balances): the one rule */
function moneyBalances(raw) {
  const K = 'money.balances';
  const totals = need(K, raw, 'totals');
  const invoices = need(K, raw, 'invoices');
  if (!invoices || typeof invoices !== 'object' || Array.isArray(invoices)) throw new ShapeError(K, 'invoices');
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  return {
    unpaid: num(totals.invoices_unpaid_value), unpaid_count: num(totals.invoices_unpaid),
    overdue: num(totals.invoices_overdue_value), overdue_count: num(totals.invoices_overdue),
    review: num(totals.invoices_review),
    invoices
  };
}

const sumOf = values => Math.round(values.reduce((a, b) => a + b, 0) * 100) / 100;
/* A sum with one unreadable amount in it is no sum: null, and the page says "check". */
const moneySum = list => (list.some(x => x.amount === null) ? null : sumOf(list.map(x => x.amount)));
const less = (a, b) => (a === null || b === null ? null : Math.round((a - b) * 100) / 100);
const unreadableOf = (...lists) => {
  const n = lists.flat().filter(x => x.amount === null).length;
  return n ? { unreadable: n } : {};
};

function _parseExpenses(K, raw) {
  return bizRecords(K, raw).map(r => {
    const d = bizData(r);
    const { value: amt, bad } = readAmount(d, 'cost');
    if (amt === null && !bad) throw new ShapeError(K, 'data.amount');
    const day = dayKey(firstOf(d, ['date'])) || dayKey(r.created_at) || null;
    const kind = String(firstOf(d, ['kind']) || 'other').toLowerCase();
    return {
      id: r.id != null ? String(r.id) : '',
      date: day,
      when: day ? when(day) : '—',
      kind,
      kind_label: cap(kind),
      description: String(firstOf(d, ['description']) || cap(kind)),
      amount: amt,
      qty: finiteNum(firstOf(d, ['qty'])),
      unit: firstOf(d, ['unit']) || null,
      job_id: firstOf(d, ['job_id']) || null
    };
  }).sort((a, b) => String(b.date || '').localeCompare(String(a.date || '')));
}

function _parsePayments(K, raw) {
  return bizRecords(K, raw).map(r => {
    const d = bizData(r);
    const { value: amt, bad } = readAmount(d, 'payment');
    if (amt === null && !bad) throw new ShapeError(K, 'data.amount');
    const rawDt = firstOf(d, ['paid_at', 'date']) || r.created_at || null;
    const day = dayKey(rawDt);
    const method = String(firstOf(d, ['method']) || 'other').toLowerCase();
    return {
      id: r.id != null ? String(r.id) : '',
      date: day,
      when: day ? when(day) : '—',
      method,
      method_label: payWord(method),
      amount: amt,
      reference: firstOf(d, ['reference']) || null,
      notes: firstOf(d, ['notes']) || null,
      invoice_id: firstOf(d, ['invoice_id']) || null,
      job_id: firstOf(d, ['job_id']) || null
    };
  }).sort((a, b) => String(b.date || '').localeCompare(String(a.date || '')));
}

function financeExpenses(raw, ctx = {}) {
  const K = 'finance.expenses';
  const now = ctx.now || new Date();
  const thisMonth = todayKey(now).slice(0, 7);
  const items = _parseExpenses(K, raw);
  const byKind = {};
  for (const it of items) (byKind[it.kind] ||= []).push(it);
  const categories = Object.entries(byKind)
    .map(([kind, list]) => ({ kind, label: cap(kind), amount: moneySum(list) }))
    .sort((a, b) => (b.amount ?? -Infinity) - (a.amount ?? -Infinity));
  return {
    has_data: items.length > 0,
    month: thisMonth,
    month_label: monthLabel(thisMonth),
    count: items.length,
    total: items.length ? moneySum(items) : null,
    mtd: items.length ? moneySum(items.filter(it => monthKey(it.date) === thisMonth)) : null,
    ...unreadableOf(items),
    categories,
    expenses: items
  };
}

function financePnl(raws) {
  const K = 'finance.pnl';
  if (!Array.isArray(raws) || raws.length < 2) throw new ShapeError(K, 'pair [payment, cost_entry]');
  const payments = _parsePayments(K, raws[0]);
  const expenses = _parseExpenses(K, raws[1]);
  const byMonth = new Map();
  const touch = m => {
    if (!byMonth.has(m)) byMonth.set(m, { month: m, payments: [], expenses: [] });
    return byMonth.get(m);
  };
  for (const p of payments) touch(monthKey(p.date) || 'Undated').payments.push(p);
  for (const e of expenses) touch(monthKey(e.date) || 'Undated').expenses.push(e);
  const months = Array.from(byMonth.values()).map(m => {
    const revenue = moneySum(m.payments), spent = moneySum(m.expenses);
    return { month: m.month, month_label: monthLabel(m.month), revenue, expenses: spent, net: less(revenue, spent),
      entries: m.payments.length + m.expenses.length };
  }).sort((a, b) => String(b.month).localeCompare(String(a.month)));
  const has_data = payments.length > 0 || expenses.length > 0;
  return {
    has_data,
    months,
    totals: {
      revenue: payments.length ? moneySum(payments) : null,
      expenses: expenses.length ? moneySum(expenses) : null,
      net: has_data ? less(moneySum(payments), moneySum(expenses)) : null,
      payment_count: payments.length,
      expense_count: expenses.length,
      ...unreadableOf(payments, expenses)
    }
  };
}

function financeOverview(raws, ctx = {}) {
  const K = 'finance.overview';
  if (!Array.isArray(raws) || raws.length < 3) throw new ShapeError(K, 'triple [payment, cost_entry, invoice]');
  const now = ctx.now || new Date();
  const thisMonth = todayKey(now).slice(0, 7);
  const payments = _parsePayments(K, raws[0]);
  const expenses = _parseExpenses(K, raws[1]);
  const invoiceCount = bizRecords(K, raws[2]).length;
  const monthPays = payments.filter(p => monthKey(p.date) === thisMonth);
  const monthCosts = expenses.filter(e => monthKey(e.date) === thisMonth);
  const mtdRev = moneySum(monthPays), mtdExp = moneySum(monthCosts);
  const transactions = [
    ...payments.map(p => ({
      id: `pay:${p.id}`,
      kind: 'payment',
      date: p.date || '',
      when: p.when,
      title: p.reference ? `Payment (${p.method_label} · ${p.reference})` : `Payment (${p.method_label})`,
      category: 'Income',
      amount: p.amount,
      signed: p.amount
    })),
    ...expenses.map(e => ({
      id: `exp:${e.id}`,
      kind: 'expense',
      date: e.date || '',
      when: e.when,
      title: e.description,
      category: e.kind_label,
      amount: e.amount,
      signed: e.amount === null ? null : -e.amount
    }))
  ].sort((a, b) => String(b.date).localeCompare(String(a.date)));

  const has_data = payments.length > 0 || expenses.length > 0;
  return {
    has_data,
    month: thisMonth,
    month_label: monthLabel(thisMonth),
    has_payments: payments.length > 0,
    has_expenses: expenses.length > 0,
    has_invoices: invoiceCount > 0,
    revenue_mtd: payments.length ? mtdRev : null,
    expenses_mtd: expenses.length ? mtdExp : null,
    net_mtd: has_data ? less(mtdRev, mtdExp) : null,
    net_recorded: has_data ? less(moneySum(payments), moneySum(expenses)) : null,
    counts: { payments: payments.length, expenses: expenses.length, invoices: invoiceCount,
      month_payments: monthPays.length, month_expenses: monthCosts.length,
      ...unreadableOf(payments, expenses) },
    transactions: transactions.slice(0, 50)
  };
}

function accountStaffSchedule(raws, ctx = {}) {
  const K = 'account.staffSchedule';
  if (!Array.isArray(raws) || raws.length < 3) throw new ShapeError(K, 'triple [time_entry, person, job]');
  const now = ctx.now || new Date();
  const today = todayKey(now);
  const weekCutoff = todayKey(new Date(now.getTime() - 7 * 86400 * 1000));

  const personById = new Map();
  for (const r of bizRecords(K, raws[1])) {
    const d = bizData(r);
    personById.set(String(r.id), String(firstOf(d, ['name', 'full_name']) || `Person #${r.id}`));
  }
  const jobById = new Map();
  for (const r of bizRecords(K, raws[2])) {
    const d = bizData(r);
    jobById.set(String(r.id), String(firstOf(d, ['title', 'name', 'service_type']) || `Job #${r.id}`));
  }

  const entries = bizRecords(K, raws[0]).map(r => {
    const d = bizData(r);
    const day = dayKey(firstOf(d, ['date', 'start'])) || dayKey(r.created_at) || null;
    const pid = firstOf(d, ['person_id']);
    const jid = firstOf(d, ['job_id']);
    const hours = finiteNum(firstOf(d, ['hours']));
    const crew = finiteNum(firstOf(d, ['crew_count']));
    return {
      id: r.id != null ? String(r.id) : '',
      date: day,
      when: day ? when(day) : '—',
      person_id: pid != null ? String(pid) : null,
      person: pid != null ? (personById.get(String(pid)) || `Person #${pid}`) : 'Unassigned',
      job_id: jid != null ? String(jid) : null,
      job: jid != null ? (jobById.get(String(jid)) || `Job #${jid}`) : '—',
      hours,
      crew_count: crew,
      notes: firstOf(d, ['notes']) || ''
    };
  }).sort((a, b) => String(b.date || '').localeCompare(String(a.date || '')));

  const todayEntries = entries.filter(e => e.date === today);
  const todayPeople = new Set(todayEntries.map(e => e.person_id || e.id)).size;
  const weekHours = entries
    .filter(e => e.date && e.date >= weekCutoff && e.hours !== null)
    .reduce((s, e) => s + e.hours, 0);
  const totalHours = entries
    .filter(e => e.hours !== null)
    .reduce((s, e) => s + e.hours, 0);

  return {
    has_data: entries.length > 0,
    today,
    summary: {
      total_entries: entries.length,
      on_today: entries.length ? todayPeople : null,
      hours_7d: entries.length ? Math.round(weekHours * 100) / 100 : null,
      hours_total: entries.length ? Math.round(totalHours * 100) / 100 : null
    },
    entries
  };
}

/* ---------- registry ---------- */

/* spam.checklist: GET /api/biz/v1/spam/checklist -> {source, items[]}. Without this adapter getLive()
   returned not_connected ("no adapter yet") and the page read "Nothing here yet" for every tenant (host 444b). */
function spamChecklist(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError('spam.checklist', 'root');
  const list = needArray('spam.checklist', raw, 'items');
  const items = list.map((i, n) => {
    if (!i || typeof i !== 'object') throw new ShapeError('spam.checklist', `items[${n}]`);
    const s = v => (typeof v === 'string' ? v : '');
    const state = ['todo', 'in_progress', 'done'].includes(i.state) ? i.state : 'todo';
    return { id: s(i.id), section: s(i.section) || 'inbound', section_title: s(i.section_title),
             title: s(i.title), why: s(i.why), how: s(i.how), who: s(i.who), state, note: s(i.note) };
  });
  return { source: typeof raw.source === 'string' ? raw.source : '', items };
}

function fmtByteSize(n) {
  if (typeof n !== 'number' || !Number.isFinite(n) || n < 0) return null;
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  return `${n} B`;
}

function safeSameOriginFileUrl(url, prefix) {
  if (typeof url !== 'string') return '';
  const u = url.trim();
  if (!u.startsWith(prefix) || u.includes('..') || /[\r\n]/.test(u)) return '';
  return u;
}

/** team.files: GET /api/biz/v1/files -> {files[], total, limit, offset}. Strict tenant-scoped store. */
function teamFiles(raw, ctx = {}) {
  const K = 'team.files';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(K, 'root');
  const list = needArray(K, raw, 'files');
  const now = ctx.now || new Date();
  const files = list.map((f, n) => {
    if (!f || typeof f !== 'object') throw new ShapeError(K, `files[${n}]`);
    const id = typeof f.id === 'string' ? f.id : '';
    const name = String(f.name || id || 'Stored file');
    const mime = String(f.content_type || 'application/octet-stream');
    const size = typeof f.size === 'number' && Number.isFinite(f.size) ? f.size : null;
    const kind = mime.startsWith('image/') ? 'image'
      : mime.startsWith('audio/') ? 'audio'
      : mime.startsWith('video/') ? 'video'
      : /pdf|word|sheet|excel|csv|text|markdown|document/i.test(mime) ? 'doc'
      : 'other';
    const rawUrl = typeof f.url === 'string' && f.url ? f.url : (id ? `/api/biz/v1/files/${id}` : '');
    return {
      id,
      name,
      url: safeSameOriginFileUrl(rawUrl, '/api/biz/v1/files/'),
      content_type: mime,
      kind,
      size,
      size_label: fmtByteSize(size),
      created_at: typeof f.created_at === 'string' ? f.created_at : null,
      when: f.created_at ? when(f.created_at, now) : '—',
      created_by: typeof f.created_by === 'string' && f.created_by ? f.created_by : null
    };
  });
  const total = typeof raw.total === 'number' && Number.isFinite(raw.total) ? raw.total : files.length;
  return {
    has_data: files.length > 0,
    total,
    files
  };
}

/** media.state: GET /api/biz/v1/media/uploads -> {items[], total, empty, counts}. */
function mediaState(raw, ctx = {}) {
  const K = 'media.state';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(K, 'root');
  const list = needArray(K, raw, 'items');
  const now = ctx.now || new Date();
  const counts = { image: 0, audio: 0, video: 0, doc: 0, other: 0 };
  const items = list.map((it, n) => {
    if (!it || typeof it !== 'object') throw new ShapeError(K, `items[${n}]`);
    const kind = ['image', 'audio', 'video', 'doc', 'other'].includes(it.kind) ? it.kind : 'other';
    counts[kind] += 1;
    const size = typeof it.size === 'number' && Number.isFinite(it.size) ? it.size : null;
    const sizeLabel = fmtByteSize(size);
    const ext = typeof it.ext === 'string' ? it.ext.toUpperCase() : '';
    const iconName = kind === 'image' ? 'image'
      : kind === 'video' ? 'movie'
      : kind === 'audio' ? 'graphic_eq'
      : kind === 'doc' ? 'description'
      : 'perm_media';
    return {
      name: String(it.name || it.rel_path || 'Uploaded file'),
      rel_path: String(it.rel_path || ''),
      url: safeSameOriginFileUrl(it.url, '/uploads/'),
      kind,
      ext: typeof it.ext === 'string' ? it.ext : '',
      icon: iconName,
      size,
      size_label: sizeLabel,
      meta: [ext || cap(kind), sizeLabel].filter(Boolean).join(' · '),
      modified_at: typeof it.modified_at === 'string' ? it.modified_at : null,
      when: it.modified_at ? when(it.modified_at, now) : '—'
    };
  });
  const total = typeof raw.total === 'number' && Number.isFinite(raw.total) ? raw.total : items.length;
  return {
    total,
    empty: items.length === 0,
    counts,
    items,
    images: items.filter(x => x.kind === 'image'),
    videos: items.filter(x => x.kind === 'video'),
    audio: items.filter(x => x.kind === 'audio'),
    docs: items.filter(x => x.kind === 'doc'),
    other: items.filter(x => x.kind === 'other'),
    songs: []
  };
}

/** finance.vendors: GET /api/biz/v1/contact filtered strictly to type in ('supplier','vendor'). */
function financeVendors(raw, ctx = {}) {
  const K = 'finance.vendors';
  const now = ctx.now || new Date();
  const recs = bizRecords(K, raw);
  const vendors = [];
  let suppliersCount = 0;
  let vendorsCount = 0;
  for (const r of recs) {
    const d = bizData(r);
    const rawType = String(firstOf(d, ['type']) || '').trim().toLowerCase();
    if (rawType !== 'supplier' && rawType !== 'vendor') continue;
    if (rawType === 'supplier') suppliersCount += 1;
    else vendorsCount += 1;
    vendors.push({
      id: r.id != null ? String(r.id) : '',
      name: String(firstOf(d, ['name', 'full_name', 'company']) || '—'),
      company: String(firstOf(d, ['company']) || '—'),
      type: rawType,
      type_label: cap(rawType),
      phone: String(firstOf(d, ['phone']) || '—'),
      email: String(firstOf(d, ['email']) || '—'),
      address: String(firstOf(d, ['address']) || '—'),
      notes: String(firstOf(d, ['notes']) || ''),
      updated: when(r.updated_at || r.created_at, now)
    });
  }
  vendors.sort((a, b) => a.name.localeCompare(b.name));
  return {
    has_data: vendors.length > 0,
    count: vendors.length,
    suppliers_count: suppliersCount,
    vendors_count: vendorsCount,
    vendors
  };
}

/** account.locations: primary business location, service areas, ZIPs, hours and timezone from company record. */
function accountLocations(raw) {
  const p = businessProfile(raw);
  const hoursList = p.hours
    ? Object.entries(p.hours)
        .filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '')
        .map(([day, val]) => ({ day: String(day), value: typeof val === 'string' ? val : JSON.stringify(val) }))
    : [];
  const hasData = Boolean(
    p.address || p.service_area.length || p.zips.length || hoursList.length || p.timezone || p.gbp_url
  );
  return {
    has_data: hasData,
    name: p.name,
    address: p.address,
    phone: p.phone,
    gbp_url: p.gbp_url,
    timezone: p.timezone,
    service_area: p.service_area,
    zips: p.zips,
    hours: hoursList,
    updated: p.updated
  };
}

/** ask.history: redacted, capped tenant-scoped conversation transcripts and hub asks from /api/biz/v1/ask/history. */
function askHistory(raw, { now = new Date() } = {}) {
  const K = 'ask.history';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(K, 'root');
  const rawItems = needArray(K, raw, 'items');
  const labelFor = ch => (ch === 'chat' ? 'Chat' : ch === 'transcript' ? 'Transcript' : ch === 'request' ? 'Request' : cap(ch || 'chat'));
  const items = rawItems.map((it, i) => {
    if (!it || typeof it !== 'object') throw new ShapeError(K, `items[${i}]`);
    const ch = String(it.channel || 'chat').toLowerCase();
    return {
      id: String(it.id || `item-${i}`),
      channel: ch,
      channel_label: labelFor(ch),
      title: String(it.title || 'Conversation'),
      preview: String(it.preview || ''),
      when: it.timestamp ? when(it.timestamp, now) : (it.date || '—'),
      status: String(it.status || 'done'),
      source: String(it.source || 'transcript')
    };
  });
  const c = raw.counts && typeof raw.counts === 'object' ? raw.counts : {};
  return {
    empty: items.length === 0,
    total: items.length,
    capped: Boolean(raw.capped),
    counts: {
      chat: Number.isFinite(Number(c.chat)) ? Number(c.chat) : items.filter(i => i.channel === 'chat').length,
      transcript: Number.isFinite(Number(c.transcript)) ? Number(c.transcript) : items.filter(i => i.channel === 'transcript').length,
      request: Number.isFinite(Number(c.request)) ? Number(c.request) : items.filter(i => i.channel === 'request').length
    },
    items
  };
}

/** support.tickets: per-tenant ticket slice from /api/biz/v1/support/tickets. */
function supportTickets(raw) {
  const K = 'support.tickets';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(K, 'root');
  const rawItems = needArray(K, raw, 'items');
  const items = rawItems.map((it, i) => {
    if (!it || typeof it !== 'object') throw new ShapeError(K, `items[${i}]`);
    const st = String(it.status || 'open').toLowerCase();
    return {
      id: String(it.id || `${i + 1}`),
      tag: String(it.tag || 'TICKET').toUpperCase(),
      section: String(it.section || 'ticket').toLowerCase(),
      status: st,
      status_label: st === 'open' ? 'Open' : 'Closed',
      title: String(it.title || ''),
      owner_title: String(it.owner_title || ''),
      added: String(it.added || '—') || '—',
      urgent: Boolean(it.urgent)
    };
  });
  const c = raw.counts && typeof raw.counts === 'object' ? raw.counts : {};
  return {
    source: String(raw.source || 'CLIENT-INBOX.md'),
    as_of: String(raw.as_of || ''),
    capped: Boolean(raw.capped),
    has_data: items.length > 0,
    counts: {
      total: Number.isFinite(Number(c.total)) ? Number(c.total) : items.length,
      open: Number.isFinite(Number(c.open)) ? Number(c.open) : items.filter(i => i.status === 'open').length,
      urgent: Number.isFinite(Number(c.urgent)) ? Number(c.urgent) : items.filter(i => i.urgent && i.status === 'open').length,
      closed: Number.isFinite(Number(c.closed)) ? Number(c.closed) : items.filter(i => i.status !== 'open').length
    },
    items
  };
}

/** account.autonomy: real per-tenant social approval rules, ads guard summary and hard-stop rails. */
function accountAutonomy(raw) {
  const K = 'account.autonomy';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ShapeError(K, 'root');
  const soc = raw.social && typeof raw.social === 'object' ? raw.social : {};
  const ads = raw.ads && typeof raw.ads === 'object' ? raw.ads : {};
  const stops = needArray(K, raw, 'hard_stops').map((h, i) => {
    if (!h || typeof h !== 'object') throw new ShapeError(K, `hard_stops[${i}]`);
    return {
      id: String(h.id || `stop-${i}`),
      title: String(h.title || ''),
      detail: String(h.detail || '')
    };
  });
  const auth = String(soc.approval_authority || 'owner_only');
  const pub = String(soc.publisher_mode || 'off');
  const authLabel = auth === 'owner_only' ? 'Owner approves every post'
    : auth === 'delegates' ? 'Owner or delegates approve'
    : cap(auth.replace(/_/g, ' '));
  const pubLabel = pub === 'off' ? 'Publishing off (drafts only)'
    : pub === 'dry_run' ? 'Dry-run preview mode'
    : pub === 'live' ? 'Live publishing enabled'
    : cap(pub.replace(/_/g, ' '));
  return {
    packs_enabled: Array.isArray(raw.packs_enabled) ? raw.packs_enabled.map(String) : [],
    social: {
      pack_enabled: Boolean(soc.pack_enabled),
      is_default: Boolean(soc.is_default),
      approval_authority: auth,
      approval_label: authLabel,
      publisher_mode: pub,
      publisher_label: pubLabel,
      after_approve: String(soc.after_approve || 'postiz_draft'),
      pause_all: Boolean(soc.pause_all),
      undo_window_min: Number.isFinite(Number(soc.undo_window_min)) ? Number(soc.undo_window_min) : 0,
      platforms_enabled: Array.isArray(soc.platforms_enabled) ? soc.platforms_enabled.map(String) : []
    },
    ads: {
      pack_enabled: Boolean(ads.pack_enabled),
      configured: Boolean(ads.configured),
      summary: ads.summary && typeof ads.summary === 'object' ? ads.summary : null
    },
    hard_stops: stops
  };
}

/** finance.tax: combine [tax_filing, invoice, cost_entry] (tracking only, never files or pays). */
function financeTax(raws) {
  const K = 'finance.tax';
  if (!Array.isArray(raws) || raws.length < 3) throw new ShapeError(K, 'expected [tax_filing, invoice, cost_entry] payloads');
  const shownAs = raws[3]?.invoices || {};     // GET /money/balances: which invoices are paid, or in doubt
  const filingRecs = bizRecords(`${K}:tax_filing`, raws[0]);
  const invRecs = bizRecords(`${K}:invoice`, raws[1]);
  const costRecs = bizRecords(`${K}:cost_entry`, raws[2]);

  const written = v => v !== undefined && v !== null && v !== '';
  const collected = [], spent = [];
  let inDoubt = 0;
  for (const r of invRecs) {
    const d = bizData(r);
    if (!written(d.tax_amount)) continue;
    const shown = shownAs[String(r.id)]?.shown;
    if (shown === 'check') { inDoubt += 1; continue; }
    // drafts and unpaid tax is not collected
    if (String(d.status || '').toLowerCase() !== 'paid' && shown !== 'paid') continue;
    collected.push({ amount: parseMoney(d.tax_amount) });
  }
  for (const r of costRecs) {
    const d = bizData(r);
    if (written(d.tax_amount)) spent.push({ amount: parseMoney(d.tax_amount) });
  }
  const invTaxCount = collected.length, costTaxCount = spent.length;

  const filings = filingRecs.map(r => {
    const d = bizData(r);
    const st = String(d.status || 'upcoming').toLowerCase();
    return {
      id: String(r.id || ''),
      period: String(firstOf(d, ['period']) || '—'),
      jurisdiction: String(firstOf(d, ['jurisdiction']) || '—'),
      due_on: dayLabel(firstOf(d, ['due_on'])),
      status: st,
      status_label: cap(st),
      amount_due: parseMoney(d.amount_due),
      ...(written(d.amount_due) && parseMoney(d.amount_due) === null ? { amount_bad: true } : {}),
      tax_collected: finiteNum(d.tax_collected),
      tax_paid: finiteNum(d.tax_paid),
      filed_on: dayLabel(firstOf(d, ['filed_on'])),
      notes: String(firstOf(d, ['notes']) || '')
    };
  });

  const upcomingCount = filings.filter(f => f.status === 'upcoming' || f.status === 'draft').length;
  const overdueCount = filings.filter(f => f.status === 'overdue').length;
  const filedCount = filings.filter(f => f.status === 'filed' || f.status === 'paid').length;

  return {
    has_data: filings.length > 0 || invTaxCount > 0 || costTaxCount > 0,
    tax_collected: invTaxCount > 0 && !inDoubt ? moneySum(collected) : null,
    tax_collected_count: invTaxCount,
    tax_paid: costTaxCount > 0 ? moneySum(spent) : null,
    tax_paid_count: costTaxCount,
    ...(inDoubt ? { review: inDoubt } : {}),
    ...(collected.some(x => x.amount === null) ? { unreadable_collected: collected.filter(x => x.amount === null).length } : {}),
    ...(spent.some(x => x.amount === null) ? { unreadable_paid: spent.filter(x => x.amount === null).length } : {}),
    upcoming_count: upcomingCount,
    overdue_count: overdueCount,
    filed_count: filedCount,
    filings
  };
}

/** team.threads: live [team_message, person] (read-only Phase 1) or fixture team.json threads. */
function teamThreads(raws, { now = new Date() } = {}) {
  const K = 'team.threads';
  if (raws && !Array.isArray(raws) && typeof raws === 'object' && Array.isArray(raws.threads)) {
    const threads = raws.threads.map((t, idx) => ({
      id: String(t.id || `thread-${idx}`),
      title: String(t.title || t.with || 'Team thread'),
      message_count: Array.isArray(t.messages) ? t.messages.length : 0,
      last_when: String(t.when || '—'),
      last_sender: String(t.with || 'Team'),
      last_preview: String(t.preview || ''),
      messages: Array.isArray(t.messages) ? t.messages : []
    }));
    return {
      has_data: threads.length > 0,
      total_messages: threads.reduce((a, b) => a + b.message_count, 0),
      total_threads: threads.length,
      threads
    };
  }
  if (!Array.isArray(raws) || raws.length !== 2) throw new ShapeError(K, 'expected [team_message, person] payloads');
  const msgRecs = bizRecords(`${K}:team_message`, raws[0]);
  const personRecs = bizRecords(`${K}:person`, raws[1]);
  const personById = new Map();
  for (const p of personRecs) {
    const pd = bizData(p);
    if (p.id && pd.name) personById.set(String(p.id), String(pd.name));
  }

  const byThread = new Map();
  for (const r of msgRecs) {
    const d = bizData(r);
    const tid = String(firstOf(d, ['thread_id']) || 'general');
    const tsRaw = String(firstOf(d, ['sent_at']) || r.created_at || r.updated_at || '');
    const sender = (d.sender_person_id && personById.get(String(d.sender_person_id)))
      || String(firstOf(d, ['sender_name']) || 'Team member');
    const body = String(firstOf(d, ['body']) || '').trim();
    if (!body) continue;
    const msg = {
      id: String(r.id || ''),
      sender,
      body,
      channel: String(firstOf(d, ['channel']) || 'hub').toLowerCase(),
      when: tsRaw ? when(tsRaw, now) : '—',
      _ts: tsRaw
    };
    if (!byThread.has(tid)) {
      byThread.set(tid, {
        id: tid,
        title: String(firstOf(d, ['thread_title']) || tid),
        _latest_ts: tsRaw,
        messages: []
      });
    }
    const th = byThread.get(tid);
    if (d.thread_title && th.title === tid) th.title = String(d.thread_title);
    if (tsRaw > th._latest_ts) th._latest_ts = tsRaw;
    th.messages.push(msg);
  }

  const threads = Array.from(byThread.values())
    .sort((a, b) => String(b._latest_ts).localeCompare(String(a._latest_ts)))
    .map(th => {
      th.messages.sort((a, b) => String(b._ts).localeCompare(String(a._ts)));
      const newest = th.messages[0];
      return {
        id: th.id,
        title: th.title,
        message_count: th.messages.length,
        last_when: newest ? newest.when : '—',
        last_sender: newest ? newest.sender : '—',
        last_preview: !newest ? '' : newest.body.length > 140 ? `${newest.body.slice(0, 139).trimEnd()}…` : newest.body,
        messages: th.messages.map(({ _ts, ...rest }) => rest)
      };
    });

  return {
    has_data: threads.length > 0,
    total_messages: threads.reduce((a, b) => a + b.message_count, 0),
    total_threads: threads.length,
    threads
  };
}

/* ---------- Takeoffs (JamDash x Takeoff P0 rev4 contract, /api/biz/v1/takeoff/...) ----------
   Binding status vocabulary (Host Ruling 463 + host 409):
     - queued / accepted_not_processing / no projection yet -> label "Received" (NEVER "Measuring")
     - processing -> "Processing"
     - needs_review (including internal "foggy", never leaked) -> "Needs review"
     - done -> "Done"
     - failed -> "Failed"
     - unknown -> "Checking" (neutral, never green)
   Zero prices/dollar keys anywhere; open-first ordering. */
const TAKEOFF_STATUS_MAP = {
  queued: 'queued',
  draft: 'queued',
  submitted: 'queued',
  accepted_not_processing: 'queued',
  processing: 'processing',
  intake: 'processing',
  scale_lock: 'processing',
  measuring: 'processing',
  validating: 'processing',
  witness: 'processing',
  needs_review: 'needs_review',
  needs_answer: 'needs_review',
  review: 'needs_review',
  ready_for_review: 'needs_review',
  foggy: 'needs_review',
  done: 'done',
  delivered: 'done',
  approved: 'done',
  complete: 'done',
  failed: 'failed',
  blocked: 'failed',
  error: 'failed',
  previous: 'previous'
};

const TAKEOFF_STATUS_LABELS = {
  queued: 'Received',
  processing: 'Processing',
  needs_review: 'Needs review',
  done: 'Done',
  failed: 'Failed',
  previous: 'Previous - ready to process',
  unknown: 'Checking'
};

const TAKEOFF_PRIORITY = {
  needs_review: 0,
  failed: 0,
  processing: 1,
  queued: 2,
  previous: 2,
  unknown: 2,
  done: 3
};

const TAKEOFF_PRICE_KEY_RE = /^(price|unit_price|cost|total_cost|quote|estimate_dollars|total_price|line_price|extended_price|subtotal|grand_total_dollars|dollar_amount|usd|price_usd|cost_usd)$/i;

// A published sentence is shown as-is unless the job has no projection yet AND the sentence
// claims measuring is under way (e.g. "Measuring walls now"). Sentences that merely mention
// measuring as a future step ("waiting on answers before measuring") are truthful and kept.
const TAKEOFF_ACTIVE_MEASURING_RE = /^\s*measuring\b|\b(?:is|are|now|currently|been)\s+measuring\b/i;
function takeoffNextStep(rawNext, noProjection, fallbackNext) {
  if (rawNext && noProjection && TAKEOFF_ACTIVE_MEASURING_RE.test(rawNext)) {
    return "Received — we'll start as soon as we can.";
  }
  return rawNext || fallbackNext;
}

const TAKEOFF_WAITING_LABEL = 'Waiting on your answers';

function normTakeoffStatus(rawStatus, { lanePaused = false, startState = null, noProjection = false, rowLabel = null } = {}) {
  const key = typeof rawStatus === 'string' ? rawStatus.trim().toLowerCase() : '';
  const canon = TAKEOFF_STATUS_MAP[key] || 'unknown';
  const label = typeof rowLabel === 'string' ? rowLabel.trim() : '';
  if (canon === 'previous') {
    // Earlier job kept on file, not yet run through the new system: never "Received"/"Checking".
    return {
      status: 'previous',
      status_label: label && label.length <= 60 ? label : TAKEOFF_STATUS_LABELS.previous,
      no_projection: true
    };
  }
  if (label === TAKEOFF_WAITING_LABEL && canon !== 'done' && canon !== 'failed') {
    return { status: canon === 'unknown' ? 'needs_review' : canon, status_label: TAKEOFF_WAITING_LABEL, no_projection: noProjection };
  }
  if (noProjection || startState === 'accepted_not_processing' || canon === 'queued' || (lanePaused && canon === 'processing')) {
    return {
      status: canon === 'done' || canon === 'failed' || canon === 'needs_review' ? canon : 'queued',
      status_label: (canon === 'done' || canon === 'failed' || canon === 'needs_review') ? TAKEOFF_STATUS_LABELS[canon] : 'Received',
      no_projection: canon === 'queued' || noProjection || startState === 'accepted_not_processing' || (lanePaused && canon === 'processing')
    };
  }
  return {
    status: canon,
    status_label: TAKEOFF_STATUS_LABELS[canon] || 'Checking',
    no_projection: false
  };
}

function stripPriceFields(obj) {
  if (!obj || typeof obj !== 'object') return obj;
  if (Array.isArray(obj)) return obj.map(stripPriceFields);
  const out = {};
  for (const [k, v] of Object.entries(obj)) {
    if (TAKEOFF_PRICE_KEY_RE.test(k)) continue;
    out[k] = typeof v === 'string' && v.includes('$') ? '' : stripPriceFields(v);
  }
  return out;
}

function normTrustSummary(ts) {
  if (!ts || typeof ts !== 'object') return { verified: 0, needs_review: 0, total: 0 };
  const verified = finiteNum(ts.verified) ?? 0;
  const needs_review = finiteNum(ts.needs_review) ?? 0;
  const total = finiteNum(ts.total) ?? (verified + needs_review);
  return { verified, needs_review, total };
}

function normTakeoffFiles(files) {
  if (!Array.isArray(files)) return [];
  return files
    .filter(f => f && typeof f === 'object')
    .map(f => {
      const name = typeof f.name === 'string' ? f.name.split(/[\\/]/).pop().trim() : '';
      const bytes = finiteNum(f.bytes ?? f.size);
      return {
        name,
        kind: typeof f.kind === 'string' && f.kind.trim() ? f.kind.trim() : null,
        bytes: bytes !== null && bytes >= 0 ? bytes : null
      };
    })
    .filter(f => f.name);
}

// Only the one start path the backend exposes is accepted: POST jobs/<job>/start (no host paths, no other verbs).
// The lane publishes the full API form (/api/biz/v1/takeoff/jobs/<job>/start); both exact forms are
// accepted and normalised to the short one.
function normProcessAction(pa, job) {
  if (!pa || typeof pa !== 'object') return null;
  if (String(pa.method || 'POST').toUpperCase() !== 'POST') return null;
  const short = `jobs/${job}/start`;
  if (pa.path !== short && pa.path !== `/api/biz/v1/takeoff/${short}`) return null;
  return {
    id: 'process',
    label: typeof pa.label === 'string' && pa.label.trim() && pa.label.length <= 60 ? pa.label.trim() : 'Process with the new system',
    method: 'POST',
    path: short
  };
}

/* Sending the same plans twice can leave a second job behind that holds nothing: never started, still asking for plans.
   The plans are in the other one, so that is the one line to show (nothing is deleted). Only a twin from the same day:
   a job with the name of an older one may be another building. */
const TAKEOFF_DRAFT_PROMPT = 'Add your plan files to begin.';
function withoutEmptyTwins(rows) {
  const titleOf = j => String(j.title || '').trim().replace(/\s+/g, ' ').toLowerCase();
  const isDraft = j => String(j.status || '').toLowerCase() === 'queued' && (!j.rev || j.rev === 'rev-0')
    && String(j.next_step_plain || '').trim() === TAKEOFF_DRAFT_PROMPT;
  const begun = rows.filter(j => !isDraft(j) && titleOf(j));
  const sameDay = (a, b) => Math.abs(Date.parse(a.created) - Date.parse(b.created)) <= 86400000;      // not known: not the same
  return rows.filter(j => !isDraft(j) || !(j.same_plans_as || begun.some(b => titleOf(b) === titleOf(j) && sameDay(b, j))));
}

function takeoffList(raw) {
  const K = 'takeoff.list';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/takeoff/jobs');
  }
  if (!Array.isArray(raw.jobs)) {
    throw new ShapeError(K, 'jobs (array)');
  }
  const lanePaused = Boolean(raw.lane_paused);
  const isFixture = Boolean(raw.is_sample_fixture);
  const jobs = withoutEmptyTwins(raw.jobs.filter(j => j && typeof j === 'object' && typeof j.job === 'string' && j.job.trim()))
    .map(rawRow => {
      const j = stripPriceFields(rawRow);
      const rev = typeof j.rev === 'string' ? j.rev.trim() : '';
      const hasProj = j.projection_exists !== false && (
        Boolean(j.revision_hash) || (rev && rev !== 'rev-0') || j.status === 'done' || j.status === 'needs_review' || j.status === 'failed'
      );
      const st = normTakeoffStatus(j.status, {
        lanePaused,
        startState: typeof j.start_state === 'string' ? j.start_state : null,
        noProjection: !hasProj,
        rowLabel: j.status_label
      });
      const fallbackNext = st.status === 'failed'
        ? 'We hit a problem — your agent has been told.'
        : st.no_projection
          ? "Received — we'll start as soon as we can."
          : '';
      const rawNext = typeof j.next_step_plain === 'string' ? j.next_step_plain.trim() : '';
      // Never show "Measuring" while no projection exists
      const safeNext = takeoffNextStep(rawNext, st.no_projection, fallbackNext);
      return {
        job: j.job.trim(),
        title: typeof j.title === 'string' && j.title.trim() ? j.title.trim() : j.job.trim(),
        created: typeof j.created === 'string' ? j.created : null,
        updated: typeof j.updated === 'string' ? j.updated : null,
        status: st.status,
        status_label: st.status_label,
        no_projection: st.no_projection,
        has_projection: !st.no_projection,
        next_step_plain: safeNext,
        rev: rev || 'rev-0',
        revision_hash: typeof j.revision_hash === 'string' ? j.revision_hash : null,
        parent_revision_hashes: Array.isArray(j.parent_revision_hashes) ? j.parent_revision_hashes : [],
        trust_summary: normTrustSummary(j.trust_summary),
        test_data: Boolean(j.test_data),
        files: normTakeoffFiles(j.files),
        file_count: finiteNum(j.file_count) ?? (Array.isArray(j.files) ? j.files.length : null),
        process_action: st.status === 'previous' ? normProcessAction(j.process_action, j.job.trim()) : null,
        phase: typeof j.phase === 'string' || typeof j.phase === 'number' ? String(j.phase) : null,
        has_model: Boolean(j.has_model)
      };
    });

  // Stable open-first partition: needs_review & failed -> processing -> queued/unknown -> done
  jobs.sort((a, b) => (TAKEOFF_PRIORITY[a.status] ?? 2) - (TAKEOFF_PRIORITY[b.status] ?? 2));

  return {
    schema_version: typeof raw.schema_version === 'string' ? raw.schema_version : 'jamdash_takeoff_index_v1',
    tenant: typeof raw.tenant === 'string' ? raw.tenant : null,
    generated_at: typeof raw.generated_at === 'string' ? raw.generated_at : null,
    lane_paused: lanePaused,
    is_sample_fixture: isFixture,
    sample_label: typeof raw.sample_label === 'string' ? raw.sample_label : (isFixture ? 'Sample data' : null),
    jobs,
    counts: {
      total: jobs.length,
      needs_review: jobs.filter(j => j.status === 'needs_review').length,
      failed: jobs.filter(j => j.status === 'failed').length,
      processing: jobs.filter(j => j.status === 'processing').length,
      queued: jobs.filter(j => j.status === 'queued').length,
      done: jobs.filter(j => j.status === 'done').length,
      previous: jobs.filter(j => j.status === 'previous').length
    }
  };
}

function takeoffArchive(raw) {
  const K = 'takeoff.archive';
  const cleanStr = v => (typeof v === 'string' && v.trim() ? v.trim() : null);
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/takeoff/archive');
  }
  const newRaw = Array.isArray(raw.new_system_takeoffs) ? raw.new_system_takeoffs : null;
  const bizRaw = Array.isArray(raw.business_jobs) ? raw.business_jobs : null;
  const cvRaw = Array.isArray(raw.canvas_takeoffs) ? raw.canvas_takeoffs : null;
  if (!newRaw || !bizRaw || !cvRaw) {
    throw new ShapeError(K, 'new_system_takeoffs, business_jobs, and canvas_takeoffs arrays');
  }
  const listNorm = takeoffList({
    schema_version: raw.schema_version || 'jamdash_takeoff_index_v1',
    tenant: raw.tenant || null,
    generated_at: raw.generated_at || null,
    lane_paused: Boolean(raw.lane_paused),
    is_sample_fixture: Boolean(raw.is_sample_fixture),
    jobs: newRaw
  });
  const metaByJob = new Map();
  for (const r of newRaw) {
    if (r && typeof r === 'object' && r.job) metaByJob.set(String(r.job), r);
  }
  const newJobs = listNorm.jobs.map(j => {
    const src = metaByJob.get(j.job) || {};
    return {
      ...j,
      viewer_url: typeof src.viewer_url === 'string' ? src.viewer_url : `/takeoff/?job=${encodeURIComponent(j.job)}`,
      linked_business_job_id: typeof src.linked_business_job_id === 'string' ? src.linked_business_job_id : null,
      source_ref: src.source_ref && typeof src.source_ref === 'object' ? src.source_ref : null,
      chain: src.chain && typeof src.chain === 'object' ? {
        plan: Boolean(src.chain.plan),
        takeoff: Boolean(src.chain.takeoff),
        verified_marks: Boolean(src.chain.verified_marks),
        engine_record: Boolean(src.chain.engine_record),
        complete: Boolean(src.chain.complete),
        verified_ready: Boolean(src.chain.verified_ready)
      } : null
    };
  });
  const businessJobs = bizRaw.filter(r => r && typeof r === 'object' && r.id).map(r => ({
    id: String(r.id),
    title: cleanStr(r.title) || cleanStr(r.project) || cleanStr(r.customer) || String(r.id),
    customer: cleanStr(r.customer),
    project: cleanStr(r.project),
    address: cleanStr(r.address),
    stage: cleanStr(r.stage),
    created_at: cleanStr(r.created_at),
    updated_at: cleanStr(r.updated_at),
    notes: cleanStr(r.notes),
    sections_count: Number.isFinite(Number(r.sections_count)) ? Number(r.sections_count) : 0,
    sections_summary: Array.isArray(r.sections_summary) ? r.sections_summary : [],
    quotes_count: Number.isFinite(Number(r.quotes_count)) ? Number(r.quotes_count) : 0,
    latest_quote: r.latest_quote && typeof r.latest_quote === 'object' ? r.latest_quote : null,
    takeoff_job_id: cleanStr(r.takeoff_job_id),
    source_kind: 'business_job',
    is_sample_fixture: Boolean(r.is_sample_fixture)
  }));
  const canvasTakeoffs = cvRaw.filter(r => r && typeof r === 'object' && r.id).map(r => {
    const filename = cleanStr(r.filename) || `${r.id}.html`;
    const safeOpen = typeof r.open_url === 'string' && r.open_url.startsWith('/pages/')
      ? r.open_url
      : `/pages/${encodeURIComponent(filename)}`;
    return {
      id: String(r.id),
      filename,
      title: cleanStr(r.title) || String(r.id),
      summary: cleanStr(r.summary),
      updated_at: cleanStr(r.updated_at),
      size_bytes: Number.isFinite(Number(r.size_bytes)) ? Number(r.size_bytes) : null,
      open_url: safeOpen,
      source_kind: 'canvas_takeoff'
    };
  });
  const counts = {
    new_system: newJobs.length,
    business_jobs: businessJobs.length,
    canvas_takeoffs: canvasTakeoffs.length,
    total: newJobs.length + businessJobs.length + canvasTakeoffs.length
  };
  return {
    schema_version: cleanStr(raw.schema_version) || 'jamdash_takeoff_archive_v1',
    tenant: cleanStr(raw.tenant),
    generated_at: cleanStr(raw.generated_at),
    lane_paused: Boolean(raw.lane_paused),
    is_sample_fixture: Boolean(raw.is_sample_fixture),
    counts,
    sources: raw.sources && typeof raw.sources === 'object' ? raw.sources : {},
    new_system_takeoffs: newJobs,
    business_jobs: businessJobs,
    canvas_takeoffs: canvasTakeoffs,
    list_counts: listNorm.counts
  };
}

function takeoffJob(raw) {
  const K = 'takeoff.get';
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ShapeError(K, 'expected object payload from /api/biz/v1/takeoff/jobs/<job>');
  }
  if (typeof raw.job !== 'string' || !raw.job.trim()) {
    throw new ShapeError(K, 'job');
  }
  const clean = stripPriceFields(raw);
  const rev = typeof clean.rev === 'string' ? clean.rev.trim() : '';
  const hasProj = clean.projection_exists !== false && (
    Boolean(clean.revision_hash) || (rev && rev !== 'rev-0') || Boolean(clean.detail) ||
    clean.status === 'done' || clean.status === 'needs_review' || clean.status === 'failed'
  );
  const st = normTakeoffStatus(clean.status, {
    lanePaused: Boolean(clean.lane_paused),
    startState: typeof clean.start_state === 'string' ? clean.start_state : null,
    noProjection: !hasProj,
    rowLabel: clean.status_label
  });
  const fallbackNext = st.status === 'failed'
    ? 'We hit a problem — your agent has been told.'
    : st.no_projection
      ? "Received — we'll start as soon as we can."
      : '';
  const rawNext = typeof clean.next_step_plain === 'string' ? clean.next_step_plain.trim() : '';
  const safeNext = takeoffNextStep(rawNext, st.no_projection, fallbackNext);

  return {
    files: normTakeoffFiles(clean.files),
    process_action: st.status === 'previous' ? normProcessAction(clean.process_action, clean.job.trim()) : null,
    schema_version: typeof clean.schema_version === 'string' ? clean.schema_version : 'jamdash_takeoff_public_v1',
    tenant: typeof clean.tenant === 'string' ? clean.tenant : null,
    is_sample_fixture: Boolean(clean.is_sample_fixture),
    sample_label: typeof clean.sample_label === 'string' ? clean.sample_label : (clean.is_sample_fixture ? 'Sample data' : null),
    job: clean.job.trim(),
    title: typeof clean.title === 'string' && clean.title.trim() ? clean.title.trim() : clean.job.trim(),
    created: typeof clean.created === 'string' ? clean.created : null,
    updated: typeof clean.updated === 'string' ? clean.updated : null,
    status: st.status,
    status_label: st.status_label,
    no_projection: st.no_projection,
    has_projection: !st.no_projection,
    next_step_plain: safeNext,
    rev: rev || 'rev-0',
    revision_hash: typeof clean.revision_hash === 'string' ? clean.revision_hash : null,
    parent_revision_hashes: Array.isArray(clean.parent_revision_hashes) ? clean.parent_revision_hashes : [],
    revisions: Array.isArray(clean.revisions) ? clean.revisions : [],
    stages: Array.isArray(clean.stages) ? clean.stages : [],
    viewer_canvas_id: typeof clean.viewer_canvas_id === 'string' && clean.viewer_canvas_id.trim()
      ? clean.viewer_canvas_id.trim() : 'takeoff-viewer',
    questions: Array.isArray(clean.questions) ? clean.questions : [],
    assumptions: Array.isArray(clean.assumptions) ? clean.assumptions : [],
    options: Array.isArray(clean.options) ? clean.options : [],
    pending_changes: Array.isArray(clean.pending_changes) ? clean.pending_changes : [],
    feedback_items: Array.isArray(clean.feedback_items) ? clean.feedback_items : [],
    trust_summary: normTrustSummary(clean.trust_summary),
    checks: Array.isArray(clean.checks) ? clean.checks : [],
    sheet_register: normSheetRegister(clean.sheet_register || (clean.checks && !Array.isArray(clean.checks) ? clean.checks.sheet_register : null)),
    detail: clean.detail && typeof clean.detail === 'object' ? clean.detail : null,
    phase: typeof clean.phase === 'string' || typeof clean.phase === 'number' ? String(clean.phase) : null,
    has_model: Boolean(clean.has_model),
    whole: clean.whole && typeof clean.whole === 'object' ? clean.whole : null,
    scope_rows: Array.isArray(clean.scope_rows) ? clean.scope_rows : (Array.isArray(clean.locations_checklist) ? clean.locations_checklist : []),
    openings: Array.isArray(clean.openings) ? clean.openings : [],
    revision_list: Array.isArray(clean.revision_list) ? clean.revision_list : [],
    test_data: Boolean(clean.test_data)
  };
}

// Sheets read / missing for the detail view: counts + sheet ids only (no paths).
function normSheetRegister(r) {
  if (!r || typeof r !== 'object') return null;
  const ids = (a) => Array.isArray(a) ? a.filter(x => typeof x === 'string' && x.trim()).map(x => x.trim()) : [];
  const num = (n) => Number.isFinite(Number(n)) ? Number(n) : null;
  return { status: typeof r.status === 'string' ? r.status : null, received: num(r.received), declared: num(r.declared), missing: ids(r.missing) };
}

export const ADAPTERS = {
  'course.state':      { fn: courseState,      provides: ['progress_pct','done','total','awaiting_client','brand_score','module_no','module_index','module_title','modules','in_flight','recent_done','wins','era2'], unbacked: [] },
  'course.next':        { fn: courseNext,       provides: ['awaiting_client','progress_pct','module_no','module_title','client_actions','recent'], unbacked: ['module_note','upcoming'] },
  'seo.snapshots':      { fn: seoSnapshots,     provides: ['latest'], unbacked: ['movers','working','keywords','gbp','ai','backlinks'] },
  'seo.history':        { fn: seoHistory,       provides: ['count','from_date','to_date','from_label','to_label','deltas','series'], unbacked: [] },
  'seo.keywords':       { fn: seoKeywords,      provides: ['keywords','total','as_of','as_of_label'], unbacked: [] },
  'seo.local':          { fn: seoLocal,         provides: ['has_data','rating','rating_source','review_count','business_records','map_queries','total_queries','star_distribution','sentiment','profile','recent_reviews'], unbacked: [] },
  'seo.backlinks':      { fn: seoBacklinks,     provides: ['has_data','domain','total_backlinks','referring_domains','domain_rank','dofollow','nofollow','as_of','as_of_label','first_seen','backlinks'], unbacked: [] },
  'seo.reports':        { fn: seoReports,       provides: ['reports'], unbacked: [] },
  'seo.audits':         { fn: seoAudits,        provides: ['has_data','count','latest_score','latest_pages','latest_errors','latest_warnings','latest_date','series'], unbacked: [] },
  'seo.competitors':    { fn: seoCompetitors,   provides: ['has_data','total','competitors'], unbacked: [] },
  'seo.alerts':         { fn: seoAlerts,        provides: ['count','unread_count','alerts'], unbacked: [] },
  'seo.tracked':        { fn: seoTracked,       provides: ['total','keywords'], unbacked: [] },
  'seo.ai':             { fn: seoAi,            provides: ['has_data','mention_count','query_count','share_pct','sentiment','top_sources','rows'], unbacked: [] },
  'seo.localGrid':      { fn: seoLocalGrid,     provides: ['enrolled','has_data','runs_count','latest_run'], unbacked: [] },
  'website.sites':      { fn: websiteSites,     provides: ['total','with_ai','with_topical_map','primary_url','sites'], unbacked: [] },
  'ask.requests':       { fn: askRequests,      provides: ['requests','more'], unbacked: [] },
  'ask.history':        { fn: askHistory,       provides: ['empty','total','capped','counts','items'], unbacked: [] },
  'leads.stats':        { fn: leadsStats,       provides: ['stats','recent'], unbacked: [] },
  'spam.caught':        { fn: spamCaught,       provides: ['forms'], unbacked: ['email','texts'] },
  'spam.folder':        { fn: spamFolder,       provides: ['total','items'], unbacked: [] },
  'spam.calls':         { fn: spamCalls,        provides: ['counts','screened','recent'], unbacked: [] },
  'leads.list':         { fn: leadsList,        provides: ['leads'], unbacked: [] },
  'leads.page':         { fn: leadsPage,        provides: ['leads','counts'], unbacked: [] },
  'crm.pipeline':       { fn: crmPipeline,      provides: ['contacts','deals','contacts_list','stages'], unbacked: ['value','value_display','stale'] },
  'jobs.list':          { fn: jobsList,         provides: ['jobs'], unbacked: [] },
  'estimates.list':     { fn: estimatesList,    provides: ['test_data','has_data','counts','open_value','accepted_value','expired_value','line_items_truncated','line_items_loaded','line_items_total','estimates_truncated','estimates_loaded','estimates_total','quotes'], unbacked: [] },
  'payments.invoices':  { fn: paymentsInvoices, provides: ['invoices'], unbacked: [] },
  'money.balances':     { fn: moneyBalances,    provides: ['unpaid','unpaid_count','overdue','overdue_count','review','invoices'], unbacked: [] },
  'payments.summary':   { fn: paymentsSummary,  provides: ['summary'], unbacked: ['recent','links'] },
  'payments.recent':    { fn: paymentsRecent,   provides: ['recent'], unbacked: [] },
  'team.roster':        { fn: teamRoster,       provides: ['roster'], unbacked: ['threads','files'] },
  'hub.summary':        { fn: hubSummary,       provides: ['sections','order','overall'], unbacked: [] },
  'business.profile':   { fn: businessProfile,  provides: ['name','initials','phone','email','address','website','gbp_url','license_no','timezone','services','service_area','zips','hours','updated'], unbacked: [] },
  'ads.config':         { fn: adsConfig,        provides: ['exists','currency','locale','timezone','gauges','stop_lines','platforms','status_sets','hub_title','platform_label','lead_outcomes','budget','owner_view'], unbacked: [] },
  'ads.board':          { fn: adsBoard,         provides: ['config_exists','empty','lists'], unbacked: [] },
  'ads.results':        { fn: adsResults,       provides: ['complete','window','newest_as_of','campaigns','daily','totals'], unbacked: [] },
  'ads.terms':          { fn: adsTerms,         provides: ['complete','rows','terms','remainder'], unbacked: [] },
  'ads.adtext':         { fn: adsAdText,        provides: ['ads'], unbacked: [] },
  'ads.share':          { fn: adsShare,         provides: ['complete','rows','daily','campaigns','overall','window'], unbacked: [] },
  'ads.segments':       { fn: adsSegments,      provides: ['complete','rows','segments'], unbacked: [] },
  'ads.keywords':       { fn: adsKeywords,      provides: ['complete','keywords'], unbacked: [] },
  'ads.adquality':      { fn: adsAdQuality,     provides: ['ads'], unbacked: [] },
  'ads.tracking':       { fn: adsTracking,      provides: ['complete','window','actions'], unbacked: [] },
  'ads.requests':       { fn: adsRecords('ads.requests'), provides: ['records','more'], unbacked: [] },
  'tools.catalog':      { fn: toolsCatalog,     provides: ['pages','categories','counts','test_data','degraded','degraded_reason'], unbacked: [] },
  'tools.pages':        { fn: toolsPages,       provides: ['pages'], unbacked: [] },
  'ads.updates':        { fn: adsRecords('ads.updates'),  provides: ['records','more'], unbacked: [] },
  'ads.tests':          { fn: adsRecords('ads.tests'),    provides: ['records','more'], unbacked: [] },
  'ads.golive':         { fn: adsRecords('ads.golive'),   provides: ['records','more'], unbacked: [] },
  'inventory.products': { fn: inventoryProducts, provides: ['products'], unbacked: [] },
  'inventory.stock':    { fn: inventoryStock,    provides: ['items','alerts','recentMoves','summary'], unbacked: [] },
  'schedule.items':     { fn: scheduleItems,     provides: ['items','counts'], unbacked: [] },
  'brand.kit':          { fn: brandKit,          provides: ['tenant','connected','empty','empty_message','completeness','checklist','summary','logos','colors','palette','docs','other','fonts','voice'], unbacked: [] },
  'brand.vision':       { fn: brandVision,       provides: ['schema','payload_schema','tenant','scope','mode','enabled','exported_at','source_doc','source_doc_sha256','watcher','counts','overview','story','present_background','questions_tensions','evidence','sources'], unbacked: [] },
  'biz.packs':          { fn: bizPacks,          provides: ['enabled','available','social_enabled'], unbacked: [] },
  'soc.posts':          { fn: socPosts,          provides: ['posts','counts','role','total','has_data','platforms','series','approval_rate_pct','scheduled_share_pct'], unbacked: [] },
  'soc.calendar':       { fn: socCalendar,       provides: ['items','postiz_connected','has_data','scheduled_count'], unbacked: [] },
  'soc.integrations':   { fn: socIntegrations,   provides: ['connected','status','accounts','has_data'], unbacked: [] },
  'soc.settings':       { fn: socSettings,       provides: ['exists','paused','publisher_mode','approval_authority','approvers_rule','undo_window_min','overview_simple'], unbacked: [] },
  'content.articles':   { fn: contentArticles,   provides: ['domain','articles','counts','completion_pct','stages','has_data'], unbacked: [] },
  'content.qc':         { fn: contentQc,         provides: ['total','complete','score_pct','has_data','items'], unbacked: [] },
  'content.calendar':   { fn: contentCalendar,   provides: ['items','has_data'], unbacked: [] },
  'finance.overview':   { fn: financeOverview,   provides: ['has_data','month','month_label','has_payments','has_expenses','has_invoices','revenue_mtd','expenses_mtd','net_mtd','net_recorded','counts','transactions'], unbacked: ['cash_balance'] },
  'finance.expenses':   { fn: financeExpenses,   provides: ['has_data','month','month_label','count','total','mtd','categories','expenses'], unbacked: [] },
  'finance.pnl':        { fn: financePnl,        provides: ['has_data','months','totals'], unbacked: ['accounting_sync'] },
  'finance.vendors':    { fn: financeVendors,    provides: ['has_data','count','suppliers_count','vendors_count','vendors'], unbacked: [] },
  'finance.tax':        { fn: financeTax,        provides: ['has_data','tax_collected','tax_collected_count','tax_paid','tax_paid_count','upcoming_count','overdue_count','filed_count','filings'], unbacked: ['auto_filing'] },
  'team.threads':       { fn: teamThreads,       provides: ['has_data','total_messages','total_threads','threads'], unbacked: ['compose'] },
  'account.staffSchedule': { fn: accountStaffSchedule, provides: ['has_data','today','summary','entries'], unbacked: ['payroll'] },
  'account.locations':  { fn: accountLocations,  provides: ['has_data','name','address','phone','gbp_url','timezone','service_area','zips','hours','updated'], unbacked: [] },
  'account.autonomy':   { fn: accountAutonomy,   provides: ['packs_enabled','social','ads','hard_stops'], unbacked: [] },
  'support.tickets':    { fn: supportTickets,    provides: ['source','as_of','capped','has_data','counts','items'], unbacked: [] },
  'team.files':         { fn: teamFiles,         provides: ['has_data','total','files'], unbacked: [] },
  'media.state':        { fn: mediaState,        provides: ['total','empty','counts','items','images','videos','audio','docs','other'], unbacked: ['songs'] },
  'spam.checklist':     { fn: spamChecklist,     provides: ['source','items'], unbacked: [] },
  'takeoff.list':       { fn: takeoffList,       provides: ['schema_version','tenant','generated_at','lane_paused','is_sample_fixture','sample_label','jobs','counts'], unbacked: [] },
  'takeoff.archive':    { fn: takeoffArchive,    provides: ['schema_version','tenant','generated_at','lane_paused','is_sample_fixture','counts','sources','new_system_takeoffs','business_jobs','canvas_takeoffs','list_counts'], unbacked: [] },
  'takeoff.get':        { fn: takeoffJob,        provides: ['schema_version','tenant','is_sample_fixture','job','title','status','status_label','no_projection','has_projection','next_step_plain','rev','revision_hash','revisions','stages','viewer_canvas_id','questions','assumptions','options','pending_changes','feedback_items','trust_summary','checks','sheet_register','files','detail','test_data'], unbacked: [] }
};

/** normalize(key, raw|raws, ctx) -> view model. Throws ShapeError / Error('no adapter'). */
export function normalize(key, raw, ctx = {}) {
  const a = ADAPTERS[key];
  if (!a) throw new Error(`no adapter for ${key}`);
  return a.fn(raw, ctx);
}

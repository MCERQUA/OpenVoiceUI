/* ==========================================================================
   CONTENT — Overview, Calendar, Approvals, Social, Articles, Media (Wave-1 PR4).
   Live mode uses ONLY verified tenant-scoped endpoints:
     - /social-api/api/websites/available + /social-api/api/website-content/:domainFolder/*
     - /api/biz/v1/brand-kit (Clerk same-origin)
     - /api/biz/v1/packs -> ONLY when pack:social is ON: /api/biz/v1/soc/*
   STRICT RULES:
     - ZERO /api/biz/v1/soc/* calls when pack:social is OFF
     - ZERO :6350 /social-api/api/social/* calls ever
     - ZERO fixtures in live mode; absent/unbacked sources render honest grey "not connected"
   ========================================================================== */

import {
  pageHead, tiles, block, table, rows, pill, filterbar, note, empty,
  approval, calendar as calGrid, mediaCard, notConnected, esc, grid, icon, liveBody,
  safeGauge, safeDonut, safeHbar, notConnectedChart
} from '../ui.js';
import { cleanMediaTitle, prioritizeMediaAssets, when as whenLabel } from '../adapters.js';
import { rememberPosts, wirePostPopup } from '../post-popup.js';

const SUB_TABS = [
  { id: 'feed',      label: 'Feed',      href: '#/content' },
  { id: 'overview',  label: 'Overview',  href: '#/content/overview' },
  { id: 'articles',  label: 'Articles',  href: '#/content/articles' },
  { id: 'media',     label: 'Media',     href: '#/content/media' },
  { id: 'calendar',  label: 'Calendar',  href: '#/content/calendar' },
  { id: 'approvals', label: 'Approvals', href: '#/content/approvals' },
  { id: 'social',    label: 'Social',    href: '#/content/social' }
];

function subTabBar(activeId) {
  return `<nav class="social-tabs" aria-label="Content sections">${
    SUB_TABS.map(t => `<a class="social-tabs__link${t.id === activeId ? ' is-active' : ''}" href="${t.href}">${esc(t.label)}</a>`).join('')
  }</nav>`;
}

async function resolvePrimaryFolder(api) {
  const sitesRes = await api.get('website.sites');
  if (!sitesRes.ok || !sitesRes.data || !Array.isArray(sitesRes.data.sites) || !sitesRes.data.sites.length) {
    return { folder: null, sites: [] };
  }
  const sites = sitesRes.data.sites;
  const preferred = sites.find(s => s.has_topical_map || s.has_ai) || sites[0];
  return { folder: preferred.folder || null, sites };
}

async function checkSocialPackEnabled(api) {
  const packsRes = await api.get('biz.packs');
  const enabled = Boolean(packsRes.ok && packsRes.data && packsRes.data.social_enabled === true);
  return { enabled, packsRes };
}

function isSafeUploadUrl(url) {
  if (typeof url !== 'string') return false;
  const u = url.trim();
  return u.startsWith('/uploads/') || u.startsWith('/api/biz/v1/');
}

function isImageFile(item) {
  const kind = String(item?.kind || '').toLowerCase();
  const ext = String(item?.ext || '').toLowerCase();
  const mime = String(item?.mime || item?.content_type || '').toLowerCase();
  const candidates = [item?.filename, item?.url, item?.path, item?.name]
    .filter(v => typeof v === 'string' && v.trim())
    .map(v => v.toLowerCase());
  return kind === 'image'
    || mime.startsWith('image/')
    || /^\.(png|jpe?g|webp|gif|svg|avif)$/.test(ext)
    || candidates.some(c => /\.(png|jpe?g|webp|gif|svg|avif)(\?|$)/.test(c));
}

function isVideoFile(item) {
  const kind = String(item?.kind || '').toLowerCase();
  const ext = String(item?.ext || '').toLowerCase();
  const mime = String(item?.mime || item?.content_type || '').toLowerCase();
  const candidates = [item?.filename, item?.url, item?.path, item?.name]
    .filter(v => typeof v === 'string' && v.trim())
    .map(v => v.toLowerCase());
  return kind === 'video'
    || mime.startsWith('video/')
    || /^\.(mp4|mov|webm|m4v|avi|mkv)$/.test(ext)
    || candidates.some(c => /\.(mp4|mov|webm|m4v|avi|mkv)(\?|$)/.test(c));
}

function mediaAssetCard(item, category) {
  const name = cleanMediaTitle(item, category);
  const rawUrl = item.url || item.web_path || item.path || '';
  const safeUrl = isSafeUploadUrl(rawUrl) ? rawUrl : null;
  const isImg = safeUrl && isImageFile(item);
  const isVid = isVideoFile(item);
  const metaParts = [category];
  if (item.size_label) metaParts.push(item.size_label);
  else if (typeof item.size === 'number' && Number.isFinite(item.size) && item.size > 0) {
    metaParts.push(item.size >= 1048576 ? `${(item.size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(item.size / 1024))} KB`);
  }
  return `<div class="card mediacard lift" data-media-cat="${esc(category.toLowerCase())}">
    <div class="mediacard__thumb">
      ${isImg
        ? `<img src="${esc(safeUrl)}" alt="${esc(name)}" loading="lazy" class="mediacard__img">`
        : icon(category === 'Documents' ? 'description' : category === 'Logos' ? 'palette' : isVid ? 'videocam' : 'perm_media')}
    </div>
    <div class="mediacard__body">
      <div class="mediacard__name" title="${esc(name)}">${esc(name)}</div>
      <div class="mediacard__meta">${esc(metaParts.join(' · '))}</div>
      ${safeUrl ? `<a class="mediacard__dl" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${icon('download')}Open</a>` : ''}
    </div>
  </div>`;
}

function stagePill(bucket, label) {
  const kind = bucket === 'completed' ? 'ok' : bucket === 'research' ? 'blue' : 'warn';
  return pill(label || 'Draft', kind);
}


/* ============================== FEED ==============================
   The Content front page: ONE feed of what has been made for this business, newest first — videos and photos from
   its uploads, social posts (with their picture), and website articles — each with a thumbnail. Tap a thumbnail and
   it opens large in a pop-up (lightbox.js). Live mode reads only the same tenant-scoped sources the other Content
   tabs read; a source that cannot be read leaves its items out and says so, it never invents any. */
const FEED_KINDS = [
  { val: 'all', label: 'Everything', icon: 'dynamic_feed' },
  { val: 'video', label: 'Videos', icon: 'videocam' },
  { val: 'photo', label: 'Photos', icon: 'image' },
  { val: 'post', label: 'Posts', icon: 'share' },
  { val: 'article', label: 'Articles', icon: 'article' }
];
const NOT_FEED_NAME = /(^|[\\/_-])(logo|favicon|icon|brand[-_ ]?kit)/i;
const msOf = iso => { const t = Date.parse(iso || ''); return Number.isFinite(t) ? t : 0; };

function feedCard(it) {
  const kindLabel = { video: 'Video', photo: 'Photo', post: 'Social post', article: 'Article' }[it.kind];
  const meta = [it.sub, it.when].filter(Boolean).join(' · ');
  const body = `<div class="feedcard__body">
      <div class="feedcard__title">${esc(it.title)}</div>
      <div class="feedcard__meta">${pill(kindLabel, it.kind === 'article' ? 'neutral' : 'blue')}${meta ? `<span>${esc(meta)}</span>` : ''}</div>
    </div>`;
  let thumb;
  if (it.src && (it.kind === 'video' || it.kind === 'photo' || it.kind === 'post')) {
    const isVid = it.mediaKind === 'video';
    thumb = `<button type="button" class="feedcard__thumb" data-lightbox data-lb-src="${esc(it.src)}" data-lb-kind="${isVid ? 'video' : 'image'}"
        data-lb-title="${esc(it.title)}" data-lb-text="${esc(it.text || '')}" aria-label="${esc((isVid ? 'Play ' : 'See ') + it.title + ' large')}">
      ${isVid ? `<video src="${esc(it.src)}#t=0.1" preload="metadata" muted playsinline tabindex="-1"></video><span class="feedcard__play">${icon('play_arrow')}</span>`
              : `<img src="${esc(it.src)}" alt="" loading="lazy" decoding="async">`}
    </button>`;
  } else if (it.kind === 'post') {
    thumb = `<button type="button" class="feedcard__thumb feedcard__thumb--icon" data-post-open="${esc(it.id)}" aria-label="${esc('Open post: ' + it.title)}">${icon('share')}</button>`;
  } else {
    thumb = `<a class="feedcard__thumb feedcard__thumb--icon" href="#/content/articles" aria-label="${esc('Open articles')}">${icon('article')}</a>`;
  }
  return `<article class="feedcard" data-feed-kind="${esc(it.kind)}">${thumb}${body}</article>`;
}

export function buildFeedItems({ media, posts, articles, now = new Date() }) {
  const out = [];
  for (const m of (media || [])) {
    if (m.kind !== 'image' && m.kind !== 'video') continue;
    if (!isSafeUploadUrl(m.url) || NOT_FEED_NAME.test(m.name || '') || NOT_FEED_NAME.test(m.rel_path || '')) continue;
    out.push({ kind: m.kind === 'video' ? 'video' : 'photo', mediaKind: m.kind, src: m.url, title: cleanMediaTitle(m, 'Media'),
      sub: m.size_label || '', when: m.modified_at ? whenLabel(m.modified_at, now) : '', ts: msOf(m.modified_at) });
  }
  for (const p of (posts || [])) {
    const first = (p.media || []).find(x => isSafeUploadUrl(x.src));
    out.push({ kind: 'post', id: p.id, mediaKind: first ? first.kind : null, src: first ? first.src : null, title: p.title,
      text: p.caption || '', sub: p.stage_label || '', when: p.when_label && p.when_label !== '—' ? p.when_label : '',
      ts: msOf(p.published_at || p.updated_at || p.scheduled_at) });
  }
  for (const a of (articles || [])) {
    out.push({ kind: 'article', title: a.title, sub: a.stage_label || '', when: a.updated_label && a.updated_label !== '—' ? a.updated_label : '', ts: msOf(a.updated_at) });
  }
  return out.sort((x, y) => y.ts - x.ts);
}

let feedWired = false;
function wireFeedFilter(doc = globalThis.document) {
  if (feedWired || !doc) return;
  feedWired = true;
  doc.addEventListener('click', e => {
    const b = e.target.closest ? e.target.closest('[data-feed-filter]') : null;
    if (!b) return;
    const val = b.getAttribute('data-feed-filter');
    const root = b.closest('[data-content-feed]');
    if (!root) return;
    for (const c of root.querySelectorAll('[data-feed-filter]')) {
      const on = c === b;
      c.classList.toggle('is-active', on);
      c.setAttribute('aria-pressed', String(on));
    }
    let shown = 0;
    for (const card of root.querySelectorAll('.feedcard')) {
      const show = val === 'all' || card.getAttribute('data-feed-kind') === val;
      card.hidden = !show;
      if (show) shown++;
    }
    const none = root.querySelector('[data-feed-none]');
    if (none) none.hidden = shown > 0;
  });
}

export async function feed({ api }) {
  const head = pageHead({ eyebrow: 'Content', title: 'Everything we make for you',
    sub: 'Your videos, photos, posts and articles, newest first. Tap a picture to see it large.',
    actions: [{ label: 'Add something', kind: 'primary', icon: 'add', create: 'content' },
              { label: 'Ask for something', icon: 'auto_awesome', href: '#/ask' }] });
  if (!api.isLive) {
    const med = await api.get('media.state');
    return `${head}${subTabBar('feed')}${block({ body: empty({ icon: 'dynamic_feed', title: 'Your feed appears on your own business hub',
      note: med.ok ? 'This is the demo. On a real business the videos, photos, posts and articles made for it show here.' : 'This is the demo.' }) })}`;
  }
  const [{ folder }, packGate, mediaRes] = await Promise.all([
    resolvePrimaryFolder(api), checkSocialPackEnabled(api), api.get('media.state')
  ]);
  const [articlesRes, postsRes] = await Promise.all([
    folder ? api.getWebsiteArticles(folder) : Promise.resolve({ ok: false }),
    packGate.enabled ? api.get('soc.posts') : Promise.resolve({ ok: false })
  ]);
  const posts = postsRes.ok && postsRes.data ? postsRes.data.posts || [] : [];
  if (posts.length) { rememberPosts(posts); wirePostPopup(); }
  const items = buildFeedItems({
    media: mediaRes.ok && mediaRes.data ? mediaRes.data.items : [],
    posts,
    articles: articlesRes.ok && articlesRes.data ? (articlesRes.data.articles || []).slice(0, 8) : []
  }).slice(0, 60);
  wireFeedFilter();
  if (!mediaRes.ok && !items.length) {
    return `${head}${subTabBar('feed')}${block({ body: liveBody(mediaRes, () => '', { what: 'your content feed', icon: 'dynamic_feed' }) })}`;
  }
  if (!items.length) {
    return `${head}${subTabBar('feed')}${block({ body: empty({ icon: 'dynamic_feed', title: 'Nothing in your feed yet',
      note: 'Videos, photos, posts and articles made for your business show up here as they are made. You can add a photo or video yourself with Add something.' }) })}`;
  }
  const count = k => items.filter(i => k === 'all' || i.kind === k).length;
  const chips = FEED_KINDS.filter(k => k.val === 'all' || count(k.val) > 0);
  const gaps = [];
  if (!mediaRes.ok) gaps.push('your uploaded videos and photos');
  if (packGate.enabled && !postsRes.ok) gaps.push('your social posts');
  return `${head}${subTabBar('feed')}
    <div data-content-feed="live">
      ${gaps.length ? note(`Can’t show ${gaps.join(' or ')} right now. Everything else is here.`, 'warn') : ''}
      <div class="filterbar" role="group" aria-label="Show">${chips.map((k, i) =>
        `<button type="button" class="chip${i === 0 ? ' is-active' : ''}" data-feed-filter="${esc(k.val)}" aria-pressed="${i === 0}">${icon(k.icon)}${esc(k.label)}<span class="chip__count">${count(k.val)}</span></button>`).join('')}</div>
      <div class="feedgrid">${items.map(feedCard).join('')}</div>
      <div data-feed-none hidden>${empty({ icon: 'dynamic_feed', title: 'Nothing of that kind yet' })}</div>
    </div>`;
}

/* ============================== OVERVIEW ============================== */
export async function overview({ api }) {
  if (!api.isLive) {
    const [soc, med] = await Promise.all([api.get('social.pending'), api.get('media.state')]);
    const s = soc.data || {}, m = med.data || {};
    return `
    ${pageHead({ eyebrow: 'Content', title: 'Everything we make for you',
      sub: 'Posts, articles, videos and images — what is coming, what needs your nod, and everything ever made.',
      actions: [
        { label: 'Ask for something', kind: 'primary', icon: 'auto_awesome', href: '#/ask' },
        { label: 'Calendar', icon: 'calendar_month', href: '#/content/calendar' }] })}
    ${subTabBar('overview')}
    ${tiles([
      api.metric({ value: s.pending, display: String(s.pending ?? ''), state: 'warn',
        icon: 'rate_review', label: 'Waiting for your nod',
        link: { href: '#/content/approvals', label: 'Review' } }),
      api.metric({ value: s.scheduled, display: String(s.scheduled ?? ''), state: 'ok',
        icon: 'schedule_send', label: 'Scheduled to go out' }),
      api.metric({ value: s.published, display: String(s.published ?? ''), state: 'ok',
        icon: 'send', label: 'Published this quarter' }),
      api.metric({ value: m.total, display: String(m.total ?? ''), state: 'ok',
        icon: 'perm_media', label: 'Videos, images & audio',
        link: { href: '#/content/media', label: 'Library' } })
    ])}
    ${grid(`
      ${block({ title: 'Needs you first', icon: 'pan_tool_alt', flush: true,
        action: { label: 'All', href: '#/content/approvals' },
        body: (s.queue || []).slice(0, 2).map(approval).join('') })}
      ${block({ title: 'Going out next', icon: 'upcoming', flush: true,
        action: { label: 'Calendar', href: '#/content/calendar' },
        body: rows((s.upcoming || []).map(u => ({
          icon: u.icon, title: u.title, meta: u.meta,
          side: pill(u.status, u.status === 'Scheduled' ? 'ok' : 'neutral') }))) })}
    `)}`;
  }

  // Live mode: strict tenant-scoped reads, pack:social gate checked FIRST
  const [{ folder }, brandRes, packGate] = await Promise.all([
    resolvePrimaryFolder(api),
    api.get('brand.kit'),
    checkSocialPackEnabled(api)
  ]);

  const [articlesRes, qcRes, socPostsRes] = await Promise.all([
    folder ? api.getWebsiteArticles(folder) : Promise.resolve({ ok: false, kind: 'not_connected' }),
    folder ? api.getWebsiteQc(folder) : Promise.resolve({ ok: false, kind: 'not_connected' }),
    packGate.enabled ? api.get('soc.posts') : Promise.resolve({ ok: false, kind: 'pack_off' })
  ]);

  const artOk = Boolean(articlesRes.ok && articlesRes.data);
  const art = artOk ? articlesRes.data : null;
  const qcOk = Boolean(qcRes.ok && qcRes.data);
  const qcPct = qcOk && qcRes.data.score_pct !== null ? qcRes.data.score_pct : (artOk ? art.completion_pct : null);

  const brandOk = Boolean(brandRes.ok && brandRes.data && brandRes.data.connected !== false);
  const brand = brandOk ? brandRes.data : null;
  const totalMedia = brand ? (brand.logos.length + brand.docs.length + brand.other.length) : null;

  const socOk = Boolean(packGate.enabled && socPostsRes.ok && socPostsRes.data);
  const soc = socOk ? socPostsRes.data : null;

  const kpiTiles = tiles([
    artOk
      ? api.metric({
          value: art.counts.total, display: String(art.counts.total),
          state: art.counts.total > 0 ? 'ok' : 'warn',
          icon: 'article', label: 'Website articles',
          note: `${art.counts.completed} completed · ${art.counts.draft} draft`,
          link: { href: '#/content/articles', label: 'Articles' }
        })
      : api.unknownMetric('Website articles', { note: folder ? 'No articles recorded yet' : 'No website on file yet' }, { icon: 'article' }),
    brandOk
      ? api.metric({
          value: totalMedia, display: String(totalMedia),
          state: totalMedia > 0 ? 'ok' : 'warn',
          icon: 'perm_media', label: 'Brand & media assets',
          note: `${brand.logos.length} logos · ${brand.docs.length} docs · ${brand.other.length} files`,
          link: { href: '#/content/media', label: 'Library' }
        })
      : api.unknownMetric('Brand & media assets', brandRes, { icon: 'perm_media' }),
    socOk
      ? (() => {
          const awaitingCount = soc.counts.awaiting_approval ?? ((soc.counts.needs_me || 0) + (soc.counts.waiting || 0));
          return api.metric({
            value: awaitingCount, display: String(awaitingCount),
            state: awaitingCount > 0 ? 'warn' : 'ok',
            icon: 'rate_review', label: 'Waiting for approval',
            link: { href: '#/content/approvals', label: 'Review' }
          });
        })()
      : api.unknownMetric('Waiting for approval', { note: 'No posts waiting for approval yet' }, { icon: 'rate_review' }),
    socOk
      ? api.metric({
          value: soc.counts.scheduled, display: String(soc.counts.scheduled),
          state: 'ok', icon: 'schedule_send', label: 'Scheduled social posts',
          link: { href: '#/content/calendar', label: 'Calendar' }
        })
      : api.unknownMetric('Scheduled social posts', { note: 'No scheduled posts yet' }, { icon: 'schedule_send' })
  ]);

  const qcGauge = safeGauge({
    connected: (qcOk || artOk) && qcPct !== null,
    label: 'Article QC readiness',
    value: qcPct,
    display: qcPct !== null ? `${qcPct}%` : null,
    max: 100,
    stopLine: 75,
    stopDisplay: '75%',
    direction: 'above',
    note: (qcOk || artOk) && qcPct !== null ? 'Share of website articles completed & passing QC' : 'No article QC scores recorded yet'
  });

  const approvalGauge = safeGauge({
    connected: socOk && soc.approval_rate_pct !== null,
    label: 'Social approval readiness',
    value: soc ? soc.approval_rate_pct : null,
    display: soc && soc.approval_rate_pct !== null ? `${soc.approval_rate_pct}%` : null,
    max: 100,
    stopLine: 70,
    stopDisplay: '70%',
    direction: 'above',
    note: !packGate.enabled
      ? 'No social posts recorded yet'
      : (socOk ? 'Share of social posts approved, scheduled, or published' : 'No social posts recorded yet')
  });

  const outputRows = [];
  if (artOk && art.counts.total > 0) outputRows.push({ label: 'Articles', value: art.counts.total, display: String(art.counts.total) });
  if (brandOk && brand.logos.length > 0) outputRows.push({ label: 'Logos', value: brand.logos.length, display: String(brand.logos.length) });
  if (brandOk && brand.other.length > 0) outputRows.push({ label: 'Media files', value: brand.other.length, display: String(brand.other.length) });
  if (brandOk && brand.docs.length > 0) outputRows.push({ label: 'Documents', value: brand.docs.length, display: String(brand.docs.length) });
  if (socOk && soc.counts.all > 0) outputRows.push({ label: 'Social posts', value: soc.counts.all, display: String(soc.counts.all) });

  const pipelineHbar = safeHbar({
    connected: outputRows.length > 0,
    label: 'Content output & pipeline',
    rows: outputRows,
    note: 'No content assets or articles indexed yet'
  });

  const recentArticlesBlock = !artOk || !art.articles.length
    ? block({
        title: 'Recent articles', icon: 'article',
        action: { label: 'All articles', href: '#/content/articles' },
        body: notConnectedChart({ label: 'Website articles', note: folder ? 'No articles found for this site yet' : 'No website on file yet', icon: 'article' })
      })
    : block({
        title: 'Recent articles', icon: 'article', flush: true,
        action: { label: 'All articles', href: '#/content/articles' },
        body: rows(art.articles.slice(0, 5).map(a => ({
          icon: 'article',
          title: a.title,
          meta: `${a.category}${a.word_count ? ` · ${a.word_count.toLocaleString()} words` : ''} · ${a.updated_label}`,
          side: stagePill(a.bucket, a.stage_label)
        })))
      });

  const recentAssets = brandOk ? [
    ...prioritizeMediaAssets(brand.logos).map(x => ({ ...x, _cat: 'Logos' })),
    ...prioritizeMediaAssets(brand.other).map(x => ({ ...x, _cat: 'Media' })),
    ...prioritizeMediaAssets(brand.docs).map(x => ({ ...x, _cat: 'Documents' }))
  ].slice(0, 5) : [];

  const recentMediaBlock = !brandOk || !recentAssets.length
    ? block({
        title: 'Brand & media library', icon: 'perm_media',
        action: { label: 'Open library', href: '#/content/media' },
        body: notConnectedChart({ label: 'Media assets', note: 'No uploaded logos, images, or docs on file yet', icon: 'perm_media' })
      })
    : block({
        title: 'Brand & media library', icon: 'perm_media', flush: true,
        action: { label: 'Open library', href: '#/content/media' },
        body: rows(recentAssets.map(a => {
          const rawUrl = a.url || a.web_path || '';
          const safeUrl = isSafeUploadUrl(rawUrl) ? rawUrl : null;
          const isImg = Boolean(safeUrl && isImageFile(a));
          const isVid = isVideoFile(a);
          const kindLabel = a._cat === 'Logos' ? 'Logo'
            : a._cat === 'Documents' ? (a.kind || 'Document')
            : isVid ? 'Video' : (isImg ? 'Photo' : 'Media');
          const metaParts = [kindLabel];
          if (a.size_label) metaParts.push(a.size_label);
          return {
            thumb: isImg ? safeUrl : null,
            icon: a._cat === 'Logos' ? 'palette'
              : a._cat === 'Documents' ? (a.icon || 'description')
              : isVid ? 'videocam' : 'image',
            title: cleanMediaTitle(a, a._cat),
            meta: metaParts.join(' · '),
            side: pill(a._cat, 'blue')
          };
        }))
      });

  return `
    ${pageHead({
      eyebrow: 'Content',
      title: 'Everything we make for you',
      sub: 'Articles, brand media, and scheduled content — live from your workspace.',
      actions: [
        { label: 'Add something', kind: 'primary', icon: 'add', create: 'content' },
        { label: 'Ask for something', icon: 'auto_awesome', href: '#/ask' },
        { label: 'Calendar', icon: 'calendar_month', href: '#/content/calendar' }
      ]
    })}
    ${subTabBar('overview')}
    ${kpiTiles}
    <div class="content-kpi-grid">
      <div class="card social-gauge-card">${qcGauge}</div>
      <div class="card social-gauge-card">${approvalGauge}</div>
      ${block({ title: 'Content output', icon: 'bar_chart', body: pipelineHbar })}
    </div>
    ${grid(`${recentArticlesBlock}${recentMediaBlock}`)}`;
}

/* ============================== ARTICLES ============================== */
export async function articles({ api }) {
  if (!api.isLive) {
    const res = await api.get('articles.index');
    if (!res.ok || !res.data?.articles?.length) {
      return `${pageHead({ eyebrow: 'Content', title: 'Articles',
        sub: 'Long-form pieces written for your site.' })}
        ${subTabBar('articles')}
        ${block({ body: empty({ icon: 'article', title: 'No articles indexed yet',
          note: 'Published articles for your website will appear here.' }) })}`;
    }
    return `
    ${pageHead({ eyebrow: 'Content', title: 'Articles',
      sub: 'Long-form pieces written for your site, and how they are performing.' })}
    ${subTabBar('articles')}
    ${block({ flush: true, body: table({
      cols: [
        { label: 'Title', key: 'title', strong: true },
        { label: 'Topic', key: 'topic', mute: true },
        { label: 'Published', key: 'when', mute: true },
        { label: 'Words', key: 'words', num: true },
        { label: 'Visits', key: 'visits', num: true }
      ], rows: res.data.articles
    }) })}`;
  }

  const { folder } = await resolvePrimaryFolder(api);
  if (!folder) {
    return `
      ${pageHead({ eyebrow: 'Content', title: 'Articles', sub: 'Long-form pieces written for your website.' })}
      ${subTabBar('articles')}
      ${block({ body: notConnectedChart({ label: 'Website articles', note: 'No website is on file for this business yet', icon: 'article' }) })}`;
  }

  const [artRes, qcRes] = await Promise.all([
    api.getWebsiteArticles(folder),
    api.getWebsiteQc(folder)
  ]);

  if (!artRes.ok || !artRes.data || !artRes.data.articles.length) {
    return `
      ${pageHead({ eyebrow: 'Content', title: 'Articles', sub: `Long-form pieces written for ${folder}.` })}
      ${subTabBar('articles')}
      ${block({ body: notConnectedChart({
        label: 'Website articles',
        note: artRes.ok ? `No articles have been created for ${folder} yet` : 'Nothing is lost — try again in a minute.',
        icon: 'article'
      }) })}`;
  }

  const d = artRes.data;
  const qcPct = qcRes.ok && qcRes.data && qcRes.data.score_pct !== null ? qcRes.data.score_pct : d.completion_pct;

  const qcGauge = safeGauge({
    connected: qcPct !== null,
    label: 'Article QC completion',
    value: qcPct,
    display: qcPct !== null ? `${qcPct}%` : null,
    max: 100,
    stopLine: 75,
    stopDisplay: '75%',
    direction: 'above',
    note: `${d.counts.completed} of ${d.counts.total} articles completed`
  });

  const stageHbar = safeHbar({
    connected: d.stages.length > 0,
    label: 'Pipeline stages',
    rows: d.stages.map(s => ({ label: s.label, value: s.count, display: String(s.count) })),
    note: 'No article pipeline stages recorded yet'
  });

  const rowsHtml = d.articles.map(a => `
    <tr data-article-bucket="${esc(a.bucket)}" data-article-title="${esc(a.title.toLowerCase())}" data-article-cat="${esc(a.category.toLowerCase())}">
      <td class="cell-strong">
        <button type="button" class="article-link" data-article-preview data-folder="${esc(folder)}" data-slug="${esc(a.slug)}">${esc(a.title)}</button>
      </td>
      <td class="cell-mute">${esc(a.category)}</td>
      <td>${stagePill(a.bucket, a.stage_label)}</td>
      <td class="num">${a.word_count !== null ? esc(a.word_count.toLocaleString()) : '—'}</td>
      <td class="cell-mute">${esc(a.updated_label)}</td>
    </tr>`).join('');

  return `
    ${pageHead({
      eyebrow: 'Content',
      title: 'Articles',
      sub: `Long-form content for ${folder}. Click any article to preview its draft or live text.`
    })}
    ${subTabBar('articles')}
    <div class="social-charts-grid">
      <div class="card social-gauge-card">${qcGauge}</div>
      ${block({ title: 'Article pipeline', icon: 'bar_chart', body: stageHbar })}
    </div>
    <div class="content-toolbar">
      ${filterbar([
        { label: 'All', val: 'all', count: d.counts.total },
        { label: 'Completed', val: 'completed', count: d.counts.completed },
        { label: 'Draft', val: 'draft', count: d.counts.draft },
        { label: 'Research', val: 'research', count: d.counts.research }
      ], 0, { group: 'articles' })}
      <div class="content-search">
        ${icon('search')}
        <input type="search" data-articles-search placeholder="Filter articles…" aria-label="Filter articles" autocomplete="off">
      </div>
    </div>
    ${block({
      flush: true,
      body: `<div class="tablewrap"><table id="articlesTable">
        <thead><tr><th>Title</th><th>Topic</th><th>Stage</th><th class="num">Words</th><th>Updated</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table></div>`
    })}
    <div class="article-drawer" id="articleDrawer" hidden role="region" aria-label="Article preview"></div>`;
}

/* ============================== MEDIA ============================== */
export async function media({ api }) {
  if (!api.isLive) {
    const res = await api.get('media.state');
    const d = res.data || {};
    return `
    ${pageHead({ eyebrow: 'Content', title: 'Media library',
      sub: 'Every video, image, song and voiceover we have made for you — all in one place, all yours to download.',
      actions: [{ label: 'Ask for something new', kind: 'primary', icon: 'auto_awesome', href: '#/ask' }] })}
    ${subTabBar('media')}
    ${filterbar([
      { label: 'Everything', count: d.total }, { label: 'Video', count: d.videos?.length, icon: 'movie' },
      { label: 'Images', count: d.images?.length, icon: 'image' },
      { label: 'Audio', count: d.audio?.length, icon: 'graphic_eq' },
      { label: 'Songs', count: d.songs?.length, icon: 'music_note' }])}
    ${liveBody(res, () => `
    ${block({ title: 'Recent', icon: 'perm_media', body:
      `<div class="media">${(d.videos || []).map(mediaCard).join('')}</div>` })}
    ${block({ title: 'Images', icon: 'image', body:
      `<div class="media">${(d.images || []).map(mediaCard).join('')}</div>` })}`,
      { what: 'your media library', icon: 'perm_media' })}`;
  }

  const [uploadsRes, brandRes] = await Promise.all([
    api.get('media.state'),
    api.get('brand.kit')
  ]);
  const uploadsOk = Boolean(uploadsRes && uploadsRes.ok && uploadsRes.data && Array.isArray(uploadsRes.data.items));
  const brandOk = Boolean(brandRes && brandRes.ok && brandRes.data && brandRes.data.connected !== false);

  if (uploadsOk) {
    const u = uploadsRes.data;
    const images = u.images || [];
    const videos = u.videos || [];
    const audio = u.audio || [];
    const docs = u.docs || [];
    const other = u.other || [];
    const visualCards = [
      ...images.map(x => mediaAssetCard(x, 'Images')),
      ...videos.map(x => mediaAssetCard(x, 'Video')),
      ...docs.map(x => mediaAssetCard(x, 'Documents')),
      ...other.map(x => mediaAssetCard(x, 'Files'))
    ];
    const libraryBody = !visualCards.length
      ? notConnectedChart({
          label: 'Uploaded brand & media files',
          note: 'No images, videos, or documents uploaded yet',
          icon: 'perm_media'
        })
      : `<div class="media" id="mediaGrid">${visualCards.join('')}</div>`;

    const audioBody = audio.length
      ? rows(audio.map(a => ({
          icon: 'graphic_eq',
          title: a.name,
          meta: [a.meta, a.when && a.when !== '—' ? a.when : null].filter(Boolean).join(' · '),
          side: a.url
            ? `<a class="btn btn--small" href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">${icon('download')}Open</a>`
            : pill('Audio', 'info')
        })))
      : notConnectedChart({ label: 'Audio & songs library', note: 'No audio tracks uploaded yet', icon: 'graphic_eq' });

    return `
      ${pageHead({
        eyebrow: 'Content',
        title: 'Media library',
        sub: 'Images, videos, audio tracks, and documents uploaded for your business — ready to view or download.',
        actions: [{ label: 'Ask for something new', kind: 'primary', icon: 'auto_awesome', href: '#/ask' }]
      })}
      ${subTabBar('media')}
      <div data-content-media="live">
        ${filterbar([
          { label: 'Everything', val: 'all', count: u.total },
          { label: 'Images', val: 'images', count: images.length, icon: 'image' },
          { label: 'Video', val: 'video', count: videos.length, icon: 'movie' },
          { label: 'Audio', val: 'audio', count: audio.length, icon: 'graphic_eq' },
          { label: 'Documents', val: 'documents', count: docs.length, icon: 'description' }
        ], 0, { group: 'media' })}
        ${block({ title: 'Uploaded media', icon: 'perm_media', body: libraryBody })}
        ${block({ title: 'Audio & songs', icon: 'graphic_eq', flush: audio.length > 0, body: audioBody })}
      </div>`;
  }

  // Fallback to brand.kit when /api/biz/v1/media/uploads is 404/absent (or surface error honestly)
  const d = brandOk ? brandRes.data : null;
  const logos = d ? d.logos : [];
  const other = d ? d.other : [];
  const docs = d ? d.docs : [];
  const total = logos.length + other.length + docs.length;

  const cards = [
    ...logos.map(x => mediaAssetCard(x, 'Logos')),
    ...other.map(x => mediaAssetCard(x, 'Files')),
    ...docs.map(x => mediaAssetCard(x, 'Documents'))
  ];

  const isHardError = !brandOk && uploadsRes && !uploadsRes.ok && uploadsRes.status && uploadsRes.status !== 404;
  const libraryBody = isHardError
    ? liveBody(uploadsRes, () => '', { what: 'your media library', icon: 'perm_media' })
    : (!brandOk || !cards.length
        ? notConnectedChart({
            label: 'Uploaded brand & media files',
            note: !brandOk ? 'Could not read your brand media library right now' : 'No logos, images, or documents uploaded yet',
            icon: 'perm_media'
          })
        : `<div class="media" id="mediaGrid">${cards.join('')}</div>`);

  return `
    ${pageHead({
      eyebrow: 'Content',
      title: 'Media library',
      sub: 'Logos, images, and documents uploaded for your business — ready to view or download.',
      actions: [{ label: 'Ask for something new', kind: 'primary', icon: 'auto_awesome', href: '#/ask' }]
    })}
    ${subTabBar('media')}
    <div data-content-media="live">
      ${filterbar([
        { label: 'Everything', val: 'all', count: brandOk ? total : undefined },
        { label: 'Logos', val: 'logos', count: brandOk ? logos.length : undefined, icon: 'palette' },
        { label: 'Images & files', val: 'files', count: brandOk ? other.length : undefined, icon: 'image' },
        { label: 'Documents', val: 'documents', count: brandOk ? docs.length : undefined, icon: 'description' }
      ], 0, { group: 'media' })}
      ${block({ title: 'Brand & uploaded media', icon: 'perm_media', body: libraryBody })}
      ${block({
        title: 'Audio & songs', icon: 'graphic_eq',
        body: notConnectedChart({ label: 'Audio & songs library', note: 'No audio tracks uploaded yet', icon: 'graphic_eq' })
      })}
    </div>`;
}

/* ============================== CALENDAR ============================== */
export async function calendar({ api }) {
  if (!api.isLive) {
    const res = await api.get('calendar.items');
    const items = res.data?.items || [];
    return `
    ${pageHead({ eyebrow: 'Content', title: 'Content calendar',
      sub: 'Everything planned for the month ahead, across every channel.',
      actions: [{ label: 'Add something', kind: 'primary', icon: 'add', create: 'content' }] })}
    ${subTabBar('calendar')}
    ${filterbar([{ label: 'Month' }, { label: 'Week' }, { label: 'List' }])}
    ${note('This is the one screen with nothing behind it yet — no scheduling system on our side currently holds future-dated content. The design is here so it can be wired up; the entries below are illustrative.', 'warn')}
    ${block({ title: 'August 2026', icon: 'calendar_month', body: calGrid({
      year: 2026, month: 7, today: 25, items
    }) })}
    ${block({ title: 'Legend', icon: 'info', body: `
      <div style="display:flex;gap:10px;flex-wrap:wrap">
        <span class="calitem calitem--sched">${icon('share')}Scheduled</span>
        <span class="calitem calitem--pending">${icon('pending')}Needs approval</span>
        <span class="calitem calitem--done">${icon('check')}Published</span>
        <span class="calitem calitem--draft">${icon('edit')}Draft</span>
      </div>` })}`;
  }

  const [{ folder }, packGate] = await Promise.all([
    resolvePrimaryFolder(api),
    checkSocialPackEnabled(api)
  ]);

  const [webCalRes, socCalRes, socPostsRes] = await Promise.all([
    folder ? api.getWebsiteCalendar(folder) : Promise.resolve({ ok: false }),
    packGate.enabled ? api.get('soc.calendar') : Promise.resolve({ ok: false, kind: 'pack_off' }),
    packGate.enabled ? api.get('soc.posts') : Promise.resolve({ ok: false, kind: 'pack_off' })
  ]);

  const combined = [];
  const seenIds = new Set();
  if (webCalRes.ok && webCalRes.data && Array.isArray(webCalRes.data.items)) {
    for (const it of webCalRes.data.items) {
      combined.push(it);
      if (it.id) seenIds.add(it.id);
    }
  }
  if (packGate.enabled && socCalRes.ok && socCalRes.data && Array.isArray(socCalRes.data.items)) {
    for (const it of socCalRes.data.items) {
      if (it.id) seenIds.add(it.id);
      combined.push({
        id: it.id,
        title: it.title,
        channel: it.platforms_display && it.platforms_display !== '—' ? it.platforms_display : 'Social',
        stage_label: it.stage_label,
        kind: it.state === 'published' ? 'done' : it.state === 'awaiting_approval' ? 'pending' : 'sched',
        date: it.day,
        when_label: it.when_label
      });
    }
  }
  if (packGate.enabled && socPostsRes.ok && socPostsRes.data && Array.isArray(socPostsRes.data.posts)) {
    for (const p of socPostsRes.data.posts) {
      if (!p || (p.id && seenIds.has(p.id))) continue;
      if (!p.is_scheduled && !p.is_approved && !p.needs_approval) continue;
      combined.push({
        id: p.id,
        title: p.title,
        channel: p.platforms_display && p.platforms_display !== '—' ? p.platforms_display : 'Social',
        stage_label: p.stage_label,
        kind: p.needs_approval ? 'pending' : 'sched',
        date: p.day || null,
        when_label: p.when_label || 'Queued'
      });
    }
  }

  const body = combined.length
    ? table({
        cols: [
          { label: 'Item', key: 'title', strong: true },
          { label: 'Channel', key: 'channel' },
          { label: 'When', key: 'when_label', mute: true },
          { label: 'Stage', html: true, get: r => pill(r.stage_label, r.kind === 'done' ? 'ok' : r.kind === 'pending' ? 'warn' : 'blue') }
        ],
        rows: combined
      })
    : notConnectedChart({
        label: 'Content calendar',
        note: packGate.enabled
          ? 'No scheduled website articles or social posts on file yet'
          : 'No scheduled website automation runs on file yet (Social pack is not enabled)',
        icon: 'calendar_month'
      });

  return `
    ${pageHead({
      eyebrow: 'Content',
      title: 'Content calendar',
      sub: 'Scheduled website content runs and social queue items for your business.'
    })}
    ${subTabBar('calendar')}
    <div data-content-calendar="live">
      ${packGate.enabled ? `
      <div class="social-feed" data-jb-soc data-variant="hub" data-mode="calendar">
        ${block({ body: empty({ icon: 'hourglass_top', title: 'Loading your posting calendar' }) })}
      </div>` : ''}
      ${block({ title: 'Scheduled & recent runs', icon: 'calendar_month', flush: combined.length > 0, body })}
    </div>`;
}

/* ============================== APPROVALS ============================== */
export async function approvals({ api }) {
  if (!api.isLive) {
    const res = await api.get('social.pending');
    const q = res.data?.queue || [];
    return `
    ${pageHead({ eyebrow: 'Content', title: 'Waiting for you',
      sub: 'Nothing here goes out until you say so. Approve, ask for changes, or leave it — nothing expires.' })}
    ${subTabBar('approvals')}
    ${filterbar([{ label: 'All', count: res.ok ? q.length : undefined }, { label: 'Social' },
                 { label: 'Articles' }, { label: 'Images' }, { label: 'Video' }])}
    ${liveBody(res, data => {
      const items = data?.queue || [];
      return items.length
        ? items.map(a => block({ flush: true, body: approval(a) })).join('')
        : `<div class="empty">${icon('done_all')}
            <div class="empty__title">You're all caught up</div>
            <div class="empty__note">Anything new will show up here and reach you by text.</div></div>`;
    }, { what: 'your approvals queue', icon: 'pending_actions' })}`;
  }

  const packGate = await checkSocialPackEnabled(api);
  if (!packGate.enabled) {
    return `
      ${pageHead({
        eyebrow: 'Content',
        title: 'Waiting for you',
        sub: 'Nothing goes out until you approve it.'
      })}
      ${subTabBar('approvals')}
      <div class="social-pack-off" data-social-pack="off" role="status">
        ${block({
          body: notConnectedChart({
            label: 'Content approvals',
            note: 'Social Media (pack:social) is not enabled for this business yet. Ask your team to turn it on.',
            icon: 'rate_review'
          })
        })}
      </div>`;
  }

  /* ONE feed: the same shared component (/jb/v1/social-approvals.js, mounted by jb-mount.js) as
     Social Media > Approvals and the Post Feed page, on the same /api/biz/v1/soc records. No second list here
     that could drift from it; the component makes its own reads. */
  return `
    ${pageHead({
      eyebrow: 'Content',
      title: 'Waiting for you',
      sub: 'Each post as it will go out. Approve it, ask for changes, edit the words or change the picture.',
      actions: [{ label: 'Open Social Approvals', kind: 'primary', icon: 'share', href: '#/social/approvals' }]
    })}
    ${subTabBar('approvals')}
    <div data-content-approvals="live">
      <div class="social-feed" data-jb-soc data-variant="hub" data-mode="feed" data-view="needs_me">
        ${block({ body: empty({ icon: 'hourglass_top', title: 'Loading your posts' }) })}
      </div>
    </div>`;
}

/* ============================== SOCIAL ============================== */
export async function social({ api }) {
  if (!api.isLive) {
    const res = await api.get('social.pending');
    return `
    ${pageHead({ eyebrow: 'Content', title: 'Social posts',
      sub: 'What has gone out, what is queued, and how each post did.' })}
    ${subTabBar('social')}
    ${filterbar([{ label: 'All' }, { label: 'Awaiting you', count: res.data?.pending },
                 { label: 'Scheduled' }, { label: 'Published' }])}
    ${liveBody(res, data => block({ flush: true, body: table({
      cols: [
        { label: 'Post', key: 'title', strong: true },
        { label: 'Where', key: 'channel' },
        { label: 'When', key: 'when', mute: true },
        { label: 'Stage', html: true, get: r => pill(r.status,
            r.status === 'Published' ? 'ok' : r.status === 'Needs you' ? 'warn' : 'info') },
        { label: 'Seen by', key: 'reach', num: true, mute: true }
      ], rows: data?.posts || []
    }) }), { what: 'your social posts', icon: 'share' })}`;
  }

  const packGate = await checkSocialPackEnabled(api);
  if (!packGate.enabled) {
    return `
      ${pageHead({
        eyebrow: 'Content',
        title: 'Social posts',
        sub: 'What has gone out, what is queued, and how each post is doing.'
      })}
      ${subTabBar('social')}
      <div class="social-pack-off" data-social-pack="off" role="status">
        ${block({
          body: notConnectedChart({
            label: 'Social posts',
            note: 'Social Media (pack:social) is not enabled for this business yet. Ask your team to turn it on.',
            icon: 'share'
          })
        })}
      </div>`;
  }

  const res = await api.get('soc.posts');
  if (!res.ok || !res.data) {
    return `
      ${pageHead({ eyebrow: 'Content', title: 'Social posts', sub: 'What has gone out and what is queued.' })}
      ${subTabBar('social')}
      <div data-content-social="live">
        ${block({ body: res.status && res.status !== 404
          ? liveBody(res, () => '', { what: 'your social posts', icon: 'share' })
          : notConnectedChart({ label: 'Social posts', note: 'No social posts recorded yet', icon: 'share' }) })}
      </div>`;
  }

  const d = res.data;
  const stageParts = [
    { label: 'Needs approval', value: d.counts.awaiting_approval ?? ((d.counts.needs_me || 0) + (d.counts.waiting || 0)) },
    { label: 'Approved', value: d.counts.approved },
    { label: 'Scheduled', value: d.counts.scheduled },
    { label: 'Published', value: d.counts.published },
    { label: 'Drafts', value: d.counts.drafts }
  ].filter(p => p.value > 0);

  const stageDonut = safeDonut({
    connected: stageParts.length > 0,
    label: 'Posts by stage',
    parts: stageParts,
    centerValue: String(d.counts.all),
    centerLabel: 'posts',
    note: 'No social posts on file yet'
  });

  return `
    ${pageHead({
      eyebrow: 'Content',
      title: 'Social posts',
      sub: 'Live posts from your Social Media workspace.',
      actions: [{ label: 'Open Social Media', kind: 'primary', icon: 'share', href: '#/social' }]
    })}
    ${subTabBar('social')}
    <div class="social-charts-grid" data-content-social="live">
      ${block({ title: 'Posts by stage', icon: 'donut_large', body: stageDonut })}
      ${block({
        title: 'All social posts', icon: 'share', flush: d.posts.length > 0,
        body: d.posts.length
          ? table({
              cols: [
                { label: 'Post', key: 'title', strong: true },
                { label: 'Platforms', key: 'platforms_display' },
                { label: 'When', key: 'when_label', mute: true },
                { label: 'Stage', html: true, get: r => pill(r.stage_label, r.is_published ? 'ok' : r.needs_approval ? 'warn' : 'blue') }
              ],
              rows: d.posts
            })
          : notConnectedChart({ label: 'Social posts', note: 'No social posts on file yet', icon: 'share' })
      })}
    </div>`;
}

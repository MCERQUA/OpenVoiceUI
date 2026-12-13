/* YOUR TOOLS — Searchable, categorized catalog & live preview (P0-B).
   Primary source: GET /api/biz/v1/tools/catalog (graceful fallback on 404/501 to /api/biz/v1/registry/pages
   with an honest status banner; zero silent fallback to fixtures in live mode).
   Every link is /pages/<file> on this business's own host, built ONLY by the adapter from a validated bare
   file name. Zero browser storage, zero hardcoded client names, zero hard-delete copy. */

import { pageHead, block, pill, empty, esc, icon, note, demobar } from '../ui.js';

function formatShortDate(iso) {
  if (!iso || typeof iso !== 'string') return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
}

/** Pure filter helper used by both SSR/initial view render and live client-side filtering.
    Default mode ('featured'): shows ONLY starred + named, categorized (non-scratch) pages.
    Scratch categories (uncategorized, tasks, weather, etc.) appear ONLY when searching OR in 'all' mode. */
export function filterToolPages(pages, { mode = 'featured', query = '' } = {}) {
  const list = Array.isArray(pages) ? pages : [];
  const q = String(query || '').trim().toLowerCase();
  const tokens = q ? q.split(/\s+/).filter(Boolean) : [];
  return list.filter(p => {
    if (!p || typeof p !== 'object') return false;
    if (tokens.length) {
      const hay = [
        p.display_name || p.label || '',
        p.description || '',
        p.category || '',
        p.category_label || '',
        p.file || '',
        p.slug || '',
        ...(Array.isArray(p.tags) ? p.tags : [])
      ].join(' ').toLowerCase();
      return tokens.every(tok => hay.includes(tok));
    }
    if (mode === 'all') return true;
    if (mode === 'starred') return p.starred === true;
    if (mode === 'featured') return p.default_visible === true || p.starred === true;
    return p.category === mode;
  });
}

function visibilityBadges(t) {
  const vis = t.is_public
    ? `<span class="pill pill--ok" data-tool-vis-pill="${esc(t.slug)}">${icon('public')}Public</span>`
    : `<span class="pill pill--neutral" data-tool-vis-pill="${esc(t.slug)}">${icon('visibility_off')}Private</span>`;
  const lock = t.is_locked
    ? `<span class="pill pill--warn" data-tool-lock-pill="${esc(t.slug)}" title="Locked by administrator">${icon('lock')}Locked</span>`
    : '';
  return `${vis}${lock}`;
}

export function renderToolCard(t, { hidden = false } = {}) {
  const updated = formatShortDate(t.modified);
  const searchText = [
    t.display_name || t.label || '',
    t.description || '',
    t.category || '',
    t.category_label || '',
    t.file || '',
    t.slug || '',
    ...(Array.isArray(t.tags) ? t.tags : [])
  ].join(' ').toLowerCase();
  const ic = t.icon || (t.is_scratch ? 'draft' : 'apps');
  return `<article class="card tool-card lift${t.is_scratch ? ' tool-card--scratch' : ''}"
    data-tool-card="${esc(t.slug)}"
    data-tool-category="${esc(t.category)}"
    data-tool-starred="${t.starred ? '1' : '0'}"
    data-tool-default="${t.default_visible ? '1' : '0'}"
    data-tool-scratch="${t.is_scratch ? '1' : '0'}"
    data-tool-public="${t.is_public ? '1' : '0'}"
    data-tool-locked="${t.is_locked ? '1' : '0'}"
    data-tool-search="${esc(searchText)}"${hidden ? ' hidden' : ''}>
    <div class="tool-card__top">
      <div class="tool-card__icon" aria-hidden="true">${icon(ic)}</div>
      <div class="tool-card__badges">
        ${pill(t.category_label || t.category || 'Uncategorized', t.is_scratch ? 'unknown' : 'info')}
        ${visibilityBadges(t)}
      </div>
      <button type="button" class="tool-card__star${t.starred ? ' is-starred' : ''}"
        data-tool-star="${esc(t.slug)}" data-starred="${t.starred ? '1' : '0'}"
        aria-pressed="${t.starred ? 'true' : 'false'}"
        aria-label="${t.starred ? `Unstar ${esc(t.display_name)}` : `Star ${esc(t.display_name)}`}"
        title="${t.starred ? 'Unstar' : 'Star'}">
        ${icon(t.starred ? 'star' : 'star_outline')}
      </button>
    </div>
    <button type="button" class="tool-card__body" data-tool-open-preview="${esc(t.slug)}">
      <h3 class="tool-card__title">${esc(t.display_name)}</h3>
      <p class="tool-card__desc">${esc(t.description || 'Interactive page built for your business.')}</p>
      <div class="tool-card__meta">
        <span>${esc(t.file)}</span>
        ${updated ? `<span>· Updated ${esc(updated)}</span>` : ''}
      </div>
    </button>
    <div class="tool-card__foot">
      <button type="button" class="btn btn--ghost btn--sm" data-tool-open-preview="${esc(t.slug)}">
        ${icon('preview')}Preview
      </button>
      <a class="btn btn--ghost btn--sm" href="${esc(t.url)}" target="_blank" rel="noopener">
        ${icon('open_in_new')}Open
      </a>
    </div>
  </article>`;
}

export function renderToolDetailPanel(t, { standalone = false, degraded = false, isLive = true } = {}) {
  const updated = formatShortDate(t.modified);
  const previewSrc = t.preview_url || `${t.url}?embed=1`;
  const visDisabled = t.is_locked || degraded;
  const visLabel = t.is_public ? 'Make Private' : 'Make Public';
  const visTitle = t.is_locked
    ? 'Locked by administrator — visibility cannot be changed here'
    : (degraded ? 'Requires the updated Tools catalog API' : (t.is_public ? 'Switch this page to Private' : 'Switch this page to Public'));
  return `<section class="card tool-detail" data-tool-detail="${esc(t.slug)}" aria-label="Tool preview: ${esc(t.display_name)}">
    <div class="tool-detail__head">
      <div class="tool-detail__titles">
        <div class="tool-detail__badges">
          ${pill(t.category_label || t.category || 'Uncategorized', t.is_scratch ? 'unknown' : 'info')}
          ${visibilityBadges(t)}
          ${t.starred ? `<span class="pill pill--blue" data-tool-star-pill="${esc(t.slug)}">${icon('star')}Starred</span>` : ''}
        </div>
        <h2 class="tool-detail__title">${esc(t.display_name)}</h2>
        ${t.description ? `<p class="tool-detail__desc">${esc(t.description)}</p>` : ''}
        <div class="tool-detail__meta">
          <span>${esc(t.file)}</span>
          ${updated ? `<span>· Updated ${esc(updated)}</span>` : ''}
          ${!standalone ? `<span>· <a class="tool-detail__permalink" href="#/tools/${encodeURIComponent(t.slug)}">Direct link</a></span>` : ''}
        </div>
      </div>
      ${standalone
        ? `<a class="btn btn--ghost btn--sm" href="#/tools">${icon('arrow_back')}All tools</a>`
        : `<button type="button" class="iconbtn" data-tool-preview-close aria-label="Close preview">${icon('close')}</button>`}
    </div>

    <div class="tool-detail__actions">
      <a class="btn btn--primary btn--sm" href="${esc(t.url)}" target="_blank" rel="noopener">
        ${icon('open_in_new')}Open in new tab
      </a>
      <button type="button" class="btn btn--ghost btn--sm${t.starred ? ' is-active-action' : ''}"
        data-tool-star="${esc(t.slug)}" data-starred="${t.starred ? '1' : '0'}"
        aria-pressed="${t.starred ? 'true' : 'false'}"${degraded ? ' disabled' : ''}>
        ${icon(t.starred ? 'star' : 'star_outline')}<span>${t.starred ? 'Unstar' : 'Star'}</span>
      </button>
      <button type="button" class="btn btn--ghost btn--sm"
        data-tool-visibility="${esc(t.slug)}"
        data-is-public="${t.is_public ? '1' : '0'}"
        data-is-locked="${t.is_locked ? '1' : '0'}"
        aria-pressed="${t.is_public ? 'true' : 'false'}"
        title="${esc(visTitle)}"${visDisabled ? ' disabled' : ''}>
        ${icon(t.is_locked ? 'lock' : (t.is_public ? 'visibility_off' : 'public'))}
        <span>${t.is_locked ? 'Visibility locked' : visLabel}</span>
      </button>
      <button type="button" class="btn btn--ghost btn--sm tool-detail__archive-btn"
        data-tool-archive-open="${esc(t.slug)}"
        data-tool-archive-name="${esc(t.display_name)}"
        ${t.is_locked || degraded ? 'disabled' : ''}>
        ${icon('archive')}Archive
      </button>
    </div>

    ${t.is_locked
      ? `<div class="tool-detail__locknote" role="status">${icon('lock')}<span>This page is locked by your administrator. Visibility and archive changes are disabled.</span></div>`
      : ''}
    <div class="tool-detail__status" data-tool-action-status role="status" aria-live="polite"></div>

    <div class="tool-preview" data-tool-preview-stage>
      <div class="tool-preview__bar">
        <span class="tool-preview__label">${icon('web')}Live same-origin preview</span>
        <span class="tool-preview__path">${esc(t.url)}</span>
        <button type="button" class="btn btn--ghost btn--sm tool-preview__size" data-tool-iframe-expand aria-pressed="false">
          ${icon('open_in_full')}Expand
        </button>
      </div>
      <div class="tool-preview__wrap">
        <div class="tool-preview__loading" data-tool-iframe-loading>
          ${icon('hourglass_top')}<span>Loading live preview…</span>
        </div>
        <iframe class="tool-preview__frame"
          data-tool-iframe="${esc(t.slug)}"
          src="${esc(previewSrc)}"
          title="Live preview of ${esc(t.display_name)}"
          loading="eager"
          referrerpolicy="same-origin"></iframe>
        <div class="tool-preview__fallback" data-tool-iframe-fallback hidden>
          ${icon('web_asset_off')}
          <div class="tool-preview__fallback-title">Preview could not be shown inline</div>
          <p class="tool-preview__fallback-note" data-tool-iframe-fallback-note>This page did not load inside the preview frame. You can still open it directly in a new tab.</p>
          <a class="btn btn--primary btn--sm" href="${esc(t.url)}" target="_blank" rel="noopener">${icon('open_in_new')}Open in new tab</a>
        </div>
      </div>
    </div>
    ${!isLive ? `<div class="tool-detail__demo-foot">${icon('science')}<span>Sample data mode — previewing local demo page. Owner actions save only on a live business hub.</span></div>` : ''}
  </section>`;
}

export function renderArchiveModal() {
  return `<div class="tool-modal" id="toolArchiveModal" hidden role="dialog" aria-modal="true" aria-labelledby="toolArchiveModalTitle">
    <div class="tool-modal__backdrop" data-tool-archive-cancel></div>
    <div class="tool-modal__panel card">
      <div class="tool-modal__head">
        <span class="tool-modal__icon">${icon('archive')}</span>
        <h3 class="tool-modal__title" id="toolArchiveModalTitle">Archive this page?</h3>
        <button type="button" class="iconbtn" data-tool-archive-cancel aria-label="Close modal">${icon('close')}</button>
      </div>
      <p class="tool-modal__body">
        <strong id="toolArchiveTargetName">This page</strong> will be <strong>archived</strong> (moves file from <code>.html</code> to <code>.bak</code> on disk) and hidden from Your Tools.
        Nothing is deleted — the <code>.bak</code> file remains on disk.
      </p>
      <div class="tool-modal__status" id="toolArchiveModalStatus" role="alert" aria-live="polite"></div>
      <div class="tool-modal__actions">
        <button type="button" class="btn btn--ghost" data-tool-archive-cancel>Cancel</button>
        <button type="button" class="btn btn--primary" id="toolArchiveConfirmBtn" data-tool-archive-confirm="">
          ${icon('archive')}Archive page
        </button>
      </div>
    </div>
  </div>`;
}

function renderCatalogError(res) {
  if (res && (res.kind === 'not_connected' || res.status === 404)) {
    return empty({
      icon: 'apps',
      title: 'No tools library available yet',
      note: 'Custom tools and pages built for your business will appear here once enabled.'
    });
  }
  return empty({
    icon: 'cloud_off',
    title: "Can't show your tools right now",
    note: res && res.error
      ? `Reason: ${res.error}. Nothing is lost — try again in a minute.`
      : 'Nothing is lost — try again in a minute.'
  });
}

async function fetchCatalog(api) {
  if (typeof api.getToolsCatalog === 'function') return api.getToolsCatalog();
  return api.get('tools.catalog');
}

function renderCatalogView({ res, api, defaultMode = 'featured', title = 'Your Tools', sub = 'Starred and categorized business tools with live preview.' }) {
  const head = pageHead({ eyebrow: 'Your Tools', title, sub });
  if (!res || !res.ok || !res.data) {
    return `${head}${block({ body: renderCatalogError(res) })}`;
  }
  const data = res.data;
  const pages = Array.isArray(data.pages) ? data.pages : [];
  const counts = data.counts || {
    total: pages.length,
    featured: pages.filter(p => p.default_visible || p.starred).length,
    starred: pages.filter(p => p.starred).length,
    scratch_count: pages.filter(p => p.is_scratch).length
  };
  const categories = Array.isArray(data.categories) ? data.categories : [];
  const isSample = !api.isLive || data.test_data === true;

  const banners = [
    isSample ? demobar('Sample data — showing demo tools. Visibility, star, and archive changes save only on a live business hub.') : '',
    data.degraded ? note(data.degraded_reason || 'Basic catalog mode — visibility, star, and archive controls require the updated Tools catalog endpoint.', 'warn') : ''
  ].filter(Boolean).join('');

  if (!pages.length) {
    return `${head}${banners}${block({
      body: empty({
        icon: 'apps',
        title: 'No tools yet',
        note: 'Custom calculators, estimators, and pages built for your business will appear here.'
      })
    })}`;
  }

  const pills = [
    { val: 'featured', label: 'Featured', count: counts.featured, icon: 'auto_awesome' },
    { val: 'starred',  label: 'Starred',  count: counts.starred,  icon: 'star' },
    { val: 'all',      label: 'All',      count: counts.total,    icon: 'grid_view' },
    ...categories.map(c => ({ val: c.id, label: c.label, count: c.count }))
  ];
  const initialVisible = new Set(filterToolPages(pages, { mode: defaultMode, query: '' }).map(p => p.slug));
  const scratchHiddenCount = defaultMode === 'featured' ? (counts.scratch_count || 0) : 0;

  return `${head}
  ${banners}
  <div class="tools-root" data-tools-root data-tools-mode="${esc(defaultMode)}" data-tools-degraded="${data.degraded ? '1' : '0'}">
    <div id="toolPreviewDrawer" class="tools-preview-drawer" hidden></div>

    <div class="tools-toolbar">
      <div class="filterbar" data-filter-group="tools" role="group" aria-label="Filter tools">
        ${pills.map(p => {
          const active = p.val === defaultMode;
          return `<button type="button" class="chip${active ? ' is-active' : ''}" data-tools-filter="${esc(p.val)}" aria-pressed="${active}">
            ${p.icon ? icon(p.icon) : ''}${esc(p.label)}
            <span class="chip__count">${esc(p.count)}</span>
          </button>`;
        }).join('')}
      </div>
      <label class="content-search tools-search">
        ${icon('search')}
        <input type="search" data-tools-search placeholder="Search all tools & pages…" aria-label="Search all tools and pages" autocomplete="off">
      </label>
    </div>

    <div class="tools-hint" id="toolsScratchHint"${scratchHiddenCount > 0 ? '' : ' hidden'}>
      ${icon('filter_list')}
      <span id="toolsScratchHintText">Showing starred and categorized tools. ${esc(scratchHiddenCount)} scratch ${scratchHiddenCount === 1 ? 'page is' : 'pages are'} hidden — search or click <strong>All</strong> to view them.</span>
    </div>

    <div class="tools-grid" id="toolsGrid">
      ${pages.map(p => renderToolCard(p, { hidden: !initialVisible.has(p.slug) })).join('')}
    </div>

    <div class="card tools-empty-filter" id="toolsFilterEmpty"${initialVisible.size === 0 ? '' : ' hidden'}>
      ${empty({
        icon: 'search_off',
        title: defaultMode === 'starred' ? 'No starred tools yet' : 'No matching tools',
        note: defaultMode === 'starred'
          ? 'Star any tool to pin it here for quick access.'
          : 'Try another search term or click All to browse every page.'
      })}
    </div>
  </div>
  ${renderArchiveModal()}`;
}

export async function index({ api }) {
  const res = await fetchCatalog(api);
  return renderCatalogView({
    res, api, defaultMode: 'featured',
    title: 'Your Tools',
    sub: 'Starred and categorized business tools. Click any card for a live preview.'
  });
}

export async function starred({ api }) {
  const res = await fetchCatalog(api);
  return renderCatalogView({
    res, api, defaultMode: 'starred',
    title: 'Starred Tools',
    sub: 'Your pinned calculators, estimators, and frequently used business pages.'
  });
}

export async function all({ api }) {
  const res = await fetchCatalog(api);
  return renderCatalogView({
    res, api, defaultMode: 'all',
    title: 'All Pages',
    sub: 'Every tool and canvas page in this workspace, including scratch pages.'
  });
}

export async function page({ api, page: p }) {
  const slug = String((p && (p.toolSlug || p.id)) || '').trim();
  const res = await fetchCatalog(api);
  if (!res || !res.ok || !res.data) {
    if (p && p.tool) {
      return `${pageHead({ eyebrow: 'Your Tools', title: p.tool.display_name || p.tool.label || slug })}${renderToolDetailPanel(p.tool, { standalone: true, degraded: true, isLive: api.isLive })}${renderArchiveModal()}`;
    }
    return `${pageHead({ eyebrow: 'Your Tools', title: slug || 'Tool' })}${block({ body: renderCatalogError(res) })}`;
  }
  const pages = Array.isArray(res.data.pages) ? res.data.pages : [];
  const found = pages.find(x => x.slug === slug || x.id === slug) || (p && p.tool) || null;
  if (!found) {
    return `${pageHead({
      eyebrow: 'Your Tools', title: 'Tool not found',
      actions: [{ label: 'Back to Your Tools', kind: 'ghost', icon: 'arrow_back', href: '#/tools' }]
    })}${block({
      body: empty({
        icon: 'apps',
        title: 'This tool page was not found',
        note: 'It may have been archived or renamed. Browse Your Tools to see active pages.'
      })
    })}`;
  }
  const isSample = !api.isLive || res.data.test_data === true;
  return `${pageHead({
    eyebrow: 'Your Tools',
    title: found.display_name,
    sub: found.description || 'Live preview and controls for this business page.'
  })}
  ${isSample ? demobar('Sample data — showing demo tool. Owner actions save only on a live business hub.') : ''}
  ${res.data.degraded ? note(res.data.degraded_reason || 'Basic catalog mode.', 'warn') : ''}
  <div class="tools-root" data-tools-root data-tools-standalone="1" data-tools-degraded="${res.data.degraded ? '1' : '0'}">
    ${renderToolDetailPanel(found, { standalone: true, degraded: Boolean(res.data.degraded), isLive: api.isLive })}
  </div>
  ${renderArchiveModal()}`;
}

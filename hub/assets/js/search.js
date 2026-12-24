/* ==========================================================================
   search.js — Global "Find My Stuff" in-memory search index & filter.
   Strictly client-side over already-authorized current-tenant data in memory.
   - ZERO localStorage / sessionStorage / IndexedDB
   - ZERO recent-search or query history persistence anywhere
   - ZERO cross-tenant reads
   ========================================================================== */

function cleanText(v, maxLen = 140) {
  if (v === null || v === undefined) return '';
  const s = String(v).replace(/\s+/g, ' ').trim();
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

/** Build a flat, deterministic search index from visible NAV + current-tenant loaded data.
    Never persists anything; returns a fresh array in memory. */
/** The page of newest leads the search read, plus the rows the Leads page holds already. -> {data, added} */
export function withLoadedLeads(data, loaded = []) {
  const have = new Set((data?.leads || []).map(l => l.id));
  const added = loaded.filter(l => !have.has(l.id));
  return { data: added.length ? { ...data, leads: [...(data?.leads || []), ...added] } : data, added: added.length };
}

/** What to say under an empty result when the business has more leads than the search looks at, else ''. */
export function leadSearchNote(data, added = 0) {
  const read = data?.leads?.length || 0, total = data?.counts?.total;
  if (!read || !(Number.isFinite(total) ? total > read : read >= 50)) return '';
  return added ? `Search looks at ${read} of your leads only.` : `Search looks at your ${read} newest leads only.`;
}

export function buildSearchIndex({ nav = [], data = {} } = {}) {
  const items = [];
  const seen = new Set();
  const push = item => {
    if (!item || !item.title || !item.href) return;
    const key = `${item.category}|${item.href}|${item.mark || ''}|${item.title.toLowerCase()}`;   // two people may share a name
    if (seen.has(key)) return;
    seen.add(key);
    const haystack = [item.title, item.subtitle, item.category, ...(item.keywords || [])]
      .filter(Boolean)
      .join(' ')
      .toLowerCase();
    items.push({
      id: `sr-${items.length + 1}`,
      category: item.category || 'Pages',
      icon: item.icon || 'arrow_forward',
      title: cleanText(item.title, 96),
      subtitle: cleanText(item.subtitle || '', 110),
      href: item.href,
      mark: item.mark || '',
      external: Boolean(item.external),
      haystack
    });
  };

  // 1. All visible navigation routes (including dynamic Your Tools; skips server-hidden pages)
  for (const s of Array.isArray(nav) ? nav : []) {
    if (!s || !s.id) continue;
    for (const p of Array.isArray(s.pages) ? s.pages : []) {
      if (p && (p.hidden || p.moved)) continue;
      const path = p.id ? `${s.id}/${p.id}` : s.id;
      const isOverview = !p.id;
      push({
        category: 'Pages & Sections',
        icon: s.icon || 'dashboard',
        title: isOverview ? s.label : `${s.label} › ${p.label}`,
        subtitle: isOverview ? `Open ${s.label} overview` : `Jump to ${p.label} in ${s.label}`,
        href: `#/${path}`,
        keywords: [s.id, p.id, s.label, p.label, s.group]
      });
    }
  }

  // 2. Your Plan modules & items (course.state)
  const course = data.course;
  if (course && typeof course === 'object') {
    const mods = Array.isArray(course.modules) ? course.modules : [];
    for (const m of mods) {
      if (!m || !m.title) continue;
      push({
        category: 'Your Plan',
        icon: 'route',
        title: m.title,
        subtitle: `Step ${m.num ?? m.number ?? ''}${m.status ? ` · ${m.status}` : ''}`.trim(),
        href: '#/plan/modules',
        keywords: ['plan', 'course', 'step', 'module', m.status]
      });
      const modItems = Array.isArray(m.items) ? m.items : [];
      for (const it of modItems) {
        if (!it || !it.title) continue;
        push({
          category: 'Your Plan',
          icon: it.status === 'done' ? 'check_circle' : 'task_alt',
          title: it.title,
          subtitle: `${m.title}${it.status ? ` · ${it.status}` : ''}`,
          href: it.needs_client ? '#/plan/your-turn' : '#/plan/modules',
          keywords: ['plan', 'task', it.status, m.title]
        });
      }
    }
  }

  // 3. Get Found keywords & reports (seo.keywords, seo.reports)
  const kwList = data.seoKeywords && Array.isArray(data.seoKeywords.keywords) ? data.seoKeywords.keywords : [];
  for (const k of kwList.slice(0, 60)) {
    const term = k && (k.keyword || k.term || k.q);
    if (!term) continue;
    const pos = Number.isFinite(k.position ?? k.rank) ? `Rank #${k.position ?? k.rank}` : 'Tracked keyword';
    push({
      category: 'Get Found',
      icon: 'travel_explore',
      title: term,
      subtitle: `${pos}${k.url ? ` · ${k.url}` : ''}`,
      href: '#/found/rankings',
      keywords: ['seo', 'ranking', 'keyword', k.url]
    });
  }
  const repList = data.seoReports && Array.isArray(data.seoReports.reports) ? data.seoReports.reports : [];
  for (const r of repList.slice(0, 20)) {
    if (!r) continue;
    const label = r.title || r.domain || r.filename;
    if (!label) continue;
    push({
      category: 'Get Found',
      icon: 'description',
      title: label,
      subtitle: `SEO Report${r.date ? ` · ${r.date}` : ''}`,
      href: '#/found/reports',
      keywords: ['seo', 'report', r.domain]
    });
  }

  // 4. Content articles (content.articles)
  const articles = data.articles && Array.isArray(data.articles.articles) ? data.articles.articles : [];
  for (const a of articles.slice(0, 80)) {
    if (!a || !a.title) continue;
    push({
      category: 'Content',
      icon: 'article',
      title: a.title,
      subtitle: `${a.stage_label || a.status || 'Article'}${a.category ? ` · ${a.category}` : ''}`,
      href: '#/content/articles',
      keywords: ['article', 'blog', 'content', a.slug, a.category, a.status]
    });
  }

  // 5. Brand kit assets & colors (brand.kit)
  const brand = data.brandKit;
  if (brand && typeof brand === 'object') {
    for (const l of (Array.isArray(brand.logos) ? brand.logos : []).slice(0, 30)) {
      const name = l && (l.name || l.filename || l.label);
      if (!name) continue;
      push({
        category: 'Brand',
        icon: 'palette',
        title: name,
        subtitle: 'Brand logo asset',
        href: '#/brand/logos',
        keywords: ['brand', 'logo', 'asset', 'media']
      });
    }
    for (const d of (Array.isArray(brand.docs) ? brand.docs : []).slice(0, 30)) {
      const name = d && (d.name || d.filename || d.label);
      if (!name) continue;
      push({
        category: 'Brand',
        icon: 'description',
        title: name,
        subtitle: 'Brand document',
        href: '#/content/media',
        keywords: ['brand', 'doc', 'document', 'media']
      });
    }
    for (const o of (Array.isArray(brand.other) ? brand.other : []).slice(0, 30)) {
      const name = o && (o.name || o.filename || o.label);
      if (!name) continue;
      push({
        category: 'Brand',
        icon: 'perm_media',
        title: name,
        subtitle: 'Uploaded media asset',
        href: '#/content/media',
        keywords: ['media', 'asset', 'upload', 'image']
      });
    }
    for (const c of (Array.isArray(brand.colors) ? brand.colors : []).slice(0, 20)) {
      const name = c && (c.name || c.hex);
      if (!name) continue;
      push({
        category: 'Brand',
        icon: 'color_lens',
        title: c.name ? `${c.name}${c.hex ? ` (${c.hex})` : ''}` : c.hex,
        subtitle: 'Brand color',
        href: '#/brand/colors',
        keywords: ['brand', 'color', 'colour', c.hex]
      });
    }
  }

  // 6. Customers (leads.list, crm.pipeline)
  const leads = data.leads && Array.isArray(data.leads.leads) ? data.leads.leads : [];
  for (const l of leads) {                                 // the one page of newest leads already read
    if (!l || !l.name || l.name === '—') continue;
    push({
      category: 'Customers',
      icon: 'person_add',
      title: l.name,
      subtitle: `Lead${l.what && l.what !== '—' ? ` · ${l.what}` : ''}${l.stage ? ` · ${l.stage}` : ''}`,
      href: '#/customers/leads',
      mark: `lead:${l.id ?? l.name}`,
      keywords: ['lead', 'customer', l.what, l.stage]
    });
  }
  const contacts = data.crm && Array.isArray(data.crm.contacts_list) ? data.crm.contacts_list : [];
  for (const c of contacts.slice(0, 40)) {
    if (!c || !c.name || c.name === '—') continue;
    push({
      category: 'Customers',
      icon: 'contacts',
      title: c.name,
      subtitle: `Contact${c.company && c.company !== '—' ? ` · ${c.company}` : ''}`,
      href: '#/customers/contacts',
      keywords: ['contact', 'customer', c.company]
    });
  }

  // 7. Social posts (ONLY populated when pack:social is ON)
  const socPosts = data.socPosts && Array.isArray(data.socPosts.posts) ? data.socPosts.posts : [];
  for (const p of socPosts.slice(0, 40)) {
    if (!p || !p.title) continue;
    push({
      category: 'Social Media',
      icon: 'share',
      title: p.title,
      subtitle: `${p.stage_label || p.state || 'Post'}${p.platforms_display && p.platforms_display !== '—' ? ` · ${p.platforms_display}` : ''}`,
      href: p.needs_approval ? '#/social/approvals' : '#/social',
      keywords: ['social', 'post', p.stage_label, p.platforms_display]
    });
  }

  // 8. Your Tools catalog pages (searchable globally without dumping 499 items into the sidebar)
  const toolPages = data.toolsCatalog && Array.isArray(data.toolsCatalog.pages) ? data.toolsCatalog.pages : [];
  for (const t of toolPages.slice(0, 200)) {
    if (!t || !t.slug) continue;
    const title = t.display_name || t.label || t.slug;
    push({
      category: 'Your Tools',
      icon: t.icon || (t.starred ? 'star' : 'apps'),
      title,
      subtitle: `${t.category_label || t.category || 'Tool'}${t.is_public ? ' · Public' : ' · Private'}`,
      href: `#/tools/${encodeURIComponent(t.slug)}`,
      keywords: ['tool', 'page', t.slug, t.file, t.category, ...(Array.isArray(t.tags) ? t.tags : [])]
    });
  }

  // 9. Admin fleet clients (ONLY populated on jamdash.jam-bot.com from admin-data/clients.json)
  const adminClients = Array.isArray(data.adminClients) ? data.adminClients : [];
  for (const r of adminClients) {
    if (!r || !r.hub_url) continue;
    const name = r.name || r.tenant;
    if (!name) continue;
    const isClient = r.group === 'clients';
    push({
      category: isClient ? 'Client Businesses' : 'Accounts',
      icon: isClient ? 'storefront' : 'person',
      title: name,
      subtitle: r.website ? `${r.website} · ${r.address || ''}`.replace(/ · $/, '') : (r.address || r.group_why || ''),
      href: r.hub_url,
      external: true,
      keywords: [r.tenant, r.address, r.website, r.group, 'hub', 'client']
    });
  }

  return items;
}

/** Pure in-memory filter. Multi-word queries match all tokens across title/subtitle/category/keywords. */
export function filterSearchItems(items, query, { limit = 30 } = {}) {
  const list = Array.isArray(items) ? items : [];
  const q = String(query || '').trim().toLowerCase();
  if (!q) {
    // Default view when palette opens: top navigation sections & key loaded items (zero history!)
    return list.slice(0, limit);
  }
  const tokens = q.split(/\s+/).filter(Boolean);
  const scored = [];
  for (const it of list) {
    if (!it || typeof it.haystack !== 'string') continue;
    if (!tokens.every(t => it.haystack.includes(t))) continue;
    const tl = it.title.toLowerCase();
    let score = 1;
    if (tl === q) score = 100;
    else if (tl.startsWith(q)) score = 60;
    else if (tl.includes(q)) score = 30;
    else if (it.category === 'Pages & Sections') score = 15;
    scored.push({ it, score });
  }
  scored.sort((a, b) => b.score - a.score || a.it.title.localeCompare(b.it.title));
  return scored.slice(0, limit).map(x => x.it);
}

/* WEBSITE — the client's digital HQ: pages, blog engine, topic map, forms. */

import { pageHead, tiles, block, table, rows, pill, filterbar, note, btn,
         notConnected, empty, progress, stepper, esc, grid, icon, liveBody,
         failed, couldNotLoad } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';
import { stagePill } from './content.js';

export async function overview({ api }) {
  if (api.isLive) {
    const [res, connRes] = await Promise.all([api.get('website.sites'), api.connectorStates()]);
    const d = res.ok ? res.data : null;
    const actions = d && d.primary_url
      ? [{ label: 'Visit your site', kind: 'primary', icon: 'open_in_new', href: d.primary_url, target: '_blank' }]
      : [];
    const gaState = resolveConnectorState(connRes, 'ga4_gsc', true);
    return `
    ${pageHead({ eyebrow: 'Website', title: 'Your website',
      sub: 'Your digital headquarters — every website on file for your business.',
      actions })}
    ${tiles([
      ...(res.ok ? [
        api.metric({ value: d.total, display: String(d.total), state: d.total > 0 ? 'ok' : 'unknown',
          icon: 'language', label: 'Websites on file',
          note: d.total > 0 ? undefined : 'No websites recorded yet',
          link: { href: '#/website/pages', label: 'See all' } }),
        api.metric({ value: d.with_topical_map, display: String(d.with_topical_map), state: d.total > 0 ? 'ok' : 'unknown',
          icon: 'account_tree', label: 'With a topic map',
          note: d.total > 0 ? `of ${d.total} on file` : 'No websites recorded yet' }),
        api.metric({ value: d.with_ai, display: String(d.with_ai), state: d.total > 0 ? 'ok' : 'unknown',
          icon: 'auto_awesome', label: 'With AI content setup',
          note: d.total > 0 ? `of ${d.total} on file` : 'No websites recorded yet' })
      ] : [
        api.unknownMetric('Websites on file', res, { icon: 'language', link: { href: '#/website/pages', label: 'See all' } }),
        api.unknownMetric('With a topic map', res, { icon: 'account_tree' }),
        api.unknownMetric('With AI content setup', res, { icon: 'auto_awesome' })
      ]),
      api.unknownMetric('Visitors this month', failed(connRes) || { note: gaState.connected === true ? 'See connected stats below' : 'Ready to connect Google Analytics' }, { icon: 'group' })
    ])}
    ${block({ title: 'Your websites', icon: 'language', flush: true,
      action: d && d.total > 0 ? { label: `All ${d.total}`, href: '#/website/pages' } : undefined,
      body: liveBody(res, data => data.sites.length ? rows(data.sites.slice(0, 8).map(s => ({
        icon: 'language',
        title: s.title,
        meta: [s.has_topical_map ? 'Topic map ready' : null, s.has_ai ? 'AI content enabled' : null].filter(Boolean).join(' · ') || 'Website on file',
        side: s.url ? btn({ label: 'Visit', small: true, href: s.url, target: '_blank' }) : pill('On file', 'neutral')
      }))) : empty({ icon: 'language', title: 'No websites on file yet', note: 'Websites built for your business will appear here.' }),
      { what: 'your websites', icon: 'language' }) })}
    ${connectorCard('ga4_gsc', gaState)}`;
  }
  const res = await api.get('website.builds');
  const d = res.data || {};
  return `
  ${pageHead({ eyebrow: 'Website', title: 'Your website',
    sub: 'Your digital headquarters — every page, whether it is healthy, and what we are adding next.',
    actions: [{ label: 'Visit your site', kind: 'primary', icon: 'open_in_new' }] })}
  ${tiles([
    ...(res.ok ? [
      api.metric({ value: d.pages, display: String(d.pages ?? ''), state: 'ok',
        icon: 'description', label: 'Pages live', delta: { dir: 'up', label: '+3' } }),
      api.metric({ value: d.speed, display: String(d.speed ?? ''), state: 'ok',
        icon: 'speed', label: 'Speed score' }),
      api.metric({ value: d.forms, display: String(d.forms ?? ''), state: 'ok',
        icon: 'contact_page', label: 'Working contact forms',
        link: { href: '#/website/forms', label: 'Check' } })
    ] : [
      api.unknownMetric('Pages live', res, { icon: 'description' }),
      api.unknownMetric('Speed score', res, { icon: 'speed' }),
      api.unknownMetric('Working contact forms', res, { icon: 'contact_page', link: { href: '#/website/forms', label: 'Check' } })
    ]),
    api.unknownMetric('Visitors this month', { note: 'Ready to connect Google Analytics' }, { icon: 'group' })
  ])}
  ${grid(`
    ${block({ title: 'Recently added', icon: 'new_releases', flush: true,
      body: rows((d.recent || []).map(r => ({
        icon: 'article', title: r.title, meta: r.when, side: pill('Live', 'ok') }))) })}
    ${block({ title: 'Being built now', icon: 'engineering',
      body: (d.building || []).map(b => `<div style="margin-bottom:16px">
        <div style="font-weight:650;margin-bottom:8px">${esc(b.title)}</div>
        ${progress(b.pct, b.stage, `${b.pct}%`)}</div>`).join('') || note('Nothing in the build queue.') })}
  `)}`;
}

export async function pages({ api }) {
  if (api.isLive) {
    const res = await api.get('website.sites');
    return `
    ${pageHead({ eyebrow: 'Website', title: 'Websites and pages',
      sub: 'Every website on file for your business.' })}
    ${liveBody(res, data => block({ flush: true, body: table({
      cols: [
        { label: 'Website', key: 'title', strong: true },
        { label: 'Topic map', html: true, get: r => pill(r.has_topical_map ? 'Ready' : 'Not set', r.has_topical_map ? 'ok' : 'neutral') },
        { label: 'AI content', html: true, get: r => pill(r.has_ai ? 'Enabled' : 'Not set', r.has_ai ? 'ok' : 'neutral') },
        { label: '', html: true, get: r => r.url ? btn({ label: 'Visit', small: true, href: r.url, target: '_blank' }) : '<span class="muted">—</span>' }
      ],
      rows: data?.sites || [],
      empty: { icon: 'language', title: 'No websites on file yet', note: 'Websites built for your business will appear here.' }
    }) }), { what: 'your websites', icon: 'language' })}`;
  }
  const res = await api.get('website.builds');
  return `
  ${pageHead({ eyebrow: 'Website', title: 'Pages',
    sub: 'Every page on your site and how it is doing in search.' })}
  ${filterbar([{ label: 'All pages' }, { label: 'Services' }, { label: 'Locations' },
               { label: 'Blog' }, { label: 'Needs work', count: api.isLive ? undefined : 2 }])}
  ${liveBody(res, data => block({ flush: true, body: table({
    cols: [
      { label: 'Page', key: 'title', strong: true },
      { label: 'Address', key: 'url', mute: true },
      { label: 'Health', html: true, get: r => pill(r.health, r.health === 'Good' ? 'ok' : 'warn') },
      { label: 'Ranks for', key: 'kws', num: true },
      { label: '', html: true, get: () => btn({ label: 'View', small: true }) }
    ], rows: data?.pageList || []
  }) }), { what: 'your pages', icon: 'description' })}`;
}

export async function blog({ api }) {
  const head = pageHead({ eyebrow: 'Website', title: 'Blog',
    sub: 'We research and publish articles that answer what your customers actually search for.' });
  if (api.isLive) {
    const sitesRes = await api.get('website.sites').catch(() => ({ ok: false }));
    const firstSite = sitesRes.ok && Array.isArray(sitesRes.data?.sites) ? sitesRes.data.sites[0] : null;
    const folder = firstSite && (firstSite.folder || firstSite.domain || firstSite.slug || null);
    const artRes = (folder && typeof api.getWebsiteArticles === 'function')
      ? await api.getWebsiteArticles(folder).catch(() => ({ ok: false }))
      : { ok: false, kind: 'not_connected' };
    const articles = artRes.ok && Array.isArray(artRes.data?.articles) ? artRes.data.articles : [];
    if (failed(sitesRes, artRes)) {
      return `${head}<div data-website-blog="live">${block({ body: couldNotLoad('your articles', { icon: 'article', from: [sitesRes, artRes] }) })}</div>`;
    }
    if (!articles.length) {
      return `${head}<div data-website-blog="live">${block({ body: empty({ icon: 'article', title: 'No scheduled articles yet',
        note: 'Published and queued articles for your site appear here and under Content › Articles once we write for you.' }) })}</div>`;
    }
    const counts = artRes.data.counts || {};
    const published = counts.completed || 0;
    const inWork = (counts.draft || 0) + (counts.research || 0);
    const SHOWN = 25;
    return `
    ${head}
    <div data-website-blog="live">
      ${tiles([
        api.metric({ value: articles.length, display: String(articles.length), state: 'ok', icon: 'article', label: 'Articles on file' }),
        api.metric({ value: published, display: String(published), state: 'ok', icon: 'check_circle', label: 'Completed' }),
        api.metric({ value: inWork, display: String(inWork), state: 'info', icon: 'schedule', label: 'In progress / queued' })
      ])}
      ${block({ title: 'Site articles', icon: 'article', flush: true, action: { label: 'All articles', href: '#/content/articles' },
        body: table({
          cols: [
            { label: 'Article', key: 'title', strong: true },
            { label: 'Stage', html: true, get: r => stagePill(r.bucket, r.stage_label) },
            { label: 'Updated', key: 'updated_label', mute: true }
          ],
          rows: articles.slice(0, SHOWN)
        }) })}
      ${articles.length > SHOWN ? note(`Showing ${SHOWN} of ${articles.length} articles. All of them are under Content › Articles.`) : ''}
    </div>`;
  }
  return `
  ${head}
  ${block({ title: 'How it works', icon: 'conveyor_belt', body:
    stepper(['Pick the topic', 'Research it', 'Write it', 'You review', 'Publish', 'Track it'], 3) })}
  ${note('Set to publish two articles a month. You can change the pace, or ask for a specific topic any time.')}
  ${grid(`
    ${block({ title: 'Publishing schedule', icon: 'event_repeat', body: `
      <div class="stack">
        <div class="row" style="padding-left:0;padding-right:0"><div class="row__main">
          <div class="row__title">How often</div>
          <div class="row__meta">Two articles per month</div></div>
          <div class="row__side">${btn({ label: 'Change', small: true })}</div></div>
        <div class="row" style="padding-left:0;padding-right:0;border:0"><div class="row__main">
          <div class="row__title">Before publishing</div>
          <div class="row__meta">We show you a draft first</div></div>
          <div class="row__side">${pill('On', 'ok')}</div></div>
      </div>` })}
    ${block({ title: 'Coming up', icon: 'upcoming', flush: true, body: rows([
      { icon: 'edit_note', title: 'How much does attic insulation cost?', meta: 'Researching · due 2 Sept', side: pill('In progress', 'info') },
      { icon: 'schedule', title: 'Signs your insulation has failed', meta: 'Queued · due 16 Sept', side: pill('Queued', 'neutral') }
    ]) })}
  `)}`;
}

export async function map({ api }) {
  const head = pageHead({ eyebrow: 'Website', title: 'Topic map',
    sub: 'The full set of questions your customers ask, and which ones your site already answers.' });
  if (api.isLive) {
    const sitesRes = await api.get('website.sites');
    if (!sitesRes.ok) {
      return `${head}<div data-website-map="live">${block({ body: liveBody(sitesRes, () => '', { what: 'your topic map', icon: 'account_tree' }) })}</div>`;
    }
    const d = sitesRes.data || {};
    const sites = Array.isArray(d.sites) ? d.sites : [];
    const mappedSites = sites.filter(s => s && s.has_topical_map === true);
    const primaryMapped = mappedSites[0] || null;
    const folder = primaryMapped && (primaryMapped.folder || primaryMapped.domain || primaryMapped.slug || null);
    const artRes = (folder && typeof api.getWebsiteArticles === 'function')
      ? await api.getWebsiteArticles(folder).catch(() => ({ ok: false }))
      : { ok: false, kind: 'not_connected' };
    const articles = artRes.ok && Array.isArray(artRes.data?.articles) ? artRes.data.articles : [];

    // Group measured site articles by category/topic cluster (never fabricated volumes)
    const clusterMap = new Map();
    for (const a of articles) {
      const cluster = String(a.category || 'General').trim() || 'General';
      const cur = clusterMap.get(cluster) || { cluster, total: 0, completed: 0, draft: 0 };
      cur.total += 1;
      if (a.bucket === 'completed' || a.stage === 'published') cur.completed += 1;
      else cur.draft += 1;
      clusterMap.set(cluster, cur);
    }
    const clusters = Array.from(clusterMap.values()).sort((a, b) => b.total - a.total);

    if (!mappedSites.length) {
      return `${head}
      <div data-website-map="live">
        ${sites.length ? tiles([
          api.metric({ value: sites.length, display: String(sites.length), state: 'ok', icon: 'language', label: 'Websites on file' }),
          api.metric({ value: 0, display: '0', state: 'neutral', icon: 'account_tree', label: 'With a topic map', note: 'None published yet' })
        ]) : ''}
        ${block({ body: empty({ icon: 'account_tree', title: 'No topic map published here yet',
          note: 'Your topic map appears here once it is ready.' }) })}
      </div>`;
    }

    return `${head}
    <div data-website-map="live">
      ${tiles([
        api.metric({ value: mappedSites.length, display: String(mappedSites.length), state: 'ok', icon: 'account_tree', label: 'Sites with a topic map',
          note: `of ${sites.length} website${sites.length === 1 ? '' : 's'} on file` }),
        ...(clusters.length ? [
          api.metric({ value: clusters.length, display: String(clusters.length), state: 'ok', icon: 'category', label: 'Topics',
            note: primaryMapped.title }),
          api.metric({ value: articles.length, display: String(articles.length), state: 'ok', icon: 'article', label: 'Mapped articles',
            link: { href: '#/content/articles', label: 'Articles' } })
        ] : [])
      ])}
      ${failed(artRes) ? block({ title: `Topics — ${primaryMapped.title}`, icon: 'account_tree', body: couldNotLoad('your topics', { icon: 'account_tree', from: artRes }) }) : ''}
      ${clusters.length ? block({ title: `Topics — ${primaryMapped.title}`, icon: 'account_tree', flush: true,
        action: { label: 'All articles', href: '#/content/articles' },
        body: table({
          cols: [
            { label: 'Topic', key: 'cluster', strong: true },
            { label: 'Articles', key: 'total', num: true },
            { label: 'Completed', key: 'completed', num: true },
            { label: 'In progress / draft', key: 'draft', num: true, mute: true }
          ],
          rows: clusters
        }) }) : ''}
      ${block({ title: 'Your websites', icon: 'language', flush: true,
        action: { label: 'All reports', href: '#/found/reports' },
        body: table({
          cols: [
            { label: 'Website', key: 'title', strong: true },
            { label: 'Topic map', html: true, get: r => pill(r.has_topical_map ? 'Ready' : 'Not published', r.has_topical_map ? 'ok' : 'neutral') },
            { label: 'AI content', html: true, get: r => pill(r.has_ai ? 'Enabled' : 'Off', r.has_ai ? 'ok' : 'neutral') },
            { label: '', html: true, get: r => r.url ? btn({ label: 'Visit', small: true, href: r.url, target: '_blank' }) : '<span class="muted">—</span>' }
          ],
          rows: sites
        }) })}
    </div>`;
  }
  return `
  ${head}
  ${tiles([
    api.metric({ value: 48, display: '48', state: 'ok', icon: 'account_tree', label: 'Topics identified' }),
    api.metric({ value: 19, display: '19', state: 'ok', icon: 'check_circle', label: 'Already covered' }),
    api.metric({ value: 29, display: '29', state: 'warn', icon: 'pending', label: 'Still to write' })
  ])}
  ${block({ flush: true, body: table({
    cols: [
      { label: 'Topic', key: 'topic', strong: true },
      { label: 'Cluster', key: 'cluster', mute: true },
      { label: 'Searches / mo', key: 'vol', num: true },
      { label: 'Status', html: true, get: r => pill(r.status, r.status === 'Live' ? 'ok' : 'neutral') }
    ],
    rows: [
      { topic: 'Attic insulation cost', cluster: 'Cost', vol: 1300, status: 'Live' },
      { topic: 'Spray foam vs fibreglass', cluster: 'Comparison', vol: 880, status: 'Live' },
      { topic: 'Closed cell vs open cell', cluster: 'Comparison', vol: 720, status: 'Planned' },
      { topic: 'Insulation rebates', cluster: 'Money', vol: 590, status: 'Planned' },
      { topic: 'Crawl space insulation', cluster: 'Service', vol: 480, status: 'Live' },
      { topic: 'How long does insulation last', cluster: 'Education', vol: 320, status: 'Planned' }
    ]
  }) })}`;
}

export async function forms({ api }) {
  const head = pageHead({ eyebrow: 'Website', title: 'Forms & inquiries',
    sub: 'What came in through your website forms.' });
  if (api.isLive) {
    const leadsRes = await api.get('leads.list').catch(() => ({ ok: false }));
    const leads = leadsRes.ok && Array.isArray(leadsRes.data?.leads) ? leadsRes.data.leads : [];
    const bySite = new Map();
    for (const l of leads) {
      const site = l.site && l.site !== '—' ? l.site : 'Form without a name';
      const cur = bySite.get(site) || { site, total: 0, latest: l.when || '—' };
      cur.total += 1;
      bySite.set(site, cur);
    }
    const siteRows = Array.from(bySite.values()).sort((a, b) => b.total - a.total);
    return `
    ${head}
    <div data-website-forms="live">
      ${block({ title: 'Inquiries by website', icon: 'contact_page', flush: siteRows.length > 0,
        action: { label: 'All leads', href: '#/customers/leads' },
        body: liveBody(leadsRes, () => siteRows.length
          ? table({
              cols: [
                { label: 'Website / form source', key: 'site', strong: true },
                { label: 'Inquiries received', key: 'total', num: true },
                { label: 'Most recent', key: 'latest', mute: true }
              ],
              rows: siteRows
            })
          : empty({ icon: 'contact_page', title: 'No website form inquiries recorded yet',
              note: 'New inquiries from your website forms appear here and under Customers › Leads.' }),
          { what: 'your website inquiries', icon: 'contact_page' }) })}
      ${block({ title: 'Form checks', icon: 'dynamic_form',
        body: empty({ icon: 'dynamic_form', title: 'No form checks yet',
          note: 'Once we test your forms for you, the results appear here.' }) })}
    </div>`;
  }
  return `
  ${head}
  ${note('We test every form automatically. If one ever stops delivering, you get a text the same day — a silent broken form is the most expensive thing on a website.')}
  ${block({ flush: true, body: table({
    cols: [
      { label: 'Form', key: 'form', strong: true },
      { label: 'On page', key: 'page', mute: true },
      { label: 'Delivers to', key: 'to', mute: true },
      { label: 'Last test', key: 'tested', mute: true },
      { label: 'Status', html: true, get: r => pill(r.ok ? 'Working' : 'Broken', r.ok ? 'ok' : 'bad') }
    ],
    rows: [
      { form: 'Get a quote', page: '/contact', to: 'you + your phone', tested: 'today', ok: true },
      { form: 'Free estimate', page: '/', to: 'you + your phone', tested: 'today', ok: true },
      { form: 'Book a callback', page: '/services', to: 'you', tested: 'today', ok: true }
    ]
  }) })}`;
}

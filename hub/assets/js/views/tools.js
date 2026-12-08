/* YOUR TOOLS — the business's own registered canvas pages (GET /api/biz/v1/registry/pages).
   Every link is /pages/<file> on this business's own host, built by the tools.pages adapter from a validated
   bare file name. Nothing here ever links to claude.ai, claude.site or another business. */

import { pageHead, block, row, empty, esc, icon, liveBody } from '../ui.js';

export async function index({ api }) {
  const res = await api.get('tools.pages');   // same cached read the menu used; a failure says so, never a blank
  return `
  ${pageHead({ eyebrow: 'Your Tools', title: 'Your Tools', sub: 'The pages and tools built for your business.' })}
  ${block({ body: liveBody(res, d => d.pages.length ? d.pages.map(t => row({
      icon: 'apps', title: t.label, meta: t.section ? t.section : '',
      side: `<a class="btn btn--ghost" href="${esc(t.url)}" target="_blank" rel="noopener">${icon('open_in_new')}Open</a>`
    })).join('')
    : empty({ icon: 'apps', title: 'No tools yet', note: 'Pages built for your business will be listed here.' }),
    { what: 'your tools', icon: 'apps' }) })}`;
}

export async function page({ page: p }) {
  const t = p.tool;
  if (!t) return empty({ icon: 'apps', title: 'This tool is not on your menu' });
  return `
  ${pageHead({ eyebrow: 'Your Tools', title: t.label, sub: 'Opens in its own page.',
    actions: [{ label: 'Open', kind: 'primary', icon: 'open_in_new', href: t.url }] })}
  ${block({ body: row({ icon: 'apps', title: t.label, meta: t.section || 'Your tool',
      side: `<a class="btn btn--primary" href="${esc(t.url)}" target="_blank" rel="noopener">${icon('open_in_new')}Open ${esc(t.label)}</a>` }) })}`;
}

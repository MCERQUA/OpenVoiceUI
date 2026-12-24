/* SUPPORT — per-tenant support tickets (wired from /api/biz/v1/support/tickets,
   which reads strictly this tenant's Anchored feed-inbound/support-tickets.json slice). */

import { pageHead, tiles, block, empty, rows, table, pill, liveBody, note } from '../ui.js';
import { filterSet } from '../filters.js';
import { shortDay } from '../dates.js';

/* A ticket is named by its subject: the owner's own words when the feed has them (owner_title), else the ticket's title.
   A ticket with neither says what kind of request it is and when it was made. So does one whose title is the agents'
   note to each other (a file, an address of theirs, server talk): that is no subject an owner could read. */
const AGENT_TALK = /\b[\w-]+\.(json|html|bak|md|py|js|sh)\b|@mesh\b|\bpack:\w+|\b(postiz|oneup|endpoint)\b|\bAPI\b/i;
const kindOf = r => (r.urgent || r.tag === 'URGENT' ? 'Urgent request' : r.tag === 'UPDATE' || r.section === 'update' ? 'Update' : 'Request');
const titleFor = r => {
  const title = String(r.title ?? '').trim();
  const subject = String(r.owner_title ?? '').trim() || (AGENT_TALK.test(title) ? '' : title);
  if (subject) return subject;
  const day = shortDay(r.added);
  return day ? `${kindOf(r)} from ${day}` : kindOf(r);
};

const ticketPill = r =>
  r.status !== 'open' ? pill('Closed', 'neutral')
  : r.urgent ? pill('Urgent', 'bad')
  : pill('Open', 'info');

export async function overview({ api }) {
  const head = pageHead({ eyebrow: 'Support', title: 'Support',
    sub: 'Open tickets and requests tracked for your business.',
    actions: [{ label: 'Ask for help', kind: 'primary', icon: 'add', create: 'ticket' }] });
  if (!api || !api.isLive) {
    return `
    ${head}
    ${tiles([
      api.unknownMetric('Open tickets', { note: 'No tickets recorded yet' }, { icon: 'confirmation_number' })
    ])}
    ${block({ title: 'Recent tickets', icon: 'confirmation_number', body:
      empty({ icon: 'confirmation_number', title: 'No support tickets yet', note: 'Support requests opened for your business will appear here.' }) })}`;
  }

  const res = await api.get('support.tickets');
  const notReady = !res.ok && (res.status === 404 || res.kind === 'not_connected');
  if (notReady) {
    return `
    ${head}
    <div data-support-overview="live">
      ${tiles([
        api.unknownMetric('Open tickets', { note: 'Support tickets are not shown here yet' }, { icon: 'confirmation_number' })
      ])}
      ${block({ title: 'Recent tickets', icon: 'confirmation_number', body:
        empty({ icon: 'confirmation_number', title: 'No support tickets yet',
          note: 'Your open and closed support requests will appear here.' }) })}
    </div>`;
  }

  const d = res.ok ? res.data : null;
  const c = d ? d.counts : null;
  return `
  ${head}
  <div data-support-overview="live">
    ${d ? tiles([
      api.metric({
        value: c.open, display: String(c.open),
        state: c.urgent > 0 ? 'warn' : c.open > 0 ? 'info' : 'ok',
        icon: 'confirmation_number', label: 'Open tickets',
        note: c.urgent > 0 ? `${c.urgent} urgent · ${c.closed} closed` : `${c.closed} closed`,
        link: { href: '#/support/tickets', label: 'All tickets' }
      })
    ]) : ''}
    ${block({ title: 'Recent tickets', icon: 'confirmation_number', flush: Boolean(d && d.items.length),
      action: { label: 'All tickets', href: '#/support/tickets' },
      body: liveBody(res, data => data.items.length
        ? rows(data.items.slice(0, 8).map(t => ({
            icon: t.urgent ? 'priority_high' : 'confirmation_number',
            title: titleFor(t),
            meta: `Number ${t.id}`,
            side: ticketPill(t)
          })))
        : empty({ icon: 'confirmation_number', title: 'No support tickets yet',
            note: 'Support requests opened for your business will appear here.' }),
        { what: 'your support tickets', icon: 'confirmation_number' }) })}
  </div>`;
}

export async function tickets({ api } = {}) {
  const live = Boolean(api && api.isLive);
  const head = pageHead({ eyebrow: 'Support', title: 'Tickets',
    sub: 'Every support request for your business, open and closed.',
    actions: [{ label: 'Ask for help', kind: 'primary', icon: 'add', create: 'ticket' }] });
  if (!live) {
    return `
    ${head}
    ${block({ body: empty({ icon: 'confirmation_number', title: 'No support tickets yet',
      note: 'Open and closed support requests for your business will appear here.' }) })}`;
  }

  const res = await api.get('support.tickets');
  const notReady = !res.ok && (res.status === 404 || res.kind === 'not_connected');
  if (notReady) {
    return `
    ${head}
    <div data-support-tickets="live">
      ${block({ body: empty({ icon: 'confirmation_number', title: 'No support tickets yet',
        note: 'Your open and closed support requests will appear here.' }) })}
    </div>`;
  }

  const d = res.ok ? res.data : null;
  const c = d ? d.counts : null;
  const set = filterSet('tickets', [
    { label: 'All' },
    { label: 'Open', test: t => t.status === 'open' },
    { label: 'Urgent', test: t => t.status === 'open' && t.urgent },
    { label: 'Closed', test: t => t.status !== 'open' }
  ], d?.items || []);
  return `
  ${head}
  <div data-support-tickets="live">
    ${d && c.total > 0 ? set.bar : ''}
    ${d && d.capped ? note('Showing your 100 newest tickets.') : ''}
    ${block({ flush: Boolean(d && d.items.length), body: liveBody(res, data => data.items.length
      ? table({
          cols: [
            { label: 'Request', strong: true, get: titleFor },
            { label: 'Status', html: true, get: r => ticketPill(r) },
            { label: 'Number', key: 'id', mute: true }
          ],
          rows: data.items, rowAttrs: set.attrs
        })
      : empty({ icon: 'confirmation_number', title: 'No support tickets yet',
          note: 'Open and closed support requests for your business will appear here.' }),
      { what: 'your support tickets', icon: 'confirmation_number' }) })}
  </div>`;
}

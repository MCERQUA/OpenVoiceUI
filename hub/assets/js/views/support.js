/* SUPPORT — per-tenant support tickets (wired from /api/biz/v1/support/tickets,
   which reads strictly this tenant's Anchored feed-inbound/support-tickets.json slice). */

import { pageHead, tiles, block, empty, rows, table, pill, filterbar, liveBody, note } from '../ui.js';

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
      api.unknownMetric('Open tickets', { note: 'No tickets recorded yet' }, { icon: 'confirmation_number' }),
      api.unknownMetric('Avg response time', { note: 'No tickets recorded yet' }, { icon: 'schedule' }),
      api.unknownMetric('Satisfaction', { note: 'No ratings recorded yet' }, { icon: 'sentiment_satisfied' })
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
        api.unknownMetric('Open tickets', { note: 'No support ticket feed published yet' }, { icon: 'confirmation_number' }),
        api.unknownMetric('Avg response time', { note: 'Not measured yet' }, { icon: 'schedule' }),
        api.unknownMetric('Satisfaction', { note: 'No ratings recorded yet' }, { icon: 'sentiment_satisfied' })
      ])}
      ${block({ title: 'Recent tickets', icon: 'confirmation_number', body:
        empty({ icon: 'confirmation_number', title: 'No support tickets yet',
          note: 'Open and closed support requests for your business will appear here once published.' }) })}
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
      }),
      api.unknownMetric('Avg response time', { note: 'Not measured yet' }, { icon: 'schedule' }),
      api.unknownMetric('Satisfaction', { note: 'No ratings recorded yet' }, { icon: 'sentiment_satisfied' })
    ]) : ''}
    ${block({ title: 'Recent tickets', icon: 'confirmation_number', flush: Boolean(d && d.items.length),
      action: { label: 'All tickets', href: '#/support/tickets' },
      body: liveBody(res, data => data.items.length
        ? rows(data.items.slice(0, 8).map(t => ({
            icon: t.urgent ? 'priority_high' : 'confirmation_number',
            title: t.title,
            meta: [`#${t.id}`, t.tag, t.added !== '—' ? t.added : null].filter(Boolean).join(' · '),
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
        note: 'Open and closed support requests for your business will appear here once published.' }) })}
    </div>`;
  }

  const d = res.ok ? res.data : null;
  const c = d ? d.counts : null;
  return `
  ${head}
  <div data-support-tickets="live">
    ${d && c.total > 0 ? filterbar([
      { label: 'All', count: c.total },
      { label: 'Open', count: c.open },
      { label: 'Urgent', count: c.urgent },
      { label: 'Closed', count: c.closed }
    ]) : ''}
    ${d && d.capped ? note('Showing your 100 newest tickets.') : ''}
    ${block({ flush: Boolean(d && d.items.length), body: liveBody(res, data => data.items.length
      ? table({
          cols: [
            { label: 'ID', key: 'id', mute: true },
            { label: 'Tag', html: true, get: r => pill(r.tag, r.urgent ? 'bad' : 'neutral') },
            { label: 'Request', key: 'title', strong: true },
            { label: 'Status', html: true, get: r => ticketPill(r) },
            { label: 'Added', key: 'added', mute: true }
          ],
          rows: data.items
        })
      : empty({ icon: 'confirmation_number', title: 'No support tickets yet',
          note: 'Open and closed support requests for your business will appear here.' }),
      { what: 'your support tickets', icon: 'confirmation_number' }) })}
  </div>`;
}

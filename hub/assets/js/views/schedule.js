/* SCHEDULE ("Calendar" in the nav) — operational jobs and calendar events.
   Live mode reads /api/biz/v1/job (scheduled_at) + /api/biz/v1/event (read-only,
   tenant-scoped server side). Fixture mode draws the honest empty month grid. */

import { pageHead, block, tiles, note, filterbar, calendar as calGrid, empty, table, pill, liveBody } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';

const MONTH_NAMES = ['January','February','March','April','May','June','July',
  'August','September','October','November','December'];

function isoDate(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

export async function overview({ api }) {
  const now = new Date();
  const year = now.getFullYear();
  const month = now.getMonth();
  const todayDay = now.getDate();
  const todayIso = isoDate(now);
  const weekEnd = new Date(now.getTime() + 7 * 86400000);
  const weekEndIso = isoDate(weekEnd);

  if (!api || !api.isLive) {
    return `
    ${pageHead({ eyebrow: 'Calendar', title: 'Schedule',
      sub: 'Appointments and bookings for the business — not marketing content.',
      actions: [{ label: 'New appointment', kind: 'primary', icon: 'add', create: 'appointment' }] })}
    ${tiles([
      api.unknownMetric('Today', { note: 'No appointments scheduled yet' }, { icon: 'today' }),
      api.unknownMetric('This week', { note: 'No appointments scheduled yet' }, { icon: 'date_range' }),
      api.unknownMetric('No-shows this month', { note: 'No appointments recorded yet' }, { icon: 'event_busy' })
    ])}
    ${filterbar([{ label: 'Month' }, { label: 'Week' }, { label: 'List' }])}
    ${note('No appointments scheduled yet. Click + on any day to add one, or ask your agent to add bookings to your calendar.', 'info')}
    ${block({ title: `${MONTH_NAMES[month]} ${year}`, icon: 'calendar_month', body: calGrid({
      year, month, today: todayDay, items: [], clickable: true
    }) })}`;
  }

  const res = await api.get('schedule.items');
  if (!res.ok) {
    return `
    ${pageHead({ eyebrow: 'Calendar', title: 'Schedule',
      sub: 'Scheduled jobs and calendar events for your business.',
      actions: [{ label: 'New appointment', kind: 'primary', icon: 'add', create: 'appointment' }] })}
    ${block({ body: liveBody(res, () => '', { what: 'your schedule', icon: 'calendar_month' }) })}`;
  }

  const d = res.data;
  const allItems = d.items || [];
  const todayCount = allItems.filter(it => it.date === todayIso).length;
  const weekCount = allItems.filter(it => it.date >= todayIso && it.date <= weekEndIso).length;

  const monthPrefix = `${year}-${String(month + 1).padStart(2, '0')}-`;
  const monthGridItems = allItems
    .filter(it => it.date.startsWith(monthPrefix))
    .map(it => ({
      day: Number(it.date.slice(8, 10)),
      label: it.time ? `${it.time} ${it.title}` : it.title,
      kind: it.kind,
      icon: it.source === 'job' ? 'construction' : 'event'
    }));

  const listBody = allItems.length
    ? table({
        cols: [
          { label: 'Date', key: 'date', strong: true },
          { label: 'Time', key: 'time', mute: true, get: r => r.time || '—' },
          { label: 'Item', key: 'title', strong: true },
          { label: 'Type', html: true, get: r => pill(r.type, r.source === 'job' ? 'info' : 'neutral') },
          { label: 'Details', key: 'meta', mute: true, get: r => r.meta || '—' }
        ],
        rows: allItems
      })
    : empty({ icon: 'calendar_month', title: 'Nothing scheduled yet',
        note: 'Scheduled jobs and calendar events recorded for your business will appear here.' });

  return `
  ${pageHead({ eyebrow: 'Calendar', title: 'Schedule',
    sub: 'Scheduled jobs and calendar events for your business.',
    actions: [{ label: 'New appointment', kind: 'primary', icon: 'add', create: 'appointment' }] })}
  ${tiles([
    api.metric({ value: todayCount, display: String(todayCount), state: 'ok', icon: 'today', label: 'Today',
      note: todayCount === 1 ? '1 item scheduled today' : `${todayCount} items scheduled today` }),
    api.metric({ value: weekCount, display: String(weekCount), state: 'ok', icon: 'date_range', label: 'Next 7 days',
      note: `${d.counts.jobs} job${d.counts.jobs === 1 ? '' : 's'} · ${d.counts.events} event${d.counts.events === 1 ? '' : 's'} total` }),
    api.metric({ value: d.counts.total, display: String(d.counts.total), state: 'ok', icon: 'calendar_month', label: 'Total scheduled',
      note: 'From your jobs and calendar events' })
  ])}
  <div data-schedule-calendar="live">
    ${block({ title: `${MONTH_NAMES[month]} ${year}`, icon: 'calendar_month', body: calGrid({
      year, month, today: todayDay, items: monthGridItems, clickable: false
    }) })}
  </div>
  <div data-schedule-list="live">
    ${block({ title: 'Scheduled jobs & events', icon: 'event', flush: allItems.length > 0, body: listBody })}
  </div>`;
}

export async function appointments({ api } = {}) {
  const connRes = api && api.isLive && typeof api.connectorStates === 'function'
    ? await api.connectorStates()
    : { ok: true, byId: { booking_calendar: { id: 'booking_calendar', connected: false } } };
  return `
  ${pageHead({ eyebrow: 'Calendar', title: 'Appointments',
    sub: 'Every booking, past and upcoming, in one list.' })}
  ${connectorCard('booking_calendar', resolveConnectorState(connRes, 'booking_calendar', false))}`;
}

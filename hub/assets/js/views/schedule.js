/* SCHEDULE ("Calendar" in the nav) — operational jobs and calendar events.
   Live mode reads /api/biz/v1/job (scheduled_at) + /api/biz/v1/event (read-only,
   tenant-scoped server side). Fixture mode draws the honest empty month grid. */

import { clockTime } from '../clock.js';
import { pageHead, block, tiles, note, filterbar, calendar as calGrid, empty, table, pill, liveBody } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';
import { todayKey, zoneNote } from '../dates.js';
import { sayDay } from '../say.js';

const MONTH_NAMES = ['January','February','March','April','May','June','July',
  'August','September','October','November','December'];

function isoDate(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

/* Today is the business's day. Asked after the first read, which is what learns the business's zone. */
function today() {
  const now = new Date(`${todayKey()}T12:00:00`);
  return { year: now.getFullYear(), month: now.getMonth(), todayDay: now.getDate(), todayIso: isoDate(now),
    weekEndIso: isoDate(new Date(now.getTime() + 6 * 86400000)) };      // today and the six days after it
}

export async function overview({ api }) {

  if (!api || !api.isLive) {
    const { year, month, todayDay } = today();
    return `
    ${pageHead({ eyebrow: 'Calendar', title: 'Calendar',
      sub: 'Your appointments and bookings.',
      actions: [{ label: 'New appointment', kind: 'primary', icon: 'add', create: 'appointment' }] })}
    ${tiles([
      api.unknownMetric('Today', { note: 'No appointments scheduled yet' }, { icon: 'today' }),
      api.unknownMetric('This week', { note: 'No appointments scheduled yet' }, { icon: 'date_range' }),
      api.unknownMetric('No-shows this month', { note: 'No appointments recorded yet' }, { icon: 'event_busy' })
    ])}
    ${filterbar([{ label: 'Month' }, { label: 'Week' }, { label: 'List' }])}
    ${note('No appointments scheduled yet. Tap a day to add one, or ask your agent to add it.', 'info')}
    ${block({ title: `${MONTH_NAMES[month]} ${year}`, icon: 'calendar_month', body: calGrid({
      year, month, today: todayDay, items: [], clickable: true
    }) })}`;
  }

  const res = await api.get('schedule.items');
  if (!res.ok) {
    return `
    ${pageHead({ eyebrow: 'Calendar', title: 'Calendar',
      sub: 'Your booked jobs and visits.',
      actions: [{ label: 'New appointment', kind: 'primary', icon: 'add', create: 'appointment' }] })}
    ${block({ body: liveBody(res, () => '', { what: 'your schedule', icon: 'calendar_month' }) })}`;
  }

  const { year, month, todayDay, todayIso, weekEndIso } = today();
  const d = res.data;
  const allItems = d.items || [];
  const inWeek = allItems.filter(it => it.date >= todayIso && it.date <= weekEndIso);
  const inDay = inWeek.filter(it => it.date === todayIso);
  const todayCount = inDay.length, weekCount = inWeek.length;
  const what = list => {
    const jobs = list.filter(it => it.source === 'job').length, other = list.length - jobs;
    return !list.length ? 'Nothing planned'
      : [jobs && `${jobs} job${jobs === 1 ? '' : 's'}`, other && `${other} other date${other === 1 ? '' : 's'}`].filter(Boolean).join(' · ');
  };

  const monthPrefix = `${year}-${String(month + 1).padStart(2, '0')}-`;
  const monthGridItems = allItems
    .filter(it => it.date.startsWith(monthPrefix))
    .map(it => ({
      id: it.id,
      day: Number(it.date.slice(8, 10)),
      label: it.time ? `${clockTime(it.time)} ${it.title}` : it.title,
      kind: it.kind,
      icon: it.source === 'job' ? 'construction' : 'event'
    }));

  const listBody = allItems.length
    ? table({
        cols: [
          { label: 'Date', strong: true, get: r => sayDay(r.date) || '—' },
          { label: 'Time', key: 'time', mute: true, get: r => clockTime(r.time) || '—' },
          { label: 'What', key: 'title', strong: true },
          { label: 'Type', html: true, get: r => pill(r.type, r.source === 'job' ? 'info' : 'neutral') },
          { label: 'Details', key: 'meta', mute: true, get: r => r.meta || '—' }
        ],
        rows: allItems
      })
    : empty({ icon: 'calendar_month', title: 'Nothing scheduled yet',
        note: 'Scheduled jobs and calendar events recorded for your business will appear here.' });

  return `
  ${pageHead({ eyebrow: 'Calendar', title: 'Calendar',
    sub: 'Your booked jobs and visits.',
    actions: [{ label: 'New appointment', kind: 'primary', icon: 'add', create: 'appointment' }] })}
  ${zoneNote() ? note(zoneNote(), 'info') : ''}
    ${tiles([
    api.metric({ value: todayCount, display: String(todayCount), state: 'ok', icon: 'today', label: 'Today',
      note: what(inDay) }),
    api.metric({ value: weekCount, display: String(weekCount), state: 'ok', icon: 'date_range', label: 'Next 7 days',
      note: what(inWeek) }),
    api.metric({ value: d.counts.total, display: String(d.counts.total), state: 'ok', icon: 'calendar_month', label: 'On your calendar in all',
      note: what(allItems) })
  ])}
  <div data-schedule-calendar="live">
    ${block({ title: `${MONTH_NAMES[month]} ${year}`, icon: 'calendar_month', body: calGrid({
      year, month, today: todayDay, items: monthGridItems, clickable: false,
      none: allItems.length ? 'Nothing this month. The other dates are in the list below.' : 'Nothing this month.'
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
  ${pageHead({ eyebrow: 'Calendar', title: 'Online booking',
    sub: 'Customers pick a time themselves. The appointments you have are on your calendar.',
    actions: [{ label: 'Open your calendar', icon: 'calendar_month', href: '#/schedule' }] })}
  ${connectorCard('booking_calendar', resolveConnectorState(connRes, 'booking_calendar', false))}`;
}

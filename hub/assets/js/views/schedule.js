/* SCHEDULE ("Calendar" in the nav) — operational appointments/bookings.
   Distinct from Content > Calendar, which is the marketing content calendar.
   No booking/appointments system exists anywhere yet, so — same treatment as
   Content > Calendar — this draws the real, empty month grid (zero
   fabricated events) rather than a notConnected() card, so the structure is
   visible without faking a single booking. */

import { pageHead, block, tiles, note, filterbar, calendar as calGrid, empty } from '../ui.js';

const MONTH_NAMES = ['January','February','March','April','May','June','July',
  'August','September','October','November','December'];

export async function overview({ api }) {
  const now = new Date();
  return `
  ${pageHead({ eyebrow: 'Calendar', title: 'Schedule',
    sub: 'Appointments and bookings for the business — not marketing content.',
    actions: [{ label: 'New appointment', kind: 'primary', icon: 'add' }] })}
  ${tiles([
    api.unknownMetric('Today', { note: 'No appointments scheduled yet' }, { icon: 'today' }),
    api.unknownMetric('This week', { note: 'No appointments scheduled yet' }, { icon: 'date_range' }),
    api.unknownMetric('No-shows this month', { note: 'No appointments recorded yet' }, { icon: 'event_busy' })
  ])}
  ${filterbar([{ label: 'Month' }, { label: 'Week' }, { label: 'List' }])}
  ${note('No appointments scheduled yet. Click + on any day to add one, or ask your agent to add bookings to your calendar.', 'info')}
  ${block({ title: `${MONTH_NAMES[now.getMonth()]} ${now.getFullYear()}`, icon: 'calendar_month', body: calGrid({
    year: now.getFullYear(), month: now.getMonth(), today: now.getDate(), items: [], clickable: true
  }) })}`;
}

export async function appointments() {
  return `
  ${pageHead({ eyebrow: 'Calendar', title: 'Appointments',
    sub: 'Every booking, past and upcoming, in one list.' })}
  ${block({ body: empty({ icon: 'calendar_month', title: 'No appointments scheduled yet',
    note: 'Upcoming and past bookings for your business will appear here.' }) })}`;
}

/* SUPPORT — a real ticket system, distinct from Ask (which is the agent
   chat / requests feed). A ticket system already exists elsewhere in
   JamBot's infrastructure but has never been surfaced into JamDash. */

import { pageHead, tiles, block, empty } from '../ui.js';

export async function overview({ api }) {
  return `
  ${pageHead({ eyebrow: 'Support', title: 'Support',
    sub: 'Open tickets and how quickly they’re handled.' })}
  ${tiles([
    api.unknownMetric('Open tickets', { note: 'No tickets recorded yet' }, { icon: 'confirmation_number' }),
    api.unknownMetric('Avg response time', { note: 'No tickets recorded yet' }, { icon: 'schedule' }),
    api.unknownMetric('Satisfaction', { note: 'No ratings recorded yet' }, { icon: 'sentiment_satisfied' })
  ])}
  ${block({ title: 'Recent tickets', icon: 'confirmation_number', body:
    empty({ icon: 'confirmation_number', title: 'No support tickets yet', note: 'Support requests opened for your business will appear here.' }) })}`;
}

export async function tickets() {
  return `
  ${pageHead({ eyebrow: 'Support', title: 'Tickets',
    sub: 'Every support request, open and closed.',
    actions: [{ label: 'New ticket', kind: 'primary', icon: 'add' }] })}
  ${block({ body: empty({ icon: 'confirmation_number', title: 'No support tickets yet',
    note: 'Open and closed support requests for your business will appear here.' }) })}`;
}

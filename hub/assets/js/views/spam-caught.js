/* PLAN > SPAM — the "what we caught" half of the spam page, shown ABOVE the checklist.
   One section per way spam reaches a business: website forms, email, texts, phone calls.
   Rule: real per-business numbers, or an honest "not tracked yet" — never a made-up zero (host 444).
   Only website-form spam is captured by the backend today (platform leads with status "spam"); email, texts and
   calls have no capture behind them, so they say so in plain words. Server data only, no browser storage. */
import { block, rows, pill, esc, empty, liveBody } from '../ui.js';
import * as plan from './plan.js';

const num = v => typeof v === 'number' && Number.isFinite(v);

/** The four sections as HTML. res = api.get('spam.caught'). */
export function spamCaught(res) {
  const forms = liveBody(res, data => {
    const f = data && data.forms;
    if (!f || !num(f.count)) return empty({ icon: 'edit_note', title: "Form spam isn't connected yet",
      note: 'Spam caught on your website forms will show here once it is switched on.' });
    if (f.count === 0) return empty({ icon: 'edit_note', title: 'No spam form entries caught',
      note: 'Nothing on your website forms has been marked as spam so far.' });
    const list = (f.recent || []).slice(0, 25);
    const head = { icon: 'shield', title: `${f.count} ${f.count === 1 ? 'entry' : 'entries'} caught as spam`,
      meta: 'Kept out of your leads. Real enquiries are not affected.', wrap: true, side: pill(String(f.count), 'warn') };
    return rows([head, ...list.map(r => ({ icon: 'block', title: r.name, meta: `${r.kind} on ${r.site} · ${r.when}`, wrap: true, side: pill('Spam', 'warn') }))]);
  }, { what: 'spam caught on your website forms', icon: 'edit_note' });

  const notTracked = (ic, title, note) => empty({ icon: ic, title, note });
  return `<div class="spamcaught">
    ${block({ title: 'Spam from your website forms', icon: 'edit_note', flush: true, body: forms })}
    ${block({ title: 'Spam email', icon: 'mail', body: notTracked('mail', "Spam email isn't counted yet",
      'Nothing is shown here rather than a made-up number. Your checklist below covers how to cut it down.') })}
    ${block({ title: 'Spam texts', icon: 'sms', body: notTracked('sms', "Spam texts aren't counted yet",
      'Nothing is shown here rather than a made-up number. Your checklist below covers how to cut them down.') })}
    ${block({ title: 'Spam phone calls', icon: 'call', body: notTracked('call', 'No spam calls recorded yet',
      "Call screening isn't switched on for your business, so blocked and flagged callers can't be listed yet. Your checklist below covers how to cut them down.") })}
  </div>`;
}

/** Split a pageHead() string from the rest of a view's HTML by counting <div> depth (no regex guess). */
export function splitPageHead(html) {
  const start = html.indexOf('<div class="page__head">');
  if (start < 0) return ['', html];
  let depth = 0; const re = /<(\/?)div\b[^>]*>/g; re.lastIndex = start; let m;
  while ((m = re.exec(html))) {
    depth += m[1] ? -1 : 1;
    if (depth === 0) return [html.slice(0, re.lastIndex), html.slice(re.lastIndex)];
  }
  return ['', html];
}

/** The Spam page: heading, what we caught (four sections), then the checklist. */
export async function spamPage(ctx) {
  const [caughtRes, checklist] = await Promise.all([ctx.api.get('spam.caught'), plan.spam(ctx)]);
  const [head, rest] = splitPageHead(checklist);
  return `${head}${spamCaught(caughtRes)}${rest}`;
}

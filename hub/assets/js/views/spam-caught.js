/* PLAN > SPAM — the "what we caught" half of the spam page, shown ABOVE the checklist.
   One section per way spam reaches a business: website forms, email, texts, phone calls.
   Rule: real per-business numbers, or an honest "not tracked yet" — never a made-up zero (host 444).
   Only website-form spam is captured by the backend today (platform leads with status "spam"); email, texts and
   calls have no capture behind them, so they say so in plain words. Server data only, no browser storage. */
import { block, rows, pill, esc, empty, liveBody } from '../ui.js';
import * as plan from './plan.js';

const num = v => typeof v === 'number' && Number.isFinite(v);

/** Spam phone calls section from api.get('spam.calls'): real counts + newest flagged calls, or an honest state. */
export function callsBody(res) {
  if (!res || !res.ok) {
    if (res && res.status === 404) return empty({ icon: 'call', title: 'No spam calls recorded yet',
      note: "There is no recorded business line on your account yet, so calls can't be listed. Your checklist below covers how to cut them down." });
    return empty({ icon: 'call', title: "Can't show your calls right now", note: 'Nothing is lost — try again in a minute.' });
  }
  const d = res.data, c = d.counts;
  if (!d.screened) return empty({ icon: 'call', title: `${c.total} ${c.total === 1 ? 'call' : 'calls'} recorded, none screened yet`,
    note: 'Calls are being logged, but nothing has checked them for spam yet, so no number is shown rather than a made-up zero.' });
  const summary = { icon: 'call', title: `${c.spam + c.sales} of ${c.screened} screened calls flagged`,
    meta: `${c.spam} spam, ${c.sales} sales pitches, ${c.kept} kept as real, ${c.skipped_other} too short or silent to judge.`, wrap: true, side: pill(String(c.spam + c.sales), c.spam + c.sales ? 'warn' : 'ok') };
  return rows([summary, ...d.recent.map(r => ({ icon: 'phone_missed', title: `${r.reason} from a number ending ${r.last4}`,
    meta: `${r.when}${r.seconds !== null ? ` · ${r.seconds}s` : ''}`, wrap: true, side: pill('Flagged', 'warn') }))]);
}

/** The four sections as HTML. res = api.get('spam.caught'), callsRes = api.get('spam.calls'). */
export function spamCaught(res, callsRes) {
  let seeAll = null;
  const forms = liveBody(res, data => {
    const f = data && data.forms;
    if (!f || !num(f.count)) return empty({ icon: 'edit_note', title: "Form spam isn't connected yet",
      note: 'Spam caught on your website forms will show here once it is switched on.' });
    if (f.count === 0) return empty({ icon: 'edit_note', title: 'No spam form entries caught',
      note: 'Nothing on your website forms has been marked as spam so far.' });
    seeAll = { label: `See all ${f.count}`, href: '#/plan/spam-folder' };
    const head = { icon: 'shield', title: `${f.count} ${f.count === 1 ? 'entry' : 'entries'} caught as spam`,
      meta: 'Kept out of your leads. Open the Spam folder to see each one, or to put a real enquiry back.', wrap: true, side: pill(String(f.count), 'warn') };
    return rows([head, ...f.recent.map(r => ({ icon: 'block', title: r.name || r.email || r.phone || 'Unnamed entry',
      meta: `${[r.form, r.site].filter(Boolean).join(' on ')} · ${r.when}`, wrap: true, side: pill('Spam', 'warn') }))]);
  }, { what: 'spam caught on your website forms', icon: 'edit_note' });

  const notTracked = (ic, title, note) => empty({ icon: ic, title, note });
  return `<div class="spamcaught">
    ${block({ title: 'Spam from your website forms', icon: 'edit_note', flush: true, action: seeAll, body: forms })}
    ${block({ title: 'Spam email', icon: 'mail', body: notTracked('mail', "Spam email isn't counted yet",
      'Nothing is shown here rather than a made-up number. Your checklist below covers how to cut it down.') })}
    ${block({ title: 'Spam texts', icon: 'sms', body: notTracked('sms', "Spam texts aren't counted yet",
      'Nothing is shown here rather than a made-up number. Your checklist below covers how to cut them down.') })}
    ${block({ title: 'Spam phone calls', icon: 'call', flush: true, body: callsBody(callsRes) })}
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
  const [caughtRes, callsRes, checklist] = await Promise.all([ctx.api.get('spam.caught'), ctx.api.get('spam.calls'), plan.spam(ctx)]);
  const [head, rest] = splitPageHead(checklist);
  return `${head}${spamCaught(caughtRes, callsRes)}${rest}`;
}

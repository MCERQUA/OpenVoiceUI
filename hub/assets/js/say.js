/* How a day is said to an owner in a sentence. The words themselves are written once, in dates.js ("today",
   "3 days ago", "Dec 24"), and always in the business's own days. Never 2026-07-26, never "2026-12". */

import { dayWords, localParts, MONTHS_LONG, todayKey } from './dates.js';
import { clockTime } from './clock.js';

/** '' when there is no date to say. */
export const sayDay = (value, now = new Date()) => dayWords(value, now);

/** 'YYYY-MM' -> "December" (or "December 2025"). */
export function sayMonth(value, now = new Date()) {
  const m = /^(\d{4})-(\d{2})/.exec(String(value || ''));
  const name = m ? MONTHS_LONG[Number(m[2]) - 1] : null;
  return !name ? '' : m[1] === todayKey(now).slice(0, 4) ? name : `${name} ${m[1]}`;
}

/** How long ago the page's figures were read: "just now", "5 minutes ago", "2 hours ago", then the day. */
export function sayAgo(value, now = new Date()) {
  const t = Date.parse(value);
  if (!Number.isFinite(t) || !dayWords(value, now)) return '';
  const min = Math.floor((now.getTime() - t) / 60000);
  if (min < 2) return 'just now';
  if (min < 60) return `${min} minutes ago`;
  if (min < 24 * 60) {
    const h = Math.floor(min / 60);
    return h === 1 ? '1 hour ago' : `${h} hours ago`;
  }
  return sayDay(value, now);
}

/** When a figure was read, to the minute: "9:40 AM", "9:40 AM yesterday", or the day for anything older. */
export function sayAsOf(value, now = new Date()) {
  const day = sayDay(value, now), at = localParts(value);
  if (!day || at.h === null) return day;
  const time = clockTime(`${at.h}:${String(at.min).padStart(2, '0')}`);
  return day === 'today' ? time : day === 'yesterday' ? `${time} yesterday` : day;
}

/** The adapters hand some views a ready-made phrase ("today, 8:04 AM", "3 days ago"): the same words, no time of day. */
export function sayWhen(phrase, now = new Date()) {
  const s = String(phrase || '').trim();
  if (!s || s === '—') return '';
  if (/^today\b/i.test(s)) return 'today';
  return /^\d{4}-\d{2}-\d{2}/.test(s) ? sayDay(s, now) : s;
}

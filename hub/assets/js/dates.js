/* Days and months are the owner's, never UTC. The one place a stored value becomes a calendar day.

   Zone: the business's time zone when its company record has a real one, else the browser's.
   A value with no time is that day; a time with no offset is already local; a time with an offset is moved
   into the zone first. Same rules as the server (services/biz/rules.py). */

export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export const MONTHS_LONG = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
  'September', 'October', 'November', 'December'];

const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
const LOCAL_TIME = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?$/;

let zone = null;          // the business's, once read; memory only
let report;               // what the server said about it; undefined = not asked yet, null = it did not say
const formats = new Map();

function formatFor(tz) {
  if (!formats.has(tz)) {
    formats.set(tz, new Intl.DateTimeFormat('en-US', { timeZone: tz, hourCycle: 'h23', year: 'numeric',
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }));
  }
  return formats.get(tz);
}

/** An IANA name the platform knows, or null. Free text ("Eastern") is not guessed at. */
export function validZone(name) {
  const tz = typeof name === 'string' ? name.trim() : '';
  if (!tz || tz.length > 64) return null;
  try { formatFor(tz); return tz; } catch (_) { return null; }
}
/** The server's answer (GET /health, `zone`): {business, set, using, from}. The server reads the name the owner
    typed; a page never judges one itself. */
export function setBusinessZone(said) {
  report = said && typeof said === 'object' ? said : null;
  zone = validZone(report?.business);
}
/** The server could not be asked: keep what it said before, else remember that nothing was said. */
export function zoneUnread() { if (report === undefined) report = null; }
/** Which day the page is using when it is not the business's own: a sentence for the owner, else ''. */
export function zoneNote() {
  if (report === undefined || zone) return '';
  if (!report) return 'Dates follow this device’s clock right now.';
  const why = report.business ? `This device does not know your business time zone (${report.business})`
    : report.set ? 'The business time zone on file is not one we recognize' : 'No business time zone is set';
  const totals = report.from === 'utc' ? ' Late totals are counted on universal (UTC) time.' : '';
  const how = report.business ? '' : ' Ask your agent to set it as a place, for example America/Chicago.';
  return `${why}, so today and dates follow this device’s clock.${totals}${how}`;
}
/** "America/Chicago" as it is said: "Central Time". A name this browser does not know stays as it is written, and so
    does every name in a browser too old for these words. */
export function zoneWords(name) {
  const stored = String(name ?? '').trim();
  try {
    return new Intl.DateTimeFormat('en-US', { timeZone: stored, timeZoneName: 'longGeneric' })
      .formatToParts(new Date()).find(p => p.type === 'timeZoneName')?.value || stored;
  } catch (_) { return stored; }
}
export const businessZone = () => zone;
export function browserZone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch (_) { return null; }
}

const pad = n => String(n).padStart(2, '0');

/** {key:'YYYY-MM-DD', h, min} of an instant, in the zone. */
function partsOf(date) {
  if (!zone) {
    return { key: `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`,
      h: date.getHours(), min: date.getMinutes() };
  }
  const p = Object.fromEntries(formatFor(zone).formatToParts(date).map(x => [x.type, x.value]));
  return { key: `${p.year}-${p.month}-${p.day}`, h: Number(p.hour) % 24, min: Number(p.minute) };
}

function realDay(key) {
  const m = DATE_ONLY.exec(key);
  if (!m) return false;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  return d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3];
}

/** A stored value -> {key, h, min}; h is null when no time was stored. null when it is not a date. */
export function localParts(value) {
  if (value instanceof Date || typeof value === 'number') {
    const d = new Date(value);
    return isNaN(d) ? null : partsOf(d);
  }
  const s = typeof value === 'string' ? value.trim() : '';
  if (!s) return null;
  if (DATE_ONLY.test(s)) return realDay(s) ? { key: s, h: null, min: null } : null;
  const local = LOCAL_TIME.exec(s);
  if (local) return realDay(local[1]) ? { key: local[1], h: +local[2], min: +local[3] } : null;
  const d = new Date(s);
  return isNaN(d) ? null : partsOf(d);
}

export const dayKey = value => localParts(value)?.key || null;
export const todayKey = (now = new Date()) => partsOf(now).key;
export const monthKey = value => dayKey(value)?.slice(0, 7) || null;

/** Whole days from a to b (b - a), both 'YYYY-MM-DD'. */
export function daysBetween(a, b) {
  const n = k => Date.UTC(+k.slice(0, 4), +k.slice(5, 7) - 1, +k.slice(8, 10)) / 86400000;
  return Math.round(n(b) - n(a));
}

/* The year 0001 or 9999 is a broken field, not a day. Unknown is left unsaid. */
const realKey = value => {
  const k = dayKey(value);
  return k && +k.slice(0, 4) >= 1970 && +k.slice(0, 4) <= 2100 ? k : null;
};

/** The one way a day is written on the dashboard: "Dec 24, 2026"; anything else -> '—'. */
export function dayLabel(value) {
  const k = realKey(value);
  return k ? `${MONTHS[+k.slice(5, 7) - 1]} ${+k.slice(8, 10)}, ${k.slice(0, 4)}` : '—';
}
/** A stored text that begins with a date, written as that day; any other text ("2 months ago") stays as it is. */
export const dayText = value => (/^\d{4}-\d{2}-\d{2}/.test(String(value ?? '').trim()) && realKey(value) ? dayLabel(value) : value);
/** The same without the year when it is this one: "Dec 24", "Dec 24, 2025". '' when there is no day to say. */
export function shortDay(value, now = new Date()) {
  const k = realKey(value);
  return !k ? '' : k.slice(0, 4) === todayKey(now).slice(0, 4) ? dayLabel(k).slice(0, -6) : dayLabel(k);
}
/** A day as it is said: "today", "yesterday", "tomorrow", "3 days ago", "1 week ago", then the day itself. */
export function dayWords(value, now = new Date()) {
  const k = realKey(value);
  if (!k) return '';
  const ago = daysBetween(k, todayKey(now));
  if (ago === 0) return 'today';
  if (ago === 1) return 'yesterday';
  if (ago === -1) return 'tomorrow';
  if (ago > 1 && ago < 7) return `${ago} days ago`;
  return ago >= 7 && ago < 14 ? '1 week ago' : shortDay(k, now);
}
/** How long something has been waiting: "since today", "1 day", "12 days". '' when the day is not known. */
export function waitedFor(value, now = new Date()) {
  const k = realKey(value);
  if (!k) return '';
  const days = Math.max(0, daysBetween(k, todayKey(now)));
  return days === 0 ? 'since today' : days === 1 ? '1 day' : `${days} days`;
}

/** 'YYYY-MM' -> "December 2026". */
export function monthLabel(key) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(key || ''));
  return m && MONTHS_LONG[+m[2] - 1] ? `${MONTHS_LONG[+m[2] - 1]} ${m[1]}` : 'No date';
}

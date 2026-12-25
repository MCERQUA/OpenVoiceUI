/* One way to write a time of day, everywhere on the dashboard: "9:00 AM", "4:00 PM" (our contractors are in the
   United States). Takes "09:00" / "16:00:00" as the records store it, or a Date (its own hour and minute).
   Anything that is not a time of day is handed back as it came, never guessed. */
const write = (h, m) => `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`;

export function clockTime(value) {
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? '' : write(value.getHours(), value.getMinutes());
  const raw = String(value ?? '').trim();
  const m = /^(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?$/.exec(raw);
  if (!m || Number(m[1]) > 23 || Number(m[2]) > 59) return raw;
  return write(Number(m[1]), Number(m[2]));
}

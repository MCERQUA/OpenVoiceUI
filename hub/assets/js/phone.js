/* What the lead card, the panel, the calendar and the contact lists need around the one rule in phone-number.js:
   the text to show when a field cannot be dialled, and the link addresses. */
import { phoneNumber } from './phone-number.js';

const HIDDEN = /[\u0000-\u0008\u000e-\u001f\u007f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g;

/** -> { text, tel, spoken? }. text: what to show ('' when the field is empty). tel: the digits to dial, or null. */
export function readPhone(value) {
  const read = phoneNumber(value);
  if (read) return { text: read.shown, tel: read.tel.slice(4), spoken: read.spoken };
  const text = String(value ?? '').replace(/\s+/g, ' ').replace(/[\u2010-\u2013]/g, '-').replace(HIDDEN, '').trim();
  return { text: text === '—' ? '' : text, tel: null };
}

export const dialable = value => readPhone(value).tel;
export const telHref = value => phoneNumber(value)?.tel ?? null;
export const smsHref = value => phoneNumber(value)?.sms ?? null;
export const sayPhone = value => phoneNumber(value)?.spoken ?? '';
/** A US or Canadian number as people write it, "(555) 010-0001"; anything else is shown as it was typed. */
export const showPhone = value => readPhone(value).text || String(value ?? '').trim();

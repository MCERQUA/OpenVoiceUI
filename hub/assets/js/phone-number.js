/* The one rule for a typed phone field: the lead cards, the lead panel and the Home page all use this file.
   A number may be dialled only when the field holds exactly ONE whole phone number (US or Canadian with area code, or
   international with "+"), with an optional extension and optionally words that carry no digit before or after it
   ("Text me: …", "… (home)"). Everything else is null: two numbers, a letter inside the number, "after 5", "5pm", a
   date, "(0)" in an international number, a stray group after it, seven digits without an area code, ten digits in one
   run beside words that do not speak of a phone ("invoice 2045551234"), hidden characters. Show the typed text then,
   and let the owner decide: a wrong number is worse than none. No imports, no page code. */
const HIDDEN = /[\u0000-\u0008\u000e-\u001f\u007f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g;
const BEFORE = "(?:[A-Za-z][A-Za-z'\\u2019./() ]{0,30}?(?:[ :,\\-]+|(?=\\()))?";
const US = '(?:\\+?1[ .\\-]{0,2})?(?:\\([2-9]\\d\\d\\)|[2-9]\\d\\d)[ .\\-]{0,3}\\d{3}[ .\\-]{0,3}\\d{4}';
const ABROAD = '\\+(?!1)\\d{1,3}(?:[ .\\-]{0,2}(?:\\(\\d{1,4}\\)|\\d{1,6})){2,6}';
const EXT = '(?: ?,? ?(?:extension|ext\\.?|x|#) ?\\d{1,6})?';
const AFTER = '(?:[ ,;.)\\-(/|]\\P{Nd}*)?';      // no digit of any script: "…/ ０１９９" is a second number
const WHOLE = new RegExp(`^(${BEFORE})(${US}|${ABROAD})(${EXT})(${AFTER})$`, 'iu');
const oneByOne = digits => digits.split('').join(' ');
/* Ten digits in one run are also what an order or invoice number looks like: beside such a run only these words. */
const PHONE_WORDS = new Set(['call', 'text', 'txt', 'sms', 'me', 'my', 'is', 'or', 'please', 'cell', 'mobile', 'phone', 'ph', 'tel',
  'home', 'work', 'office', 'at', 'on']);
/* An international number as typed, group by group after the country code: it does not end in a lone digit, and once
   it has two long groups ("7946 0958") nothing more belongs to it. */
function stray(number) {
  const groups = number.match(/\d+/g).slice(1);
  let long = 0;
  for (const g of groups) {
    if (long >= 2 || (long === 1 && g.length < 3)) return true;
    if (g.length >= 4) long++;
  }
  return groups.length > 0 && groups[groups.length - 1].length < 2;
}

/** typed -> null, or {shown, tel, sms, spoken}.
 *  shown: what to write ("(602) 555-0100" for a bare US or Canadian number, otherwise the typed text).
 *  tel, sms: the link addresses ("tel:6025550100"); an extension is never part of them.
 *  spoken: for a screen reader, digit by digit, the extension named. */
export function phoneNumber(typed) {
  const text = String(typed ?? '').replace(/\s+/g, ' ').replace(/[\u2010-\u2013]/g, '-').trim();
  if (!text || text.length > 80 || text !== text.replace(HIDDEN, '')) return null;
  const m = WHOLE.exec(text);
  if (!m) return null;
  const [, before, number, extension, after] = m;
  if (/\(0\)/.test(number)) return null;                 // "+44 (0)20": the 0 is dialled only at home
  const plus = number.startsWith('+'), digits = number.replace(/\D/g, '');
  if (plus && (digits.length < 8 || digits.length > 15)) return null;
  if (plus && stray(number)) return null;
  if (/^\+?\d+$/.test(number) && (`${before} ${after}`.match(/\p{L}+/gu) || []).some(word => !PHONE_WORDS.has(word.toLowerCase()))) return null;
  const withOne = digits.length === 11 && digits[0] === '1';
  const dial = (plus || withOne ? '+' : '') + digits;
  const us = withOne ? digits.slice(1) : !plus && digits.length === 10 ? digits : '';
  const parts = us && [us.slice(0, 3), us.slice(3, 6), us.slice(6)];
  const own = extension.replace(/\D/g, '');
  return {
    shown: us && !before && !extension && !after ? `(${parts[0]}) ${parts[1]}-${parts[2]}` : text,
    tel: `tel:${dial}`,
    sms: `sms:${dial}`,
    spoken: (plus && !us ? 'plus ' : '') + (parts || number.match(/\d+/g)).map(oneByOne).join(', ')
      + (own ? `, extension ${oneByOne(own)}` : '')
  };
}

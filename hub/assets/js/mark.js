/* "Which one did I tap?": the next list drawn scrolls to the row asked for and marks it for a moment.
   A view puts data-record="<kind>:<id>" on its rows. */
let wanted = null;
export const markNext = key => { wanted = key || null; };

/** -> the key that was asked for (drawn or not), or null. */
export function showMarked(root) {
  if (!wanted) return null;
  const key = wanted;
  wanted = null;
  const row = [...root.querySelectorAll('[data-record]')].find(el => el.getAttribute('data-record') === key);
  if (!row) return key;
  row.classList.add('is-new', 'is-picked');
  row.setAttribute('tabindex', '-1');
  row.focus?.({ preventScroll: true });
  row.scrollIntoView?.({ block: 'center' });
  return key;
}

/* "Show more" for a long list on a phone: the first few are shown, the rest one tap away (app.css `.capped`).
   Wider screens show everything, as before. Nothing is stored. */
export function capped(inner, total, shown, cls = '', attrs = '', noun = '') {
  if (total <= shown + 1) return cls ? `<div class="${cls}"${attrs}>${inner}</div>` : inner;
  return `<div class="${cls ? `${cls} ` : ''}capped capped--${shown}"${attrs}>${inner}</div>
    <div class="showmore showmore--phone"><button type="button" class="btn btn--ghost btn--full" data-show-all>Show ${total - shown} more${noun ? ` ${noun}` : ''}</button></div>`;
}

/** Take the cap off (a filter must search the whole list). */
export function uncap(box) {
  if (!box || !box.classList.contains('capped')) return;
  box.classList.remove(...[...box.classList].filter(c => c === 'capped' || c.startsWith('capped--')));
  const next = box.nextElementSibling;
  if (next && next.classList.contains('showmore')) next.remove();
}

globalThis.document?.addEventListener?.('click', e => {
  const b = e.target.closest?.('[data-show-all]');
  if (b) uncap(b.parentElement.previousElementSibling);
});

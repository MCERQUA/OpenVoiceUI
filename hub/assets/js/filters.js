/* The one way to filter a list. A view names its buttons once, each with its test; a button shows how many of the
   listed rows it keeps, is marked when chosen, and hides the rest. A button without a test keeps everything.
   scripts/test-buttons-do-something.mjs fails on any button that nothing listens to. */
import { filterbar, esc } from './ui.js';

export function filterSet(group, defs, list) {
  const keeps = item => d => !d.test || d.test(item);
  return {
    bar: `<div data-filter-set="${esc(group)}">${filterbar(defs.map((d, i) =>
      ({ label: d.label, val: String(i), count: list.filter(x => !d.test || d.test(x)).length })), 0, { group })}
      <p class="muted" data-filter-none role="status" hidden>Nothing in this list under that button.</p></div>`,
    /* put on each row: which buttons keep it */
    attrs: item => ` data-in-${esc(group)}="${defs.map((d, i) => (keeps(item)(d) ? i : '')).filter(i => i !== '').join(' ')}"`
  };
}

export function applyFilter(chip, doc = chip.ownerDocument) {
  const set = chip.closest('[data-filter-set]');
  const group = set.getAttribute('data-filter-set');
  for (const other of set.querySelectorAll('.chip')) {
    other.classList.toggle('is-active', other === chip);
    other.setAttribute('aria-pressed', String(other === chip));
  }
  const want = chip.getAttribute('data-filter-val');
  let shown = 0;
  for (const row of doc.querySelectorAll(`[data-in-${group}]`)) {
    const keep = row.getAttribute(`data-in-${group}`).split(' ').includes(want);
    row.hidden = !keep;
    if (keep) shown++;
  }
  const none = set.querySelector('[data-filter-none]');
  if (none) none.hidden = shown > 0;
}

export function wireFilters(doc) {
  doc.addEventListener('click', e => {
    const chip = e.target.closest?.('[data-filter-set] .chip');
    if (chip) applyFilter(chip, doc);
  });
}

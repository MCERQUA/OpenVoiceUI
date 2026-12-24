// An estimate that a takeoff filled with measured surfaces, and nobody has priced yet, shows those quantities.
// Positive AND negative controls. Run: node tests/js/hub-quote-quantities.test.mjs
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'hub', 'assets', 'js');
const imp = f => import(pathToFileURL(join(ROOT, f)).href);
let bad = 0; const rec = (n, ok, d = '') => { console.log(`${ok ? 'PASS' : 'FAIL'} ${n} ${ok ? '' : d}`); if (!ok) bad++; };

const { normalize } = await imp('adapters.js');
const { detail } = await imp('views/quotes.js');
const NOW = new Date('2026-12-24T12:00:00Z');
async function page(data, { lines = [], raw = {} } = {}) {
  const read = normalize('estimates.list', [{ records: [{ id: 'est-1', data: { title: 'TEST house', status: 'draft', ...data } }], next_cursor: null },
    { records: lines, next_cursor: null, ...raw }], { now: NOW });
  const api = { isLive: true, get: async () => ({ ok: true, data: read }), metric: m => ({ ...m }), unknownMetric: (label, m, o) => ({ value: null, display: '—', state: 'unknown', label, ...m, ...o }) };
  return detail({ api, params: { id: 'est-1' } });
}
const rows = html => [...html.matchAll(/<tr role="row">\s*<td[\s\S]*?<\/tr>/g)].map(m => [...m[0].matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map(c => c[1]));
const WALL = { name: 'North wall', product: 'closed_cell', area_sqft: 320, thickness_in: 2.5, openings_sqft: 20, net_sqft: 1300.25, board_feet: 3250.63, surface_id: 's-1', certainty: 'measured' };
const ROOF = { name: 'Roof', product: 'open_cell', thickness_in: 5.5, net_sqft: 900, board_feet: 4950 };

// ---- the quantities stand there, without money ------------------------------------------------------------------
const draft = await page({ areas: [WALL, ROOF] });
rec('heading says that nothing is priced', draft.includes('Quantities, not priced yet'));
rec('one row for each surface, with its own figures', JSON.stringify(rows(draft)) === JSON.stringify([
  ['North wall', 'Closed cell', '2.5 in', '1,300.25', '3,250.63'], ['Roof', 'Open cell', '5.5 in', '900', '4,950']]), JSON.stringify(rows(draft)));
rec('columns', ['Surface', 'Material', 'Thickness', 'Net sq ft', 'Board feet'].every(t => draft.includes(`>${t}</th>`)));
rec('no amount of money on the page', !/\$\s*\d/.test(draft));
rec('"No line items recorded" does not stand beside it', !/No line items recorded|data-quote-line-items/.test(draft));

// ---- what was there before stays exactly as it was ---------------------------------------------------------------
const LINE = [{ id: 'li-1', data: { parent_collection: 'estimate', parent_id: 'est-1', description: 'Foam', qty: 2, rate: 50 } }];
const priced = { subtotal: 100, tax: 0, total: 100 };
const withAreas = await page({ ...priced, areas: [WALL, ROOF] }, { lines: LINE }), without = await page(priced, { lines: LINE });
rec('an estimate with line items is the same page, with or without areas', withAreas === without && without.includes('Line items (1)') && !without.includes('Quantities'));
const embedded = await page({ ...priced, areas: [WALL], lines: [{ description: 'Foam', qty: 1, rate: 100 }] });
rec('line items inside the estimate count too', embedded.includes('Line items (1)') && !embedded.includes('Quantities'));
const nothing = await page({});
rec('an estimate with neither keeps its words', nothing.includes('No line items recorded') && !nothing.includes('Quantities'));
rec('an empty list of areas is the same as none', await page({ areas: [] }) === nothing && await page({ areas: null }) === nothing);

// ---- "not priced yet" only when that is known --------------------------------------------------------------------
const total = await page({ total: 4000, areas: [WALL] });
rec('a recorded total: quantities, but not called unpriced', total.includes('Quantities') && !total.includes('not priced yet') && total.includes('No line items recorded'));
const cut = await page({ areas: [WALL] }, { raw: { has_more: true } });
rec('line items not all loaded: quantities, but not called unpriced', cut.includes('Quantities') && !cut.includes('not priced yet'));

// ---- text stays text ---------------------------------------------------------------------------------------------
const evil = '<img src=x onerror=alert(1)>';
const hostile = await page({ areas: [{ ...WALL, name: evil, product: `${evil}"'` }] });
rec('markup in a name or a material stands as text', !hostile.includes('<img') && hostile.includes('&lt;img src=x onerror=alert(1)&gt;'));

// ---- damaged and half filled -------------------------------------------------------------------------------------
const half = await page({ areas: [{ name: 'Gable' }, { net_sqft: 12 }, { product: 'open_cell', net_sqft: -5, board_feet: 'many', thickness_in: {} }] });
rec('what is missing or impossible is a dash, never 0', JSON.stringify(rows(half)) === JSON.stringify([
  ['Gable', '—', '—', '—', '—'], ['Unnamed surface', '—', '—', '12', '—'], ['Unnamed surface', 'Open cell', '—', '—', '—']]), JSON.stringify(rows(half)));
const JUNK = [null, 5, 'x', true, [], [[1]], {}, { name: {} }, { name: [1], net_sqft: [3] }, { net_sqft: 'NaN' }, { name: '  ' }];
for (const x of JUNK) {
  const html = await page({ areas: [WALL, x] });
  rec(`damaged entry ${JSON.stringify(x)}: left out and said`, rows(html).length === 1 && html.includes('1 more surface could not be read'), String(rows(html).length));
}
const two = await page({ areas: [WALL, null, 7] });
rec('two damaged entries are counted', two.includes('2 more surfaces could not be read and are not in this list.'));
for (const x of [5, 'x', true, { a: 1 }, [null], [[]]]) {
  const html = await page({ areas: x });
  rec(`areas that are ${JSON.stringify(x)}: the page stands and says it`, html.includes('data-quotes-view="detail"') && html.includes('could not be read') && !rows(html).length);
}

console.log(bad ? `${bad} FAILED` : 'ALL PASS');
process.exit(bad ? 1 : 0);

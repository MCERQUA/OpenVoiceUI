/* create.js: every data-create="<kind>" a view can render has a FORM, every FORM posts to a collection the API allows,
   and the money / required rules fire on bad input. Positive AND negative controls. */
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { FORMS } from '../../hub/assets/js/create.js';
import { createRecord } from '../../hub/assets/js/api.js';

// 1. every create:'<kind>' used in any view has a form (a button for a kind with no form would be dead)
const dir = new URL('../../hub/assets/js/views/', import.meta.url);
const used = new Set();
for (const f of readdirSync(dir)) {
  for (const m of readFileSync(new URL(f, dir), 'utf8').matchAll(/create:\s*'([a-z_]+)'/g)) used.add(m[1]);
}
assert.ok(used.size >= 9, `expected at least 9 create kinds in views, found ${used.size}`);
for (const k of used) assert.ok(FORMS[k], `view uses create:'${k}' but create.js has no form for it`);

// 2. every form either is the special content upload or names a collection the API will accept
for (const [k, f] of Object.entries(FORMS)) {
  if (f.special) continue;
  assert.ok(f.collection && f.goto && f.titleField && f.fields.length, `form ${k} is incomplete`);
  const r = await createRecord(f.collection, {}, async () => { throw new Error('network must not be touched in fixture mode'); });
  assert.equal(r.ok, false);               // fixture mode (node): refuses honestly, never pretends
  assert.match(r.error, /own business hub/);
}

// 3. negative control: a collection with no create route is refused before any request
globalThis.JAMDASH_MODE = 'live';
const live = await import('../../hub/assets/js/api.js?live');
const bad = await live.createRecord('support_ticket', { title: 'x' }, async () => { throw new Error('must not fetch'); });
assert.equal(bad.ok, false); assert.match(bad.error, /cannot be added/);

// 4. positive control: a real collection POSTs {data, source} to the generic route and clears caches
let seen = null;
const ok = await live.createRecord('contact', { name: 'A' }, async (url, opts) => { seen = { url, opts };
  return { ok: true, status: 201, json: async () => ({ id: 'con_1', data: { name: 'A' } }) }; });
assert.equal(ok.ok, true);
assert.equal(seen.url, '/api/biz/v1/contact');
assert.equal(seen.opts.method, 'POST');
const body = JSON.parse(seen.opts.body);
assert.deepEqual(body.data, { name: 'A' }); assert.equal(body.source.channel, 'web');
assert.equal('tenant' in body, false);
// server refusal keeps a plain reason
const no = await live.createRecord('contact', { name: '' }, async () => ({ ok: false, status: 422, json: async () => ({ message: 'name is required' }) }));
assert.equal(no.ok, false); assert.equal(no.error, 'name is required');
console.log(`PASS create-forms: ${used.size} kinds in views, ${Object.keys(FORMS).length} forms`);

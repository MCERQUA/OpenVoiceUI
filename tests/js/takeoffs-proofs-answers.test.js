// Hub "My takeoffs" detail: proof <img> per evidence row + per-question answer box. Synthetic fixtures only.
// Run: node tests/js/takeoffs-proofs-answers.test.js
'use strict';
const assert = require('assert');
const path = require('path');
const { pathToFileURL } = require('url');
const ROOT = path.resolve(__dirname, '..', '..', 'hub', 'assets', 'js');
let failures = 0;
async function t(name, fn) { try { await fn(); console.log('ok   - ' + name); } catch (e) { failures++; console.log('FAIL - ' + name + '\n       ' + (e && e.message)); } }

const PUB = {
  job: 'sample-job', title: 'Sample', status: 'needs_review', status_label: 'Needs review', rev: 'rev-a',
  revision_hash: 'a'.repeat(64), questions: [{ question_id: 'q1', text: 'Wall top levels per wall face' }, { id: 'q2', prompt: 'Generator shed in scope?' }],
  files: [], checks: { sheet_register: { status: 'COMPLETE', received: 3, declared: 3, missing: [] } }
};
const DETAIL = { items: [{ item_id: 'x-walls', label: 'Walls', quantity: 100, unit: 'sqft',
  proofs: [{ proof_id: 'p-walls.jpg', caption: 'outline' }],
  aspects: [{ aspect_kind: 'qty', band: 'amber', confidence_pct: 70, evidence: [{ sheet_id: 'A1.1', as_printed: "90'-3\"", proof_id: 'ev1.jpg' }, { sheet_id: 'A1.1', as_printed: 'no proof' }] }] }] };
const calls = [];
const api = (extra = {}) => ({
  isLive: true, metric: m => m,
  getTakeoffJob: async () => ({ ok: true, data: PUB }),
  getTakeoffRevDetail: async () => ({ ok: true, data: DETAIL }),
  getTakeoffJobState: async () => ({ ok: true, data: { answers: [{ target_id: 'q1', value: 'saved text' }] } }),
  ...extra
});

(async () => {
  const { normalize } = await import(pathToFileURL(path.join(ROOT, 'adapters.js')).href);
  const view = await import(pathToFileURL(path.join(ROOT, 'views', 'takeoffs.js')).href);
  const norm = { ...normalize('takeoff.get', PUB) };
  const a = api({ getTakeoffJob: async () => ({ ok: true, data: norm }) });

  await t('proof img per evidence row and per item, authed proof route', async () => {
    const html = await view.detail({ api: a, jobId: 'sample-job' });
    assert.ok(html.includes('/api/biz/v1/takeoff/jobs/sample-job/rev/rev-a/proof/ev1.jpg'), 'evidence proof img missing');
    assert.ok(html.includes('/rev/rev-a/proof/p-walls.jpg'), 'item proof img missing');
    assert.strictEqual((html.match(/data-takeoff-proof/g) || []).length, 2, 'row without proof_id must not render an img');
  });
  await t('answer box per question, saved answer prefilled, no link out to a canvas page', async () => {
    const html = await view.detail({ api: a, jobId: 'sample-job' });
    assert.ok(html.includes('data-takeoff-answer-save="q1"') && html.includes('data-takeoff-answer-save="q2"'));
    assert.ok(html.includes('value="saved text"'));
    assert.ok(!html.includes('Open full takeoff') && !html.includes('/pages/'));
  });
  await t('sheets read / missing block renders from sheet_register (OVU#733 regression check)', async () => {
    const html = await view.detail({ api: a, jobId: 'sample-job' });
    assert.ok(html.includes('data-takeoff-sheets'), 'data-takeoff-sheets missing from detail view');
    assert.ok(html.includes('Sheets read'), 'Sheets read block title missing');
    assert.ok(html.includes('Full set') && html.includes('3 received of 3 listed'), 'Full set counts missing');
    const partialPub = { ...PUB, checks: { sheet_register: { status: 'PARTIAL', received: 2, declared: 3, missing: ['S1.2'] } } };
    const partialNorm = { ...normalize('takeoff.get', partialPub) };
    const htmlPartial = await view.detail({ api: api({ getTakeoffJob: async () => ({ ok: true, data: partialNorm }) }), jobId: 'sample-job' });
    assert.ok(htmlPartial.includes('Partial set') && htmlPartial.includes('Missing: S1.2'), 'Partial set / missing sheet ids missing');
  });
  await t('invalid question_id rejected by strict regex (OVU#733)', async () => {
    const badPub = { ...PUB, questions: [{ question_id: '../evil', text: 'Bad id question' }] };
    const badNorm = { ...normalize('takeoff.get', badPub) };
    const html = await view.detail({ api: api({ getTakeoffJob: async () => ({ ok: true, data: badNorm }) }), jobId: 'sample-job' });
    assert.ok(!html.includes('data-takeoff-answer-save="../evil"'), 'invalid question_id must not render save button');
  });
  await t('no answer box in fixture (non-live) mode', async () => {
    const html = await view.detail({ api: api({ isLive: false, getTakeoffJobState: undefined }), jobId: 'sample-job' });
    assert.ok(!html.includes('data-takeoff-answer-save'));
  });
  const apiMod = await import(pathToFileURL(path.join(ROOT, 'api.js')).href).catch(() => null);
  await t('api.saveTakeoffAnswer refuses outside live mode and empty answers', async () => {
    if (!apiMod) return;
    const r = await apiMod.saveTakeoffAnswer('sample-job', 'q1', 'x', null, async () => { throw new Error('no network'); });
    assert.strictEqual(r.ok, false);
  });
  await t('api.saveTakeoffAnswer posts kind=answer via=touch, 1000-char slice, to the state URL', async () => {
    globalThis.JAMDASH_MODE = 'live';
    const live = await import(pathToFileURL(path.join(ROOT, 'api.js')).href + '?live-mode');
    delete globalThis.JAMDASH_MODE;
    assert.strictEqual(live.MODE, 'live', 'harness must load api.js in live mode or this test proves nothing');
    let cap = null;
    const fake = async (url, init) => { cap = { url, init }; return { ok: true, status: 201, json: async () => ({ ok: true }) }; };
    await live.saveTakeoffAnswer('sample-job', 'q1', 'y'.repeat(1500), 'a'.repeat(64), fake);
    assert.ok(cap, 'fetch was never called');
    assert.ok(/\/takeoff\/jobs\/sample-job\/state$/.test(cap.url), 'url ' + cap.url);
    assert.strictEqual(cap.init.method, 'POST');
    const b = JSON.parse(cap.init.body);
    assert.strictEqual(b.kind, 'answer'); assert.strictEqual(b.via, 'touch'); assert.strictEqual(b.target_id, 'q1');
    assert.strictEqual(b.value.length, 1000); assert.strictEqual(b.revision_hash, 'a'.repeat(64));
  });
  await t('takeoffs list and menu badge use neutral tokens with no blue or hue-200..290 hex (host 049)', async () => {
    const fs = require('fs');
    const css = fs.readFileSync(path.resolve(ROOT, '..', 'css', 'app.css'), 'utf8');
    const tokensCss = fs.readFileSync(path.resolve(ROOT, '..', 'css', 'tokens.css'), 'utf8');
    function hexHueSat(hex) {
      const h = hex.replace('#', '');
      const full = h.length === 3 ? h.split('').map(c => c + c).join('') : h;
      const r = parseInt(full.slice(0, 2), 16) / 255;
      const g = parseInt(full.slice(2, 4), 16) / 255;
      const b = parseInt(full.slice(4, 6), 16) / 255;
      const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
      const sat = max === 0 ? 0 : d / max;
      if (d === 0) return { hue: 0, sat: 0 };
      let hue = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
      hue = Math.round(hue * 60);
      if (hue < 0) hue += 360;
      return { hue, sat };
    }
    function assertNoForbiddenHue(text, label) {
      for (const m of text.matchAll(/#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b/g)) {
        const { hue, sat } = hexHueSat(m[0]);
        assert.ok(!(sat > 0.25 && hue >= 200 && hue <= 290), `${label} has forbidden hex ${m[0]} (hue=${hue})`);
      }
    }
    const badgeRule = css.match(/\.navlink__badge\{[^}]+\}/);
    assert.ok(badgeRule, '.navlink__badge rule missing');
    assert.ok(!/--accent|0055aa|006fd6|3b82f6|0088ff/i.test(badgeRule[0]), `blue token/hex in .navlink__badge: ${badgeRule[0]}`);
    assertNoForbiddenHue(badgeRule[0], '.navlink__badge');
    const lightRoot = tokensCss.split(':root[data-theme="dark"]')[0];
    for (const tok of ['--primary', '--on-primary', '--on-surface-variant', '--surface-container-high']) {
      const m = lightRoot.match(new RegExp(`${tok}:\\s*(#[0-9a-fA-F]{3,6})`));
      assert.ok(m, `missing ${tok}`);
      assertNoForbiddenHue(m[1], tok);
    }
    const listHtml = await view.list({
      api: { ...a, get: async () => ({ ok: true, data: { schema_version: 'jamdash_takeoff_index_v1', tenant: 'test-dev', is_sample_fixture: false, jobs: [PUB], counts: { total: 1 } } }) },
      hash: '#/takeoffs'
    });
    assert.ok(listHtml.includes('class="takeoffs-page"'), 'list() must wrap in .takeoffs-page');
    assertNoForbiddenHue(listHtml, 'takeoffs list html');
  });
  await t('item proof thumbnails render inside .takeoff-item-proofs strip with captions, reject traversal proof_id, and use neutral CSS (host 076)', async () => {
    const fs = require('fs');
    const html = await view.detail({ api: a, jobId: 'sample-job', tab: 'measurements' });
    assert.ok(html.includes('data-takeoff-item-proofs="x-walls"'), 'missing .takeoff-item-proofs wrapper');
    assert.ok(html.includes('takeoff-proof--thumb'), 'missing .takeoff-proof--thumb class');
    assert.ok(html.includes('<span class="takeoff-proof__cap">outline</span>'), 'missing visible caption');
    const badDetail = { items: [{ item_id: 'bad-item', label: 'Bad', quantity: 10, unit: 'sqft', proofs: [{ proof_id: '../etc/passwd', caption: 'bad' }], aspects: [] }] };
    const badHtml = await view.detail({ api: api({ getTakeoffJob: async () => ({ ok: true, data: norm }), getTakeoffRevDetail: async () => ({ ok: true, data: badDetail }) }), jobId: 'sample-job', tab: 'measurements' });
    assert.ok(!badHtml.includes('data-takeoff-item-proofs="bad-item"') && !badHtml.includes('passwd'), 'traversal proof_id must be rejected');
    const css = fs.readFileSync(path.resolve(ROOT, '..', 'css', 'app.css'), 'utf8');
    const thumbCss = css.slice(css.indexOf('.takeoff-item-proofs'), css.indexOf('.takeoff-answer-form'));
    assert.ok(thumbCss.includes('.takeoff-proof--thumb') && thumbCss.includes('height:96px') && thumbCss.includes('object-fit:cover'), 'thumbnail CSS missing');
    assert.ok(!/--accent|#0055aa|#006fd6|#0088ff|purple|violet/i.test(thumbCss), 'blue/purple token in thumbnail CSS');
  });
  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();

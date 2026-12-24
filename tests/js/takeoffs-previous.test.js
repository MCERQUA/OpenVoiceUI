// Hub "My takeoffs": status "previous" (earlier takeoffs imported from old formats).
// Run: node tests/js/takeoffs-previous.test.js   (synthetic fixtures only; no browser, no network)
'use strict';
const assert = require('assert');
const path = require('path');
const { pathToFileURL } = require('url');

const ROOT = path.resolve(__dirname, '..', '..', 'hub', 'assets', 'js');
let failures = 0;
async function t(name, fn) {
  try { await fn(); console.log('ok   - ' + name); }
  catch (e) { failures++; console.log('FAIL - ' + name + '\n       ' + (e && e.message)); }
}

const ROW = {
  job: 'sample-previous-job', title: 'Sample earlier takeoff', status: 'previous',
  status_label: 'Previous - ready to process', created: '2026-01-02T10:00:00Z', updated: '2026-01-03T10:00:00Z',
  next_step_plain: 'An earlier job we kept on file. Press Process to run it through the new system.',
  rev: 'rev-0', trust_summary: { verified: 0, needs_review: 0, total: 0 }, test_data: false,
  previous: true, file_count: 2,
  files: [
    { name: 'plans-a.pdf', kind: 'plan', bytes: 2048, sha256: 'a'.repeat(64), path: '/srv/secret/plans-a.pdf' },
    { name: 'sheet-b.png', kind: 'image', bytes: 3 * 1024 * 1024, sha256: 'b'.repeat(64) }
  ],
  process_action: { id: 'process', label: 'Process with the new system', method: 'POST', path: 'jobs/sample-previous-job/start' }
};
const stubApi = (rows, extra = {}) => ({
  isLive: true,
  get: async () => ({ ok: true, data: { jobs: rows, lane_paused: false } }),
  metric: m => ({ ...m, __metric: true }),
  ...extra
});

(async () => {
  const { normalize } = await import(pathToFileURL(path.join(ROOT, 'adapters.js')).href);
  const view = await import(pathToFileURL(path.join(ROOT, 'views', 'takeoffs.js')).href);

  await t('adapter keeps status previous with the row label (not Checking/Received)', () => {
    const d = normalize('takeoff.list', { jobs: [ROW] });
    assert.strictEqual(d.jobs[0].status, 'previous');
    assert.strictEqual(d.jobs[0].status_label, 'Previous - ready to process');
    assert.strictEqual(d.jobs[0].process_action.path, 'jobs/sample-previous-job/start');
  });

  await t('adapter falls back to default label when row has none', () => {
    const d = normalize('takeoff.list', { jobs: [{ ...ROW, status_label: undefined }] });
    assert.strictEqual(d.jobs[0].status_label, 'Previous - ready to process');
  });

  await t('adapter drops a process_action that points anywhere but this job start', () => {
    const d = normalize('takeoff.list', { jobs: [{ ...ROW, process_action: { ...ROW.process_action, path: 'jobs/other-job/start' } }] });
    assert.strictEqual(d.jobs[0].process_action, null);
  });

  await t('adapter accepts the lane full API start path and normalises it', () => {
    const full = { ...ROW.process_action, path: `/api/biz/v1/takeoff/jobs/${ROW.job}/start` };
    const d = normalize('takeoff.list', { jobs: [{ ...ROW, process_action: full }] });
    assert.ok(d.jobs[0].process_action, 'full API path dropped');
    assert.strictEqual(d.jobs[0].process_action.path, `jobs/${ROW.job}/start`);
    for (const bad of ['/api/biz/v1/takeoff/jobs/other-job/start', `/api/biz/v1/takeoff/jobs/${ROW.job}/start/x`,
      `https://elsewhere.example/api/biz/v1/takeoff/jobs/${ROW.job}/start`, `../jobs/${ROW.job}/start`]) {
      const d2 = normalize('takeoff.list', { jobs: [{ ...ROW, process_action: { ...full, path: bad } }] });
      assert.strictEqual(d2.jobs[0].process_action, null, 'accepted ' + bad);
    }
  });

  await t('adapter carries "Waiting on your answers" label', () => {
    const d = normalize('takeoff.list', { jobs: [{ job: 'sample-wait-job', status: 'needs_answer', status_label: 'Waiting on your answers' }] });
    assert.strictEqual(d.jobs[0].status_label, 'Waiting on your answers');
  });

  await t('list renders previous row: label, date, files, no paths/hashes, Process button', async () => {
    const html = await view.list({ api: stubApi([ROW]), hash: '#/takeoffs' });
    assert.ok(html.includes('data-takeoff-status="previous"'), 'previous row missing');
    assert.ok(html.includes('Previous - ready to process'), 'label missing');
    assert.ok(html.includes('Updated Jan 3'), 'date missing');
    assert.ok(html.includes('plans-a.pdf') && html.includes('sheet-b.png'), 'file names missing');
    assert.ok(html.includes('2 KB') && html.includes('3.0 MB'), 'sizes missing');
    assert.ok(html.includes('data-takeoff-process="sample-previous-job"'), 'Process button missing');
    assert.ok(!html.includes('/srv/secret') && !html.includes('aaaaaaaa'), 'path or hash leaked');
    assert.ok(!/Checking/.test(html), 'rendered as Checking');
  });

  await t('previous row without process_action renders no Process button', async () => {
    const html = await view.list({ api: stubApi([{ ...ROW, process_action: null }]), hash: '#/takeoffs' });
    assert.ok(!html.includes('data-takeoff-process='), 'button should not render');
  });

  await t('detail renders previous files + Process button', async () => {
    const api = stubApi([ROW], { getTakeoffJob: async () => ({ ok: true, data: normalize('takeoff.get', ROW) }) });
    const html = await view.detail({ api, jobId: 'sample-previous-job' });
    assert.ok(html.includes('data-takeoff-prevfiles') && html.includes('plans-a.pdf'));
    assert.ok(html.includes('data-takeoff-process="sample-previous-job"'));
  });

  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();

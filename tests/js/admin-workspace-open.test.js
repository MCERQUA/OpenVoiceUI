// admin-workspace-open.test.js — runs the Workspace object out of src/admin.html with a stub page.
//
//   node tests/js/admin-workspace-open.test.js
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', '..', 'src/admin.html'), 'utf8');
const start = html.indexOf('const Workspace={');
const end = html.indexOf('\n};', start) + 3;

const els = {};
const $ = id => (els[id] = els[id] || { value: '', textContent: '', innerHTML: '', readOnly: false, style: {} });
const calls = [];
const toasts = [];
let reply;
const fetch = async (url, opts) => {
  calls.push(`${(opts && opts.method) || 'GET'} ${url}`);
  if (url.startsWith('/api/workspace/browse')) return { ok: true, status: 200, json: async () => ({ entries: [] }) };
  return reply(url);
};
const Workspace = new Function('$', 'fetch', 'toast', 'esc', 'confirm', 'ic',
  `${html.slice(start, end)} return Workspace;`)($, fetch, m => toasts.push(m), s => s, () => true, () => '');

const answer = (status, body) => async () => ({ ok: status < 300, status, json: async () => body });
let failed = 0;
const check = (name, ok) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}`); if (!ok) failed++; };
const puts = () => calls.filter(c => c.startsWith('PUT')).length;

(async () => {
  reply = answer(200, { content: 'hello' });
  await Workspace.openFile('Uploads/a.txt');
  check('opens through /api/workspace/read', calls.includes('GET /api/workspace/read?path=Uploads%2Fa.txt'));
  check('text is in an editable editor', $('ws-editor').value === 'hello' && !$('ws-editor').readOnly);
  await Workspace.save();
  check('an opened file can be saved', puts() === 1);

  const bad = [
    ['404', answer(404, { error: 'File not found' })],
    ['too large', answer(200, { error: 'File too large', too_large: true })],
    ['binary', answer(200, { error: 'Binary file', binary: true })],
    ['no content', answer(200, {})],
    ['not JSON', async () => ({ ok: false, status: 502, json: async () => { throw new Error('bad JSON'); } })],
    ['network', async () => { throw new Error('offline'); }],
  ];
  for (const [name, r] of bad) {
    reply = r;
    const before = puts();
    await Workspace.openFile('Uploads/b.txt');
    check(`${name}: nothing typed into the editor`, $('ws-editor').value === '' && $('ws-editor').readOnly);
    $('ws-editor').value = 'typed anyway';
    Workspace.dirty = true;
    await Workspace.save();
    Workspace.dirty = false;
    check(`${name}: Save stays off and sends nothing`, $('ws-save-btn').style.display === 'none' && puts() === before);
  }

  reply = answer(200, { content: 'x' });
  const before = puts();
  await Workspace.openFile('Uploads/pic.png');
  await Workspace.save();
  check('a media preview cannot be saved over', puts() === before);
  process.exit(failed ? 1 : 0);
})();

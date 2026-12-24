// admin-workspace-open.test.js — runs the Workspace object out of src/admin.html with a stub page.
//
//   node tests/js/admin-workspace-open.test.js
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', '..', 'src/admin.html'), 'utf8');
const start = html.indexOf('const Workspace={');
const end = html.indexOf('\n};', start) + 3;
const esc = new Function(`${html.match(/^const esc = .*$/m)[0]} return esc;`)();

const els = {};
const $ = id => (els[id] = els[id] || { value: '', textContent: '', innerHTML: '', readOnly: false, style: {} });
const calls = [];
const toasts = [];
let reply;
let entries = [];
const fetch = async (url, opts) => {
  calls.push({ method: (opts && opts.method) || 'GET', url, body: opts && opts.body && JSON.parse(opts.body) });
  if (url.startsWith('/api/workspace/browse')) return { ok: true, status: 200, json: async () => ({ entries }) };
  return reply(url, opts);
};
const Workspace = new Function('$', 'fetch', 'toast', 'esc', 'confirm', 'ic',
  `${html.slice(start, end)} return Workspace;`)($, fetch, m => toasts.push(m), esc, () => true, () => '');

const res = (status, body) => ({ ok: status < 300, status, json: async () => body });
const answer = (status, body) => async () => res(status, body);
// an answer that is given when the test says so
const held = () => { let go; let drop; const p = new Promise((r, j) => { go = r; drop = j; }); return { p, go, drop }; };
let failed = 0;
const check = (name, ok) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}`); if (!ok) failed++; };
const puts = () => calls.filter(c => c.method === 'PUT');
const type = text => { $('ws-editor').value = text; Workspace.dirty = true; $('ws-save-btn').style.display = ''; };
// what a browser's text box does to line ends
const asTextBox = () => { let v = ''; Object.defineProperty($('ws-editor'), 'value', { get: () => v, set: s => { v = String(s).replace(/\r\n?/g, '\n'); } }); };

(async () => {
  asTextBox();
  reply = answer(200, { content: 'hello', sha256: 'h1' });
  await Workspace.openFile('Uploads/a.txt');
  check('opens through /api/workspace/read', calls.some(c => c.url === '/api/workspace/read?path=Uploads%2Fa.txt'));
  check('text is in an editable editor', $('ws-editor').value === 'hello' && !$('ws-editor').readOnly);
  reply = answer(200, { ok: true, sha256: 'h2' });
  await Workspace.save();
  check('an opened file is saved with the hash it was opened with', puts().length === 1 && puts()[0].body.base_sha256 === 'h1');
  await Workspace.save();
  check('the next save uses the hash of what was saved', puts()[1].body.base_sha256 === 'h2');

  reply = answer(409, { error: 'The file changed since you opened it.', changed: true });
  type('mine');
  await Workspace.save();
  check('a changed file: message, work stays unsaved', /a\.txt: The file changed/.test(toasts.at(-1)) && Workspace.dirty && $('ws-editor').value === 'mine');
  Workspace.dirty = false;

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
    const before = puts().length;
    await Workspace.openFile('Uploads/b.txt');
    check(`${name}: nothing typed into the editor`, $('ws-editor').value === '' && $('ws-editor').readOnly);
    type('typed anyway');
    await Workspace.save();
    Workspace.dirty = false;
    check(`${name}: nothing is sent`, puts().length === before);
  }

  // line ends and byte-order mark
  reply = answer(200, { content: 'a\r\nb\r\n', sha256: 'c' });
  await Workspace.openFile('Uploads/win.txt');
  reply = answer(200, { ok: true });
  await Workspace.save();
  check('CRLF is put back on save', puts().at(-1).body.content === 'a\r\nb\r\n');
  reply = answer(200, { content: 'a\nb\n', sha256: 'c' });
  await Workspace.openFile('Uploads/unix.txt');
  reply = answer(200, { ok: true });
  await Workspace.save();
  check('LF stays LF', puts().at(-1).body.content === 'a\nb\n');
  for (const [name, content] of [['mixed line ends', 'a\r\nb\n'], ['lone CR', 'a\rb'], ['byte-order mark', '\ufeffa\n']]) {
    reply = answer(200, { content, sha256: 'c' });
    const before = puts().length;
    await Workspace.openFile('Uploads/odd.txt');
    await Workspace.save();
    check(`${name}: read only, with a note`, $('ws-editor').readOnly && puts().length === before && /read only/.test($('ws-file-size').textContent));
  }

  // late answers: A, B, A and A twice — only the newest open may fill the editor
  for (const [name, order] of [['A, B, A', ['A', 'B', 'A']], ['A twice', ['A', 'A']]]) {
    for (const late of ['text', 'refusal', 'network error']) {
      const gates = [];
      reply = () => { const g = held(); gates.push(g); return g.p; };
      const opens = order.map(f => Workspace.openFile(`Uploads/${f}.txt`));
      gates.at(-1).go(res(200, { content: 'newest', sha256: 'n' }));
      await opens.at(-1);
      type('typed by me');
      const toastsBefore = toasts.length;
      gates.slice(0, -1).forEach(g => (late === 'network error' ? g.drop(new Error('late'))
        : g.go(late === 'refusal' ? res(500, { error: 'late' }) : res(200, { content: 'old', sha256: 'o' }))));
      await Promise.all(opens);
      check(`${name}, late ${late}: typed text and state stay`,
        $('ws-editor').value === 'typed by me' && !$('ws-editor').readOnly && Workspace.baseHash === 'n' && toasts.length === toastsBefore);
      Workspace.dirty = false;
    }
  }

  // a save that ends late
  reply = answer(200, { content: 'one', sha256: 's1' });
  await Workspace.openFile('Uploads/first.txt');
  let gate = held();
  reply = () => gate.p;
  type('one saved');
  let saving = Workspace.save();
  type('one saved, and more');
  gate.go(res(200, { ok: true, sha256: 's2' }));
  await saving;
  check('typed during a save: still unsaved, Save still shown', Workspace.dirty && $('ws-save-btn').style.display === '');
  gate = held();
  reply = () => gate.p;
  saving = Workspace.save();
  Workspace.dirty = false;
  reply = answer(200, { content: 'two', sha256: 't1' });
  await Workspace.openFile('Uploads/second.txt');
  type('two, unsaved');
  gate.go(res(200, { ok: true, sha256: 's3' }));
  await saving;
  check('a save of another file ends: this one stays unsaved and keeps its hash', Workspace.dirty && Workspace.baseHash === 't1');
  check('the message names the file that was saved', toasts.at(-1) === 'Saved: first.txt');
  Workspace.dirty = false;

  // names from the disk are data, never script
  const evil = `x');alert(1);//".txt`;
  entries = [{ type: 'file', name: evil, size: 3 }, { type: 'dir', name: `d');alert(2);//` }];
  await Workspace.load(`p');alert(3);//`);
  const tree = $('ws-tree').innerHTML;
  const handlers = [...tree.matchAll(/ onclick="([^"]*)"/g)].map(m => m[1]);
  check('tree handlers are fixed code', handlers.length === 3 && handlers.every(h => /^Workspace\.(load|openFile)\(this\.dataset\.a\)$/.test(h)));
  const unescape = s => s.replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&');
  check('the name arrives whole in data-a', [...tree.matchAll(/ data-a="([^"]*)"/g)].map(m => unescape(m[1])).includes(`p');alert(3);///${evil}`));
  entries = [];

  // media preview, then delete
  reply = answer(200, { content: 'x' });
  const before = puts().length;
  await Workspace.openFile('Uploads/pic.png');
  await Workspace.save();
  check('a media preview cannot be saved over', puts().length === before);
  reply = answer(200, { ok: true });
  await Workspace.deleteFile('Uploads/pic.png');
  check('after delete the button and the preview are gone',
    $('ws-del-btn').style.display === 'none' && $('ws-media').innerHTML === '' && $('ws-media').style.display === 'none' && $('ws-save-btn').style.display === 'none');
  process.exit(failed ? 1 : 0);
})();

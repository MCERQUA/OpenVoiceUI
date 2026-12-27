// default-pages-behaviour.test.js — runs functions out of the ready-made pages against a stand-in page:
// what each page does when the server says no, and that names stay text wherever they are written.
//
//   node tests/js/default-pages-behaviour.test.js
const fs = require('fs');
const path = require('path');

const PAGES = process.env.PAGES || path.join(__dirname, '..', '..', 'default-pages');
const read = name => fs.readFileSync(path.join(PAGES, name), 'utf8');

// one function of a page, from its first line to the closing brace at the same indent
function fn(html, name) {
  const m = new RegExp('^([ \\t]*)(?:async )?function ' + name + '\\(.*$', 'm').exec(html);
  if (!m) throw new Error('no function ' + name);
  if (/\}\s*$/.test(m[0])) return m[0];
  const end = html.indexOf('\n' + m[1] + '}', m.index + m[0].length);
  return html.slice(m.index, end + m[1].length + 2);
}
const line = (html, start) => {
  const at = html.indexOf(start);
  if (at < 0) throw new Error('no line ' + start);
  return html.slice(at, html.indexOf('\n', at));
};
function build(scope, code, names) {
  return new Function(...Object.keys(scope), `${code}\nreturn { ${names} };`)(...Object.values(scope));
}

function element() {
  const classes = new Set();
  return {
    textContent: '', innerHTML: '', value: '', src: '', disabled: false, style: {}, children: [],
    classList: {
      add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
      toggle: (c, on) => { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); },
    },
    appendChild(child) { this.children.push(child); }, focus() {}, scrollIntoView() {}, querySelector: () => element(),
  };
}
function standIn() {
  const els = {};
  const get = id => (els[id] = els[id] || element());
  return { els, get, document: { getElementById: get, querySelector: () => element(), createElement: element } };
}
const answer = (status, body) => ({
  ok: status < 400, status, headers: { get: () => 'application/json' },
  json: async () => body, text: async () => JSON.stringify(body || {}),
});
const settle = () => new Promise(done => setTimeout(done, 20));

let failed = 0;
const check = (name, ok, got) => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + got}`);
  if (!ok) failed++;
};

async function gridOrder() {
  const html = read('grid-creator.html');
  for (const status of [500, 200]) {
    const page = standIn(), spoken = [];
    page.get('brief').value = 'spring offer';
    const { placeOrder } = build({
      $: page.get, fetch: async () => answer(status, {}), uuid: () => 'r1', gridType: 'post', layout: 'composite',
      window: { parent: { postMessage: m => spoken.push(m) } }, loadJobs: () => {}, renderRefs: () => {}, setTimeout: () => 0,
    }, `let chosenRefs = [];\n${fn(html, 'showError')}\n${fn(html, 'placeOrder')}`, 'placeOrder');
    await placeOrder();
    const said = page.get('orderError').textContent;
    if (status === 500) {
      check('grid: an order the server did not save is not sent on', spoken.length === 0, JSON.stringify(spoken));
      check('grid: it says so and keeps what was typed',
        /not saved/.test(said) && page.get('brief').value === 'spring offer', said);
    } else check('grid: a saved order is sent on', spoken.length === 1 && !said, spoken.length + ' ' + said);
  }
}

async function imageStudio() {
  const html = read('ai-image-creator.html');
  for (const url of ['', '/uploads/a.png']) {
    const page = standIn(), toasts = [], calls = [];
    page.get('creator-prompt').value = 'a red van';
    const app = build({
      document: page.document, selectedStyle: '', selectedModel: 'model', selectedQuality: '', selectedAspect: '1:1',
      refImages: [], toast: t => toasts.push(t), renderGallery: () => {}, setInterval: () => 0, clearInterval: () => {},
      console: { log() {}, error() {} },
      fetch: async (address, opts) => {
        calls.push(`${opts.method} ${address}`);
        return answer(200, { images: [{ url, data: 'AAAA', mime_type: 'image/png' }] });
      },
    }, `let lastResult = null, galleryItems = [];
${['generateImage', 'readAnswer', 'showError', 'galleryCall', 'saveToGallery'].map(n => fn(html, n)).join('\n')}`,
    'generateImage, saveToGallery');
    await app.generateImage();
    const warned = page.get('gen-error').textContent;
    await app.saveToGallery();
    const listed = calls.includes('POST /api/image-gen/saved');
    if (url) {
      check('image studio: a saved picture gets no warning and can be listed', !warned && listed, warned + ' ' + calls);
    } else {
      check('image studio: a picture that was not saved says so at once', /could not be saved/.test(warned), warned);
      check('image studio: it is not listed and says why',
        !listed && /not saved on the server/.test(toasts.join(' ')), calls + ' ' + toasts);
    }
  }
}

function albumsPage(page, fetch, seen) {
  const html = read('job-albums.html');
  return build({
    document: page.document, fetch, console: { error() {} },
    FormData: class { append(key, file) { seen.sent.push(file.name); } },
    renderAlbums: albums => seen.albums.push(albums.length), openAlbum: async () => {},
    showToast: (text, kind) => seen.toasts.push(`${kind}: ${text}`),
  }, `let currentAlbum = { id: 'a1' };
${line(html, 'const waitingPhotos')}
${['getJson', 'loadAlbums', 'whyNotAdded', 'showAddError', 'addPhotos', 'retryAdd', 'sendPhotos'].map(n => fn(html, n)).join('\n')}`,
  'loadAlbums, addPhotos, retryAdd');
}

async function albums() {
  for (const [status, words] of [[401, /signed out/], [500, /could not be loaded/], [200, null]]) {
    const page = standIn(), seen = { albums: [], toasts: [], sent: [] };
    await albumsPage(page, async () => answer(status, { albums: [] }), seen).loadAlbums();
    const box = page.get('albums-error'), said = page.get('albums-error-msg').textContent;
    if (words) {
      check(`albums: error ${status} is said, not shown as an empty list`,
        box.classList.contains('on') && words.test(said) && !seen.albums.length, said);
    } else check('albums: a good answer shows the list and no error', !box.classList.contains('on') && seen.albums.length === 1, said);
  }

  const offline = () => { throw new TypeError('offline'); };
  for (const [name, reply, words] of [
    ['a sign-in that ran out', () => answer(401, {}), /sign-in ran out/],
    ['a file that is too large', () => answer(413, {}), /too large/],
    ['no connection', offline, /No connection/]]) {
    const page = standIn(), seen = { albums: [], toasts: [], sent: [] };
    let now = reply;
    const app = albumsPage(page, async () => now(), seen);
    const input = { files: [{ name: 'one.jpg' }, { name: 'two.jpg' }], value: 'x' };
    await app.addPhotos(input);
    const said = page.get('add-error-msg').textContent;
    check(`add photos: ${name} is the reason given`,
      page.get('add-error').classList.contains('on') && /2 photos were not added/.test(said) && words.test(said), said);
    now = () => answer(200, {});
    seen.sent.length = 0;
    await app.retryAdd();
    check(`add photos: Retry sends the same two files again after ${name}`,
      seen.sent.join() === 'one.jpg,two.jpg' && !page.get('add-error').classList.contains('on'), seen.sent.join());
  }
}

async function voices() {
  const html = read('voice-studio.html');
  const page = standIn();
  const { loadVoiceLibrary } = build({
    $: page.get, apiFetch: async () => answer(401, {}), renderVoiceLibrary: () => {}, updateTestSelect: () => {},
  }, `let allVoices = [];\n${['escHtml', 'problem', 'why', 'loadVoiceLibrary'].map(n => fn(html, n)).join('\n')}`,
  'loadVoiceLibrary');
  loadVoiceLibrary();
  await settle();
  const said = page.get('voiceLibrary').innerHTML;
  check('voice studio: voices that could not be loaded say why', /could not be loaded\. You are signed out/.test(said), said);
}

function names() {
  const hostile = 'a"b\'c<img src=x onerror=1>&';
  const safe = out => !/["'<>]/.test(out) && out.includes('&quot;') && out.includes('&#39;') && out.includes('&lt;');
  const decode = out => out.replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
  const takes = (page, code, name) => build({ document: standIn().document }, code, name)[name];
  const helpers = [
    ['interactive-map.html', h => takes(h, fn(h, 'esc'), 'esc')],
    ['bulk-image-uploader.html', h => takes(h, fn(h, 'esc'), 'esc')],
    ['chatgpt-import.html', h => takes(h, fn(h, 'esc'), 'esc')],
    ['job-albums.html', h => takes(h, fn(h, 'esc'), 'esc')],
    ['camera-capture.html', h => takes(h, fn(h, 'esc'), 'esc')],
    ['voice-studio.html', h => takes(h, fn(h, 'escHtml'), 'escHtml')],
    ['website-setup.html', h => takes(h, line(h, 'const esc='), 'esc')],
    ['desktop.html', h => takes(h, fn(h, '_escHtml'), '_escHtml')],
  ];
  for (const [name, pick] of helpers) {
    const out = pick(read(name))(hostile);
    check(`${name}: a name stays text, also inside quotes`, safe(out) && decode(out) === hostile, out);
  }

  const map = read('interactive-map.html');
  const from = map.indexOf('const popup = `');
  const popupCode = map.slice(from, map.indexOf('</div>`;', from) + '</div>`;'.length);
  const value = 'x" onmouseover="alert(1)';
  const popup = build({
    esc: takes(map, fn(map, 'esc'), 'esc'), title: value, subtitle: value, phone: value, email: value, addr: value,
    status: value, catName: value, color: '#3b82f6', loc: {},
  }, popupCode, 'popup').popup;
  check('map pin: a quote in a phone or e-mail value adds no attribute',
    !/"\s*onmouseover=/.test(popup) && popup.includes('href="tel:x&quot;'), popup);

  const voice = read('voice-studio.html');
  const { jsArg } = build({}, `${fn(voice, 'escHtml')}\n${fn(voice, 'jsArg')}`, 'jsArg');
  const spoken = "x'); alert(1); ('";
  let got = [];
  new Function('quickTest', decode(`quickTest(${jsArg(spoken)})`))((...a) => { got = a; });
  check('voice studio: a voice id in a button stays one value', got.length === 1 && got[0] === spoken, got);
}

async function explorer() {
  const html = read('file-explorer.html');
  const page = standIn();
  const { loadDir } = build({
    document: page.document, fetch: async () => answer(401, { error: 'Unauthorized' }), renderFileList: () => {},
  }, `let currentEntries = [];\n${['loadDir', 'showListMsg', 'showSignedOut', 'showUnavail'].map(n => fn(html, n)).join('\n')}`,
  'loadDir');
  await loadDir('');
  const box = page.get('list-msg'), link = box.children[0] || {};
  check('files: a sign-in that ran out is said, with a way back in',
    /signed out/.test(box.textContent) && link.target === '_top' && link.href === '/', box.textContent);

  const { fetchTree } = build({ fetch: async () => answer(401, { error: 'Unauthorized' }) }, fn(html, 'fetchTree'), 'fetchTree');
  const tree = await fetchTree('');
  check('files: the folder tree answers instead of loading for ever', tree.signedOut && Array.isArray(tree.dirs), JSON.stringify(tree));
}

async function clearForm() {
  const html = read('website-setup.html');
  for (const replaced of [true, false]) {
    const page = standIn(), posts = [];
    const app = build({
      $: page.get, formData: {}, authGet: async () => answer(200, {}),
      authPost: async address => { posts.push(address); return answer(200, replaced ? { ok: true, replaced: true } : { ok: true }); },
    }, `let _loaded = true, _templateBefore = null, _resetSaved = Promise.resolve();
${['_replaceRecord', '_showSaved', '_persistReset'].map(n => fn(html, n)).join('\n')}`, '_persistReset');
    app._persistReset();
    await settle();
    const said = page.get('saveLabel').textContent;
    check('clear form: it asks the server to replace the record', posts[0].endsWith('website-creator.json?replace=1'), posts[0]);
    check(replaced ? 'clear form: a replaced record says saved' : 'clear form: a record that was only merged does not say saved',
      replaced ? said === 'All changes saved' : /Not cleared/.test(said), said);
  }
}

function uploadRow() {
  const html = read('bulk-image-uploader.html');
  const page = standIn();
  const { setQI } = build({ $: page.get, updQCt: () => {} }, fn(html, 'setQI'), 'setQI');
  setQI(1, 0, 'err', 'Not sent');
  const red = page.get('qi1').classList.contains('failed');
  setQI(1, 40, 'up');
  const again = page.get('qi1').classList.contains('failed');
  setQI(1, 100, 'ok');
  check('uploader: a row is marked failed only while it is failed',
    red && !again && !page.get('qi1').classList.contains('failed'), `${red} ${again}`);
}

async function clearTwice() {
  const html = read('website-setup.html');
  const page = standIn(), posts = [], undos = [];
  const app = build({
    $: page.get, authPost: async (address, body) => { posts.push([address, JSON.stringify(body)]); return answer(200, {}); },
    closeReset: () => {}, populateUI: () => {}, renderStitchState: () => {}, hideBuildPanel: () => {}, toast: () => {},
    offerUndo: (text, back) => undos.push(back), _persistReset: () => {}, _undoReset: () => {}, console: { error() {} },
  }, `let formData, _buildProject, _consoleLastLineCount, _pollInterval = null, saveTimer = null, _keptBeforeClear = null, _templateBefore = null;
${['_defaultFormData', '_holdsAnswers', 'doReset'].map(n => fn(html, n)).join('\n')}
formData = _defaultFormData(); formData.basics.businessName = 'Example Bakery';
const read = () => formData;`, 'doReset, read');
  app.doReset();
  app.doReset();
  const kept = posts.filter(p => p[0].endsWith('website-creator-previous.json'));
  check('clear twice: the kept copy is written once, with the answers', kept.length === 1 && kept[0][1].includes('Example Bakery'),
    kept.length);
  undos[undos.length - 1]();
  check('clear twice: Undo still brings the answers back', app.read().basics.businessName === 'Example Bakery',
    app.read().basics.businessName);

  const marks = [{ slug: 'calm-blue' }, { cleared: true }];
  const cleared = build({
    $: page.get, formData: {}, authGet: async () => answer(200, marks.shift()),
    authPost: async () => answer(200, { ok: true, replaced: true }),
  }, `let _loaded = true, _templateBefore = null, _resetSaved = Promise.resolve();
${['_replaceRecord', '_showSaved', '_persistReset'].map(n => fn(html, n)).join('\n')}
const template = () => _templateBefore;`, '_persistReset, template');
  cleared._persistReset();
  await settle();
  cleared._persistReset();
  await settle();
  check('clear twice: the chosen template is still there for Undo', (cleared.template() || {}).slug === 'calm-blue',
    JSON.stringify(cleared.template()));
}

// the desktop draws a page's own icon in its menus and windows, the built-in glyph when it has none
function ownIcons() {
  const html = read('desktop.html');
  const { ownIconHtml } = build({ getIcon: glyph => `<svg>${glyph}</svg>` },
    `${fn(html, '_escHtml')}\n${fn(html, 'ownIconHtml')}`, 'ownIconHtml');
  check('desktop: no own icon, the glyph', ownIconHtml(null, 'chart') === '<svg>chart</svg>', ownIconHtml(null, 'chart'));
  check('desktop: the own icon', ownIconHtml('/icons/a.png', 'chart').startsWith('<img src="/icons/a.png"'), ownIconHtml('/icons/a.png', 'chart'));
  const odd = ownIconHtml('/a" onerror="x', 'chart');
  check('desktop: an odd icon address stays inside its quotes', !odd.includes('" onerror="'), odd);
  const bare = html.split('\n').filter(l => l.includes('getIcon(getPageIconType(') && !/^\s*: getIcon/.test(l));
  check('desktop: no place draws a page without looking at its own icon', bare.length === 0, bare.join('\n'));
}

(async () => {
  for (const part of [ownIcons, gridOrder, imageStudio, albums, voices, names, explorer, clearForm, uploadRow, clearTwice]) {
    try { await part(); } catch (e) { check(`${part.name} ran`, false, e.stack); }
  }
  console.log(failed ? `${failed} failed` : 'all passed');
  process.exit(failed ? 1 : 0);
})();

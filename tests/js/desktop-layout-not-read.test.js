// A saved desktop layout that could not be read is never saved over (a refused read looked like a first visit).
const fs = require('fs'), path = require('path'), assert = require('assert');
const html = fs.readFileSync(process.argv[2] || path.join(__dirname, '../../default-pages/desktop.html'), 'utf8');
const cut = (from, to) => { const a = html.indexOf(from), b = html.indexOf(to, a); assert(a > 0 && b > a, from); return html.slice(a, b); };
const code = cut('let _stateDirty = false;', '/* ═') + cut('let _manifestEtag = null;', '    // Categories to hide from desktop') +
  "    if (knownPages.length === 0) { knownPages = Object.keys(data.pages); desktopPages = ['hermes']; saveState(); }\n  } catch (e) { failed.push(e.message); }\n}\n";
const LAYOUT = { theme: 'ubuntu', iconPositions: { a: { x: 1 } }, customFolders: [{ id: 'f' }], desktopPages: ['a'], knownPages: ['a', 'b'] };

async function open(answers) {
  const saved = [], failed = [];
  const fetch = async (url, o = {}) => {
    if (o.method === 'PATCH') { saved.push(JSON.parse(JSON.parse(o.body).description)); return { ok: true, status: 200 }; }
    if (/desktop-(tablet|phone)$/.test(url)) return { ok: false, status: 404 };
    if (/page\/desktop$/.test(url)) {
      const a = answers.length > 1 ? answers.shift() : answers[0];
      if (a === 'lost') throw new Error('network');
      return { ok: a.status === 200, status: a.status, json: async () => { if (a.broken) throw new Error('half'); return a.body; } };
    }
    return { ok: true, status: 200, headers: { get: () => null }, json: async () => ({ pages: { a: {}, b: {} }, categories: {} }) };
  };
  const run = new Function('fetch', 'failed', 'applyWallpaper', 'console', `
    let currentTheme = 'xp', iconPositions = {}, iconPositionsTablet = {}, iconPositionsPhone = {}, recycleBin = [], customFolders = [],
      desktopPages = [], knownPages = [], wallpaperUrl = null, savedPageCategories = {}, recentPages = [], currentBreakpoint = 'desktop', _saveTimer;
    ${code}
    return { loadState, fetchManifest, save: _doSaveState, state: () => ({ currentTheme, knownPages, customFolders }) };`)(fetch, failed, () => {}, { warn() {} });
  await run.loadState(); await run.fetchManifest(); await new Promise(r => setTimeout(r, 600));
  return { run, saved, failed };
}

(async () => {
  const good = { status: 200, body: { description: JSON.stringify(LAYOUT) } };
  for (const bad of [{ status: 401 }, { status: 429 }, { status: 502 }, 'lost', { status: 200, broken: true }, { status: 200, body: { description: '{"theme":' } }]) {
    const r = await open([bad]);
    assert.deepStrictEqual(r.saved, [], 'saved over an unread layout: ' + JSON.stringify(bad));
    assert.strictEqual(r.failed.length, 1);
    r.run.save(); assert.deepStrictEqual(r.saved, [], 'a direct save goes out too');
  }
  let r = await open([{ status: 401 }, good]);                         // refused once, read at the next try
  assert.strictEqual(r.run.state().currentTheme, 'ubuntu'); assert.strictEqual(r.run.state().customFolders.length, 1);
  assert.deepStrictEqual(r.saved, []);
  r.run.save(); assert.strictEqual(r.saved[0].theme, 'ubuntu');         // from then on changes are saved
  for (const first of [{ status: 404 }, { status: 200, body: {} }, { status: 200, body: { description: 'Your desktop' } }]) {   // a real first visit still gets its defaults
    r = await open([first]); assert.strictEqual(r.saved.length, 1); assert.deepStrictEqual(r.saved[0].desktopPages, ['hermes']);
  }
  console.log('ok');
})().catch(e => { console.error(e); process.exit(1); });

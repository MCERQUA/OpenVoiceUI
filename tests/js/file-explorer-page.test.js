// file-explorer-page.test.js — runs functions out of default-pages/file-explorer.html with a stub page.
//
//   node tests/js/file-explorer-page.test.js
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', '..', 'default-pages/file-explorer.html'), 'utf8');
const cut = (from, to) => html.slice(html.indexOf(from), html.indexOf(to, html.indexOf(from)));

const els = {};
const document = { getElementById: id => (els[id] = els[id] || { innerHTML: '', textContent: '' }) };
let sites = [];
const fetch = async () => ({ headers: { get: () => 'application/json' }, json: async () => ({ entries: sites }) });
const escHtml = cut('function escHtml', '\n');
const page = new Function('document', 'fetch', `
  ${escHtml}
  ${cut('/* MARKDOWN RENDERER */', '/* ICON & FORMAT HELPERS */')}
  ${cut('function updateBreadcrumb', '/* LOAD DIRECTORY */')}
  ${cut('async function buildQuickAccess', '/* MARKDOWN RENDERER */')}
  return { renderMarkdown, safeUrl, updateBreadcrumb, buildQuickAccess };`)(document, fetch);

let failed = 0;
const check = (name, ok, got) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + got}`); if (!ok) failed++; };
const md = page.renderMarkdown;
// every tag in the output is one the renderer writes, with only the attributes it writes
const OURS = /^<(\/?(h[1-6]|p|ul|ol|li|blockquote|pre|code|strong|em|del|table|thead|tbody|tr|th|td|span|a)|br|hr|span class="md-img"|a href="[^"<>]*" target="_blank" rel="noopener")>$/;
const clean = out => (out.match(/<[^>]*>?/g) || []).every(t => OURS.test(t));
const hrefs = out => [...out.matchAll(/ href="([^"]*)"/g)].map(m => m[1]);

const X = '<img src=x onerror=alert(1)>';
for (const [name, text] of [['paragraph', X], ['heading', '# ' + X], ['list', '- ' + X], ['numbered list', '1. ' + X],
  ['quote', '> ' + X], ['table', `|${X}|b|\n|-|-|\n|${X}|d|`], ['bold', `**${X}**`], ['code span', '`' + X + '`'],
  ['code block', '```\n' + X + '\n```'], ['unclosed code block', '```\n' + X], ['link label', `[${X}](https://a.example)`],
  ['image alt', `![${X}](a.png)`], ['code language', '```' + X + '\n```']]) {
  const out = md(text);
  check(`markup in a ${name} stays text`, clean(out) && !out.includes('<img'), out);
}
for (const url of ['javascript:alert(1)', 'JavaScript:alert(1)', 'JAVASCRIPT:alert(1)', ' javascript:alert(1)',
  'java\tscript:alert(1)', 'jav\u0001ascript:alert(1)', '\u0000javascript:alert(1)', 'java\u200bscript:alert(1)',
  '\u00a0javascript:alert(1)', 'data:text/html,hi', 'vbscript:x', 'file:///etc/passwd']) {
  const out = md(`[go](${url})`);
  check(`no link for ${JSON.stringify(url)}`, hrefs(out).length === 0 && clean(out), out);
}
for (const url of ['https://a.example/x?a=1&b=2', 'HTTP://a.example', 'mailto:a@example.com', '/pages/x.html', 'notes/a_b_c.md', '#part', '../x*y*.md']) {
  const out = md(`[go](${url})`);
  check(`a link for ${url}`, hrefs(out)[0] === url.replace(/&/g, '&amp;') && clean(out), out);
}
let out = md('[go](https://a.example/" onmouseover="alert(1))');
check('a double quote stays inside the link target', clean(out) && !/" onmouseover="/.test(out), out);
out = md("[go](https://a.example/'x) and [x](&#106;avascript:alert(1))");
check('quotes and entities are not decoded into markup or a scheme', clean(out) && hrefs(out).every(h => !h.startsWith('javascript') && !h.includes("'")), out);
out = md('`a_b_ **c** [d](e)` and **bold** [_it_](x.md)');
check('a code span is left as typed; emphasis and links still work',
  out.includes('<code>a_b_ **c** [d](e)</code>') && out.includes('<strong>bold</strong>') && out.includes('<a href="x.md" target="_blank" rel="noopener"><em>it</em></a>'), out);
out = md('```\n<b> & "q"\n```');
check('a code block shows its text', out === '<pre><code>&lt;b&gt; &amp; &quot;q&quot;</code></pre>', out);

(async () => {
  // folder names are data, never script
  const evil = `x');alert(1);//"<b>`;
  page.updateBreadcrumb(`a/${evil.replace(/\//g, '')}`);
  sites = [{ type: 'dir', name: evil }];
  await page.buildQuickAccess();
  for (const [name, out] of [['breadcrumb', els.breadcrumb.innerHTML], ['quick access', els['qa-sites'].innerHTML]]) {
    const handlers = [...out.matchAll(/ onclick="([^"]*)"/g)].map(m => m[1]);
    check(`${name}: handlers are fixed code and the name is not markup`,
      handlers.length >= 2 && handlers.every(h => h === "navigate('')" || h === 'navigate(this.dataset.path)') && !out.includes('<b>'), out);
  }
  process.exit(failed ? 1 : 0);
})();

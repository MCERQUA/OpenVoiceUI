// website-setup-phone.test.js — on a phone the form of the website setup page stays reachable
//
//   node tests/js/website-setup-phone.test.js
//   PAGE=/path/to/website-setup.html node tests/js/website-setup-phone.test.js      # another copy
//
// The build monitor opened over the form whenever an earlier build was found, and the box for a failed
// upload stood over the buttons without a way to close it. Now a build found when the page opens shows only
// the title bar on a phone, one the person has just started opens the monitor, a monitor that is already there
// stays as the person has it, and the box stands above the buttons (and above "Undo") and has a Close button.
//
// Runs the page's own functions with a small made-up page around them.

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const html = fs.readFileSync(process.env.PAGE || path.join(__dirname, '..', '..', 'default-pages', 'website-setup.html'), 'utf8');
let bad = 0;
const check = (name, ok, more) => { if (!ok) bad++; console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok || more === undefined ? '' : '  ' + JSON.stringify(more))); };
const cut = (from, to) => { const i = html.indexOf(from), j = html.indexOf(to, i); if (i < 0 || j < 0) throw new Error('not found: ' + from); return html.slice(i, j); };
const CODE = cut('let _bpExpanded=false', 'function bpTab(') + '\n' + cut('function uploadFailed(', 'async function handleUpload(')
  + '\n' + cut('let undoFn=null', '// ── Toast ──');

function page(width, height) {
  if (width === true) [width, height] = [390, 844];
  if (width === false) [width, height] = [1440, 900];
  const root = {};
  class El {
    constructor(tag) { this.tag = tag; this.children = []; this.style = {}; this.className = ''; this.attrs = {}; this.parent = null; this.offsetHeight = 0; this.textContent = ''; }
    get classList() {
      const el = this, list = () => el.className.split(/\s+/).filter(Boolean);
      return {
        add: (c) => { if (!list().includes(c)) el.className = [...list(), c].join(' '); },
        remove: (c) => { el.className = list().filter((x) => x !== c).join(' '); },
        toggle: (c, on) => { on ? el.classList.add(c) : el.classList.remove(c); },
        contains: (c) => list().includes(c),
      };
    }
    setAttribute(k, v) { this.attrs[k] = v; }
    append(...e) { e.forEach((x) => this.appendChild(x)); }
    appendChild(e) { if (e.parent) e.parent.children = e.parent.children.filter((x) => x !== e); e.parent = this; this.children.push(e); return e; }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter((x) => x !== this); this.parent = null; }
    all() { return this.children.flatMap((c) => [c, ...c.all()]); }
    querySelector(q) { return this.all().find((e) => e.classList.contains(q.slice(1))) || null; }
  }
  const body = new El('body'), panel = new El('div'), bar = new El('div'), undo = new El('div'), msg = new El('span');
  panel.id = 'buildPanel'; panel.className = 'build-panel bp-hidden'; bar.className = 'action-bar'; bar.offsetHeight = 132;
  undo.id = 'undoBar'; undo.className = 'undo-bar'; undo.offsetHeight = 60; msg.id = 'undoMsg'; undo.append(msg);
  body.append(panel, bar, undo);
  const box = {
    document: { body, createElement: (t) => new El(t), querySelector: (q) => body.querySelector(q), documentElement: { style: { setProperty: (k, v) => { root[k] = v; } } } },
    $: (id) => body.all().find((e) => e.id === id) || null,
    console, toast() {}, setTimeout: (fn) => { box.late = fn; return 1; }, clearTimeout() {},
  };
  box.window = box; box.addEventListener = () => {}; box.removeEventListener = () => {};
  box.matchMedia = (q) => ({ matches: q.split(',').some((one) => {
    const m = one.trim().match(/^\((max)-(width|height): (\d+)px\)$/); if (!m) throw new Error('not understood: ' + q);
    return (m[2] === 'width' ? width : height) <= Number(m[3]);
  }) });
  vm.createContext(box);
  vm.runInContext(CODE + '\nthis.f={showBuildPanel,hideBuildPanel,toggleBuildPanel,uploadFailed,offerUndo,runUndo};', box);
  return { f: box.f, body, panel, root, undo, late: () => box.late(), open: () => panel.classList.contains('expanded'), shown: () => !panel.classList.contains('bp-hidden') };
}

let p = page(true);
p.f.showBuildPanel();
check('phone: a build found when the page opens shows only its title bar', p.shown() && !p.open(), p.panel.className);
p.f.toggleBuildPanel();
check('phone: a tap on the title bar opens it', p.open());
p.f.showBuildPanel();
check('phone: opened by hand stays open when the build is found again', p.open());
p = page(true); p.f.showBuildPanel(true);
check('phone: a build just started opens the monitor', p.open());
p.f.showBuildPanel();
check('phone: and it stays open when the build is found again', p.open());
p.f.toggleBuildPanel(); p.f.showBuildPanel();
check('phone: closed by hand stays closed', !p.open());
p.f.showBuildPanel(true);
check('phone: the next build opens it again', p.open());
p = page(844, 390); p.f.showBuildPanel();
check('phone on its side: only the title bar', p.shown() && !p.open());
p = page(820, 1180); p.f.showBuildPanel();
check('tablet: opens as before', p.open());
p = page(false); p.f.showBuildPanel();
check('computer: opens as before', p.open());
p.f.toggleBuildPanel(); p.f.showBuildPanel();
check('computer: closed by hand stays closed', !p.open());
p.f.hideBuildPanel(); p.f.showBuildPanel();
check('computer: after the form was cleared it opens as before', p.open());

p = page(true);
let again = 0;
p.f.uploadFailed('roof.jpg: too large', () => { again++; });
p.f.uploadFailed('logo.png: no connection', () => { again++; });
const box = p.body.all().find((e) => e.id === 'upRetry');
const buttons = () => box.all().filter((e) => e.tag === 'button');
check('failed uploads: the box stands above the buttons', /bottom:calc\(var\(--bar-h,\d+px\) \+ 10px/.test(box.style.cssText) && p.root['--bar-h'] === '132px', [box.style.cssText, p.root]);
check('failed uploads: one line and one "Try again" each, one Close', buttons().map((b) => b.textContent).sort().join() === 'Close,Try again,Try again', buttons().map((b) => b.textContent));
check('failed uploads: every button is at least 44 px high', buttons().every((b) => /min-height:44px/.test(b.style.cssText)));
buttons().find((b) => b.textContent === 'Try again').onclick();
check('failed uploads: trying one again leaves the other', again === 1 && box.parent && buttons().filter((b) => b.textContent === 'Try again').length === 1);
buttons().find((b) => b.textContent === 'Try again').onclick();
check('failed uploads: after the last one the box is gone', again === 2 && !box.parent);
p.f.uploadFailed('roof.jpg: too large', () => {});
const next = p.body.all().find((e) => e.id === 'upRetry');
next.all().find((e) => e.textContent === 'Close').onclick();
check('failed uploads: Close takes the box away', !p.body.all().some((e) => e.id === 'upRetry'));

// "Undo" after clearing the form and the box for a failed upload are both there: neither covers the other
p = page(true);
p.f.uploadFailed('roof.jpg: too large', () => {});
const place = () => p.body.all().find((e) => e.id === 'upRetry').style.cssText;
p.f.offerUndo('Form cleared', () => {});
check('the box makes room for "Undo"', p.undo.classList.contains('on') && p.root['--undo-h'] === '68px' && /\+ var\(--undo-h,0px\)\)/.test(place()), [p.root, place()]);
p.f.runUndo();
check('after "Undo" the box is back above the buttons', !p.undo.classList.contains('on') && p.root['--undo-h'] === '0px', p.root);
p.f.offerUndo('Form cleared', () => {}); p.late();
check('and also when "Undo" goes away by itself', !p.undo.classList.contains('on') && p.root['--undo-h'] === '0px', p.root);

const calls = [...html.matchAll(/^\s*showBuildPanel\(([^)]*)\);/gm)].map((m) => m[1]);
check('the three starts say so, the two finds do not', calls.join() === ',,true,true,true', calls);
console.log(bad ? bad + ' failed' : 'all passed');
process.exit(bad ? 1 : 0);

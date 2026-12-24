// While a picture goes up (and while it is tried again), the website setup and the desktop say so,
// until it has arrived or failed.
//   node tests/js/upload-shows-progress.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const PAGES = process.env.PAGES || path.join(__dirname, '..', '..', 'default-pages');

// The named functions of a page, those it has: each starts a line and ends with a brace at the start of a line.
function functions(file, names) {
    const source = fs.readFileSync(path.join(PAGES, file), 'utf8');
    return names.map((name) => source.match(new RegExp(`\\n((?:async )?function ${name}\\([\\s\\S]*?\\n\\})\\n`)))
        .filter(Boolean).map((found) => found[1]).join('\n');
}

function screen() {
    const element = () => ({
        children: [], textContent: '', parent: null,
        setAttribute() {},
        appendChild(child) { child.parent = this; this.children.push(child); },
        remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); },
        get firstChild() { return this.children[0] || null; },
    });
    const body = element();
    const document = {
        body, createElement: element, querySelectorAll: () => [],
        getElementById: (id) => body.children.find((child) => child.id === id) || null,
    };
    return { document, shown: () => body.children.flatMap((box) => box.children.map((line) => line.textContent)).join(' | ') };
}

function later() {
    let answer;
    const promise = new Promise((resolve) => { answer = resolve; });
    return { promise, answer };
}

const tick = () => new Promise(setImmediate);
const stored = { ok: true, status: 200, json: async () => ({ url: '/uploads/a.png' }) };
const refused = (status) => ({ ok: false, status, json: async () => ({ error: 'No room' }) });

function build(code, name, fakes) {
    return new Function(...Object.keys(fakes), `${code}\nreturn ${name};`)(...Object.values(fakes));
}

async function setupPage() {
    const { document, shown } = screen();
    const answers = [];
    const upload = build(functions('website-setup.html', ['uploadStatus', 'handleUpload']), 'handleUpload', {
        document, FormData: class { append() {} }, readIntoMemory: async (file) => file,
        authUpload: () => { const next = later(); answers.push(next); return next.promise; },
        formData: { images: { logo: {}, hero: {}, team: {} }, branding: {} },
        showUploadPreview() {}, scheduleSave() {}, toast() {}, uploadFailed() {},
    });
    const first = upload('logo', { name: 'logo.png' });
    const second = upload('hero', { name: 'hero.png' });
    await tick();
    assert.ok(shown().includes('logo.png') && shown().includes('hero.png'), 'setup: both uploads are on the screen');
    answers[0].answer(stored);
    await first;
    assert.ok(!shown().includes('logo.png') && shown().includes('hero.png'), 'setup: the other upload stays on the screen');
    answers[1].answer(refused(500));
    await second;
    assert.strictEqual(shown(), '', 'setup: nothing is left after a failure');
}

async function gallery() {
    const { document, shown } = screen();
    const answers = [];
    const formData = { images: { gallery: [] } };
    const upload = build(functions('website-setup.html', ['uploadStatus', 'handleBulkUpload']), 'handleBulkUpload', {
        document, FormData: class { append() {} }, readIntoMemory: async (file) => file,
        authUpload: () => { const next = later(); answers.push(next); return next.promise; },
        formData, renderGallery() {}, scheduleSave() {}, uploadFailed() {},
    });
    const run = upload([{ name: 'roof.png' }, { name: 'yard.png' }]);
    await tick();
    assert.ok(shown().includes('Uploading roof.png'), 'gallery: on the screen while it goes up');
    answers[0].answer(stored);
    await tick();
    assert.ok(!shown().includes('roof.png') && shown().includes('Uploading yard.png'), 'gallery: the next one is shown');
    answers[1].answer(refused(500));
    await run;
    assert.strictEqual(shown(), '', 'gallery: nothing is left after a failure');
    assert.strictEqual(formData.images.gallery.length, 1, 'gallery: the stored picture is kept');
}

async function desktop() {
    const { document, shown } = screen();
    const answers = [];
    const waits = [];
    let asked = 0;
    const upload = build(functions('desktop.html', ['uploadStatus', 'uploadWallpaper']), 'uploadWallpaper', {
        document, window: {}, FormData: class { append() {} },
        optimizeWallpaperImage: async (file) => file, readIntoMemory: async (file) => file,
        fetch: () => { const next = later(); answers.push(next); return next.promise; },
        setTimeout: (go) => waits.push(go),
        applyWallpaper() {}, saveState() {}, buildWallpaperSection: () => '', showConfirmModal: () => { asked += 1; },
    });
    const run = upload({ name: 'sea.jpg' });
    await tick();
    assert.ok(shown().includes('Uploading sea.jpg'), 'desktop: on the screen while it goes up');
    answers[0].answer(refused(429));
    await tick();
    assert.ok(shown().includes('again'), 'desktop: says it is tried again');
    waits[0]();
    await tick();
    answers[1].answer(refused(500));
    await run;
    assert.strictEqual(asked, 1, 'desktop: the failure is asked about');
    assert.strictEqual(shown(), '', 'desktop: nothing is left after a failure');
}

(async () => {
    await setupPage();
    await gallery();
    await desktop();
    console.log('OK upload-shows-progress');
})().catch((error) => { console.error('FAIL', error.message); process.exit(1); });

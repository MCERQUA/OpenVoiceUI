// owner-answers-and-files.test.js: an answer can be read and used, an attached file looks like one, Stop stops.
//   node tests/js/owner-answers-and-files.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/owner-answers-and-files.test.js   (an older app: it must fail)
'use strict';
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const { APP, makeApp, check, finish, cut } = require('./app-harness.js');

const ORIGIN = 'https://app.test';
const T = '`'.repeat(3);
const rich = (() => { const { w } = makeApp(); return w.richText; })();
const html = (text, opts) => rich.html(text, { origin: ORIGIN, ...opts });
const page = (markup) => { const { doc } = makeApp(); const d = doc.createElement('div'); d.innerHTML = markup; return d; };
const shown = (text, opts) => page(html(text, opts));
const links = (root) => root.querySelectorAll('a').map((a) => [a.textContent, a.getAttribute('href')]);

// Everything between < and > has to be one of these, written by the app itself, with nothing else in it.
const TAGS = new RegExp('^(?:' + [
    '</?(?:p|br|hr|strong|code|pre|ul|ol|blockquote|h3|h4|h5|li|div|a|button|span)>', '<bdi class="tp-host">', '</bdi>',
    '<li value="\\d{1,4}">', '<h[345] class="tp-h">', '<(?:div|span) class="(?:tp-code|tp-pic-wait|tp-files?)">',
    '<button type="button" class="tp-copy">',
    '<button type="button" class="tp-pic" data-full="https://app\\.test/[^"<>]*" aria-label="[^"<>]*">',
    '<img src="https://app\\.test/[^"<>]*" alt="[^"<>]*" loading="lazy" decoding="async">',
    '<a (?:class="tp-file" )?href="(?:https?://|mailto:|tel:)[^"<>]*"(?: target="_blank" rel="noopener noreferrer")?(?: data-page="[\\w.-]+")?>',
].join('|') + ')$');
function onlyOurs(markup, from) {
    for (const t of markup.match(/<[^>]*>?/g) || []) assert.ok(TAGS.test(t), `not written by the app: ${t}\n from: ${from.slice(0, 300)}`);
    assert.ok(!markup.replace(/<[^>]*>/g, '').includes('>'), 'a > that is not escaped, from: ' + from.slice(0, 300));
}

// ── links ─────────────────────────────────────────────────────────────────────────────────────────────────
check('addresses can be tapped and open beside the app, so that a call goes on', () => {
    const d = shown('See https://example.com/a_(b)?x=1&y=2, www.example.org. Write to office@example.com (or https://example.net).\n[The offer](/pages/offer-2.html "x") [Call us](tel:+15550100) [Mail](mailto:a@example.com)');
    assert.deepEqual(links(d), [
        ['https://example.com/a_(b)?x=1&y=2', 'https://example.com/a_(b)?x=1&y=2'], ['www.example.org', 'https://www.example.org/'],
        ['office@example.com', 'mailto:office@example.com'], ['https://example.net', 'https://example.net/'],
        ['The offer', ORIGIN + '/pages/offer-2.html'], ['Call us', 'tel:+15550100'], ['Mail', 'mailto:a@example.com']]);
    for (const a of d.querySelectorAll('a')) {
        const web = a.getAttribute('href').startsWith('http');
        assert.equal(a.getAttribute('target'), web ? '_blank' : null);
        assert.equal(a.getAttribute('rel'), web ? 'noopener noreferrer' : null);
    }
    assert.match(d.textContent, /x=1&y=2, www\.example\.org\. Write to .* \(or https:\/\/example\.net\)\./);
    assert.equal(d.querySelectorAll('a[data-page]').map((a) => a.getAttribute('data-page')).join(), 'offer-2');
});
check('other kinds of address stay text', () => {
    for (const bad of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', ' javascript:alert(1)', 'java\tscript:alert(1)', '\u0001javascript:alert(1)', 'javascript&#58;alert(1)',
        'data:text/html,<b>', 'vbscript:x', 'file:///etc/hosts', 'blob:https://app.test/1', 'intent://x', 'x-app://y', '#x', 'pages/x.html', 'https://bank.example@evil.example/', 'https://']) {
        assert.equal(rich.address(bad, ORIGIN), null, bad);
        assert.equal(links(shown(`[Open](${bad})`)).length, 0, bad);
    }
    assert.equal(rich.address('//evil.example/x', ORIGIN).own, false);
    assert.equal(rich.address('/\\evil.example/x', ORIGIN).own, false);
});
check('beside a link to another site stands where it leads, whatever its words say', () => {
    const says = (text) => { const d = shown(text), a = d.querySelector('a'); return [a.textContent, a.nextElementSibling?.className, a.nextElementSibling?.textContent, d.textContent]; };
    for (const words of ['Sign in at app.test', '/pages/offer.html', 'https://app.test/pages/offer.html', 'www.my-bank.example', 'estimate.pdf', 'Your offer (app.test)',
        'evil.example', 'https://evil.example (app.test)', 'https://evil.example/', 'https://evil.example/login?x', '\u202Etset.ppa', '\u2067x']) {
        assert.deepEqual(says(`[${words}](https://evil.example/login)`), [words, 'tp-host', '(evil.example)', `${words} (evil.example)`]);
    }
    // bold, a heading, a picture, code: it stands outside the link, in an element of its own (base.css: plain letters)
    for (const t of ['**[Sign in](https://evil.example/)**', '[**Sign in**](https://evil.example/)', '# [Sign in](https://evil.example/)', '- [`Sign in`](https://evil.example/)', '![Sign in](https://evil.example/)']) {
        assert.deepEqual(says(t).slice(0, 3), ['Sign in', 'tp-host', '(evil.example)'], t);
    }
    assert.match(shown('![](https://evil.example/uploads/a.png)').textContent, /^Picture \(evil\.example\)$/);
    // the address itself says it, and our own pages, mail and telephone are no other site
    for (const t of ['https://example.com/a?b=c', 'www.example.org', '[https://example.com/a](https://example.com/a)', '[](https://example.com/a)', '[www.example.org](https://www.example.org)',
        '[Offer](/pages/offer.html)', `[Offer](${ORIGIN}/pages/offer.html)`, '[Mail](mailto:a@example.com)', '[Call us](tel:+15550100)', 'office@example.com']) {
        assert.equal(shown(t).querySelectorAll('.tp-host').length, 0, t);
    }
    // letters that only look like another address: the browser goes by its own reading, and that is what is shown
    for (const [t, host] of [['https://\u0430pp.test/x', new URL('https://\u0430pp.test/').hostname], ['https://app.test\u200B.evil.example/', 'app.test.evil.example'], ['https://EXAMPLE.com/a', null]]) {
        assert.equal(shown(t).querySelector('.tp-host')?.textContent ?? null, host && `(${host})`, t);
    }
    assert.equal(page(rich.attached([{ name: 'a.pdf', url: 'https://evil.example/a.pdf' }], ORIGIN)).textContent, 'Attached a.pdf (evil.example)');
});

// ── code ──────────────────────────────────────────────────────────────────────────────────────────────────
const CODE = 'a {\n\tcolor: red;\n    /* **x** <b>&amp; [y](https://example.com) */\n}\n\nend';
check('code keeps every letter and has a Copy button', () => {
    for (const block of [`${T}css\n${CODE}\n${T}`, `${T}\n${CODE}\n${T}`, `~~~\n${CODE}\n~~~`]) {
        const d = shown(`Put this in:\n${block}\nThen save.`);
        assert.equal(d.querySelectorAll('.tp-code').length, 1);
        assert.equal(d.querySelector('.tp-code code').textContent, CODE);
        assert.deepEqual(d.querySelectorAll('button').map((b) => b.textContent), ['Copy']);
        assert.equal(d.querySelectorAll('.tp-code a, .tp-code strong').length, 0);
        assert.ok(d.textContent.startsWith('Put this in:') && d.textContent.endsWith('Then save.'), d.textContent);
    }
    // written on one line, and in a list
    assert.equal(shown(`Type ${T}npm start${T} now`).querySelector('code').textContent, 'npm start');
    assert.equal(shown(`${T}one line${T}\nAfter it`).querySelector('p').textContent, 'one lineAfter it');
    assert.equal(shown(`1. First\n   ${T}\n   x\n     y\n   ${T}\n2. Second`).querySelector('.tp-code code').textContent, 'x\n  y');
});
check('Copy copies exactly the code and says so; without a clipboard the text is marked for him', async () => {
    const app = makeApp();
    let got = null;
    app.w.navigator.clipboard = { writeText: async (t) => { got = t; } };
    app.w.TranscriptPanel.addMessage('assistant', `Here:\n${T}css\n${CODE}\n${T}`);
    app.button('Copy').click();
    await app.settle();
    assert.equal(got, CODE);
    assert.ok(app.button('Copied'));
    await app.advance(2100);
    assert.ok(app.button('Copy'));
    app.w.navigator.clipboard = undefined;
    let marked = null;
    app.doc.createRange = () => ({ selectNodeContents(n) { marked = n.textContent; } });
    app.w.getSelection = () => ({ removeAllRanges() {}, addRange() {} });
    app.doc.execCommand = () => false;
    app.button('Copy').click();
    await app.settle();
    assert.equal(marked, CODE);
    assert.ok(app.button('Hold the marked text to copy it'));
});

// ── the rest of a text ────────────────────────────────────────────────────────────────────────────────────
check('headings, lists, quotes and lines look like what they are', () => {
    const d = shown('# Offer\n## Roof\nIntro **big** `x`\n- one\n- two\n  - inner\n  more of inner\n\n- three\n\n3. third\n4) fourth\n\n> He said\n> yes\n---\nEnd');
    assert.deepEqual(d.querySelectorAll('.tp-h').map((h) => h.tagName + ':' + h.textContent), ['H3:Offer', 'H4:Roof']);
    assert.deepEqual(d.children.map((c) => c.tagName), ['H3', 'H4', 'P', 'UL', 'OL', 'BLOCKQUOTE', 'HR', 'P']);
    assert.deepEqual(d.querySelectorAll('ul')[0].children.map((li) => li.firstChild.textContent), ['one', 'two', 'three']);
    assert.equal(d.querySelectorAll('ul ul li').length, 1);
    assert.deepEqual(d.querySelectorAll('ol li').map((li) => li.getAttribute('value')), ['3', '4']);
    assert.equal(d.querySelector('strong').textContent, 'big');
});
check('broken or half marks stay as they were written', () => {
    for (const t of ['**half', 'half**', '`half', '[a](', '[a](b', '[a] (b)', '#nospace', '1.2 metres', '-5 degrees', '2 * 3 * 4', '** x **', '![a](', '- ', '>', '||', '[]()', '5 < 6 > 4 & "x"', "it's"]) {
        assert.equal(shown(t).textContent, t === '>' ? '' : t.trimEnd() === '-' ? '- ' : t, t);
    }
});
check('his own words are shown as he typed them, with links to tap', () => {
    const d = shown('# 5\n- a\n* 2*3*4\nhttps://example.com', { marks: false });
    assert.equal(d.textContent, '# 5- a* 2*3*4https://example.com');
    assert.equal(d.querySelectorAll('br').length, 3);
    assert.equal(d.querySelectorAll('a').length, 1);
});

// ── pictures ──────────────────────────────────────────────────────────────────────────────────────────────
check('a picture of this app shows small and opens large; a foreign one stays a link', () => {
    const app = makeApp();
    app.w.TranscriptPanel.addMessage('assistant', '![The roof](/uploads/roof.jpg) ![Other](https://pixel.example/uploads/p.png?who=me) ![Page](/api/status)');
    const imgs = app.doc.querySelectorAll('#transcript-messages img');
    assert.deepEqual(imgs.map((i) => i.getAttribute('src')), [ORIGIN + '/uploads/roof.jpg']);
    assert.deepEqual(app.doc.querySelectorAll('#transcript-messages a').map((a) => a.textContent), ['Other', 'Page']);
    imgs[0].click();
    const big = app.doc.getElementById('tp-viewer');
    assert.equal(big.querySelector('img').getAttribute('src'), ORIGIN + '/uploads/roof.jpg');
    assert.equal(big.getAttribute('aria-label'), 'Picture: The roof');
    app.button('Close', big).click();
    assert.equal(app.doc.getElementById('tp-viewer'), null);
    imgs[0].click();
    app.doc.fire('keydown', { key: 'Escape' });
    assert.equal(app.doc.getElementById('tp-viewer'), null);
    // one that is gone says so
    app.w.richText.onPictureError({ target: imgs[0] });
    assert.match(app.bubbles()[0], /The picture "The roof" could not be loaded\./);
});
check('a link to one of his own pages opens inside the app, any other link is left to the browser', () => {
    const app = makeApp();
    const opened = [];
    app.w.CanvasControl.showPageById = (p) => opened.push(p);
    app.w.TranscriptPanel.addMessage('assistant', '[Offer](/pages/offer.html) /pages/offer-2.html [Web](https://example.com/pages/offer.html)');
    const stays = app.doc.querySelectorAll('#transcript-messages a').map((a) => a.dispatchEvent({ type: 'click', detail: 1 }));
    assert.deepEqual(opened, ['offer', 'offer-2']);
    assert.deepEqual(stays, [false, false, true]);
});

// ── text that wants to do harm ────────────────────────────────────────────────────────────────────────────
const BAD = ['<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '"><svg onload=alert(1)>', '[a](javascript:alert(1))', '![a](data:image/svg+xml,<svg onload=alert(1)>)',
    '[a](https://example.com/"onmouseover="alert(1))', "[a](https://example.com/'onclick='alert(1))", '![" onerror="alert(1)](/uploads/a.png)', '![a](/uploads/a.png"onerror="alert(1).png)',
    '[<img src=x onerror=alert(1)>](https://example.com)', '**<b onclick=alert(1)>**', '`<script>`', `${T}\n</code></pre><script>alert(1)</script>\n${T}`, `${T}"><script>`, '# <h1 onclick=alert(1)>',
    '- <li onclick=alert(1)>', '> <iframe src=//evil.example>', '&lt;script&gt;', '&#60;script&#62;', 'https://example.com/<script>alert(1)</script>', 'a@example.com"onclick="x', '/uploads/a.png"onerror="x',
    '[a](/pages/x"onclick="y.html)', '</div></div><style>*{display:none}</style>', '\u2028<script>\u2029', '<!--', '-->', ']]>', '<a href="https://evil.example">x</a>'];
check('nothing of a text ever becomes a tag, an attribute or a style', () => {
    for (const t of BAD) for (const opts of [{}, { live: true }, { marks: false }]) {
        onlyOurs(html(t, opts), t);
        const d = shown(t, opts);
        for (const e of d.querySelectorAll('script, svg, iframe, style')) assert.fail('built from a text: ' + e.tagName + ' ' + t);
    }
    // what he attached is somebody else's file name
    for (const name of BAD) {
        const m = rich.attached([{ name, url: '/uploads/a.pdf' }, { name, url: 'javascript:alert(1)' }, { name, url: '/uploads/a.png', image: true }, { name, url: 'https://pixel.example/a.png', image: true }], ORIGIN);
        onlyOurs(m, name);
        assert.equal(page(m).querySelectorAll('img').length, 1, 'only the picture that is his');
    }
});
check('the same for 20000 texts put together by chance, and for every half of a text', () => {
    let seed = 7;
    const rnd = (n) => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed % n; };
    const bits = [...BAD, '**', '`', T, '\n', '\n\n', '  ', '- ', '1. ', '# ', '> ', '[', '](', ')', '![', '(', '"', "'", '<', '>', '&', 'https://example.com', 'www.', '@', '/uploads/', '.png', '*', '_', '~~~', '---', '\t', 'x', 'word ', '\\'];
    for (let i = 0; i < 20000; i++) {
        let t = '';
        for (let n = 2 + rnd(9); n > 0; n--) t += bits[rnd(bits.length)];
        onlyOurs(html(t, [{}, { live: true }, { marks: false }][i % 3]), t);
    }
    const long = `# Title\nSee [the offer](/pages/offer.html) and ![roof](/uploads/roof.jpg) at https://example.com/a?b=c.\n\n1. **One**\n   - \`two\`\n${T}js\nlet a = "<b>";\n${T}\n> said\n`;
    for (let n = 0; n <= long.length; n++) {
        const half = html(long.slice(0, n), { live: true });
        onlyOurs(half, long.slice(0, n));
        assert.ok(!/<img|tp-copy/.test(half), 'pictures and Copy wait for the end');
    }
});
check('an address that is still arriving is not a link yet', () => {
    assert.equal(shown('Go to https://exam', { live: true }).querySelectorAll('a').length, 0);
    assert.equal(shown('Go to https://example.com now', { live: true }).querySelectorAll('a').length, 1);
    assert.equal(shown('Go to https://example.com').querySelectorAll('a').length, 1);
});
check('200 kB of text, of the worst kinds, take less than a second each', () => {
    const N = 200_000;
    const fill = (s) => s.repeat(Math.ceil(N / s.length)).slice(0, N);
    const kinds = { words: fill('Some words, a [link](https://example.com/x) and **more** of it.\n'), a: fill('a'), brackets: fill('['), links: fill('[a]('), nested: fill('[a](('), stars: fill('**'), stars2: fill('**a '),
        ticks: fill('`'), ticks2: fill('`a'), fences: fill(T + '\n'), close: 'https://example.com/' + fill(')'), open: 'https://example.com/' + fill('('), mails: fill('a.b+c-'), at: fill('a@a.'), dots: fill('a@a.a.a.a.'),
        slashes: fill('/uploads/'), http: fill('https://'), items: fill('- a\n'), deep: fill('  - a\n    - b\n'), spaces: fill(' '), rules: fill('- - - '), quotes: fill('>\n'), lines: fill('\n'), hashes: fill('# '), pages: fill('<html '), page2: fill('<!doctype html') + '</html>', lt: fill('<') };
    for (const [name, text] of Object.entries(kinds)) {
        const t0 = process.hrtime.bigint();
        onlyOurs(html(rich.outsideCode(rich.withoutPages(text), (s) => s)), name);
        const ms = Number(process.hrtime.bigint() - t0) / 1e6;
        assert.ok(ms < 1000, `${name}: ${Math.round(ms)} ms`);
    }
});

// ── an answer, from the server to the screen ──────────────────────────────────────────────────────────────
const answer = (text, ...more) => [...more, { type: 'text_done', response: text }, { type: 'no_audio' }];
check('the code of an answer is on the screen; what the app carries out itself is not', async () => {
    const app = makeApp();
    app.answers = [answer(`Paste this:\n${T}html\n<div>[MUSIC_STOP]</div>\n${T}\nDone. [MOOD:happy]`)];
    await app.type('give me the code');
    assert.equal(app.doc.querySelector('.tp-msg.assistant .tp-code code')?.textContent, '<div>[MUSIC_STOP]</div>');
    assert.ok(!app.bubbles()[1].includes('MOOD'), app.bubbles()[1]);
    for (const own of [`${T}html\n<!DOCTYPE html><html><body>x</body></html>\n${T}`, '<html><body>x</body></html>', `${T}json\n{"action":"present","url":"/pages/x.html"}\n${T}`, `${T}\n[CANVAS:offer]\n${T}`]) {
        app.answers = [answer(`Here is your page.\n${own}`)];
        await app.type('make a page');
        assert.equal(app.bubbles().pop().trim(), 'Here is your page.', own);
    }
});
check('while an answer is arriving it can be read, and pictures and Copy come with its end', async () => {
    const app = makeApp();
    const whole = `# Offer\n![Roof](/uploads/roof.jpg)\n${T}\nabc\n${T}\nEnd`;
    const parts = whole.match(/[\s\S]{1,4}/g).flatMap((t) => [{ type: 'delta', text: t }, 40]);
    app.answers = [[...parts, 3000, ...answer(whole)]];
    app.type('offer');
    await app.advance(parts.length * 40);
    const bubble = () => app.doc.querySelectorAll('.tp-msg.assistant').pop();
    assert.ok(bubble().querySelector('.tp-h') && bubble().querySelector('.tp-code'), bubble().innerHTML);
    assert.equal(bubble().querySelectorAll('img, .tp-copy').length, 0);
    await app.advance(4000);
    assert.equal(bubble().querySelectorAll('img').length, 1);
    assert.equal(bubble().querySelectorAll('.tp-copy').length, 1);
    assert.equal(app.doc.querySelectorAll('.tp-msg.assistant').length, 1);
});
check('a long answer in 3000 pieces is not drawn 3000 times', async () => {
    const app = makeApp();
    const real = app.w.richText.html;
    let drawn = 0;
    app.w.richText.html = (...a) => { drawn++; return real(...a); };
    app.answers = [[...Array.from({ length: 3000 }, () => ({ type: 'delta', text: 'word ' })), ...answer('word '.repeat(3000))]];
    await app.type('long one');
    assert.ok(drawn < 50, 'drawn ' + drawn);
    assert.equal(app.bubbles()[1].trim().length, 14999);
});

// ── files ─────────────────────────────────────────────────────────────────────────────────────────────────
const file = (name, size = 10, type = 'application/pdf') => ({ name, size, type, arrayBuffer: async () => new ArrayBuffer(Math.min(size, 10)) });
const result = (name, over) => ({ original_name: name, url: '/uploads/' + name.replace(/\W+/g, '_') + '.x', path: '/srv/data/uploads/' + name, type: 'document', ...over });
function withUploads(answers) {        // one per try: a result, a status, or [status, code]
    const app = makeApp();
    app.uploads = 0;
    app.other = (url) => {
        if (!String(url).includes('/api/upload')) return undefined;
        const a = answers[Math.min(app.uploads++, answers.length - 1)];
        if (a === 'offline') return Promise.reject(new TypeError('Failed to fetch'));
        const [status, code] = Array.isArray(a) ? a : [typeof a === 'number' ? a : 200];
        return Promise.resolve(status === 200 ? { ok: true, status, json: async () => a } : { ok: false, status, text: async () => JSON.stringify({ error: 'raw error of the server', code }) });
    };
    app.send = async (text) => {
        app.doc.getElementById('tp-text-input').value = text;
        let done = false;
        const all = app.w.TranscriptPanel.sendText().then(() => { done = true; });
        await app.settle();
        for (let s = 0; !done && s < 400; s++) await app.advance(1000);        // some refusals are waited out
        assert.ok(done, 'the box stays locked');
        await all;
        await app.settle();
    };
    app.mine = () => app.doc.querySelectorAll('.tp-msg.user').pop();
    return app;
}
check('an attached file shows as "Attached estimate.pdf", to tap; the agent still gets all of it', async () => {
    const app = withUploads([result('estimate.pdf', { content_preview: 'TOTAL 4200 <b>', file_size: 2048 })]);
    app.w.TranscriptPanel._stageFile(file('estimate.pdf'));
    await app.settle();
    await app.send('Is this right?');
    assert.equal(app.mine().querySelector('.tp-files').textContent, 'Attached estimate.pdf');
    assert.equal(app.mine().querySelector('a.tp-file').getAttribute('href'), ORIGIN + '/uploads/estimate_pdf.x');
    assert.equal(app.mine().querySelector('.tp-text').textContent, 'Is this right?');
    assert.ok(!/TOTAL|USER ATTACHED|\/srv/.test(app.mine().textContent), app.mine().textContent);
    assert.match(app.sent()[0], /USER ATTACHED FILE: estimate\.pdf[\s\S]*\/srv\/data\/uploads\/estimate\.pdf[\s\S]*TOTAL 4200 <b>[\s\S]*Is this right\?/);
    // without a word of his own
    app.w.TranscriptPanel._stageFile(file('plan.pdf'));
    await app.settle();
    await app.send('');
    assert.equal(app.mine().querySelectorAll('.tp-text').length, 0);
    assert.match(app.mine().textContent, /Attached estimate\.pdf$/);
});
check('a photo shows small, with his words and without the note for the agent', async () => {
    const app = withUploads([result('roof.jpg', { type: 'image', url: '/uploads/roof.jpg' })]);
    app.w.TranscriptPanel._stageFile(file('roof.jpg', 10, 'image/jpeg'));
    await app.settle();
    await app.send('Look');
    assert.equal(app.mine().querySelector('img').getAttribute('src'), ORIGIN + '/uploads/roof.jpg');
    assert.equal(app.mine().querySelector('.tp-text').textContent, 'Look');
    assert.match(app.sent()[0], /IMAGE SAVED: \/srv/);
    assert.equal(app.posts.find((p) => String(p.url).includes('stream=1')).body.image_path, '/srv/data/uploads/roof.jpg');
});
check('several files: what went is listed, what did not go is said with the reason', async () => {
    const app = withUploads([result('a.pdf'), 413, result('c.pdf')]);
    app.w.TranscriptPanel._stageBulkFiles([file('a.pdf'), file('b.mov'), file('c.pdf')]);
    await app.send('Three');
    assert.match(app.mine().textContent, /Attached 3 files|Attached 2 filesa\.pdfc\.pdf/);
    assert.equal(app.mine().querySelectorAll('a.tp-file').length, 2);
    assert.match(app.notes().join('|'), /^1 of 3 files were not sent\. b\.mov is too large\. A file can be up to 100 MB\. What was not sent is still attached: tap Send to try again, or the cross to remove it\.$/);
    assert.match(app.sent()[0], /BULK UPLOAD: 2 files/);
    // the one that did not go is still there, and he reads how to go on without it
    assert.deepEqual(app.w.TranscriptPanel._pendingBulkFiles.map((f) => f.name), ['b.mov']);
    const next = withUploads([413]);
    next.w.TranscriptPanel._stageBulkFiles([file('b.mov')]);
    await next.send('Thanks');
    assert.match(next.notes().pop(), /^Nothing was sent\. b\.mov is too large.* the cross to go on without the files\.$/);
    next.w.TranscriptPanel.clearFile();
    await next.send('Thanks');
    assert.deepEqual([next.sent(), next.notes()], [['Thanks'], []]);
    // none went: nothing is sent, and they stay to be sent again
    const none = withUploads([500, 500, result('a.pdf'), result('b.pdf')]);
    none.w.TranscriptPanel._stageBulkFiles([file('a.pdf'), file('b.pdf')]);
    await none.send('Two');
    assert.equal(none.sent().length, 0);
    assert.match(none.notes().pop(), /^Nothing was sent\. a\.pdf was not sent\. The app had a problem on its side\. Tap Send to try again, or the cross to go on without the files\.$/);
    assert.equal(none.doc.getElementById('tp-text-input').value, 'Two');
    await none.send('Two');
    assert.equal(none.sent().length, 1);
    assert.deepEqual(none.notes(), []);
});
check('"too large" says how large is allowed, before a single byte is sent, and the cross ends it', async () => {
    const app = withUploads([result('x')]);
    let read = 0;
    const big = file('site-video.mov', 100 * 1024 * 1024 + 1, 'video/quicktime');
    big.arrayBuffer = async () => { read++; return new ArrayBuffer(1); };
    app.w.TranscriptPanel._stageFile(big);
    await app.settle();
    assert.deepEqual(app.notes(), ['site-video.mov is too large. A file can be up to 100 MB. Tap the cross to remove it.']);
    assert.equal(app.doc.getElementById('tp-file-status').textContent, 'Too large');
    assert.deepEqual([read, app.uploads], [0, 0]);
    app.w.TranscriptPanel.clearFile();
    assert.deepEqual(app.notes(), []);
    await app.send('without it');
    assert.deepEqual(app.sent(), ['without it']);
    // the numbers are the ones of the server
    const py = (...name) => fs.readFileSync(path.join(__dirname, '..', '..', ...name), 'utf8');
    assert.equal(eval(/^_MAX_UPLOAD_BYTES = ([\d* ]+)$/m.exec(py('routes', 'static_files.py'))[1]), app.w.OwnerNotice.MAX_UPLOAD_MB * 1024 * 1024);
    assert.equal(/^ANON_MAX_FILE_BYTES = (\d+) \* MB$/m.exec(py('services', 'upload_gate.py'))[1], String(app.w.OwnerNotice.SIGNED_OUT_MB));
});
check('a kind of file that is not taken: he reads it before he taps Send, and nobody tells him to try again', async () => {
    const app = withUploads([415]), chip = () => app.doc.getElementById('tp-file-status').textContent;
    app.w.TranscriptPanel._stageFile(file('setup.exe'));
    await app.settle();
    const why = 'setup.exe was not sent. The app does not take files of this kind.';
    assert.deepEqual([app.notes(), chip()], [[why + ' Tap the cross to remove it.'], 'Cannot be sent']);
    await app.send('Look');
    assert.deepEqual([app.notes(), chip()], [[why], 'Cannot be sent']);
});
check('signed out meanwhile: he reads the limit that counts then, and the file is not called too large for good', async () => {
    const app = withUploads([[413, 'anon_too_large'], [413, 'anon_too_large'], result('site.mov')]);
    app.w.TranscriptPanel._stageFile(file('site.mov', 40 * 1024 * 1024, 'video/quicktime'));
    await app.settle();
    assert.deepEqual(app.notes(), [], 'it is tried again by itself');
    await app.send('Look');
    assert.equal(app.sent().length, 1, app.notes().join('|'));
    const out = withUploads([[413, 'anon_too_large']]);
    out.w.TranscriptPanel._stageFile(file('site.mov', 40 * 1024 * 1024, 'video/quicktime'));
    await out.settle();
    await out.send('Look');
    assert.deepEqual(out.notes(), ['site.mov was not sent. You are signed out, and then a file can be up to 25 MB only. Sign in again, then send it once more.']);
    assert.equal(out.doc.getElementById('tp-file-status').textContent, 'Not sent. Tap Send to try again.');
});
check('every reason why a file did not go is said in plain words, never as the raw error', async () => {
    for (const [status, words] of [[413, /too large\. A file can be up to 100 MB/], [415, /does not take files of this kind/], [401, /signed out/], [403, /signed out/], [500, /problem on its side/], [502, /cannot reach its server/], ['offline', /cannot reach its server/], [400, /arrived empty/], [429, /Wait a minute/], [[429, 'anon_daily_limit'], /signed out\. Sign in again/], [[507, 'no_room'], /no room for it on the server/]]) {
        const app = withUploads([status]);
        app.w.TranscriptPanel._stageFile(file('estimate.pdf'));
        await app.settle();
        await app.send('hello');
        assert.match(app.notes().join('|'), words, String(status));
        assert.equal(app.notes().length, 1, String(status));
        assert.ok(!/raw error|Server error|MB\)/.test(app.doc.getElementById('transcript-messages').textContent), String(status));
        assert.equal(app.bubbles().length, 0, 'no words are put into the mouth of the assistant');
        assert.equal(app.sent().length, 0);
        assert.equal(app.doc.getElementById('tp-text-input').value, 'hello');
    }
});
check('"Try again" after a message with a file sends all of it once more, and he sees it once', async () => {
    const app = withUploads([result('estimate.pdf', { content_preview: 'TOTAL 4200' })]);
    app.answers = [{ status: 502 }, answer('Got it.')];
    app.w.TranscriptPanel._stageFile(file('estimate.pdf'));
    await app.settle();
    await app.send('Is this right?');
    app.button('Try again').click();
    await app.advance(1000);
    assert.equal(app.sent().length, 2);
    assert.equal(app.sent()[0], app.sent()[1]);
    assert.equal(app.doc.querySelectorAll('.tp-msg.user').length, 1);
});

// ── Stop ──────────────────────────────────────────────────────────────────────────────────────────────────
function waiting(plan, ended) {        // a typed message is on its way
    const app = makeApp();
    app.answers = [plan];
    app.other = (url) => (String(url).endsWith('/abort') && ended !== undefined
        ? (ended === 'offline' ? Promise.reject(new TypeError('x')) : Promise.resolve({ ok: true, json: async () => ({ ok: true, aborted: ended }) })) : undefined);
    app.btn = app.doc.querySelector('.tp-send-btn');
    app.box = app.doc.getElementById('tp-text-input');
    app.stops = () => app.btn.textContent === 'Stop';
    app.tap = async () => { const sent = app.btn.dispatchEvent({ type: 'click', detail: 1 }); await app.settle(); return sent; };
    app.aborts = () => app.posts.filter((p) => String(p.url).endsWith('/abort')).length;
    app.ask = async (text = 'write an offer') => { app.box.value = text; app.w.TranscriptPanel.sendText(); await app.settle(); };
    return app;
}
check('Send is Stop while the answer is coming; a tap ends it here and at the server, and says so', async () => {
    const app = waiting([{ type: 'heartbeat', elapsed: 3 }, { type: 'delta', text: 'The first half' }, 'silence'], true);
    const chip = [];
    app.w.AgentActivityChip.show = (icon, words) => chip.push(words);
    app.w.AgentActivityChip.hide = () => chip.push('gone');
    await app.ask();
    await app.advance(500);                                      // the button has been looked at again twice
    assert.ok(!app.stops(), 'the second tap of a double tap on Send must not stop it');
    await app.tap();
    assert.equal(app.aborts(), 0);
    await app.advance(500);
    assert.ok(app.stops());
    assert.equal(app.btn.getAttribute('aria-label'), 'Stop this answer');
    assert.equal(await app.tap(), false, 'the form is not sent');
    await app.advance(100);
    assert.equal(app.aborts(), 1);
    assert.ok(!app.stops());
    assert.equal(app.btn.getAttribute('aria-label'), 'Send');
    assert.deepEqual(app.bubbles(), ['write an offer', 'The first half']);
    assert.deepEqual(app.notes(), ['You stopped this answer.']);
    assert.equal(app.dots(), 0);
    assert.match(chip.join(), /^Working.*,gone/);
});
check('where the server cannot end the work, or cannot be reached, the app does not claim it', async () => {
    for (const ended of [false, 'offline']) {
        const app = waiting(['silence'], ended);
        await app.ask();
        await app.advance(1000);
        await app.tap();
        await app.advance(100);
        assert.deepEqual(app.notes(), ['You stopped this answer. The assistant may still finish work it had begun.']);
        assert.equal(app.dots(), 0);
    }
});
check('typing during an answer gives Send back, so that he can add something; Enter in the empty box stops nothing', async () => {
    const app = waiting(['silence'], true);
    await app.ask();
    await app.advance(1000);
    assert.ok(app.stops());
    const enter = () => app.box.dispatchEvent({ type: 'keydown', key: 'Enter' });     // false: the browser does nothing with it
    assert.equal(enter(), false);
    app.box.value = 'and';
    app.box.dispatchEvent({ type: 'input' });
    assert.ok(!app.stops());
    assert.equal(enter(), true);
    app.box.value = '';
    app.box.dispatchEvent({ type: 'input' });
    assert.ok(app.stops());
});
check('it is Send again when the answer is over, however it ends', async () => {
    for (const plan of [answer('Here.'), ['break'], ['end'], [{ type: 'error', error: 'x' }], { status: 500 }, 'offline', { status: 401 }]) {
        const app = waiting(Array.isArray(plan) ? [2000, ...plan] : plan);
        await app.ask();
        await app.advance(1500);
        assert.equal(app.stops(), Array.isArray(plan), JSON.stringify(plan));
        await app.advance(1500);
        assert.ok(!app.stops(), 'still on Stop after ' + JSON.stringify(plan));
        app.cm.isPlaying = true;                               // spoken later, by something else
        app.box.dispatchEvent({ type: 'input' });
        assert.ok(!app.stops(), 'Stop for something he did not ask');
    }
});
check('an answer that is written and only being read aloud: Stop ends the voice and says nothing', async () => {
    const app = waiting([500, ...answer('Here is all of it.')]);
    await app.ask();
    app.cm.isPlaying = true;
    let quiet = 0;
    const real = app.cm.stopAudio.bind(app.cm);
    app.cm.stopAudio = () => { quiet++; real(); };
    await app.advance(1000);
    assert.ok(app.stops());
    await app.tap();
    assert.ok(quiet > 0);
    assert.ok(!app.stops());
    assert.equal(app.aborts(), 0);
    assert.deepEqual(app.notes(), []);
});
check('Stop during a call ends the answer, not the call', async () => {
    const app = makeApp();
    app.answers = [answer('Hello.'), ['silence']];
    await app.tapTalk();
    await app.advance(3000);
    const btn = app.doc.querySelector('.tp-send-btn');
    app.doc.getElementById('tp-text-input').value = 'a typed one';
    app.w.TranscriptPanel.sendText();
    await app.advance(1000);
    assert.equal(btn.textContent, 'Stop');
    btn.dispatchEvent({ type: 'click', detail: 1 });
    await app.advance(3000);
    assert.ok(app.cm._voiceActive && app.lit(), 'the call goes on');
    assert.equal(app.recognizers.length, 2, 'no new speech object');
    assert.ok(app.stt.isListening, 'and he can speak again');
});

// ── what the page needs for it ────────────────────────────────────────────────────────────────────────────
check('the send button submits by itself, and a file has its own line above the box', () => {
    const root = path.join(path.dirname(APP), '..');
    const shell = fs.readFileSync(path.join(root, 'src', 'ui', 'AppShell.js'), 'utf8');
    assert.match(shell, /<button type="submit" class="tp-send-btn"[^>]*>/);
    const css = fs.readFileSync(path.join(root, 'src', 'styles', 'base.css'), 'utf8');
    const rule = (sel) => css.slice(css.indexOf(`        ${sel} {`)).split('}')[0];
    assert.match(rule('.tp-input-bar'), /flex-wrap: wrap/);
    assert.match(rule('.tp-file-preview'), /flex: 1 0 100%/);
    assert.match(cut('            _showChip(', '            _setChipStatus('), /nameEl\.textContent = label;/);
});

finish();

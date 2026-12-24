/**
 * richText.js: what the assistant writes, made usable: links to tap, code with a Copy button, headings, lists, and
 * this app's own pictures. Also what the owner attached to his own message.
 *
 * The text is not trusted: the assistant repeats what it has read in mails and on web pages. Every piece of it is
 * escaped first and only then put between tags that are written here. No tag, attribute or style comes from the text.
 *   links     only http, https, mailto, tel and this app's own addresses, in a new tab, so that a call goes on. Beside a
 *             link to another site stands where it leads
 *   pictures  only from this app itself. A foreign picture stays a link: loading it would tell its owner who reads.
 *
 * html() needs time in proportion to the length of the text. The patterns use no lookbehind: an iPhone older than
 * iOS 16.4 would refuse the whole file because of one.
 */

export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

const here = () => (typeof location !== 'undefined' && location.origin) || 'http://localhost';

// An address out of the text -> { href, own, page, picture }, or null when it may not become a link. The browser's own
// parser reads it, and what the parser made of it is what is used: no trick with blanks, backslashes or capitals is left.
export function address(raw, origin = here()) {
    let s = String(raw).trim();
    if (/^www\./i.test(s)) s = `https://${s}`;
    if (!/^(?:https?:|mailto:|tel:|\/|\?)/i.test(s)) return null;
    let u;
    try { u = new URL(s, `${origin}/`); } catch (e) { return null; }
    if (!['http:', 'https:', 'mailto:', 'tel:'].includes(u.protocol) || u.username || u.password) return null;
    const own = u.origin === origin;
    const page = own ? (/^\/pages\/([\w-][\w.-]*)\.html$/.exec(u.pathname) || [])[1] : null;
    return {
        href: u.href, own, page: page || null,
        picture: own && /^\/(?:uploads|images|pages|static)\/.+\.(?:png|jpe?g|gif|webp|avif|svg)$/i.test(u.pathname),
    };
}

const NEW_TAB = ' target="_blank" rel="noopener noreferrer"';
const isWeb = (href) => /^https?:/i.test(href);

// The words of a link to another site are not ours either, and they can say anything: that it is a page of this app, a
// sign-in, another address. So the app writes beside them where it leads, outside the link. Left out only where the words
// are that very address and its host can be read in them, letter for letter. <bdi>: marks in the words that turn the
// direction of writing end before it.
function leadsTo(a, words) {
    if (a.own || !isWeb(a.href)) return '';
    const host = new URL(a.href).hostname;
    const read = words.toLowerCase().replace(/^https?:\/\//, '');
    if (address(words)?.href === a.href && read.startsWith(host)) return '';
    return ` <bdi class="tp-host">(${esc(host)})</bdi>`;
}

// inner: what is shown, already written as tags. words: the same as it came.
const link = (a, inner, words) => `<a href="${esc(a.href)}"${isWeb(a.href) ? NEW_TAB : ''}${a.page ? ` data-page="${esc(a.page)}"` : ''}>${inner}</a>`
    + leadsTo(a, words);

const picture = (href, alt) => `<button type="button" class="tp-pic" data-full="${esc(href)}" `
    + `aria-label="${esc(alt ? `Open picture: ${alt}` : 'Open picture')}"><img src="${esc(href)}" alt="${esc(alt)}" loading="lazy" decoding="async"></button>`;

// ── Within a line ─────────────────────────────────────────────────────────────────────────────────────────
const INLINE = new RegExp([
    '(`{1,3})([^`\\n]{1,4000})\\1',                                                               // 1 marks 2 code
    '(!?)\\[([^\\[\\]\\n]{0,300})\\]\\(\\s{0,4}((?:[^()\\s]|\\([^()\\s]{0,200}\\)){1,2000}?)'    // 3 picture? 4 words
        + '(?:\\s{1,4}"[^"\\n]{0,300}")?\\s{0,4}\\)',                                            // 5 address ("title")
    '\\*\\*(?=\\S)([^\\n]{1,4000}?)\\*\\*',                                                      // 6 bold
    '((?:https?:\\/\\/|www\\.)[^\\s<>"`]{3,2000})',                                              // 7 web address
    '(\\/(?:uploads|pages)\\/[^\\s<>"\'`]{1,500})',                                              // 8 own address
    '([\\w.+-]{1,64}@(?:[a-z\\d-]{1,63}\\.){1,4}[a-z]{2,24})',                                   // 9 mail address
].join('|'), 'gi');

// A full stop or a bracket after an address belongs to the sentence.
function trimmed(raw) {
    let end = raw.length, extra = raw.split(')').length - raw.split('(').length;
    for (; end > 0; end--) {
        if (/[.,;:!?'*_\]}]/.test(raw[end - 1])) continue;
        if (raw[end - 1] === ')' && extra > 0) { extra--; continue; }
        break;
    }
    return raw.slice(0, end);
}

function inline(text, o, links = true) {
    let out = '', at = 0;
    const put = (m, length, made) => { out += esc(text.slice(at, m.index)) + made; at = m.index + length; };
    for (const m of text.matchAll(INLINE)) {
        const [all, , code, bang, words, target, bold, web, own, mail] = m;
        if (code !== undefined) put(m, all.length, `<code>${esc(code)}</code>`);
        else if (bold !== undefined) put(m, all.length, `<strong>${inline(bold, o, links)}</strong>`);
        else if (!links) continue;
        else if (target !== undefined) {
            const a = address(target, o.origin);
            if (!a) continue;                                     // stays as it was written
            if (bang && a.picture) put(m, all.length, o.live ? `<span class="tp-pic-wait">${esc(words || 'Picture')}</span>` : picture(a.href, words));
            else {
                const shown = words || (bang ? 'Picture' : target);
                put(m, all.length, link(a, words ? inline(words, o, false) : esc(shown), shown));
            }
        } else {
            if ((own || mail) && /[\w/.@-]/.test(text[m.index - 1] || '')) continue;    // in the middle of something else
            if (o.growing && m.index + all.length === text.length) continue;            // the rest of it is still coming
            const raw = trimmed(web || own || mail);
            const a = address(mail ? `mailto:${raw}` : raw, o.origin);
            if (a) put(m, raw.length, link(a, esc(raw), raw));
        }
    }
    return out + esc(text.slice(at));
}

// ── Lines ─────────────────────────────────────────────────────────────────────────────────────────────────
const FENCE = /^( {0,12})(?:(`{3,})[^`]*|(~{3,}).*)$/;       // with a second mark on the same line it is not a block
const ITEM = /^( {0,12})(?:[-*•+]|(\d{1,4})[.)]) +(\S.*)$/;
const RULE = /^ {0,3}([-*_])(?: {0,3}\1){2,} *$/;

function list(items) {
    const level = (i, indent) => {                // -> [html, next index]
        const numbered = items[i].n !== undefined;
        let out = numbered ? '<ol>' : '<ul>';
        while (i < items.length && items[i].indent >= indent && (items[i].n !== undefined) === numbered) {
            const it = items[i++];
            let inner = it.lines.join('<br>');
            while (i < items.length && items[i].indent > it.indent + 1) {
                const [sub, next] = level(i, items[i].indent);
                inner += sub;
                i = next;
            }
            out += `<li${numbered ? ` value="${it.n}"` : ''}>${inner}</li>`;
        }
        return [out + (numbered ? '</ol>' : '</ul>'), i];
    };
    let out = '', i = 0;
    while (i < items.length) { const [part, next] = level(i, items[i].indent); out += part; i = next; }
    return out;
}

// marks: headings, lists and code blocks (an answer). Without: his own words as he typed them, with links to tap.
// live:  the text is still coming. Pictures and Copy wait for the end; an address at the very end is not a link yet.
export function html(text, { marks = true, live = false, origin = here() } = {}) {
    const raw = String(text ?? '').replace(/\r\n?/g, '\n').split('\n');
    const lines = raw.map((s) => (/^ *\t/.test(s) ? s.replace(/^[ \t]+/, (b) => b.replace(/\t/g, '    ')) : s));   // a tab indents by four
    const o = { origin, live, growing: false };
    const row = (s, i) => inline(s, i === lines.length - 1 && live ? { ...o, growing: true } : o);
    if (!marks) return lines.map(row).join('<br>');

    const out = [];
    let para = [];
    const flush = () => { if (para.length) out.push(`<p>${para.join('<br>')}</p>`); para = []; };
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const fence = FENCE.exec(line);
        if (fence) {
            flush();
            const code = [], cut = fence[1].length, mark = fence[2] || fence[3];
            let closed = false;
            for (i++; i < lines.length; i++) {
                const end = lines[i].trim();
                if (end.startsWith(mark) && !end.replaceAll(mark[0], '')) { closed = true; break; }
                code.push(raw[i].slice(0, cut).trim() ? raw[i] : raw[i].slice(cut));       // his to copy: as it came
            }
            const body = code.join('\n');
            if (body.trim() || !closed) {
                out.push(`<div class="tp-code"><pre><code>${esc(body)}</code></pre>${live ? '' : '<button type="button" class="tp-copy">Copy</button>'}</div>`);
            }
            continue;
        }
        if (!line.trim()) { flush(); continue; }
        const head = /^ {0,3}(#{1,6}) +(\S.*)$/.exec(line);
        if (head) {
            flush();
            const level = Math.min(5, head[1].length + 2);
            out.push(`<h${level} class="tp-h">${row(head[2], i)}</h${level}>`);
            continue;
        }
        if (RULE.test(line)) { flush(); out.push('<hr>'); continue; }
        if (ITEM.test(line)) {
            flush();
            const items = [];
            for (; i < lines.length; i++) {
                const it = ITEM.exec(lines[i]);
                if (it && !RULE.test(lines[i])) { items.push({ indent: it[1].length, n: it[2], lines: [row(it[3], i)] }); continue; }
                if (/^ {2,}\S/.test(lines[i]) && !FENCE.test(lines[i])) { items[items.length - 1].lines.push(row(lines[i].trim(), i)); continue; }
                // A blank line between two items does not end the list.
                if (!lines[i].trim() && i + 1 < lines.length && ITEM.test(lines[i + 1]) && !RULE.test(lines[i + 1])) continue;
                break;
            }
            i--;
            out.push(list(items));
            continue;
        }
        if (/^ {0,3}>/.test(line)) {
            flush();
            const said = [];
            for (; i < lines.length && /^ {0,3}>/.test(lines[i]); i++) said.push(row(lines[i].replace(/^ {0,3}> ?/, ''), i));
            i--;
            out.push(`<blockquote>${said.join('<br>')}</blockquote>`);
            continue;
        }
        para.push(row(line, i));
    }
    flush();
    return out.join('');
}

// What the app itself carries out is not for reading: a whole page (it opens on the screen), a screen command in JSON,
// a block that holds only the app's own tags. Every other code block stays where it is.
export function withoutPages(text) {
    if (!/```|<html|<!doctype/i.test(text)) return text;
    const isTags = (body) => /^\s*(?:\[[A-Z][A-Z0-9_]*(?::[^\]]*)?\]\s*)+$/.test(body);
    const isPage = (lang, body) => {
        const start = body.trimStart().slice(0, 14).toLowerCase();
        return start.startsWith('<html') || (!!start && '<!doctype html'.startsWith(start)) || (/^html\b/i.test(lang) && start.startsWith('<h1'));
    };
    const isCommand = (body) => {
        if (!/"action"\s*:\s*"present"/.test(body)) return false;
        try { return !!JSON.parse(body).url; } catch (e) { return true; }     // half of it is here
    };
    const kept = text.replace(/```([^\n`]*)\n?([\s\S]*?)(?:```|$)/g,
        (all, lang, body) => (isPage(lang, body) || isCommand(body) || isTags(body) ? '' : all));
    // A page written without a code block is opened as well. Looked for only up to the last end tag: a start without an
    // end would be searched to the end of the text again and again.
    return outsideCode(kept, (words) => {
        const last = words.toLowerCase().lastIndexOf('</html>') + 7;
        return last < 7 ? words : words.slice(0, last).replace(/(?:<!doctype\s+html|<html[\s>])[\s\S]*?<\/html>/gi, '') + words.slice(last);
    });
}

// The app's own tags are taken out of the words, never out of code that he may copy.
export const outsideCode = (text, fn) => text.split(/(```[\s\S]*?(?:```|$))/).map((part, i) => (i % 2 ? part : fn(part))).join('');

// What he sent along: a picture small, any other file by its name, each to tap. files: [{ name, url, image }]
export function attached(files, origin = here()) {
    if (!files?.length) return '';
    const one = files.length === 1;
    const rows = files.map((f) => {
        const local = /^blob:/.test(f.url || '');                 // the copy in this browser, until the server has its own
        const a = local ? null : address(f.url || '', origin);
        const name = f.name || (f.image ? 'picture' : 'file');
        const words = esc(one ? `Attached ${name}` : name);
        const pic = f.image && (local || a?.own) ? picture(local ? f.url : a.href, f.name || '') : '';
        if (pic) return `<div class="tp-file">${pic}<div>${words}</div></div>`;
        return a ? `<a class="tp-file" href="${esc(a.href)}"${NEW_TAB}>${words}</a>${leadsTo(a, name)}` : `<div class="tp-file">${words}</div>`;
    });
    return `<div class="tp-files">${one ? '' : `<div>Attached ${files.length} files</div>`}${rows.join('')}</div>`;
}

// ── Taps ──────────────────────────────────────────────────────────────────────────────────────────────────
async function copy(button) {
    const code = button.closest('.tp-code')?.querySelector('code');
    if (!code) return;
    let done = false;
    try { await navigator.clipboard.writeText(code.textContent); done = true; } catch (e) {
        // No clipboard here (an older browser, a page without https): mark the text and ask the browser the old way.
        const range = document.createRange(), marked = window.getSelection();
        range.selectNodeContents(code);
        marked.removeAllRanges();
        marked.addRange(range);
        try { done = document.execCommand('copy'); } catch (e2) { /* it stays marked, he can copy it himself */ }
    }
    button.textContent = done ? 'Copied' : 'Hold the marked text to copy it';
    setTimeout(() => { button.textContent = 'Copy'; }, done ? 2000 : 6000);
}

export function closePicture() {
    const v = document.getElementById('tp-viewer');
    if (!v) return false;
    document.removeEventListener('keydown', v._onKey);
    v.remove();
    v._back?.focus?.();
    return true;
}

export function showPicture(src, alt = '') {
    closePicture();
    const v = document.createElement('div');
    v.id = v.className = 'tp-viewer';
    v.setAttribute('role', 'dialog');
    v.setAttribute('aria-modal', 'true');
    v.setAttribute('aria-label', alt ? `Picture: ${alt}` : 'Picture');
    const img = document.createElement('img');
    img.setAttribute('src', src);
    img.setAttribute('alt', alt);
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'owner-btn';
    close.textContent = 'Close';
    v.appendChild(img);
    v.appendChild(close);
    v._back = document.activeElement;
    v._onKey = (e) => { if (e.key === 'Escape') closePicture(); };
    v.addEventListener('click', (e) => { if (e.target !== img) closePicture(); });
    document.addEventListener('keydown', v._onKey);
    document.body.appendChild(v);
    close.focus();
}

// One listener for the whole transcript. openPage(name, address): shows one of this app's own pages inside the app; the
// address may say more than the name: "?id=42".
export function onTap(e, openPage) {
    const on = (sel) => e.target?.closest?.(sel);
    if (on('.tp-copy')) return copy(on('.tp-copy'));
    const pic = on('.tp-pic');
    if (pic) return showPicture(pic.getAttribute('data-full'), pic.querySelector('img')?.getAttribute('alt') || '');
    const page = on('a[data-page]');
    if (page && openPage) { e.preventDefault(); return openPage(page.getAttribute('data-page'), new URL(page.getAttribute('href'))); }
}

// A picture that does not load says so instead of leaving a hole. (Listen in the capture phase: "error" does not bubble.)
export function onPictureError(e) {
    const pic = e.target?.closest?.('.tp-pic');
    if (!pic) return;
    const gone = document.createElement('span');
    gone.className = 'tp-pic-wait';
    const name = e.target.getAttribute('alt');
    gone.textContent = name ? `The picture "${name}" could not be loaded.` : 'The picture could not be loaded.';
    pic.after(gone);
    pic.remove();
}

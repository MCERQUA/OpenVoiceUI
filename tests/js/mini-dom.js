// mini-dom.js: the few pieces of a page the transcript needs, for tests that run the real app code in plain node.
// Not a browser: no layout, no focus rules, no CSS. innerHTML is really parsed, so a test sees elements and
// attributes, not strings.
'use strict';

const VOID = new Set(['br', 'img', 'input', 'hr', 'meta', 'link', 'source', 'wbr']);
const NAMED = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0' };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
    if (e[0] === '#') return String.fromCodePoint(e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
    return NAMED[e.toLowerCase()] ?? m;
});
const encode = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

class Node {
    constructor(doc) { this.ownerDocument = doc; this.parentElement = null; this.childNodes = []; }
    get parentNode() { return this.parentElement; }
    remove() {
        const p = this.parentElement;
        if (p) { p.childNodes = p.childNodes.filter((c) => c !== this); this.parentElement = null; }
    }
    get isConnected() { let e = this; while (e.parentElement) e = e.parentElement; return e === this.ownerDocument.documentElement; }
}

class Text extends Node {
    constructor(doc, data) { super(doc); this.nodeType = 3; this.data = data; }
    get textContent() { return this.data; }
    set textContent(v) { this.data = String(v); }
    get nodeValue() { return this.data; }
    set nodeValue(v) { this.data = String(v); }
}

class Element extends Node {
    constructor(doc, tag) {
        super(doc);
        this.nodeType = 1;
        this.tagName = tag.toUpperCase();
        this.attributes = new Map();
        this.listeners = {};
        this.style = Object.defineProperty({}, 'setProperty', { value(k, v) { this[k] = v; } });
        this.scrollTop = 0;
        this.clientHeight = 0;
        this.disabled = false;
        const el = this;
        const list = () => (el.attributes.get('class') || '').split(/\s+/).filter(Boolean);
        this.classList = {
            contains: (c) => list().includes(c),
            add: (...cs) => { el.className = [...new Set([...list(), ...cs])].join(' '); },
            remove: (...cs) => { el.className = list().filter((c) => !cs.includes(c)).join(' '); },
            toggle: (c, on) => { const want = on === undefined ? !list().includes(c) : !!on; el.classList[want ? 'add' : 'remove'](c); return want; },
        };
        this.dataset = new Proxy({}, {
            get: (_, k) => el.getAttribute('data-' + String(k).replace(/[A-Z]/g, (c) => '-' + c.toLowerCase())) ?? undefined,
            set: (_, k, v) => { el.setAttribute('data-' + String(k).replace(/[A-Z]/g, (c) => '-' + c.toLowerCase()), v); return true; },
        });
    }
    get id() { return this.getAttribute('id') || ''; }
    set id(v) { this.setAttribute('id', v); }
    get className() { return this.getAttribute('class') || ''; }
    set className(v) { this.setAttribute('class', v); }
    get href() { return this.getAttribute('href') || ''; }
    set href(v) { this.setAttribute('href', v); }
    get src() { return this.getAttribute('src') || ''; }
    set src(v) { this.setAttribute('src', v); }
    get title() { return this.getAttribute('title') || ''; }
    set title(v) { this.setAttribute('title', v); }
    get type() { return this.getAttribute('type') || ''; }
    set type(v) { this.setAttribute('type', v); }
    get hidden() { return this.attributes.has('hidden'); }
    set hidden(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); }
    getAttribute(n) { return this.attributes.has(n) ? this.attributes.get(n) : null; }
    setAttribute(n, v) { this.attributes.set(n, String(v)); }
    hasAttribute(n) { return this.attributes.has(n); }
    removeAttribute(n) { this.attributes.delete(n); }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get childElementCount() { return this.children.length; }
    get firstChild() { return this.childNodes[0] || null; }
    get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
    get firstElementChild() { return this.children[0] || null; }
    get lastElementChild() { const c = this.children; return c[c.length - 1] || null; }
    get nextElementSibling() { const c = this.parentElement?.children || []; return c[c.indexOf(this) + 1] || null; }
    get previousElementSibling() { const c = this.parentElement?.children || []; return c[c.indexOf(this) - 1] || null; }
    get scrollHeight() { return this.childNodes.length * 40; }
    appendChild(n) { n.remove(); n.parentElement = this; this.childNodes.push(n); return n; }
    append(...ns) { ns.forEach((n) => this.appendChild(typeof n === 'string' ? new Text(this.ownerDocument, n) : n)); }
    prepend(...ns) { ns.reverse().forEach((n) => this.insertBefore(typeof n === 'string' ? new Text(this.ownerDocument, n) : n, this.firstChild)); }
    insertBefore(n, ref) {
        n.remove(); n.parentElement = this;
        const i = ref ? this.childNodes.indexOf(ref) : -1;
        if (i < 0) this.childNodes.push(n); else this.childNodes.splice(i, 0, n);
        return n;
    }
    after(...ns) { let ref = this.nextSibling; ns.forEach((n) => this.parentElement.insertBefore(n, ref)); }
    get nextSibling() { const c = this.parentElement?.childNodes || []; return c[c.indexOf(this) + 1] || null; }
    replaceChildren(...ns) { this.childNodes.forEach((c) => { c.parentElement = null; }); this.childNodes = []; this.append(...ns); }
    get textContent() { return this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.replaceChildren(); if (v !== '' && v != null) this.appendChild(new Text(this.ownerDocument, String(v))); }
    get innerText() { return this.textContent; }
    get innerHTML() { return this.childNodes.map((c) => (c.nodeType === 3 ? encode(c.data) : c.outerHTML)).join(''); }
    get outerHTML() {
        const t = this.tagName.toLowerCase();
        const a = [...this.attributes].map(([k, v]) => ` ${k}="${encode(v).replace(/"/g, '&quot;')}"`).join('');
        return VOID.has(t) ? `<${t}${a}>` : `<${t}${a}>${this.innerHTML}</${t}>`;
    }
    set innerHTML(html) { this.replaceChildren(); parse(this, String(html)); }
    insertAdjacentHTML(_, html) { parse(this, String(html)); }
    contains(n) { for (let e = n; e; e = e.parentElement) if (e === this) return true; return false; }
    matches(sel) { return sel.split(',').some((s) => matchPath(this, s.trim().split(/\s+/))); }
    closest(sel) { for (let e = this; e; e = e.parentElement) if (e.matches(sel)) return e; return null; }
    querySelectorAll(sel) {
        const out = [];
        const walk = (e) => e.children.forEach((c) => { if (c.matches(sel)) out.push(c); walk(c); });
        walk(this);
        return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
    removeEventListener(t, f) { this.listeners[t] = (this.listeners[t] || []).filter((x) => x !== f); }
    dispatchEvent(ev) {
        ev.target = ev.target || this;
        ev.preventDefault = ev.preventDefault || (() => { ev.defaultPrevented = true; });
        ev.stopPropagation = ev.stopPropagation || (() => { ev._stop = true; });
        for (let e = this; e && !ev._stop; e = e.parentElement) {
            ev.currentTarget = e;
            (e.listeners[ev.type] || []).slice().forEach((f) => f.call(e, ev));
        }
        return !ev.defaultPrevented;
    }
    click() { if (!this.disabled) this.dispatchEvent({ type: 'click' }); }
    focus() { this.ownerDocument.activeElement = this; }
    blur() { this.ownerDocument.activeElement = null; }
    getBoundingClientRect() { return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
}

function matchOne(el, s) {
    const re = /([#.]?)([\w-]+)|\[([\w-]+)(?:=["']?([^"'\]]*)["']?)?\]/g;
    let m, any = false;
    while ((m = re.exec(s))) {
        any = true;
        if (m[3]) { if (!el.hasAttribute(m[3]) || (m[4] !== undefined && el.getAttribute(m[3]) !== m[4])) return false; }
        else if (m[1] === '#') { if (el.id !== m[2]) return false; }
        else if (m[1] === '.') { if (!el.classList.contains(m[2])) return false; }
        else if (el.tagName !== m[2].toUpperCase()) return false;
    }
    return any;
}
function matchPath(el, parts) {
    if (!matchOne(el, parts[parts.length - 1])) return false;
    let i = parts.length - 2;
    for (let e = el.parentElement; e && i >= 0; e = e.parentElement) if (matchOne(e, parts[i])) i--;
    return i < 0;
}

function parse(root, html) {
    const re = /<!--[\s\S]*?-->|<\/([a-z][\w-]*)\s*>|<([a-z][\w-]*)((?:\s+[^\s=>"'/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+))?|\s*\/)*)\s*>/gi;
    let at = 0, m, top = root;
    const text = (s) => { if (s) top.appendChild(new Text(root.ownerDocument, decode(s))); };
    while ((m = re.exec(html))) {
        text(html.slice(at, m.index));
        at = re.lastIndex;
        if (m[1]) {
            for (let e = top; e && e !== root; e = e.parentElement) if (e.tagName === m[1].toUpperCase()) { top = e.parentElement; break; }
        } else if (m[2]) {
            const el = new Element(root.ownerDocument, m[2]);
            for (const a of (m[3] || '').matchAll(/([^\s=>"'/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)) {
                el.setAttribute(a[1].toLowerCase(), decode(a[2] ?? a[3] ?? a[4] ?? ''));
            }
            top.appendChild(el);
            if (!VOID.has(m[2].toLowerCase())) top = el;
        }
    }
    text(html.slice(at));
}

function makeDocument(html = '') {
    const doc = { activeElement: null, listeners: {} };
    doc.createElement = (t) => new Element(doc, t);
    doc.createTextNode = (s) => new Text(doc, String(s));
    doc.documentElement = new Element(doc, 'html');
    doc.head = doc.documentElement.appendChild(new Element(doc, 'head'));
    doc.body = doc.documentElement.appendChild(new Element(doc, 'body'));
    doc.getElementById = (id) => doc.documentElement.querySelectorAll('#' + id)[0] || null;
    doc.querySelector = (s) => doc.documentElement.querySelector(s);
    doc.querySelectorAll = (s) => doc.documentElement.querySelectorAll(s);
    doc.addEventListener = (t, f) => { (doc.listeners[t] = doc.listeners[t] || []).push(f); };
    doc.removeEventListener = (t, f) => { doc.listeners[t] = (doc.listeners[t] || []).filter((x) => x !== f); };
    doc.fire = (t, ev = {}) => (doc.listeners[t] || []).slice().forEach((f) => f({ type: t, preventDefault() {}, stopPropagation() {}, ...ev }));
    doc.body.innerHTML = html;
    return doc;
}

module.exports = { makeDocument };

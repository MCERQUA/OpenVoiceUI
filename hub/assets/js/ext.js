/* ==========================================================================
   ext.js — Hub extension registry loader.

   The OpenVoiceUI Hub serves GET /hub/ext/manifest.json (schema "ovu-hub-ext/1") and
   GET /hub/ext/assets/<extension>/<path> when an extension directory (OVU_EXT_DIR) is mounted.
   This module reads the manifest at boot and registers each listed view as an extra rail section
   + lazy-loaded view (nav.js registerExtSections, views/index.js registerExtViews).

   FAIL-OPEN: a missing/404/slow/garbled manifest, or an extension module that fails to load, never
   breaks the Hub. No extension = the built-in hub exactly as before. Extension code is only ever
   imported from the Hub's own /hub/ext/assets/ path (same origin, behind the Hub gate).

   Extension view module contract (ES module served from module_url):
     export default async function render(ctx) -> HTML string      (or: export const render)
     export function init(host)            optional, called once after load; host = { api, ui, adapters }
   ctx = { api, ui, adapters, section, page, path, hash, params }  (params.rest = extra route segments).
   ========================================================================== */

import { registerExtSections } from './nav.js';
import { registerExtViews } from './views/index.js';
import * as api from './api.js';
import * as ui from './ui.js';
import * as adapters from './adapters.js';

export const EXT_SCHEMA = 'ovu-hub-ext/1';
const DEFAULT_BASE = '/hub/ext';
const MANIFEST_TIMEOUT_MS = 4000;
const SLUG_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const ROUTE_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;

/* Normalise a manifest route ("takeoffs", "/takeoffs", "#/takeoffs") to one bare route segment, or null. */
function bareRoute(r) {
  const s = String(r == null ? '' : r).trim().replace(/^#?\/+/, '').replace(/\/+$/, '');
  return ROUTE_RE.test(s) ? s : null;
}

function safeAssetUrl(u, base, kinds) {
  if (typeof u !== 'string' || !u) return null;
  const prefix = `${base}/assets/`;
  if (!u.startsWith(prefix)) return null;
  const rest = u.slice(prefix.length);
  if (/[?#\\]|\.\.|\/\//.test(rest) || /[\x00-\x1f]/.test(rest)) return null;
  const ext = (rest.match(/\.([a-z0-9]+)$/i) || [])[1];
  if (!ext || !kinds.includes(ext.toLowerCase())) return null;
  return u;
}

/* Validate a manifest object; returns [view] with only well-formed rows (bad rows are dropped, never thrown on). */
export function parseManifest(raw, base = DEFAULT_BASE) {
  if (!raw || typeof raw !== 'object' || raw.schema !== EXT_SCHEMA || !Array.isArray(raw.views)) return [];
  const seenIds = new Set(), out = [];
  for (const v of raw.views) {
    if (!v || typeof v !== 'object') continue;
    const id = String(v.id || '');
    const route = bareRoute(v.route);
    const moduleUrl = safeAssetUrl(v.module_url, base, ['js', 'mjs']);
    const cssUrl = v.css_url ? safeAssetUrl(v.css_url, base, ['css']) : null;
    if (!SLUG_RE.test(id) || seenIds.has(id) || !route || !moduleUrl) continue;
    if (v.css_url && !cssUrl) continue;
    const label = String(v.label || '').trim().slice(0, 80);
    if (!label) continue;
    seenIds.add(id);
    out.push({
      id, route, label, extension: String(v.extension || ''),
      icon: typeof v.icon === 'string' && /^[a-z0-9_]{1,64}$/.test(v.icon) ? v.icon : '',
      section: typeof v.section === 'string' ? v.section.trim() : '',
      order: Number.isFinite(v.order) ? v.order : 100,
      admin_only: v.admin_only === true,
      module_url: moduleUrl, css_url: cssUrl
    });
  }
  return out;
}

/* Fetch the manifest; any failure -> []. */
export async function fetchManifest({ fetchFn = globalThis.fetch, base = DEFAULT_BASE, timeoutMs = MANIFEST_TIMEOUT_MS, onMeta } = {}) {
  if (typeof fetchFn !== 'function') return [];
  const ctl = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), timeoutMs) : null;
  try {
    const res = await fetchFn(`${base}/manifest.json`, { credentials: 'same-origin', cache: 'no-store', signal: ctl ? ctl.signal : undefined });
    if (!res || !res.ok) return [];
    const raw = await res.json();
    if (typeof onMeta === 'function') onMeta({ admin: Boolean(raw) && raw.admin === true });   // server-side admin verdict; absent/false = not admin (fail-closed)
    return parseManifest(raw, base);
  } catch (_) {
    return [];
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/* Lazy loader used by every ext view: import the module once (and its css once), cache the render function. */
export function makeLoader({ importer = u => import(/* @vite-ignore */ u), addCss = defaultAddCss, host } = {}) {
  const cache = new Map();
  return function loader(view) {
    if (!cache.has(view.id)) {
      cache.set(view.id, (async () => {
        if (view.css_url) addCss(view.css_url);
        const mod = await importer(view.module_url);
        const render = typeof mod.default === 'function' ? mod.default : mod.render;
        if (typeof render !== 'function') throw new Error(`extension view ${view.id} has no render()`);
        if (typeof mod.init === 'function') await mod.init(host);
        return ctx => render(Object.assign({}, ctx, host));
      })().catch(err => { cache.delete(view.id); throw err; }));   // a failed load can be retried next visit
    }
    return cache.get(view.id);
  };
}

function defaultAddCss(href) {
  if (typeof document === 'undefined') return;
  if ([...document.querySelectorAll('link[data-hub-ext]')].some(l => l.getAttribute('href') === href)) return;
  const l = document.createElement('link');
  l.rel = 'stylesheet'; l.href = href; l.setAttribute('data-hub-ext', '1');
  document.head.appendChild(l);
}

/* Boot entry (app.js): fetch + register. Live hubs read /hub/ext; any other mode only when
   globalThis.JAMDASH_EXT_BASE is set (tests/tools). Always resolves; returns {added, skipped}. */
export async function loadHubExtensions(opts = {}) {
  const base = String(opts.base || globalThis.JAMDASH_EXT_BASE || DEFAULT_BASE).replace(/\/+$/, '');
  const enabled = opts.force || api.isLive || Boolean(globalThis.JAMDASH_EXT_BASE);
  if (!enabled) return { added: [], skipped: [] };
  try {
    let manifestAdmin = false;
    const views = await fetchManifest({ fetchFn: opts.fetchFn, base, timeoutMs: opts.timeoutMs, onMeta: m => { manifestAdmin = m.admin === true; } });
    if (!views.length) return { added: [], skipped: [] };
    const res = registerExtSections(views, { admin: opts.admin === true || manifestAdmin || globalThis.JAMDASH_EXT_ADMIN === true });
    registerExtViews(res.added, makeLoader({ importer: opts.importer, addCss: opts.addCss, host: { api, ui, adapters } }));
    return res;
  } catch (_) {
    return { added: [], skipped: [] };
  }
}

/* ==========================================================================
   jb-mount.js — mount a shared JamBot component into a Hub view.

   OpenVoiceUI serves a few components at /jb/v1/ that a business's own pages also use. A Hub view that
   wants one leaves a mount point in its HTML and the router calls hydrateJbMounts() after it draws:

     <div data-jb-soc data-variant="hub"></div>     the post feed (/jb/v1/social-approvals.js)

   It is the SAME module on the SAME server records as the page on the business's desktop, so the Hub and
   the page are one feed, never two copies that drift. The component brings its own styles and draws them
   from this app's design tokens (tokens.css).

   FAIL-OPEN: a component that cannot load (an OpenVoiceUI image that predates it, the fixture sandbox,
   a network blip) leaves a plain "could not load" card in the mount point; the rest of the Hub is untouched.
   Only same-origin /jb/v1/ scripts are ever loaded.

   "Time to post" (/jb/v1/social-now.js) needs no mount point: it is put under the tabs of the Social Media screens
   that are about posts. An image without it, or a business with nothing to post, shows nothing at all.
   ========================================================================== */

import { mountRepeating } from './jb-repeating.js';

export const JB_COMPONENTS = {
  soc: { attr: 'data-jb-soc', src: '/jb/v1/social-approvals.js', global: 'jbSoc' },
  socNow: { attr: null, src: '/jb/v1/social-now.js', global: 'jbSocNow' }
};

const loadsByDoc = new WeakMap();     // one in-flight/finished load per document per component

/* Load one component script once (a failed load can be retried on the next visit). */
export function loadJbComponent(name, { doc = globalThis.document, win = globalThis } = {}) {
  const c = JB_COMPONENTS[name];
  if (!c) return Promise.reject(new Error(`unknown component ${name}`));
  if (win[c.global] && typeof win[c.global].mount === 'function') return Promise.resolve(win[c.global]);
  let loads = loadsByDoc.get(doc);
  if (!loads) { loads = new Map(); loadsByDoc.set(doc, loads); }
  if (!loads.has(name)) {
    loads.set(name, new Promise((resolve, reject) => {
      const s = doc.createElement('script');
      s.src = c.src;
      s.async = true;
      s.onload = () => (win[c.global] && typeof win[c.global].mount === 'function'
        ? resolve(win[c.global]) : reject(new Error(`${c.src} loaded without ${c.global}`)));
      s.onerror = () => reject(new Error(`${c.src} did not load`));
      (doc.head || doc.documentElement).appendChild(s);
    }).catch(err => { loads.delete(name); throw err; }));
  }
  return loads.get(name);
}

export function mountFailedHtml() {
  return `<div class="card"><div class="empty">
    <span class="material-symbols-outlined" aria-hidden="true">error</span>
    <div class="empty__title">Your posts could not be loaded</div>
    <div class="empty__note">Nothing is lost. Try again in a minute.</div></div></div>`;
}

/* What is to be posted now, under the tabs of Overview, Calendar and Approvals. Resolves true when it was mounted. */
export async function mountTimeToPost(root, { doc = globalThis.document, win = globalThis } = {}) {
  const tabs = root?.querySelector?.('.social-tabs');
  const here = tabs?.querySelector('.is-active')?.getAttribute('href') || '';
  if (!/^#\/social(\/(calendar|approvals))?$/.test(here) || root.querySelector('[data-social-pack="off"]')) return false;
  const el = doc.createElement('div');
  el.setAttribute('data-jb-soc-now', '');
  el.hidden = true;
  tabs.insertAdjacentElement('afterend', el);
  try {
    const mod = await loadJbComponent('socNow', { doc, win });
    if (!root.contains(el)) return false;          // the person already left this view
    mod.mount(el, { variant: 'hub' });
    return true;
  } catch { return false; }                          // an OpenVoiceUI image without it: the screen is as before
}

/* Mount every shared component the freshly drawn view asked for. Always resolves. */
export async function hydrateJbMounts(root, { doc = globalThis.document, win = globalThis, onError } = {}) {
  let mounted = 0;
  mountTimeToPost(root, { doc, win });                // not awaited: it never holds up the screen
  for (const [name, c] of Object.entries(JB_COMPONENTS)) {
    if (!c.attr) continue;
    const nodes = root && root.querySelectorAll ? [...root.querySelectorAll(`[${c.attr}]`)] : [];
    // A separate marker keeps the shared script's auto-mount from loading Feed
    // before we have checked for series support and supplied a read-only opener.
    if (name === 'soc' && root?.querySelectorAll) nodes.push(...root.querySelectorAll('[data-jb-repeating]'));
    if (!nodes.length) continue;
    try {
      const mod = await loadJbComponent(name, { doc, win });
      for (const n of nodes) {
        if (root.contains && !root.contains(n)) continue;          // the person already left this view
        if (n.getAttribute('data-jb-repeating') != null) {
          if (!mountRepeating(n, mod)) {
            n.innerHTML = '<div class="card empty" role="status"><div class="empty__title">Repeating posts are unavailable</div>' +
              '<div class="empty__note">This version of the dashboard cannot show repeats. You can still use Approvals.</div></div>';
            continue;
          }
        } else mod.mount(n, { variant: n.getAttribute('data-variant') || 'hub' });
        mounted++;
      }
    } catch (err) {
      for (const n of nodes) n.innerHTML = mountFailedHtml();
      if (typeof onError === 'function') onError(name, err);
    }
  }
  return mounted;
}

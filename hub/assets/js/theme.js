/* ==========================================================================
   theme.js — System / Light / Dark. One saved choice per person and business,
   kept on the server (/hub/appearance) and applied by the server to the page
   before it is painted. No browser storage or cookies.
   Dashboard pages served outside this app keep their own copy of this logic:
   change them together.
   ========================================================================== */
import { isLive } from './api.js';

const URL_APPEARANCE = '/hub/appearance';
const WAIT_MS = 8000;
const MODES = ['system', 'light', 'dark'];
const THEME_COLORS = { light: '#f6f1ea', dark: '#0a0a0c' };
const LABELS = { system: 'System', light: 'Light', dark: 'Dark' };
const svg = body => `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" focusable="false">${body}</svg>`;
const ICONS = {
  system: svg('<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>'),
  light: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
  dark: svg('<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z"/>')
};

let currentMode = 'system';
let changes = 0;       // a slow answer from the server must never undo a newer tap
let saving = false;
let unsaved = false;   // a save failed: this page keeps its choice until it is closed
let noteTimer = 0;
let sent = null;       // the choice last sent to the server
let unchecked = false; // the last catching up failed, and that has been said
const CATCH_UP_MS = 1500;
const AFTER_BACK_MS = 5000;
const APP_PAGES = /^\/(hub|takeoff)\/?$/;
let handed = null;     // a choice carried here in the address while its save was still on the way
let handedUntil = 0;
let handedByUs = false; // it was one of our two pages that handed it over
const listeners = new Set();
const mql = typeof window !== 'undefined' && window.matchMedia
  ? window.matchMedia('(prefers-color-scheme: dark)')
  : null;

export function resolvedTheme(mode = currentMode) {
  if (mode === 'light' || mode === 'dark') return mode;
  return mql && mql.matches ? 'dark' : 'light';
}

export function getTheme() {
  return currentMode;
}

export function applyTheme(mode) {
  const next = MODES.includes(mode) ? mode : 'system';
  currentMode = next;
  const root = document.documentElement;
  if (next === 'system') {
    root.removeAttribute('data-theme');
  } else {
    root.setAttribute('data-theme', next);
  }
  if (root.style) root.style.colorScheme = next === 'system' ? '' : next;
  const resolved = resolvedTheme(next);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', THEME_COLORS[resolved]);
  syncControls();
  listeners.forEach(fn => { try { fn(next, resolved); } catch (_) {} });
  return next;
}

function note(text) {
  const el = document.getElementById('themeNote');
  if (!el) return;
  clearTimeout(noteTimer);
  el.hidden = !text;           // shown first: a screen reader may miss text put into a hidden box
  el.textContent = text;
  if (text) noteTimer = setTimeout(() => { el.hidden = true; }, 8000);
}

// The page's own signed fetch where it has one: the sign-in cookie lasts a minute and a sleeping phone outlives it.
const signed = (opts) => (globalThis.authFetch || fetch)(URL_APPEARANCE, { credentials: 'same-origin', ...opts });
const asSave = (theme) => ({
  method: 'POST', keepalive: true,
  headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
  body: JSON.stringify({ theme })
});

/* A request that never answers must end too, so that the person is told. */
function ask(opts) {
  const stop = new AbortController();
  let timer;
  const late = new Promise((_, fail) => {
    timer = setTimeout(() => { stop.abort(); fail(new Error('timeout')); }, WAIT_MS);
  });
  const answer = signed({ ...opts, signal: stop.signal }).then(res => {
    if (!res.ok) throw new Error(`http ${res.status}`);
    return res.json();
  });
  return Promise.race([answer, late]).finally(() => clearTimeout(timer));
}

// One request at a time, so two quick taps cannot reach the server in the wrong order.
async function save() {
  if (!isLive || saving) return;
  saving = true;
  let ok;
  do {
    sent = currentMode;
    try {
      ok = (await ask(asSave(sent))).theme === sent;
    } catch (_) {
      ok = false;
    }
  } while (sent !== currentMode);
  saving = false;
  unsaved = !ok;
  note(ok ? '' : "Couldn't save that. It stays this way until you close this page.");
}

/* Leaving while a save is under way would lose the taps waiting behind it: send the last one on the way out.
   Plain fetch with the cookie, because a leaving page cannot wait for anything. */
function flush() {
  if (!saving || currentMode === sent) return;
  fetch(URL_APPEARANCE, { credentials: 'same-origin', ...asSave(currentMode) }).catch(() => {});
}

/** A choice the person made: show it now, keep it on the server. */
export function chooseTheme(mode) {
  changes += 1;
  handed = null;
  applyTheme(mode);
  save();
}

/* A link followed while the save is still on the way would draw the next page with the old choice, so the
   choice goes along in the address. It changes what that page shows; nothing is ever saved from an address. */
function handOver(e) {
  if (!saving || (e.button || 0) > 0) return;
  const link = e.target?.closest?.('a[href]');
  if (!link) return;
  const was = link.getAttribute('href');
  const here = window.location;
  const to = new URL(was, here.href);
  if (to.origin !== here.origin || to.pathname === here.pathname || !APP_PAGES.test(to.pathname)) return;
  to.searchParams.set('theme', currentMode);
  link.setAttribute('href', to.pathname + to.search + to.hash);
  setTimeout(() => link.setAttribute('href', was), 0);   // the browser has taken the address by then
}

function fromOurPage() {
  try {
    const before = new URL(document.referrer);
    return before.origin === window.location.origin && APP_PAGES.test(before.pathname);
  } catch (_) {
    return false;           // typed in, or a new tab
  }
}

/* The other half: note what was carried over, and take it out of the address, whatever it says. */
function takeCarried() {
  const here = window.location;
  if (!here?.search) return;
  const query = new URLSearchParams(here.search);
  if (!query.has('theme')) return;
  const theme = query.get('theme');
  if (MODES.includes(theme)) {
    handed = theme;
    handedUntil = Date.now() + WAIT_MS;
    handedByUs = fromOurPage();
  }
  query.delete('theme');
  const rest = query.toString();
  window.history.replaceState(window.history.state, '', here.pathname + (rest ? `?${rest}` : '') + here.hash);
}

/* Another window or page may have changed the choice since this one was drawn. */
async function follow(quiet) {
  if (!isLive || saving || unsaved || document.visibilityState === 'hidden') return;
  const at = changes;
  try {
    const { theme } = await ask({ cache: 'no-store', headers: { Accept: 'application/json' } });
    unchecked = false;
    if (at !== changes || saving || !MODES.includes(theme)) return;
    if (handed && theme !== handed) {
      if (Date.now() < handedUntil) return;   // its save may still be on the way
      // an address from somewhere else was never his choice: nothing of his failed to save
      if (handedByUs) note("Couldn't save that theme choice. Tap the button to choose again.");
    }
    handed = null;
    if (theme !== currentMode) applyTheme(theme);
  } catch (_) {                 // keep what is on screen, and say so once
    if (quiet === true) return;   // nobody asked for this look
    if (!unchecked) note("Couldn't check your theme setting. Reload the page to try again.");
    unchecked = true;
  }
}

export function cycleTheme() {
  const idx = MODES.indexOf(currentMode);
  chooseTheme(MODES[(idx + 1) % MODES.length]);
}

export function onThemeChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function syncControls() {
  const topBtn = document.getElementById('themeBtn');
  if (topBtn) {
    const ic = topBtn.querySelector('.themebtn__icon');
    const lb = topBtn.querySelector('.themebtn__label');
    if (ic) ic.innerHTML = ICONS[currentMode];
    if (lb) lb.textContent = LABELS[currentMode];
    topBtn.setAttribute('aria-label', `Theme: ${LABELS[currentMode]}. Click to switch.`);
    topBtn.setAttribute('title', `Theme: ${LABELS[currentMode]}`);
  }
  document.querySelectorAll('[data-theme-pick]').forEach(btn => {
    const active = btn.dataset.themePick === currentMode;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  });
}

export function initTheme() {
  const saved = globalThis.JAMBOT_HUB?.theme;
  const attr = document.documentElement.getAttribute('data-theme');
  takeCarried();
  applyTheme(handed || (MODES.includes(saved) ? saved : attr));

  if (mql) {
    const onSys = () => { if (currentMode === 'system') applyTheme('system'); };
    if (mql.addEventListener) mql.addEventListener('change', onSys);
    else if (mql.addListener) mql.addListener(onSys);
  }

  window.addEventListener('focus', follow);
  window.addEventListener('pageshow', e => {                  // Back to a page kept as it was
    if (!e.persisted) return;
    follow();
    setTimeout(follow, AFTER_BACK_MS, true);
  });
  document.addEventListener('visibilitychange', follow);
  window.addEventListener('pagehide', flush);
  document.addEventListener('click', handOver, true);
  // a save made on the page before may land just after this one was drawn
  setTimeout(follow, CATCH_UP_MS, true);
  // Back during a slow save draws the page before it lands: one more look, later
  setTimeout(follow, AFTER_BACK_MS, true);
  if (handed) setTimeout(follow, WAIT_MS + CATCH_UP_MS, true);

  document.addEventListener('click', e => {
    const top = e.target.closest('#themeBtn');
    if (top) {
      e.preventDefault();
      cycleTheme();
      return;
    }
    const pick = e.target.closest('[data-theme-pick]');
    if (pick) {
      e.preventDefault();
      chooseTheme(pick.dataset.themePick);
    }
  });
}

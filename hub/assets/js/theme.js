/* ==========================================================================
   theme.js — Light / Dark / System theme controller (Phase A: in-page state).
   No browser storage or cookies.
   Phase B persistence will sync {theme} via a server-side user prefs endpoint.
   ========================================================================== */

const MODES = ['system', 'light', 'dark'];
const THEME_COLORS = { light: '#f6f1ea', dark: '#0a0a0c' };
const LABELS = { system: 'System', light: 'Light', dark: 'Dark' };
const ICONS = { system: 'contrast', light: 'light_mode', dark: 'dark_mode' };

let currentMode = 'system';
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
  const resolved = resolvedTheme(next);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', THEME_COLORS[resolved]);
  syncControls();
  listeners.forEach(fn => { try { fn(next, resolved); } catch (_) {} });
  return next;
}

export function cycleTheme() {
  const idx = MODES.indexOf(currentMode);
  return applyTheme(MODES[(idx + 1) % MODES.length]);
}

export function onThemeChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function syncControls() {
  const topBtn = document.getElementById('themeBtn');
  if (topBtn) {
    const ic = topBtn.querySelector('.material-symbols-outlined');
    const lb = topBtn.querySelector('.themebtn__label');
    if (ic) ic.textContent = ICONS[currentMode];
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
  const attr = document.documentElement.getAttribute('data-theme');
  applyTheme(attr === 'light' || attr === 'dark' ? attr : 'system');

  if (mql) {
    const onSys = () => { if (currentMode === 'system') applyTheme('system'); };
    if (mql.addEventListener) mql.addEventListener('change', onSys);
    else if (mql.addListener) mql.addListener(onSys);
  }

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
      applyTheme(pick.dataset.themePick);
    }
  });
}

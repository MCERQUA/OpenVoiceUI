/* ==========================================================================
   embed.js — ?embed=1 & inFrame (window.self !== window.top) compact mode.
   Pure helpers so both app.js and unit tests share one source of truth.
   Zero browser storage; never mutates history or leaks query tokens.
   ========================================================================== */

/** Detect whether JamDash is running in compact embedded mode via either
    ?embed=1 (or ?embed=true) OR being hosted inside an <iframe> (window.self !== window.top).
    Cross-origin iframe access to window.top throws SecurityError -> treated as inFrame=true. */
export function detectEmbedMode(win = (typeof window !== 'undefined' ? window : null)) {
  if (!win) return { embedded: false, viaQuery: false, viaFrame: false, reason: 'none' };
  let viaQuery = false;
  try {
    const search = win.location && typeof win.location.search === 'string' ? win.location.search : '';
    const val = new URLSearchParams(search).get('embed');
    viaQuery = val === '1' || val === 'true';
  } catch (_) {
    viaQuery = false;
  }
  let viaFrame = false;
  try {
    if ('self' in win && 'top' in win && win.self != null && win.top != null) {
      viaFrame = win.self !== win.top;
    }
  } catch (_) {
    // Cross-origin frame raises SecurityError when reading window.top
    viaFrame = true;
  }
  const embedded = viaQuery || viaFrame;
  const reason = viaQuery && viaFrame ? 'both' : viaQuery ? 'query' : viaFrame ? 'iframe' : 'none';
  return { embedded, viaQuery, viaFrame, reason };
}

/** Build the full top-level Hub URL from the current URL, stripping ?embed=... while preserving
    pathname, any other query parameters, and the exact #/... hash route. */
export function buildFullHubUrl(href) {
  try {
    const u = new URL(String(href || ''), 'https://hub.local/');
    u.searchParams.delete('embed');
    // If caller passed a relative path, keep it relative; otherwise return full origin+path+search+hash.
    if (!/^https?:\/\//i.test(String(href || ''))) {
      return `${u.pathname}${u.search}${u.hash}`;
    }
    return u.toString();
  } catch (_) {
    return '#/home';
  }
}

/** Apply or clear html[data-embed="1"] based on detectEmbedMode(win). */
export function applyEmbedMode(doc = (typeof document !== 'undefined' ? document : null), win = (typeof window !== 'undefined' ? window : null)) {
  const state = detectEmbedMode(win);
  if (doc && doc.documentElement) {
    if (state.embedded) doc.documentElement.dataset.embed = '1';
    else delete doc.documentElement.dataset.embed;
  }
  return state;
}

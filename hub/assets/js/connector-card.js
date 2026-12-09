/* ==========================================================================
   connector-card.js — ONE two-state card for every integration (Google Business, Google Ads,
   GA4/Search Console, Social/Postiz). 2026-12-09 [probation, Tier 2 ui:jamhub-connector-card].

   Not Connected: a plain "Not Connected" notice, what connecting unlocks, a Connect button that opens
   client-friendly steps, and an "I sent the invite" button that asks the server to hand a structured task
   to THIS business's own agent. Connected: real numbers the server measured, nothing else. Unknown
   state (server unreachable / odd answer): "Can't show this right now", never a blank and never a guess.

   ISOLATION: the card shows only the viewing business's own state. Nothing here sends or reads a tenant
   id: the server derives the business from the authenticated session/host (see CONNECT_API below). The
   instruction TEXT is shared; connect state, accounts and links are per business and come from the server.
   Pure functions (string out) so they unit-test without a browser.
   ========================================================================== */
import { esc, icon } from './ui.js';

/** Server contract (served by OVU same-origin; this file only consumes it):
      GET  /api/connect/v1/connectors            -> { connectors:[ { id, connected:bool, account?:str,
                                                       connect_url?:https-url, stats?:[{label,value,as_of?}] } ] }
      POST /api/connect/v1/connectors/<id>/invite-sent  (empty body) -> { ok:true, event_id }
    No tenant parameter in either: tenant = authenticated session, server side. */
export const CONNECT_API = { list: '/api/connect/v1/connectors', sent: id => `/api/connect/v1/connectors/${id}/invite-sent` };

/* Shared copy. Words only; never a state. `steps` may use {{address}} for the sanctioned invite address
   the server sends as `invite_address` (never a new address, never invented here). */
export const CONNECTORS = {
  google_business: {
    title: 'Google Business Profile', icon: 'storefront',
    unlocks: 'Your Google reviews, calls, and how people find you on Maps and Search.',
    steps: ['Open your Google Business Profile and go to Business Profile settings, then People and access.',
            'Add the address shown below as a Manager.', 'Come back here and tap "I sent the invite".']
  },
  google_ads: {
    title: 'Google Ads', icon: 'ads_click',
    unlocks: 'What your ads cost and the calls and leads they bring in, from your own Google Ads account.',
    steps: ['Open Google Ads and go to Admin, then Access and security.',
            'Invite the address shown below with Standard access.', 'Come back here and tap "I sent the invite".']
  },
  ga4_gsc: {
    title: 'Website traffic and Google Search', icon: 'monitoring',
    unlocks: 'Visits to your website and the searches that bring people to it.',
    steps: ['In Google Analytics, open Admin, then Property access management, and add the address shown below as a Viewer.',
            'In Search Console, open Settings, then Users and permissions, and add the same address.',
            'Come back here and tap "I sent the invite".']
  },
  social: {
    title: 'Social accounts', icon: 'share',
    unlocks: 'Posts for your approval, a posting calendar, and how your posts perform.',
    steps: ['Tap Connect to open your own secure connect page. You do not need to log in to anything else.',
            'Choose the accounts to link (Facebook, Instagram and so on) and approve.', 'Come back here and tap "I sent the invite" if asked.']
  }
};

const safeUrl = u => { try { const x = new URL(String(u)); return x.protocol === 'https:' ? x.href : null; } catch { return null; } };
const isStat = s => s && typeof s.label === 'string' && s.value !== null && s.value !== undefined && String(s.value) !== '';

/** state: the server's entry for this connector, or {error} (list failed), or undefined (server did not list it). */
export function connectorCard(id, state) {
  const c = CONNECTORS[id];
  if (!c) return '';
  const head = `<div class="cc__head">${icon(c.icon)}<div class="cc__title">${esc(c.title)}</div>`;
  const wrap = (inner, st) => `<section class="card cc" data-connector="${esc(id)}" data-state="${st}">${inner}</section>`;

  if (!state || state.error || typeof state.connected !== 'boolean') {
    return wrap(`${head}<span class="chip">Unknown</span></div>
      <div class="cc__note">Can't show this right now${state && state.error ? `: ${esc(state.error)}` : ''}. Nothing is lost, try again in a minute.</div>`, 'unknown');
  }
  if (state.connected) {
    const stats = (Array.isArray(state.stats) ? state.stats : []).filter(isStat);
    const body = stats.length
      ? `<div class="cc__stats">${stats.map(s => `<div class="cc__stat"><div class="cc__val">${esc(s.value)}</div>
          <div class="cc__lbl">${esc(s.label)}${s.as_of ? ` <span class="cc__asof">as of ${esc(s.as_of)}</span>` : ''}</div></div>`).join('')}</div>`
      : `<div class="cc__note">Connected. No numbers have come in yet; they will appear here as soon as there are some.</div>`;
    return wrap(`${head}<span class="chip chip--ok">Connected</span></div>
      ${state.account ? `<div class="cc__acct">${esc(state.account)}</div>` : ''}${body}`, 'connected');
  }
  const url = safeUrl(state.connect_url);
  const isGoogle = id === 'google_business' || id === 'google_ads' || id === 'ga4_gsc';
  const addr = state.invite_address
    ? `<div class="cc__addr">${esc(state.invite_address)}</div>`
    : (isGoogle ? `<div class="cc__note">Invite address not configured yet — ask your assistant for the address to invite.</div>` : '');
  return wrap(`${head}<span class="chip chip--warn">Not Connected</span></div>
    <div class="cc__unlocks">${esc(c.unlocks)}</div>
    <button type="button" class="btn btn--primary" data-cc-connect="${esc(id)}">Connect</button>
    <div class="cc__steps" hidden><ol>${c.steps.map(s => `<li>${esc(s)}</li>`).join('')}</ol>${addr}
      ${url ? `<a class="btn" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open my connect page</a>` : ''}
      <button type="button" class="btn" data-cc-sent="${esc(id)}">I sent the invite</button>
      <span class="cc__msg" role="status"></span></div>`, 'not_connected');
}

/** Resolve one connector's state from api.connectorStates(). When /connect/v1/connectors is not deployed yet
    (HTTP 404) and the view's own backend confirmed the integration is not connected, pass fallbackUnconnected=true
    to render the actionable Not Connected card; real server errors still render "Can't show this right now". */
export function resolveConnectorState(res, id, fallbackUnconnected = false) {
  if (res && res.ok) return res.byId[id] || { error: 'the server did not list it' };
  if (fallbackUnconnected && res && res.status === 404) return { id, connected: false };
  return { error: (res && res.error) || 'no answer' };
}

/** Cards for the given ids from one server answer (res = api.connectorStates() result). */
export const connectorCards = (ids, res, fallbackUnconnected = false) => ids.map(id =>
  connectorCard(id, resolveConnectorState(res, id, fallbackUnconnected))).join('');

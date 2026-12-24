/* ==========================================================================
   connector-card.js — ONE registry-driven two-state card for every integration
   (Google Business, Google Ads, GA4/Search Console, Social, Meta Ads, Payment processor,
   Accounting, Booking calendar). Updated 2026-12-11 (Mike 12-11 / host 481).

   Not Connected: a plain "Not Connected" notice, what connecting unlocks, and ONE Connect action:
   - Invite connectors (Google scopes): Connect opens client-friendly invite steps + "I sent the invite".
   - Generic connectors (Social, Meta Ads, Payment processor, Accounting, Booking calendar):
     one click opens the server-supplied https connect_url if present, else POSTs
     /api/connect/v1/connectors/<id>/request to hand a structured task to THIS business's own agent.
   Connected: real numbers the server measured, nothing else.
   Unknown state (server unreachable / odd answer): "Can't show this right now", never blank/guess.

   ISOLATION: shows only the viewing business's own server-measured state. Zero browser storage,
   zero tenant parameter, zero platform keys. Stable data-connector / data-cc-connect hooks so
   the tenant agent can drive every control (TV/hands-free).
   ========================================================================== */
import { esc, icon, tryAgain, signedOut, failed, couldNotLoad } from './ui.js';

/** Server contract (served by OVU same-origin; this file only consumes it):
      GET  /api/connect/v1/connectors                   -> { connectors:[ { id, connected:bool, account?:str,
                                                              connect_url?:https-url, stats?:[{label,value,as_of?}] } ] }
      POST /api/connect/v1/connectors/<id>/invite-sent  -> { ok:true, event_id }
      POST /api/connect/v1/connectors/<id>/request      -> { ok:true, event_id }
    No tenant parameter in any call: tenant = authenticated session, server side. */
export const CONNECT_API = {
  list: '/api/connect/v1/connectors',
  sent: id => `/api/connect/v1/connectors/${id}/invite-sent`,
  request: id => `/api/connect/v1/connectors/${id}/request`
};

/* Shared registry. Words & flow mode only; never a state. */
export const CONNECTORS = {
  google_business: {
    title: 'Google Business Profile', icon: 'storefront', flow: 'invite',
    unlocks: 'Your Google reviews, calls, and how people find you on Maps and Search.',
    steps: ['Open your Google Business Profile and go to Business Profile settings, then People and access.',
            'Add the address shown below as a Manager.', 'Come back here and tap "I sent the invite".']
  },
  google_ads: {
    title: 'Google Ads', icon: 'ads_click', flow: 'invite',
    unlocks: 'What your ads cost and the calls and leads they bring in, from your own Google Ads account.',
    steps: ['Open Google Ads and go to Admin, then Access and security.',
            'Invite the address shown below with Standard access.', 'Come back here and tap "I sent the invite".']
  },
  ga4_gsc: {
    title: 'Website traffic and Google Search', icon: 'monitoring', flow: 'invite',
    unlocks: 'Visits to your website and the searches that bring people to it.',
    steps: ['In Google Analytics, open Admin, then Property access management, and add the address shown below as a Viewer.',
            'In Search Console, open Settings, then Users and permissions, and add the same address.',
            'Come back here and tap "I sent the invite".']
  },
  social: {
    title: 'Social accounts', icon: 'share', flow: 'connect',
    unlocks: 'Link your Facebook, Instagram, and other social channels so approved posts publish automatically. Tap Connect and your posting tool opens. You sign in to Facebook or Instagram there yourself, then come back here and your accounts show up.',
    addLabel: 'Add another account', addNote: 'Opens your posting tool, where you sign in to Facebook, Instagram or another channel yourself.',
    steps: ['Tap Connect to link your social channels or ask your assistant to set up your connection.']
  },
  meta_ads: {
    title: 'Meta Ads (Facebook & Instagram)', icon: 'campaign', flow: 'connect',
    unlocks: 'Facebook and Instagram ad campaigns, spend, and leads from your own Meta ad account.',
    steps: ['Tap Connect to link your Meta Ads account or ask your assistant to walk you through it.']
  },
  payments_processor: {
    title: 'Payment processor', icon: 'credit_card', flow: 'connect',
    unlocks: 'Card payments, Pay Now payment links, and automatic deposits to your bank.',
    steps: ['Tap Connect to link your payment processor (such as Stripe) or ask your assistant to help set it up.']
  },
  accounting: {
    title: 'Accounting', icon: 'account_balance', flow: 'connect',
    unlocks: 'Monthly profit and loss, categorized business expenses, and synced books.',
    steps: ['Tap Connect to link your accounting software (such as QuickBooks or Xero) or ask your assistant to help set it up.']
  },
  booking_calendar: {
    title: 'Booking calendar', icon: 'calendar_month', flow: 'connect',
    unlocks: 'Online appointments and customer bookings synced straight into your schedule.',
    steps: ['Tap Connect to link your booking calendar (such as Google Calendar or Cal.com) or ask your assistant to help set it up.']
  }
};

export const ALL_CONNECTOR_IDS = Object.keys(CONNECTORS);

const safeUrl = u => { try { const x = new URL(String(u)); return x.protocol === 'https:' ? x.href : null; } catch { return null; } };
const isStat = s => s && typeof s.label === 'string' && s.value !== null && s.value !== undefined && String(s.value) !== '';

/** state: the server's entry for this connector, or {error} (list failed), or undefined (server did not list it). */
export function connectorCard(id, state) {
  const c = CONNECTORS[id];
  if (!c) return '';
  const head = `<div class="cc__head">${icon(c.icon)}<div class="cc__title">${esc(c.title)}</div>`;
  const wrap = (inner, st) => `<section class="card cc" data-connector="${esc(id)}" data-state="${st}">${inner}</section>`;

  if (!state || state.error || typeof state.connected !== 'boolean') {
    return wrap(`${head}<span class="chip">Can't tell</span></div>
      <div data-load-failed><div class="cc__note">${signedOut(state) ? 'You are signed out.' : "Can't show this right now."}</div>
      <div class="cc__note">${signedOut(state) ? 'Sign in again to see this. Nothing is lost.' : 'Nothing is lost — try again in a minute.'}</div>
      <div class="cc__actions">${tryAgain(state)}</div></div>`, 'unknown');
  }
  if (state.connected) {
    const stats = (Array.isArray(state.stats) ? state.stats : []).filter(isStat);
    const body = stats.length
      ? `<div class="cc__stats">${stats.map(s => `<div class="cc__stat"><div class="cc__val">${esc(s.value)}</div>
          <div class="cc__lbl">${esc(s.label)}${s.as_of ? ` <span class="cc__asof">as of ${esc(s.as_of)}</span>` : ''}</div></div>`).join('')}</div>`
      : `<div class="cc__note">Connected. No numbers have come in yet; they will appear here as soon as there are some.</div>`;
    // A connected card is not a dead end: a business adds another channel (or reconnects one) from here.
    const addUrl = c.flow === 'connect' && c.addLabel ? safeUrl(state.connect_url) : null;
    const add = c.flow === 'connect' && c.addLabel
      ? `<div class="cc__actions">${addUrl
          ? `<a class="btn btn--primary" href="${esc(addUrl)}" target="_blank" rel="noopener noreferrer" data-cc-connect="${esc(id)}" data-cc-mode="url" data-cc-add="1">${esc(c.addLabel)}</a>`
          : `<button type="button" class="btn btn--primary" data-cc-connect="${esc(id)}" data-cc-request="${esc(id)}" data-cc-mode="request" data-cc-add="1">${esc(c.addLabel)}</button>`}
          <span class="cc__msg" role="status"></span></div>${c.addNote ? `<div class="cc__note">${esc(c.addNote)}</div>` : ''}`
      : '';
    return wrap(`${head}<span class="chip chip--ok">Connected</span></div>
      ${state.account ? `<div class="cc__acct">${esc(state.account)}</div>` : ''}${body}${add}`, 'connected');
  }

  const url = safeUrl(state.connect_url);
  if (c.flow === 'invite') {
    const addr = state.invite_address
      ? `<div class="cc__addr">${esc(state.invite_address)}</div>`
      : `<div class="cc__note">Invite address not configured yet — ask your assistant for the address to invite.</div>`;
    return wrap(`${head}<span class="chip chip--warn">Not Connected</span></div>
      <div class="cc__unlocks">${esc(c.unlocks)}</div>
      <button type="button" class="btn btn--primary" data-cc-connect="${esc(id)}" data-cc-mode="invite">Connect</button>
      <div class="cc__steps" hidden><ol>${c.steps.map(s => `<li>${esc(s)}</li>`).join('')}</ol>${addr}
        ${url ? `<a class="btn" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open my connect page</a>` : ''}
        <button type="button" class="btn" data-cc-sent="${esc(id)}">I sent the invite</button>
        <span class="cc__msg" role="status"></span></div>`, 'not_connected');
  }

  // Generic one-click connect flow: open server-supplied https connect_url if present,
  // else POST /api/connect/v1/connectors/<id>/request to this business's own agent.
  const actionHtml = url
    ? `<a class="btn btn--primary" href="${esc(url)}" target="_blank" rel="noopener noreferrer" data-cc-connect="${esc(id)}" data-cc-mode="url">Connect</a>`
    : `<button type="button" class="btn btn--primary" data-cc-connect="${esc(id)}" data-cc-request="${esc(id)}" data-cc-mode="request">Connect</button>`;
  return wrap(`${head}<span class="chip chip--warn">Not Connected</span></div>
    <div class="cc__unlocks">${esc(c.unlocks)}</div>
    <div class="cc__actions">${actionHtml}<span class="cc__msg" role="status"></span></div>`, 'not_connected');
}

/** Resolve one connector's state from api.connectorStates(). When /connect/v1/connectors is not deployed yet
    (HTTP 404) and the view's own backend confirmed the integration is not connected, pass fallbackUnconnected=true
    to render the actionable Not Connected card; real server errors still render "Can't show this right now". */
export function resolveConnectorState(res, id, fallbackUnconnected = false) {
  if (res && res.ok) return res.byId[id] || { error: 'the server did not list it' };
  if (fallbackUnconnected && res && res.status === 404) return { id, connected: false };
  return { ok: false, status: res && res.status, error: (res && res.error) || 'no answer' };
}

/** The linked channels are a read of their own (soc.integrations): when it lists one that is connected, the card above
    the list must not say "Not Connected"; when it did not come, nobody knows. */
export function withChannels(state, res) {
  if (!state || state.connected !== false) return state;
  if (failed(res)) return { ok: false, status: res.status, error: res.error };
  const n = (res && res.ok && Array.isArray(res.data?.accounts) ? res.data.accounts : []).filter(a => a && a.connected).length;
  return n ? { ...state, connected: true, stats: [{ label: n === 1 ? 'channel linked' : 'channels linked', value: n }] } : state;
}

/** Cards for the given ids from one server answer (res = api.connectorStates() result). When that one answer did not
    come it is said once, not on every card. */
export const connectorCards = (ids, res, fallbackUnconnected = false, channels = null) =>
  ids.length > 1 && failed(res) ? `<div class="card" data-state="unknown">${couldNotLoad('your connected apps', { icon: 'hub', from: res })}</div>`
    : ids.map(id => {
      const state = resolveConnectorState(res, id, fallbackUnconnected);
      return connectorCard(id, id === 'social' ? withChannels(state, channels) : state);
    }).join('');

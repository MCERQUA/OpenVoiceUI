/* ==========================================================================
   SOCIAL MEDIA — Top-level section (Wave-1 PR3).
   Backed STRICTLY by Clerk-authenticated same-origin /api/biz/v1/packs and
   /api/biz/v1/soc/* per caller tenant.
   - ZERO calls to :6350 /social-api/api/social/*
   - ZERO unauthenticated feeds or public _data/*.json
   - ZERO fixture fallbacks in live mode
   - Strict pack:social gating: when pack:social is OFF (disabled or absent),
     renders an honest "not enabled" state and makes ZERO /api/biz/v1/soc/*
     requests.
   ========================================================================== */

import { pageHead, tiles, block, table, rows, pill, note, empty, esc, icon, safeGauge, safeDonut, safeSpark, safeHbar, notConnectedChart, failed, couldNotLoad, partFailed } from '../ui.js';
import { connectorCard, resolveConnectorState, withChannels } from '../connector-card.js';
import { rememberPosts, wirePostPopup, wordsFor } from '../post-popup.js';
import { rememberAccounts, wireAccountPopup, POSTIES_LINE } from '../account-popup.js';

import { NAV } from '../nav.js';

function subTabBar(activeId) {
  const pages = NAV.find(s => s.id === 'social').pages;
  return `<nav class="social-tabs" aria-label="Social Media sections">${
    pages.map(({ id, label }) => {
      const active = (id || 'overview') === activeId;
      return `<a class="social-tabs__link${active ? ' is-active' : ''}" href="#/social${id ? '/' + id : ''}"${active ? ' aria-current="page"' : ''}>${esc(label)}</a>`;
    }).join('')
  }</nav>`;
}

function stagePill(state, label) {
  const s = String(state || '').toLowerCase();
  const kind = s === 'published' || s === 'approved' ? 'ok'
    : s === 'awaiting_approval' || s === 'changes_requested' ? 'warn'
    : s === 'failed' || s === 'expired' || s === 'rejected' ? 'bad'
    : s === 'scheduled' || s === 'in_postiz' ? 'info'
    : 'neutral';
  return pill(label || state || 'Draft', kind);
}

/** Strict pack:social gate. Checks /api/biz/v1/packs FIRST before any /soc/* read.
    Returns { enabled: boolean, html: string | null }. When enabled is false, caller
    MUST return html immediately and make ZERO /api/biz/v1/soc/* calls. */
async function checkSocialPack(api, { title, sub }) {
  if (!api.isLive) {
    return {
      enabled: false,
      html: `
        ${pageHead({ eyebrow: 'Social Media', title, sub })}
        <div class="social-pack-off" data-social-pack="off" role="status">
          ${block({
            body: empty({
              icon: 'share',
              title: 'Social Media is not enabled in demo preview',
              note: 'Social Media is not enabled here. On a live business hub, your posts, accounts, calendar and approvals appear after you sign in.'
            })
          })}
        </div>`
    };
  }

  const packsRes = await api.get('biz.packs');
  const socialEnabled = packsRes?.ok === true && packsRes.data?.social_enabled === true;
  if (!socialEnabled) {
    if (failed(packsRes)) {
      return { enabled: false, html: `${pageHead({ eyebrow: 'Social Media', title, sub })}
        ${block({ body: couldNotLoad('your social media', { icon: 'share', from: packsRes }) })}` };
    }
    return {
      enabled: false,
      html: `
        ${pageHead({ eyebrow: 'Social Media', title, sub })}
        <div class="social-pack-off" data-social-pack="off" role="status">
          ${block({
            body: empty({
              icon: 'block',
              title: 'Social Media is not enabled',
              note: 'Ask your agent when you want it switched on.'
            })
          })}
        </div>`
    };
  }
  return { enabled: true, html: null };
}

/** Said BEFORE an Approve button is tapped: with no connected account, approving cannot publish anything.
    res = api.get('soc.integrations'). '' only when an account is known to be connected. */
export function publishWarning(res) {
  if (failed(res)) return `${partFailed('whether a social account is connected', res)}<p class="muted" data-publish-unknown>An approved post only goes out when one is.</p>`;
  const d = res && res.ok ? res.data : null;
  if (d && d.connected && (d.accounts || []).some(a => a.connected)) return '';
  return `<div class="note note--warn" data-publish-blocked>${icon('warning')}<span><strong>Nothing can be published yet.</strong> No social account is connected, so approving a post does not send it anywhere. <a href="#/social/accounts">Connect an account</a></span></div>`;
}

/* ============================== OVERVIEW ============================== */
export async function overview({ api }) {
  const gate = await checkSocialPack(api, {
    title: 'Social Media',
    sub: 'Connected accounts, scheduled posts, and drafts waiting for your approval.'
  });
  if (!gate.enabled) return gate.html;

  const [postsRes, acctRes, settingsRes] = await Promise.all([
    api.get('soc.posts'),
    api.get('soc.integrations'),
    api.get('soc.settings')
  ]);

  const postsOk = Boolean(postsRes.ok && postsRes.data);
  const pd = postsOk ? postsRes.data : null;
  const c = pd ? pd.counts : null;

  const acctOk = Boolean(acctRes.ok && acctRes.data);
  const ad = acctOk ? acctRes.data : null;
  const connectedCount = ad && ad.connected ? ad.accounts.filter(a => a.connected).length : null;

  /* Per-business server setting (soc.settings.overview_simple, default off): a simple Overview drops the dials,
     the line of posting days and the ring by stage. Off = the full page. */
  const simple = settingsRes.ok && settingsRes.data?.overview_simple === true;

  const pausedBanner = failed(settingsRes) ? partFailed('whether publishing is paused', settingsRes)
    : settingsRes.ok && settingsRes.data?.paused
    ? note('Social publishing is currently paused in your settings. Approved posts are held until you unpause.', 'warn')
    : '';

  const accountStatusLine = failed(acctRes) ? partFailed('your connected accounts', acctRes)
    : acctOk && ad.connected && connectedCount > 0
    ? note(`${connectedCount} social account${connectedCount === 1 ? '' : 's'} linked (${ad.accounts.filter(a => a.connected).map(a => a.name || a.platform).slice(0, 3).join(', ')}).`)
    : note('No social accounts linked yet — posts and images created for your business still appear below.');

  const kpiTiles = tiles([
    postsOk
      ? api.metric({
          value: c.needs_me, display: String(c.needs_me),
          state: c.needs_me > 0 ? 'warn' : 'ok',
          icon: 'rate_review', label: 'Waiting for approval',
          link: { href: '#/social/approvals', label: 'Review' }
        })
      : api.unknownMetric('Waiting for approval', postsRes, { icon: 'rate_review' }),
    postsOk
      ? api.metric({
          value: c.scheduled, display: String(c.scheduled),
          state: 'ok', icon: 'schedule_send', label: 'Scheduled in queue',
          link: { href: '#/social/calendar', label: 'Queue' }
        })
      : api.unknownMetric('Scheduled in queue', postsRes, { icon: 'schedule_send' }),
    postsOk
      ? api.metric({
          value: c.published, display: String(c.published),
          state: 'ok', icon: 'send', label: 'Published posts'
        })
      : api.unknownMetric('Published posts', postsRes, { icon: 'send' }),
    acctOk && ad.connected
      ? api.metric({
          value: connectedCount, display: String(connectedCount),
          state: connectedCount > 0 ? 'ok' : 'warn',
          icon: 'hub', label: 'Connected accounts',
          link: { href: '#/social/accounts', label: 'Accounts' }
        })
      : api.unknownMetric('Connected accounts', failed(acctRes) || { note: 'No social accounts linked yet' }, { icon: 'hub', link: { href: '#/social/accounts', label: 'Accounts' } })
  ]);

  const approvalGauge = safeGauge({
    from: postsRes, what: 'your approval score',
    connected: postsOk && pd.approval_rate_pct !== null,
    label: 'Posts approved',
    value: pd ? pd.approval_rate_pct : null,
    display: pd && pd.approval_rate_pct !== null ? `${pd.approval_rate_pct}%` : null,
    max: 100,
    stopLine: 70,
    stopDisplay: '70%',
    direction: 'above',
    note: postsOk ? 'Share of active posts approved, scheduled, or published' : 'No social posts recorded yet'
  });

  const scheduleGauge = safeGauge({
    from: postsRes, what: 'your posts with a date',
    connected: postsOk && pd.scheduled_share_pct !== null,
    label: 'Posts with a date',
    value: pd ? pd.scheduled_share_pct : null,
    display: pd && pd.scheduled_share_pct !== null ? `${pd.scheduled_share_pct}%` : null,
    max: 100,
    stopLine: 50,
    stopDisplay: '50%',
    direction: 'above',
    note: postsOk ? 'Share of posts scheduled or published' : 'No scheduled posts yet'
  });

  const stageParts = postsOk ? [
    { label: 'Needs approval', value: c.needs_me },
    { label: 'Approved', value: c.approved },
    { label: 'Scheduled', value: c.scheduled },
    { label: 'Published', value: c.published },
    { label: 'Drafts', value: c.drafts }
  ].filter(p => p.value > 0) : [];
  // the ring says how many posts there are: the ones in no stage above (changes asked, turned down, a problem) count too
  const others = postsOk ? c.all - stageParts.reduce((n, p) => n + p.value, 0) : 0;
  if (others > 0 && stageParts.length) stageParts.push({ label: 'Other', value: others });

  const stageDonut = safeDonut({
    from: postsRes, what: 'your post stages',
    connected: postsOk && stageParts.length > 0,
    label: 'Posts by stage',
    parts: stageParts,
    centerValue: postsOk ? String(c.all) : '',
    centerLabel: 'posts',
    note: postsOk ? 'No social posts on file yet' : 'No social posts recorded yet'
  });

  const platformBars = safeHbar({
    from: postsRes, what: 'your posts by platform',
    connected: postsOk && pd.platforms.length > 0,
    label: 'Posts by platform',
    rows: postsOk ? pd.platforms.map(p => ({ label: p.platform, value: p.count, display: String(p.count) })) : [],
    note: postsOk ? 'No platform posts recorded yet' : 'No platform posts recorded yet'
  });

  const cadenceSpark = safeSpark({
    from: postsRes,
    connected: postsOk && pd.series.length >= 2,
    values: postsOk ? pd.series.map(s => s.count) : [],
    label: 'How often you post',
    note: 'Not enough dated posts yet'
  });

  if (postsOk) { rememberPosts(pd.posts); wirePostPopup(); }
  const recentPostsBlock = !postsOk
    ? block({
        title: 'Recent social activity', icon: 'dynamic_feed',
        body: notConnectedChart({ from: postsRes, what: 'your recent posts', label: 'Social posts', note: 'No social posts recorded yet', icon: 'share' })
      })
    : block({
        title: 'Recent social activity', icon: 'dynamic_feed', flush: true,
        action: { label: 'Approvals', href: '#/social/approvals' },
        body: pd.posts.length
          ? rows(pd.posts.slice(0, 6).map(p => {
              const img = (p.media || []).find(m => m.kind === 'image');
              const first = (p.platforms_raw && p.platforms_raw[0]) || 'facebook';
              const words = wordsFor(p, first).text.replace(/\s+/g, ' ').trim();
              return {
                icon: 'article',
                thumb: img ? img.src : undefined,
                title: p.title,
                meta: `${p.platforms_display} · ${p.when_label}`,
                preview: words.length > 160 ? `${words.slice(0, 159).trim()}\u2026` : words,
                open: p.id,
                side: stagePill(p.state, p.stage_label)
              };
            }))
          : empty({ icon: 'inbox', title: 'No social posts yet', note: 'Posts created for your business will appear here.' })
      });

  return `
    ${pageHead({
      eyebrow: 'Social Media',
      title: 'Social Media',
      sub: 'Connected accounts, scheduled posts, and drafts waiting for your approval.',
      actions: [
        { label: 'Approvals', kind: 'primary', icon: 'rate_review', href: '#/social/approvals' },
        { label: 'Post queue', icon: 'calendar_month', href: '#/social/calendar' }
      ]
    })}
    ${subTabBar('overview')}
    ${pausedBanner}
    ${accountStatusLine}
    ${kpiTiles}
    ${simple ? '' : `<div class="social-gauges-grid">
      <div class="card social-gauge-card">${approvalGauge}</div>
      <div class="card social-gauge-card">${scheduleGauge}</div>
      <div class="card social-gauge-card">
        <div class="social-cadence__title">How often you post</div>
        <div class="social-cadence__spark">${cadenceSpark}</div>
        <div class="social-cadence__note">${failed(postsRes) ? 'Can’t show this right now.' : postsOk && pd.series.length >= 2 ? `Posts on ${pd.series.length} days` : 'Needs at least 2 dated posts'}</div>
      </div>
    </div>`}
    <div class="social-charts-grid">
      ${simple ? '' : block({ title: 'Posts by stage', icon: 'donut_large', body: stageDonut })}
      ${block({ title: 'Posts by platform', icon: 'bar_chart', body: platformBars })}
    </div>
    ${recentPostsBlock}`;
}

/* ============================== ACCOUNTS ============================== */
export async function accounts({ api }) {
  const gate = await checkSocialPack(api, {
    title: 'Social accounts',
    sub: 'Channels connected for this business through your signed-in workspace.'
  });
  if (!gate.enabled) return gate.html;

  const [res, connRes] = await Promise.all([
    api.get('soc.integrations'),
    api && api.isLive && typeof api.connectorStates === 'function'
      ? api.connectorStates()
      : Promise.resolve({ ok: true, byId: { social: { id: 'social', connected: false } } })
  ]);
  const ok = Boolean(res.ok && res.data);
  const d = ok ? res.data : null;
  const hasLinked = Boolean(ok && d.connected && d.accounts.length);
  const cardHtml = connectorCard('social', withChannels(resolveConnectorState(connRes, 'social', false), res));

  const connState = connRes && connRes.ok && connRes.byId ? connRes.byId.social : null;
  if (hasLinked) { rememberAccounts(d.accounts, connState && connState.connect_url); wireAccountPopup(); }
  /* Each row is a button: tap it for the channel's details and the way to Posties (data-acct-open). */
  const acctRow = r => `<tr class="acct-row" data-acct-open="${esc(r.id)}" role="button" tabindex="0" aria-label="${esc('Details for ' + r.name)}">
      <td class="cell-strong tc-who">${esc(r.name)}</td><td class="tc-what">${esc(r.platform)}</td><td class="cell-mute tc-line">${esc(r.handle)}</td>
      <td class="tc-state tc-top">${pill(r.connected ? 'Connected' : r.status, r.connected ? 'ok' : 'warn')}</td><td class="cell-mute tc-meta" data-label="Last sync">${esc(r.synced_label)}</td></tr>`;
  const channelsBlock = hasLinked
    ? block({
        title: 'Connected channels', icon: 'hub', flush: true,
        body: `<div class="tablewrap"><table class="acct-table cards">
          <thead><tr><th>Account</th><th>Platform</th><th>Handle</th><th>Status</th><th>Last sync</th></tr></thead>
          <tbody>${d.accounts.map(acctRow).join('')}</tbody></table></div>
          <p class="acct-hint">Tap an account for its details. ${esc(POSTIES_LINE)}</p>`
      })
    : '';

  return `
    ${pageHead({
      eyebrow: 'Social Media',
      title: 'Social accounts',
      sub: 'Channels connected for this business through your signed-in workspace.'
    })}
    ${subTabBar('accounts')}
    ${cardHtml}
    ${failed(res) ? block({ title: 'Connected channels', icon: 'hub', body: couldNotLoad('your connected channels', { icon: 'hub', from: res }) }) : channelsBlock}`;
}

/* ============================== CALENDAR & QUEUE ============================== */
/* The posting calendar, the composer ("New post") and the approval feed are ONE shared component,
   /jb/v1/social-approvals.js, served by OpenVoiceUI. These two views do not draw it: each leaves a mount point
   and app.js (jb-mount.js) mounts the component into it. It is the same module, on the same /api/biz/v1/soc
   records, as the "Post Feed" page on the business's desktop, so a post approved or planned in one shows in the
   other. The component makes its own /soc/ reads, so the pack:social gate below still runs first and an OFF
   pack makes none. */
function socMount(mode, loading) {
  return `
    <div class="social-feed" data-jb-soc data-variant="hub" data-mode="${mode}">
      ${block({ body: empty({ icon: 'hourglass_top', title: loading }) })}
    </div>`;
}

export async function calendar({ api }) {
  const head = {
    title: 'Post queue',
    sub: 'Plan a post, pick its day, and see what is going out. Nothing publishes until an owner approves it.'
  };
  const gate = await checkSocialPack(api, head);
  if (!gate.enabled) return gate.html;
  const warning = publishWarning(await api.get('soc.integrations'));

  return `
    ${pageHead({ eyebrow: 'Social Media', title: head.title, sub: head.sub })}
    ${subTabBar('calendar')}
    ${warning}
    ${socMount('calendar', 'Loading your calendar')}`;
}

/* ============================== APPROVALS ============================== */
export async function approvals({ api }) {
  const head = {
    title: 'Approvals',
    sub: 'See each post as it will go out. Approve it, or say what to change. Nothing publishes until an owner approves the current version.'
  };
  const gate = await checkSocialPack(api, head);
  if (!gate.enabled) return gate.html;
  const warning = publishWarning(await api.get('soc.integrations'));

  return `
    ${pageHead({ eyebrow: 'Social Media', title: head.title, sub: head.sub })}
    ${subTabBar('approvals')}
    ${warning}
    ${socMount('feed', 'Loading your posts')}`;
}

export async function repeating({ api }) {
  const head = {
    title: 'Repeating posts',
    sub: 'Review each series, change its schedule or pause it. Edited posts need approval again.'
  };
  const gate = await checkSocialPack(api, head);
  if (!gate.enabled) return gate.html;
  return `
    ${pageHead({ eyebrow: 'Social Media', ...head })}
    ${subTabBar('repeating')}
    <div class="social-feed" data-jb-repeating data-variant="hub" data-mode="repeating">
      <div role="status">${block({ body: empty({ icon: 'hourglass_top', title: 'Loading repeating posts' }) })}</div>
    </div>
    <p class="social-repeat-start">To start a series, open a post in <a href="#/social/approvals">Approvals</a> and choose “Repeat this post”.</p>`;
}

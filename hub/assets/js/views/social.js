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

import {
  pageHead, tiles, block, table, rows, pill, note, empty, esc, icon,
  safeGauge, safeDonut, safeSpark, safeHbar, notConnectedChart
} from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';

const SUB_TABS = [
  { id: 'overview',  label: 'Overview',         href: '#/social' },
  { id: 'accounts',  label: 'Accounts',         href: '#/social/accounts' },
  { id: 'calendar',  label: 'Calendar & Queue', href: '#/social/calendar' },
  { id: 'approvals', label: 'Approvals',        href: '#/social/approvals' }
];

function subTabBar(activeId) {
  return `<nav class="social-tabs" aria-label="Social Media sections">${
    SUB_TABS.map(t => `<a class="social-tabs__link${t.id === activeId ? ' is-active' : ''}" href="${t.href}">${esc(t.label)}</a>`).join('')
  }</nav>`;
}

function stagePill(state, label) {
  const s = String(state || '').toLowerCase();
  const kind = s === 'published' || s === 'approved' ? 'ok'
    : s === 'awaiting_approval' || s === 'changes_requested' ? 'warn'
    : s === 'failed' || s === 'expired' || s === 'rejected' ? 'bad'
    : s === 'scheduled' || s === 'in_postiz' ? 'blue'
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
              note: 'Social Media is not enabled here. On a live business hub with pack:social enabled, posts, accounts, calendar and approvals load via your signed-in session.'
            })
          })}
        </div>`
    };
  }

  const packsRes = await api.get('biz.packs');
  const socialEnabled = Boolean(packsRes.ok && packsRes.data && packsRes.data.social_enabled === true);
  if (!socialEnabled) {
    const reason = !packsRes.ok && packsRes.status && packsRes.status !== 404
      ? `Social Media is not enabled for this business right now (${packsRes.error || 'pack check unavailable'}).`
      : 'Social Media (pack:social) is not enabled for this business yet. Ask your team when you are ready to turn it on.';
    return {
      enabled: false,
      html: `
        ${pageHead({ eyebrow: 'Social Media', title, sub })}
        <div class="social-pack-off" data-social-pack="off" role="status">
          ${block({
            body: empty({
              icon: 'block',
              title: 'Social Media is not enabled',
              note: reason
            })
          })}
        </div>`
    };
  }
  return { enabled: true, html: null };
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

  const pausedBanner = settingsRes.ok && settingsRes.data?.paused
    ? note('Social publishing is currently paused in your settings. Approved posts are held until you unpause.', 'warn')
    : '';

  const accountStatusLine = acctOk && ad.connected && connectedCount > 0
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
      : api.unknownMetric('Connected accounts', { note: 'No social accounts linked yet' }, { icon: 'hub', link: { href: '#/social/accounts', label: 'Accounts' } })
  ]);

  const approvalGauge = safeGauge({
    connected: postsOk && pd.approval_rate_pct !== null,
    label: 'Approval readiness',
    value: pd ? pd.approval_rate_pct : null,
    display: pd && pd.approval_rate_pct !== null ? `${pd.approval_rate_pct}%` : null,
    max: 100,
    stopLine: 70,
    stopDisplay: '70%',
    direction: 'above',
    note: postsOk ? 'Share of active posts approved, scheduled, or published' : 'No social posts recorded yet'
  });

  const scheduleGauge = safeGauge({
    connected: postsOk && pd.scheduled_share_pct !== null,
    label: 'Schedule coverage',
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

  const stageDonut = safeDonut({
    connected: postsOk && stageParts.length > 0,
    label: 'Posts by stage',
    parts: stageParts,
    centerValue: postsOk ? String(c.all) : '',
    centerLabel: 'posts',
    note: postsOk ? 'No social posts on file yet' : 'No social posts recorded yet'
  });

  const platformBars = safeHbar({
    connected: postsOk && pd.platforms.length > 0,
    label: 'Posts by platform',
    rows: postsOk ? pd.platforms.map(p => ({ label: p.platform, value: p.count, display: String(p.count) })) : [],
    note: postsOk ? 'No platform posts recorded yet' : 'No platform posts recorded yet'
  });

  const cadenceSpark = safeSpark({
    connected: postsOk && pd.series.length >= 2,
    values: postsOk ? pd.series.map(s => s.count) : [],
    label: 'Publishing cadence',
    note: 'Not enough dated posts yet'
  });

  const recentPostsBlock = !postsOk
    ? block({
        title: 'Recent social activity', icon: 'dynamic_feed',
        body: notConnectedChart({ label: 'Social posts', note: 'No social posts recorded yet', icon: 'share' })
      })
    : block({
        title: 'Recent social activity', icon: 'dynamic_feed', flush: true,
        action: { label: 'Approvals', href: '#/social/approvals' },
        body: pd.posts.length
          ? rows(pd.posts.slice(0, 6).map(p => ({
              icon: 'article',
              title: p.title,
              meta: `${p.platforms_display} · ${p.when_label}`,
              side: stagePill(p.state, p.stage_label)
            })))
          : empty({ icon: 'inbox', title: 'No social posts yet', note: 'Posts created for your business will appear here.' })
      });

  return `
    ${pageHead({
      eyebrow: 'Social Media',
      title: 'Social Media',
      sub: 'Connected accounts, scheduled posts, and drafts waiting for your approval.',
      actions: [
        { label: 'Approvals', kind: 'primary', icon: 'rate_review', href: '#/social/approvals' },
        { label: 'Calendar & Queue', icon: 'calendar_month', href: '#/social/calendar' }
      ]
    })}
    ${subTabBar('overview')}
    ${pausedBanner}
    ${accountStatusLine}
    ${kpiTiles}
    <div class="social-gauges-grid">
      <div class="card social-gauge-card">${approvalGauge}</div>
      <div class="card social-gauge-card">${scheduleGauge}</div>
      <div class="card social-gauge-card">
        <div class="social-cadence__title">Publishing cadence</div>
        <div class="social-cadence__spark">${cadenceSpark}</div>
        <div class="social-cadence__note">${postsOk && pd.series.length >= 2 ? `${pd.series.length} active days in feed` : 'Needs at least 2 dated posts'}</div>
      </div>
    </div>
    <div class="social-charts-grid">
      ${block({ title: 'Pipeline breakdown', icon: 'donut_large', body: stageDonut })}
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
  const cardHtml = connectorCard('social', resolveConnectorState(connRes, 'social', false));

  const channelsBlock = hasLinked
    ? block({
        title: 'Connected channels', icon: 'hub', flush: true,
        body: table({
          cols: [
            { label: 'Account', key: 'name', strong: true },
            { label: 'Platform', key: 'platform' },
            { label: 'Handle', key: 'handle', mute: true },
            { label: 'Status', html: true, get: r => pill(r.connected ? 'Connected' : r.status, r.connected ? 'ok' : 'warn') },
            { label: 'Last sync', key: 'synced_label', mute: true }
          ],
          rows: d.accounts
        })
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
    ${channelsBlock}`;
}

/* ============================== CALENDAR & QUEUE ============================== */
export async function calendar({ api }) {
  const gate = await checkSocialPack(api, {
    title: 'Calendar & Queue',
    sub: 'Upcoming scheduled posts and publishing queue for your channels.'
  });
  if (!gate.enabled) return gate.html;

  const [calRes, postsRes] = await Promise.all([
    api.get('soc.calendar'),
    api.get('soc.posts')
  ]);

  const calOk = Boolean(calRes.ok && calRes.data);
  const postsOk = Boolean(postsRes.ok && postsRes.data);
  const calItems = calOk ? calRes.data.items : [];
  const fallbackQueued = (!calItems.length && postsOk)
    ? postsRes.data.posts.filter(p => p.is_scheduled || p.is_approved)
    : [];
  const queueRows = calItems.length ? calItems : fallbackQueued;

  const queueBody = (!calOk && !postsOk)
    ? notConnectedChart({ label: 'Scheduled queue', note: 'No scheduled posts yet', icon: 'calendar_month' })
    : queueRows.length
      ? table({
          cols: [
            { label: 'Post', key: 'title', strong: true },
            { label: 'Platforms', key: 'platforms_display' },
            { label: 'Scheduled', key: 'when_label', mute: true },
            { label: 'Stage', html: true, get: r => stagePill(r.state, r.stage_label) }
          ],
          rows: queueRows
        })
      : notConnectedChart({ label: 'Scheduled queue', note: 'No posts are scheduled in your queue yet', icon: 'calendar_month' });

  return `
    ${pageHead({
      eyebrow: 'Social Media',
      title: 'Calendar & Queue',
      sub: 'Upcoming scheduled posts and publishing queue for your channels.'
    })}
    ${subTabBar('calendar')}
    ${calOk && !calRes.data.postiz_connected ? note('Scheduled items below come from your business approval queue; external publisher sync can be linked in Social › Accounts.') : ''}
    ${block({ title: 'Scheduled posts', icon: 'calendar_month', flush: queueRows.length > 0, body: queueBody })}`;
}

/* ============================== APPROVALS ============================== */
export async function approvals({ api }) {
  const gate = await checkSocialPack(api, {
    title: 'Approvals',
    sub: 'Nothing publishes until an owner approves the current version.'
  });
  if (!gate.enabled) return gate.html;

  const res = await api.get('soc.posts');
  const ok = Boolean(res.ok && res.data);
  const d = ok ? res.data : null;

  if (!ok) {
    return `
      ${pageHead({
        eyebrow: 'Social Media',
        title: 'Approvals',
        sub: 'Nothing publishes until an owner approves the current version.'
      })}
      ${subTabBar('approvals')}
      ${block({
        body: notConnectedChart({ label: 'Approval queue', note: 'No posts waiting for approval yet', icon: 'rate_review' })
      })}`;
  }

  const pending = d.posts.filter(p => p.needs_approval || p.state === 'changes_requested');
  const queueHtml = pending.length
    ? pending.map(p => `
        <article class="card social-card" data-social-post-id="${esc(p.id)}">
          <div class="social-card__head">
            <div class="social-card__title">${esc(p.title)}</div>
            <div class="social-card__badges">
              ${stagePill(p.state, p.stage_label)}
              <span class="pill pill--neutral">v${esc(String(p.version))}</span>
            </div>
          </div>
          ${p.caption ? `<p class="social-card__caption">${esc(p.caption)}</p>` : ''}
          <div class="social-card__meta">
            <span>${p.platforms.map(pl => `<span class="social-platform-chip">${esc(pl)}</span>`).join('') || '<span class="muted">No platform selected</span>'}</span>
            <span class="muted">${esc(p.when_label)}</span>
          </div>
        </article>`).join('')
    : block({
        body: empty({
          icon: 'done_all',
          title: 'You are all caught up',
          note: 'No posts are waiting for approval right now.'
        })
      });

  return `
    ${pageHead({
      eyebrow: 'Social Media',
      title: 'Approvals',
      sub: 'Nothing publishes until an owner approves the current version.'
    })}
    ${subTabBar('approvals')}
    ${tiles([
      api.metric({ value: d.counts.needs_me, display: String(d.counts.needs_me), state: d.counts.needs_me > 0 ? 'warn' : 'ok', icon: 'rate_review', label: 'Needs your approval' }),
      api.metric({ value: d.counts.changes, display: String(d.counts.changes), state: d.counts.changes > 0 ? 'warn' : 'ok', icon: 'edit_note', label: 'Changes requested' }),
      api.metric({ value: d.counts.approved, display: String(d.counts.approved), state: 'ok', icon: 'verified', label: 'Approved' })
    ])}
    <div class="social-queue">${queueHtml}</div>`;
}

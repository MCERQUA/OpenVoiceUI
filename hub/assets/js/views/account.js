/* ACCOUNT — business profile, connected apps, AUTONOMY, team, billing, help.
   The autonomy screen is the most important control in the product: it is the
   setting that makes "the owner doesn't have to use this" literally true.
   Lifted from the Stitch reference's content-preferences onboarding step. */

import { pageHead, block, rows, pill, btn, table, note, empty, liveBody,
         filterbar, esc, grid, icon, tiles, themePicker } from '../ui.js';
import { getTheme } from '../theme.js';
import { connectorCards, ALL_CONNECTOR_IDS } from '../connector-card.js';
import { companyShell } from '../company.js';
import { showPhone } from '../detail-sheet.js';
import { dayText, zoneWords } from '../dates.js';

const field = (label, value, hint) => `<div style="margin-bottom:16px">
  <label style="display:block;font-size:12.5px;font-weight:650;color:var(--on-surface-variant);
    margin-bottom:6px">${esc(label)}</label>
  <input value="${esc(value)}" style="width:100%;padding:11px 14px;border-radius:var(--radius-control);
    border:1px solid var(--border-control);background:var(--surface);color:var(--ink);outline:none;font-size:14.5px">
  ${hint ? `<div style="font-size:12px;color:var(--outline);margin-top:5px">${esc(hint)}</div>` : ''}
</div>`;

export async function business() {
  return `
  ${pageHead({ eyebrow: 'Account', title: 'Your business',
    sub: 'What we know about you. Everything we write, build and publish uses this.',
    actions: [{ label: 'Save changes', kind: 'primary', icon: 'check' }] })}
  ${block({ title: 'Appearance', icon: 'contrast', body: `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap">
      <div>
        <div style="font-weight:600;color:var(--primary);font-size:14.5px">Theme</div>
        <div style="font-size:13px;color:var(--outline);margin-top:2px">Follow your device setting, or lock JamDash to Light or Dark mode.</div>
      </div>
      ${themePicker(getTheme())}
    </div>` })}
  ${block({ title: 'The basics', icon: 'storefront', body: `
    <div class="grid grid--2">
      <div>${field('Business name', 'Demo Insulation Co.')}
        ${field('Website', 'https://demoinsulation.com')}
        ${field('Phone', '(555) 123-4567')}</div>
      <div>${field('Email', 'hello@demoinsulation.com')}
        ${field('Industry', 'Insulation & building envelope')}
        ${field('Service area', 'Greater Phoenix, 120km radius',
          'Where you take jobs — this drives every local ranking decision we make.')}</div>
    </div>` })}
  ${block({ title: 'What you sell', icon: 'sell', flush: true, body: rows([
    { icon: 'star', title: 'Spray foam insulation', meta: 'Main offering · has its own page', side: pill('Primary', 'info') },
    { icon: 'check', title: 'Attic top-ups', meta: 'Has its own page', side: pill('Live', 'ok') },
    { icon: 'check', title: 'Crawl space encapsulation', meta: 'Page being built', side: pill('Building', 'warn') },
    { icon: 'add', title: 'Add a service', meta: 'Tell us and we build the page for it', side: btn({ label: 'Add', small: true, create: 'service' }) }
  ]) })}
  ${block({ title: 'Who you want', icon: 'groups', body: `
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px">
      ${['Homeowners', 'Property managers', 'Builders', 'Commercial'].map(t => pill(t, 'info')).join('')}
    </div>
    <div style="font-size:12.5px;font-weight:650;color:var(--on-surface-variant);margin-bottom:8px">
      What you want more of</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      ${['More leads', 'More phone calls', 'Quote requests', 'Local visibility'].map(t => pill(t, 'ok')).join('')}
    </div>` })}`;
}

/* The one "Your business" page: the facts an owner can edit (company.js), then what else is on file. */
export async function company({ api } = {}) {
  const head = pageHead({ eyebrow: 'Account', title: 'Your business',
    sub: 'The facts every quote and takeoff starts from. Add as much as you like; you can change it any time.' });
  return `${head}
  ${companyShell()}
  ${api ? onFile(await api.get('business.profile')) : ''}
  ${block({ title: 'Appearance', icon: 'contrast', body: `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap">
      <div style="font-size:13.5px;color:var(--on-surface-variant)">Light, dark, or the same as your phone.</div>
      ${themePicker(getTheme())}
    </div>` })}`;
}

/* Contact details as they are on file; the agent changes these. Nothing typed on this page is repeated here
   (services, area and license are in the form above), so no copy can go out of date after a save. */
function onFile(res) {
  const contact = block({ title: 'Contact details', icon: 'storefront', flush: true, body: liveBody(res, d => {
    const have = [['call', 'Phone', d.phone], ['mail', 'Email', d.email], ['home_pin', 'Address', d.address],
      ['language', 'Website', d.website], ['public', 'Google listing', d.gbp_url]]
      .filter(x => x[2]);
    return have.length ? rows(have.map(([ic, title, value]) => ({ icon: ic, title, meta: value, wrap: true })))
      : empty({ icon: 'storefront', title: 'No contact details yet', note: 'Ask your agent to add them.' });
  }, { what: 'your contact details' }) });
  return `${contact}${block({ flush: true, body: rows([{ icon: 'add', title: 'Add a service',
    meta: 'Tell us and we build the page for it', side: btn({ label: 'Add', small: true, create: 'service' }) }]) })}`;
}

export async function platforms({ api } = {}) {
  const head = pageHead({ eyebrow: 'Account', title: 'Connected apps',
    sub: 'Connect the accounts you want JamBot to work with.' });
  const disclaimer = note('We never publish anywhere without your approval, and you can unlink any channel at any time.');

  if (api && api.isLive) {
    const [connRes, socRes, courseRes] = await Promise.all([
      typeof api.connectorStates === 'function' ? api.connectorStates() : Promise.resolve({ ok: false, error: 'unavailable' }),
      api.get('soc.integrations').catch(() => ({ ok: false })),
      api.get('course.state').catch(() => ({ ok: false }))
    ]);

    const cardsHtml = `<div class="cc-grid">${connectorCards(ALL_CONNECTOR_IDS, connRes, false, socRes)}</div>`;

    const socData = socRes && socRes.ok && socRes.data ? socRes.data : null;
    const socChannels = socData && Array.isArray(socData.accounts) ? socData.accounts : [];
    const socialChannelsBlock = socChannels.length
      ? block({
          title: 'Linked social channels',
          icon: 'share',
          flush: true,
          action: { label: 'Open Social', href: '#/social' },
          body: rows(socChannels.map(ch => ({
            icon: 'share',
            title: ch.name || ch.platform || 'Social channel',
            meta: [ch.platform, ch.handle && ch.handle !== '—' ? ch.handle : null].filter(Boolean).join(' · ') || 'Social channel',
            side: pill(ch.connected ? 'Connected' : ch.status || 'Linked', ch.connected ? 'ok' : 'warn')
          })))
        })
      : '';

    // Real Brand Course m7 social presence evidence (already domain-guarded by adapters.js).
    const cMods = courseRes && courseRes.ok && Array.isArray(courseRes.data?.modules) ? courseRes.data.modules : [];
    const m7 = cMods.find(m => m && m.id === 'm7');
    const m7Items = m7 && Array.isArray(m7.items)
      ? m7.items.filter(it => it && (it.status === 'done' || it.proof_url))
      : [];
    const m7Block = m7Items.length
      ? block({
          title: 'Social profiles we set up',
          icon: 'verified',
          flush: true,
          body: rows(m7Items.slice(0, 10).map(it => ({
            icon: 'public',
            title: it.title || it.id,
            meta: it.proof_url || (it.status === 'done' ? 'Done' : 'Being set up'),
            side: pill(it.status === 'done' ? 'Verified' : 'In progress', it.status === 'done' ? 'ok' : 'info')
          })))
        })
      : '';

    return `${head}${disclaimer}${cardsHtml}${socialChannelsBlock}${m7Block}`;
  }

  // Fixture / demo preview only — never shown on a live tenant hub.
  // Social (Facebook & Instagram) is ON for everyone; only Google Business, Google Ads, and Google Analytics may show Not connected.
  const apps = [
    { name: 'Your website', icon: 'language', on: true, note: 'Active — forms deliver to you and your phone' },
    { name: 'Google Business Profile', icon: 'storefront', on: false, note: 'Not connected in demo preview' },
    { name: 'Facebook', icon: 'thumb_up', on: true, note: 'Active — posts, approvals and calendar are on for every workspace' },
    { name: 'Instagram', icon: 'photo_camera', on: true, note: 'Active — posts, approvals and calendar are on for every workspace' },
    { name: 'Google Ads', icon: 'ads_click', on: false, note: 'Not connected in demo preview' },
    { name: 'Google Analytics', icon: 'analytics', on: false, note: 'Not connected — visitor numbers stay blank until it is' }
  ];
  return `
  ${head}
  ${disclaimer}
  ${block({ flush: true, body: rows(apps.map(a => ({
    icon: a.icon, title: a.name, meta: a.note,
    side: a.on ? pill('Active', 'ok')
               : pill('Not connected', 'neutral')
  }))) })}`;
}

export async function autonomy() {
  const modes = [
    { id: 'all', title: 'Show me everything first',
      note: 'Nothing at all goes out until you have looked at it. Most control, most messages from us.',
      chosen: false },
    { id: 'major', title: 'Just the big things',
      note: 'We handle routine posts and updates ourselves, and check with you on campaigns, new pages and anything customer-facing.',
      chosen: true },
    { id: 'auto', title: 'Run it without me',
      note: 'We act on everything. You still see it all here, and we still stop for anything that spends your money or contacts a customer directly.',
      chosen: false }
  ];
  return `
  ${pageHead({ eyebrow: 'Account', title: 'How much we do',
    sub: 'The single most important setting here. It decides how often we interrupt you.' })}
  ${modes.map(m => `<div class="card block lift" style="padding:20px;display:flex;gap:16px;align-items:flex-start;
      ${m.chosen ? 'border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-ring)' : ''}">
    <div class="row__icon" style="background:${m.chosen ? 'var(--accent-deep)' : 'var(--surface-container)'};
      color:${m.chosen ? 'var(--on-accent)' : 'var(--outline)'}">${icon(m.chosen ? 'radio_button_checked' : 'radio_button_unchecked')}</div>
    <div style="flex:1">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px">
        <h3 style="font-size:16.5px">${esc(m.title)}</h3>${m.chosen ? pill('Your setting', 'info') : ''}</div>
      <p style="margin:0;font-size:14.5px;color:var(--on-surface-variant);max-width:74ch">${esc(m.note)}</p>
    </div></div>`).join('')}
  ${note('Whatever you pick, three things always wait for you: spending money, signing anything, and messaging a customer directly.')}
  ${block({ title: 'How we reach you', icon: 'notifications', flush: true, body: rows([
    { icon: 'sms', title: 'Text message', meta: 'For anything that needs you today', side: pill('On', 'ok') },
    { icon: 'mail', title: 'Email', meta: 'Weekly summary and monthly report', side: pill('On', 'ok') },
    { icon: 'dashboard', title: 'Here', meta: 'Everything, always, nothing expires', side: pill('Always', 'info') }
  ]) })}`;
}

export async function team({ api } = {}) {
  const live = api?.MODE === 'live' || api?.isLive;
  if (live) {
    const res = await api.get('team.roster');
    return `
    ${pageHead({ eyebrow: 'Account', title: 'Team',
      sub: 'Everyone on your team.' })}
    ${block({ flush: true, body: liveBody(res, d => d.roster.length
      ? table({
          cols: [
            { label: 'Person', key: 'name', strong: true },
            { label: 'Role', key: 'role' },
            { label: 'Phone', mute: true, get: r => showPhone(r.phone) },
            { label: 'Status', html: true, get: r => pill(r.status, r.status === 'Active' ? 'ok' : 'neutral') }
          ],
          rows: d.roster
        })
      : empty({ icon: 'groups', title: 'No team members added yet', note: 'People added to your team appear here automatically.' }),
      { what: 'your team', icon: 'groups' }) })}`;
  }
  return `
  ${pageHead({ eyebrow: 'Account', title: 'Team',
    sub: 'Give your staff their own login. Everyone sees what they need and nothing they should not.',
    actions: [{ label: 'Invite someone', kind: 'primary', icon: 'person_add' }] })}
  ${note('Roles are not switched on yet — right now every login sees everything. Ask us before adding staff.', 'warn')}
  ${block({ flush: true, body: table({
    cols: [
      { label: 'Person', key: 'name', strong: true },
      { label: 'Email', key: 'email', mute: true },
      { label: 'Role', html: true, get: r => pill(r.role, r.role === 'Owner' ? 'info' : 'neutral') },
      { label: 'Last seen', key: 'seen', mute: true }
    ],
    rows: [
      { name: 'Alex Demo', email: 'alex@demoinsulation.com', role: 'Owner', seen: 'Now' },
      { name: 'Sam Office', email: 'sam@demoinsulation.com', role: 'Staff', seen: '2 days ago' }
    ]
  }) })}`;
}

export async function schedule({ api }) {
  const head = pageHead({ eyebrow: 'Account', title: 'Staff scheduling',
    sub: 'Who worked, on which job, and for how long.' });
  if (!api || !api.isLive) {
    return `
    ${head}
    ${tiles([
      api.unknownMetric('On shift today', { note: 'No shifts scheduled yet' }, { icon: 'badge' }),
      api.unknownMetric('Hours logged (last 7 days)', { note: 'No shifts scheduled yet' }, { icon: 'schedule' }),
      api.unknownMetric('Payroll this period', { note: 'No payroll rates configured yet' }, { icon: 'payments' })
    ])}
    ${block({ title: 'Crew time entries', icon: 'calendar_view_week', body:
      empty({ icon: 'calendar_view_week', title: 'No shifts or time entries logged yet', note: 'Staff shifts and logged hours will appear here once added for your team.' }) })}`;
  }

  const res = await api.get('account.staffSchedule');
  const d = res.ok ? res.data : null;
  const s = d ? d.summary : null;

  return `
  ${head}
  <div data-account-staff-schedule="live">
    ${tiles(d && d.has_data ? [
      api.metric({ value: s.on_today, display: String(s.on_today), state: s.on_today > 0 ? 'ok' : 'info',
        icon: 'badge', label: 'Logged today', note: dayText(d.today) }),
      api.metric({ value: s.hours_7d, display: `${s.hours_7d}h`, state: 'ok',
        icon: 'schedule', label: 'Hours logged (last 7 days)', note: `${s.hours_total}h across ${s.total_entries} entries` }),
      api.unknownMetric('Payroll this period', { note: 'No payroll rates configured yet' }, { icon: 'payments' })
    ] : [
      api.unknownMetric('Logged today', res.ok ? { note: 'No shifts logged yet' } : res, { icon: 'badge' }),
      api.unknownMetric('Hours logged (last 7 days)', res.ok ? { note: 'No time entries logged yet' } : res, { icon: 'schedule' }),
      api.unknownMetric('Payroll this period', { note: 'No payroll rates configured yet' }, { icon: 'payments' })
    ])}
    ${block({ title: 'Crew time entries', icon: 'calendar_view_week', flush: Boolean(d && d.entries.length),
      body: liveBody(res, data => data.entries.length
        ? table({
            cols: [
              { label: 'Date', key: 'when', mute: true },
              { label: 'Person', key: 'person', strong: true },
              { label: 'Job', key: 'job' },
              { label: 'Hours', num: true, get: r => r.hours !== null ? `${r.hours}h` : '—' },
              { label: 'Crew', num: true, mute: true, get: r => r.crew_count !== null ? String(r.crew_count) : '—' },
              { label: 'Notes', key: 'notes', mute: true }
            ],
            rows: data.entries
          })
        : empty({ icon: 'calendar_view_week', title: 'No shifts or time entries logged yet',
            note: 'Staff shifts and logged crew hours will appear here once recorded.' }),
        { what: 'your staff schedule', icon: 'calendar_view_week' }) })}
  </div>`;
}

export async function locations({ api } = {}) {
  const head = pageHead({ eyebrow: 'Account', title: 'Locations',
    sub: 'Your primary business address, service areas, hours, and time zone.' });
  if (api && api.isLive) {
    const res = await api.get('account.locations');
    return `${head}
    <div data-account-locations="live">
      ${block({ title: 'Primary location', icon: 'storefront', flush: Boolean(res.ok && res.data && res.data.has_data),
        body: liveBody(res, d => {
          if (!d.has_data) {
            return empty({ icon: 'storefront', title: 'No location details recorded yet',
              note: 'Your business address, service areas, ZIP codes, and hours will appear here once added to your profile.' });
          }
          const detailRows = [
            { icon: 'storefront', title: d.name || 'Primary business location',
              meta: [d.address, d.timezone ? zoneWords(d.timezone) : null, showPhone(d.phone)].filter(Boolean).join(' · ') || 'Primary business location',
              side: pill('Primary', 'ok') }
          ];
          if (d.gbp_url) {
            detailRows.push({
              icon: 'public', title: 'Google Business Profile', meta: d.gbp_url,
              side: btn({ label: 'Open', small: true, href: d.gbp_url, target: '_blank' })
            });
          }
          return rows(detailRows);
        }, { what: 'your locations', icon: 'storefront' }) })}
      ${res.ok && res.data && res.data.has_data ? grid(`
        ${block({ title: 'Service areas & ZIP codes', icon: 'map', body:
          (d => {
            const areas = d.service_area.length
              ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:${d.zips.length ? '12px' : '0'}">${d.service_area.map(a => pill(a, 'ok')).join('')}</div>`
              : '';
            const zips = d.zips.length
              ? `<div style="font-size:12px;color:var(--outline);margin-bottom:6px">ZIP / Postal codes</div><div style="display:flex;gap:6px;flex-wrap:wrap">${d.zips.map(z => pill(z, 'neutral')).join('')}</div>`
              : '';
            return (areas + zips) || empty({ icon: 'map', title: 'No service areas listed yet', note: 'Cities and ZIP codes you serve will appear here.' });
          })(res.data) })}
        ${block({ title: 'Operating hours', icon: 'schedule', flush: res.data.hours.length > 0, body:
          res.data.hours.length
            ? rows(res.data.hours.map(h => ({ icon: 'schedule', title: h.day, meta: h.value })))
            : empty({ icon: 'schedule', title: 'No hours listed yet', note: 'Business hours on file will appear here.' }) })}
      `) : ''}
    </div>`;
  }
  return `
  ${head}
  ${block({ body: empty({ icon: 'storefront', title: 'Single location active',
    note: 'Your primary business address and service area live under Account › Your business. Additional locations will appear here when added.' }) })}`;
}

export async function billing() {
  return `
  ${pageHead({ eyebrow: 'Account', title: 'Billing',
    sub: 'Your plan, invoices and payment method.' })}
  ${block({ body: empty({ icon: 'receipt_long', title: 'No billing invoices yet',
    note: 'Your plan invoices and payment history will appear here once recorded.' }) })}`;
}

export async function help() {
  return `
  ${pageHead({ eyebrow: 'Account', title: 'Help',
    sub: 'A real person, or your agent — whichever you prefer.' })}
  ${grid(`
    ${block({ title: 'Ask your agent', icon: 'auto_awesome',
      body: `<p style="margin:0 0 14px;color:var(--on-surface-variant);font-size:14.5px">
        It can answer almost anything about your account, and do most of it for you.</p>
        ${btn({ label: 'Open chat', kind: 'primary', icon: 'forum', href: '#/ask' })}` })}
    ${block({ title: 'Talk to us', icon: 'support_agent',
      body: `<p style="margin:0 0 14px;color:var(--on-surface-variant);font-size:14.5px">
        Text or call — we answer during business hours and read everything overnight.</p>
        ${btn({ label: 'Send a message', icon: 'sms', href: '#/ask' })}` })}
  `)}
  ${block({ title: 'Common questions', icon: 'help', flush: true, body: rows([
    { icon: 'help', title: 'How do I approve something?', meta: 'Anything waiting shows on Home under "Needs you"' },
    { icon: 'help', title: 'How do I ask for a new page or campaign?', meta: 'Ask › Requests, or just tell your agent' },
    { icon: 'help', title: 'Where are my videos and photos?', meta: 'Content › Media' },
    { icon: 'help', title: 'Can I change how often you contact me?', meta: 'Account › How much we do' }
  ]) })}`;
}

/* YOUR PLAN — the Brand Launch Course, in client language.
   Full 12-module parity backed by /social-api/api/course/* (state, next, confirm, artifact).
   Server-side state only: zero writes to localStorage or sessionStorage. */

import {
  pageHead, tiles, block, rows, pill, progress, stepper, table,
  note, icon, esc, grid, liveBody, empty, couldNotLoad, failed,
  safeGauge, safeDonut, safeHbar, safeLineChart, openFirst
} from '../ui.js';
import { isAllowedCourseEvidenceUrl } from '../adapters.js';
import { capped } from '../show-more.js';
import { sayWhen } from '../say.js';
import { shortDay } from '../dates.js';

const isNum = v => typeof v === 'number' && Number.isFinite(v);

function paragraphs(text) {
  const clean = String(text || '').trim();
  if (!clean) return '';
  return clean
    .split(/\n{2,}/)
    .map(p => p.trim())
    .filter(Boolean)
    .map(p => `<p class="course-para">${esc(p).replace(/\n/g, '<br>')}</p>`)
    .join('');
}

function ownerChip(owner) {
  const o = String(owner || '').toLowerCase();
  if (o === 'client') return '<span class="owner-chip owner-chip--you">YOU DO</span>';
  if (o === 'together') return '<span class="owner-chip owner-chip--together">TOGETHER</span>';
  return '<span class="owner-chip owner-chip--we">WE DO</span>';
}

function statusPill(status) {
  switch (status) {
    case 'done': return pill('Done', 'ok');
    case 'in_progress': return pill('In progress', 'info');
    case 'awaiting_verify': return pill('Checking', 'info');
    case 'awaiting_client': return pill('Waiting on you', 'warn');
    case 'not_applicable': return pill('Not needed', 'unknown');
    case 'locked': return pill('Locked', 'unknown');
    default: return pill('Up next', 'unknown');
  }
}

/* A proof value is often a machine's note (true, 33, a file name). Only words and days are shown. */
export function proofWords(value) {
  const t = String(value ?? '').trim();
  if (/^\d{4}-\d{2}-\d{2}([T ][\d:.+Z-]+)?$/.test(t)) return shortDay(t);
  if (/^\[[\s\S]*\]$/.test(t)) {
    try { return JSON.parse(t).filter(x => typeof x !== 'object').map(proofWords).filter(Boolean).join(' · '); } catch (_) { /* not a list after all */ }
  }
  return /^(true|false|yes|no|null|undefined|[\d.,%]+)$/i.test(t) || /\.(json|md|html|txt|py|csv)\b/i.test(t)
    || /^\S*_\S*$/.test(t) ? '' : t.replace(/\bthe client['’]s\b/gi, 'your').replace(/\bfor the client\b/gi, 'for you');
}

const notStarted = () => block({ body: empty({ icon: 'route', title: 'Your plan has not started yet',
  note: 'The twelve steps appear here once it does.' }) });

function proofControl(url, value, label = 'View proof', allowedDomains = null, tenantSlug = '') {
  const u = String(url || '').trim();
  if (/^https?:\/\//i.test(u)) {
    // Defense-in-depth B13 guard: never render an external URL whose host is not allowed for this tenant.
    if (allowedDomains !== null && !isAllowedCourseEvidenceUrl(u, allowedDomains, tenantSlug)) {
      return `<span class="muted">${esc(proofWords(value) || '—')}</span>`;
    }
    return `<a class="block__action" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>`;
  }
  if (u && (u.startsWith('/pages/') || u.startsWith('/uploads/') || u.startsWith('file:'))) {
    return `<span class="artifact-wrap"><button type="button" class="btn btn--ghost btn--sm" data-course-artifact="${esc(u)}">${icon('description')}View file</button></span>`;
  }
  return `<span class="muted">${esc(proofWords(value) || '—')}</span>`;
}

function itemFoot(it, isLive) {
  const proof = proofControl(it.proof_url, it.proof_value);
  const none = proof === '<span class="muted">—</span>';
  if (none && !it.confirmable) return '';
  return `<div class="course-item__foot">
          ${none ? '' : `<div class="course-item__proof">${proof}</div>`}
          ${it.confirmable ? confirmControl(it.id, isLive) : ''}
        </div>`;
}

function confirmControl(itemId, isLive) {
  if (!itemId) return '';
  return `<div class="course-confirm-wrap">
    <button type="button" class="btn btn--primary btn--sm" data-course-confirm="${esc(itemId)}"${isLive ? '' : ' data-demo-confirm="1"'}>
      ${icon('check')}I did this
    </button>
    <span class="course-confirm-status" role="status" aria-live="polite"></span>
  </div>`;
}

export async function overview({ api }) {
  const res = await api.get('course.state');
  const d = res.ok && res.data ? res.data : null;
  const connected = Boolean(res.ok && d);

  const progressPct = connected && isNum(d.progress_pct) ? d.progress_pct : null;
  const doneCount = connected && isNum(d.done) ? d.done : null;
  const totalCount = connected && isNum(d.total) ? d.total : null;
  const awaitingCount = connected && isNum(d.awaiting_client) ? d.awaiting_client : null;
  const brandScore = connected && isNum(d.brand_score) ? d.brand_score : null;
  const inFlightCount = connected && Array.isArray(d.in_flight) ? d.in_flight.length : 0;
  const remainingCount = (doneCount !== null && totalCount !== null && awaitingCount !== null)
    ? Math.max(0, totalCount - doneCount - awaitingCount - inFlightCount)
    : null;

  const donutParts = connected && totalCount && totalCount > 0 ? [
    { label: 'Completed', value: doneCount || 0 },
    { label: 'In progress', value: inFlightCount },
    { label: 'Waiting on you', value: awaitingCount || 0 },
    { label: 'Remaining', value: remainingCount || 0 }
  ].filter(p => p.value > 0) : [];

  const modBars = connected && Array.isArray(d.modules)
    ? d.modules.map(m => ({
        label: `${m.no}. ${m.short || m.title}`,
        value: isNum(m.pct) ? m.pct : null,
        display: isNum(m.pct) ? `${m.pct}%` : '—'
      }))
    : [];

  const era2 = connected && d.era2 ? d.era2 : null;
  const era2Series = era2 ? [
    { name: 'Brand score', points: era2.brand_score_series || [] },
    { name: 'Reviews', points: era2.reviews_series || [] },
    { name: 'Keywords', points: era2.keywords_series || [] }
  ] : [];
  const sprintRows = era2 && Array.isArray(era2.sprints)
    ? era2.sprints.map(s => ({
        label: s.title,
        value: isNum(s.pct) ? s.pct : null,
        display: isNum(s.pct) ? `${s.pct}%` : (s.status || '—')
      }))
    : [];

  const head = pageHead({
    eyebrow: 'Your plan',
    title: 'Getting your business found',
    sub: 'Twelve steps from "nobody can find us" to a complete online presence. We do most of it. You confirm the few things only an owner can.',
    actions: [
      { label: 'What needs me', kind: 'primary', icon: 'pan_tool_alt', href: '#/plan/your-turn' },
      { label: 'All 12 steps', icon: 'route', href: '#/plan/modules' }
    ]
  });
  if (connected && !totalCount && !modBars.length) return `${head}${notStarted()}`;     // no steps: no score of 0 either
  return `
  ${head}
  ${tiles(connected ? [
    progressPct !== null
      ? api.metric({ value: progressPct, display: `${progressPct}%`, state: 'ok', icon: 'donut_large', label: 'Overall progress' })
      : api.unknownMetric('Overall progress', { note: 'No progress recorded yet' }, { icon: 'donut_large' }),
    doneCount !== null
      ? api.metric({ value: doneCount, display: totalCount !== null ? `${doneCount} / ${totalCount}` : String(doneCount), state: 'ok', icon: 'check_circle', label: 'Steps completed' })
      : api.unknownMetric('Steps completed', { note: 'No steps recorded yet' }, { icon: 'check_circle' }),
    awaitingCount !== null
      ? api.metric({ value: awaitingCount, display: String(awaitingCount), state: awaitingCount > 0 ? 'warn' : 'ok', icon: 'pan_tool_alt', label: 'Waiting on you', link: { href: '#/plan/your-turn', label: 'Open' } })
      : api.unknownMetric('Waiting on you', { note: 'Nothing waiting yet' }, { icon: 'pan_tool_alt', link: { href: '#/plan/your-turn', label: 'Open' } }),
    brandScore !== null
      ? api.metric({ value: brandScore, display: String(brandScore), state: 'ok', icon: 'verified', label: 'Brand health score' })
      : api.unknownMetric('Brand health score', { note: 'Not measured yet' }, { icon: 'verified' })
  ] : [
    api.unknownMetric('Overall progress', res, { icon: 'donut_large' }),
    api.unknownMetric('Steps completed', res, { icon: 'check_circle' }),
    api.unknownMetric('Waiting on you', res, { icon: 'pan_tool_alt', link: { href: '#/plan/your-turn', label: 'Open' } }),
    api.unknownMetric('Brand health score', res, { icon: 'verified' })
  ])}

  ${block({
    title: 'How far along you are',
    icon: 'speed',
    body: `<div class="gaugegrid">
      ${safeGauge({
        from: res, what: 'your plan progress',
        connected: connected && progressPct !== null,
        label: 'Plan progress',
        value: progressPct,
        display: progressPct !== null ? `${progressPct}%` : null,
        max: 100,
        direction: 'above',
        note: connected && doneCount !== null && totalCount !== null ? `${doneCount} of ${totalCount} tasks done` : 'No progress recorded yet'
      })}
      ${safeGauge({
        from: res, what: 'your brand health score',
        connected: connected && brandScore !== null,
        label: 'Brand health score',
        value: brandScore,
        display: brandScore !== null ? `${brandScore}/100` : null,
        max: 100,
        direction: 'above',
        note: brandScore !== null ? 'From our latest checks' : 'Not measured yet'
      })}
      <div class="plan-donut-cell">
        ${safeDonut({
          from: res, what: 'your tasks',
          connected: connected && donutParts.length > 0,
          label: 'Task status breakdown',
          parts: donutParts,
          centerLabel: 'tasks',
          centerValue: totalCount !== null ? String(totalCount) : '',
          note: 'No tasks recorded yet'
        })}
      </div>
    </div>`
  })}

  ${grid(`
    ${block({
      title: 'Your 12 steps',
      icon: 'bar_chart',
      action: { label: 'See each step', href: '#/plan/modules' },
      body: safeHbar({
        from: res, what: 'your steps',
        connected: connected && modBars.length > 0,
        label: 'Progress by step',
        rows: modBars,
        note: 'No step progress recorded yet'
      })
    })}
    ${block({
      title: 'Growth since set-up',
      icon: 'show_chart',
      body: `<div class="plan-era2">
        ${safeLineChart({
          from: res, what: 'your growth history',
          connected: connected && era2Series.length > 0,
          label: 'Growth history',
          series: era2Series,
          note: 'Shows after two checks'
        })}
        <div style="margin-top:16px">
          ${safeHbar({
            from: res, what: 'the work under way',
            connected: connected && sprintRows.length > 0,
            label: 'Work under way',
            rows: sprintRows,
            note: 'Nothing under way recorded yet'
          })}
        </div>
      </div>`
    })}
  `)}

  ${liveBody(res, data => block({
    title: 'Where you are',
    icon: 'route',
    action: { label: 'View all 12 steps', href: '#/plan/modules' },
    body: `${stepper((data.modules || []).map(m => m.short), isNum(data.module_index) ? data.module_index : 0)}
      ${isNum(data.progress_pct) ? `<div style="margin-top:20px">${progress(
        data.progress_pct,
        `Step ${isNum(data.module_no) ? data.module_no : '–'} of ${(data.modules || []).length || 12} · ${esc(data.module_title || '')}`,
        isNum(data.done) && isNum(data.total) ? `${data.done} of ${data.total} tasks done` : ''
      )}</div>` : ''}`
  }), { what: 'your plan progress', icon: 'route' })}

  ${connected ? grid(`
    ${block({
      title: 'Happening now', icon: 'bolt', flush: true,
      body: (d?.in_flight || []).length
        ? rows(d.in_flight.map(i => ({
            icon: i.icon, title: i.title, meta: i.meta, side: pill('We\'re on it', 'info')
          })))
        : empty({ icon: 'bolt', title: 'Nothing in progress right now', note: 'Active tasks will appear here as we work through your plan.' })
    })}
    ${block({
      title: 'Recently finished', icon: 'task_alt', flush: true,
      action: { label: 'All wins', href: '#/plan/wins' },
      body: (d?.recent_done || []).length
        ? rows(d.recent_done.map(i => ({
            icon: 'check_circle', title: i.title, meta: sayWhen(i.when), side: pill('Done', 'ok')
          })))
        : empty({ icon: 'task_alt', title: 'No completed steps yet', note: 'Finished steps will appear here as your plan moves forward.' })
    })}
  `) : ''}`;
}

export async function yourTurn({ api }) {
  const res = await api.get('course.next');
  return `
  ${pageHead({
    eyebrow: 'Your turn',
    title: 'Only you can do these',
    sub: 'Small things, big effect. Each one takes a few minutes and unlocks work we can then do for you.'
  })}
  ${note('Tap “I did this” when a step is done. We check it.')}
  ${liveBody(res, data => {
    const items = data?.client_actions || [];
    return items.length ? items.map(a => block({
      title: a.module, icon: a.icon || 'flag',
      body: `<div class="course-action-head">
          <h3 style="font-size:17px;margin:0 0 8px">${esc(a.title)}</h3>
          ${ownerChip(a.owner || 'client')}
        </div>
        ${paragraphs(a.why)}
        ${a.how ? `<div class="course-how"><strong style="color:var(--primary)">How:</strong>${paragraphs(a.how)}</div>` : ''}
        <div class="approval__actions">
          ${confirmControl(a.id, api.isLive)}
        </div>`
    })).join('')
      : block({ body: `<div class="empty">${icon('celebration')}
          <div class="empty__title">You're all caught up</div></div>` });
  }, { what: 'your to-do list', icon: 'pan_tool_alt' })}`;
}

function renderItemGroup(heading, groupItems, isLive) {
  if (!groupItems.length) return '';
  return `<div class="course-group">
    <h4 class="course-group__title">${esc(heading)} <span class="muted">(${groupItems.length})</span></h4>
    <div class="course-items">
      ${groupItems.map(it => `<div class="course-item" data-item-id="${esc(it.id)}" data-item-status="${esc(it.status)}">
        <div class="course-item__top">
          <div class="course-item__title-wrap">
            ${it.num ? `<span class="course-item__num">${esc(it.num)}</span>` : ''}
            <span class="course-item__title">${esc(it.title)}</span>
          </div>
          <div class="course-item__chips">
            ${ownerChip(it.owner)}
            <span class="course-item__status">${statusPill(it.status)}</span>
          </div>
        </div>
        ${it.why ? `<div class="course-item__why">${esc(it.why)}</div>` : ''}
        ${it.how ? `<details class="course-item__how"><summary>Read guide</summary>${paragraphs(it.how)}</details>` : ''}
        ${itemFoot(it, isLive)}
      </div>`).join('')}
    </div>
  </div>`;
}

export async function modules({ api }) {
  const res = await api.get('course.state');
  return `
  ${pageHead({
    eyebrow: 'Your plan',
    title: 'The twelve steps',
    sub: 'What each step is, who does it, and what is done.'
  })}
  ${liveBody(res, data => {
    const all = data?.modules || [];
    const activeIdx = isNum(data?.module_index) ? data.module_index : 0;
    const activeMod = all[activeIdx];
    // open-first: unfinished steps lead, completed steps sit at the bottom
    const mods = openFirst(all, m => m.pct === 100);
    if (!mods.length) return notStarted();
    return mods.map(m => {
      const items = Array.isArray(m.items) ? m.items : [];
      const awaiting = items.filter(it => it.status === 'awaiting_client');
      const inProg = items.filter(it => it.status === 'in_progress' || it.status === 'awaiting_verify');
      const done = items.filter(it => it.status === 'done');
      const rest = items.filter(it => !['awaiting_client', 'in_progress', 'awaiting_verify', 'done'].includes(it.status));
      const pctLabel = isNum(m.pct) ? (m.pct === 100 ? 'Complete' : `${m.pct}%`) : '—';
      const countLabel = isNum(m.done) && isNum(m.total) ? `${m.done} of ${m.total} done` : '';
      const awaitingLabel = isNum(m.awaiting) && m.awaiting > 0 ? `${m.awaiting} waiting on you` : '';

      return `<details class="card course-mod" data-module-id="${esc(m.id || `m${m.no}`)}"${m === activeMod ? ' open' : ''}>
        <summary class="course-mod__summary">
          <div class="course-mod__head">
            ${icon(m.icon || 'check_circle')}
            <div>
              <div class="course-mod__title">${esc(`${m.no}. ${m.title}`)}</div>
              <div class="course-mod__meta">${esc(countLabel)}${awaitingLabel ? ` · ${esc(awaitingLabel)}` : ''}</div>
            </div>
          </div>
          <div class="course-mod__right">
            ${pill(pctLabel, m.pct === 100 ? 'ok' : (m.awaiting > 0 ? 'warn' : 'info'))}
          </div>
        </summary>
        <div class="course-mod__body">
          ${isNum(m.pct) ? `<div style="margin-bottom:16px">${progress(m.pct, countLabel, awaitingLabel)}</div>` : ''}
          <div class="course-lesson">${paragraphs(m.lesson || m.why)}</div>
          ${items.length ? `
            ${renderItemGroup('Waiting on you', awaiting, api.isLive)}
            ${renderItemGroup('In progress', inProg, api.isLive)}
            ${renderItemGroup('Completed', done, api.isLive)}
            ${renderItemGroup('Up next', rest, api.isLive)}
          ` : '<div class="muted">No checklist items in this step yet.</div>'}
        </div>
      </details>`;
    }).join('');
  }, { what: 'your plan steps', icon: 'route' })}`;
}

export async function wins({ api }) {
  const res = await api.get('course.state');
  return `
  ${pageHead({
    eyebrow: 'Your plan',
    title: 'Wins',
    sub: 'Everything finished for you, newest first. Open the proof for any of them.'
  })}
  ${liveBody(res, data => block({
    flush: true,
    body: table({
      cols: [
        { label: 'What we did', key: 'title', strong: true },
        { label: 'Area', key: 'area' },
        { label: 'When', mute: true, get: r => sayWhen(r.when) || '—' },
        {
          label: 'Proof',
          html: true,
          get: r => proofControl(r.proof_url, r.proof_value, r.proof && r.proof !== '—' ? r.proof : 'View proof')
        }
      ],
      rows: data?.wins || [],
      empty: {
        icon: 'emoji_events',
        title: 'No completed steps yet',
        note: 'Finished steps and proof links will appear here as your plan moves forward.'
      }
    })
  }), { what: 'your wins', icon: 'task_alt' })}`;
}

/* SPAM CHECKLIST — rendered from data/spam-checklist.json (generated from the one authoritative
   docs/jambot/client-spam-reduction-checklist.md). Per section: to-do first, done last. */
const SPAM_ICONS = [[/call/i, 'call'], [/text/i, 'sms'], [/domain/i, 'dns'], [/email/i, 'mail'], [/form/i, 'edit_note'],
  [/social|review|ads/i, 'forum'], [/listing/i, 'list_alt']];
const spamIcon = s => (SPAM_ICONS.find(([re]) => re.test(s.title || '')) || [])[1] || (s.id === 'inbound' ? 'move_to_inbox' : 'outbox');

/* Owner-facing wording only. The checklist source is written for the team (command lines, internal fact keys, lane
   names); none of that belongs on a client's screen. Hide it here, at render time, for every tenant. */
const INTERNAL = /jamfact|@mesh|\brails\b|\bscripts\/|\.(py|md|sh)\b|\bcurl\b|\bdig\b|\bgrep\b|\bhost\b|\bagent\b|\blane\b|JamFlow|NEWBORN|docs\/|preview\b|`/i;
export const ownerWords = text => {
  let t = String(text ?? '')
    .replace(/\s*\((?:[^()]*\b(?:jamfact|scripts\/|\.py|\.md|host|rails)\b[^()]*)\)/gi, '')   // "(jamfact `x`)" and the like
    .replace(/`([^`]*)`/g, (m, c) => (INTERNAL.test(c) && /[\/_.\\]|\s/.test(c) && /jamfact|scripts|\.py|\.md|curl|dig/.test(c) ? '' : c));
  // a sentence that still names an internal thing is the team's, not the owner's
  const parts = t.split(/(?<=[.;])\s+/).filter(x => x && !INTERNAL.test(x));
  return parts.join(' ').replace(/\s{2,}/g, ' ').trim();
};
export const OWNER_WHO = 'We handle this for you.';

export async function spam({ api }) {
  const res = await api.get('spam.checklist');
  const done = i => i.state === 'done';
  const kindOf = i => done(i) ? 'ok' : i.state === 'in_progress' ? 'info' : 'warn';
  const label = i => done(i) ? 'Done' : i.state === 'in_progress' ? 'In progress' : 'To do';
  return `
  ${pageHead({ eyebrow: 'Your plan', title: 'Spam checklist',
    sub: 'Every way spam reaches you (website forms, email, your domain, phone calls, texts, social media, listings) and how to keep your own mail and calls from being marked as spam. Open items first; finished ones sit at the bottom.' })}
  ${liveBody(res, data => {
    const items = data?.items || [];
    const secs = [];
    for (const i of items) {
      // One block per section TITLE (spam calls, email, domain, ...); direction (inbound/outbound) picks the icon.
      const key = `${i.section}|${i.section_title || ''}`;
      let s = secs.find(x => x.key === key);
      if (!s) secs.push(s = { key, id: i.section, title: i.section_title, items: [] });
      s.items.push(i);
    }
    const lists = secs.map(s => {
      const n = s.items.filter(done).length;
      return block({
        title: `${s.title} (${n} of ${s.items.length} done)`, icon: spamIcon(s),
        flush: true,
        body: capped(rows(openFirst(s.items, done).map(i => ({
          icon: done(i) ? 'check_circle' : 'radio_button_unchecked', done: done(i),
          wrap: true,
          title: ownerWords(i.title) || ownerWords(i.why) || 'A step to keep spam out', meta: [ownerWords(i.why), ownerWords(i.note), OWNER_WHO].filter(Boolean).join(' '),
          side: pill(label(i), kindOf(i))
        }))), s.items.length, 2)
      });
    });
    return capped(lists.join(''), lists.length, 1, '', '', 'lists');
  }, { what: 'your spam checklist', icon: 'shield' })}`;
}

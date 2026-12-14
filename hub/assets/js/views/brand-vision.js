/* BRAND VISION — pure read-only renderer for GET /api/biz/v1/brand/vision (Step 1, host 494).
   Pure in-DOM state only (zero client-side persistence). Theme uses standard surface/brand-blue tokens.
   All tenant isolation, verbatim verification, and jail-cell guards live in the backend
   (services/biz/brand_vision.py + host scripts/brand-vision-export.py). */

import { pageHead, block, rows, pill, table, empty, filterbar, esc, grid, icon, note } from '../ui.js';

const TABS = [
  { id: 'overview',  label: 'Overview',          icon: 'auto_awesome' },
  { id: 'story',     label: 'Story & direction', icon: 'menu_book' },
  { id: 'present',   label: 'Show vs keep back', icon: 'splitscreen' },
  { id: 'questions', label: 'Questions & tensions', icon: 'help_outline' },
  { id: 'evidence',  label: 'Evidence & sources', icon: 'fact_check' }
];

function stateKind(st) {
  const s = String(st || '').toLowerCase();
  if (s === 'ok' || s === 'live' || s === 'yes' || s === 'processed') return 'ok';
  if (s === 'warn' || s === 'planned' || s.startsWith('partly') || s === 'idea') return 'warn';
  if (s === 'bad' || s === 'no') return 'bad';
  return 'info';
}

function statusPillForSite(val) {
  const s = String(val || '').toLowerCase();
  if (s.startsWith('yes') && !s.includes('weak')) return pill(val, 'ok');
  if (s.startsWith('partly') || s.includes('weak')) return pill(val, 'warn');
  if (s.startsWith('no')) return pill(val, 'bad');
  return pill(val || 'Unknown', 'neutral');
}

function eidPills(ids) {
  if (!Array.isArray(ids) || !ids.length) return '';
  return `<span style="display:inline-flex;gap:5px;flex-wrap:wrap;margin-left:6px">${
    ids.map(id => pill(id, 'neutral')).join('')
  }</span>`;
}

function statTile(label, value, sub = '', kind = 'info') {
  return `<div class="card" style="padding:18px;background:var(--surface-container-low);border-radius:var(--radius)">
    <div style="font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--outline);margin-bottom:6px">${esc(label)}</div>
    <div style="font-size:28px;font-weight:700;color:var(--on-surface);line-height:1.15">${esc(String(value))}</div>
    ${sub ? `<div style="margin-top:8px">${pill(sub, kind)}</div>` : ''}
  </div>`;
}

function renderOverviewTab(d) {
  const ov = d.overview || {};
  const c = d.counts || {};
  const w = d.watcher || {};
  const wState = String(w.state || 'unknown');
  const promises = Array.isArray(ov.promises) ? ov.promises : [];
  const topQ = Array.isArray(ov.top_open_questions) ? ov.top_open_questions : [];

  return `
  <div class="grid grid--4" style="margin-bottom:18px">
    ${statTile('Evidence quotes', c.evidence ?? 0, c.last_evidence ? `Last ${c.last_evidence}` : 'None yet', 'info')}
    ${statTile('Raw sources', c.sources ?? 0, (c.unprocessed ?? 0) === 0 ? 'All processed' : `${c.unprocessed} unprocessed`, (c.unprocessed ?? 0) === 0 ? 'ok' : 'warn')}
    ${statTile('Open questions', c.open_questions ?? 0, `${topQ.length} for Mike`, topQ.length ? 'warn' : 'ok')}
    ${statTile('JamFlow watch', wState.toUpperCase(), w.node || 'ext:host:brand-vision', stateKind(wState))}
  </div>

  ${block({
    title: 'What JamBot is',
    icon: 'lightbulb',
    body: `
      ${ov.one_paragraph_definition ? `
        <div style="margin-bottom:16px">
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
            <span style="font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--outline)">Working one-paragraph definition</span>
            ${ov.working_definition_inferred ? pill('INFERRED synthesis', 'warn') : pill('Owner wording', 'ok')}
          </div>
          <p style="margin:0;font-size:18px;line-height:1.55;color:var(--on-surface);max-width:72ch">${esc(ov.one_paragraph_definition)}</p>
        </div>` : ''}
      ${ov.mikes_words_definition ? `
        <div class="card" style="padding:16px;background:var(--surface-container-low);border-left:4px solid var(--primary)">
          <div style="font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--outline);margin-bottom:6px">In Mike's words (E0002)</div>
          <p style="margin:0;font-size:15.5px;line-height:1.5;color:var(--on-surface-variant)">${esc(ov.mikes_words_definition)}</p>
        </div>` : ''}`
  })}

  ${grid(`
    ${block({
      title: 'The promise',
      icon: 'verified',
      flush: true,
      body: promises.length
        ? rows(promises.map(p => ({
            icon: 'check_circle',
            title: p.title || `Promise ${p.num || ''}`,
            meta: p.text || '',
            side: (p.evidence_ids && p.evidence_ids.length) ? pill(p.evidence_ids.join(', '), 'info') : ''
          })))
        : empty({ icon: 'verified', title: 'No promises recorded yet' })
    })}
    ${block({
      title: 'Sharpest open questions (Mike)',
      icon: 'help_outline',
      flush: true,
      body: topQ.length
        ? rows(topQ.map(q => ({
            icon: 'priority_high',
            title: `${q.id}: ${q.text}`,
            meta: 'Owner decision pending',
            side: pill(q.owner || 'Mike', 'warn')
          })))
        : empty({ icon: 'task_alt', title: 'No open questions' })
    })}
  `)}`;
}

function renderStoryTab(d) {
  const st = d.story || {};
  const defBullets = Array.isArray(st.definition_bullets) ? st.definition_bullets : [];
  const audience = Array.isArray(st.audience) ? st.audience : [];
  const voiceRules = Array.isArray(st.voice_rules) ? st.voice_rules : [];
  const touchpoints = Array.isArray(st.touchpoints) ? st.touchpoints : [];
  const journey = Array.isArray(st.journey_stages) ? st.journey_stages : [];
  const visuals = Array.isArray(st.visual_identity_pointers) ? st.visual_identity_pointers : [];

  return `
  ${grid(`
    ${block({
      title: 'Definition & backstory',
      icon: 'history_edu',
      flush: true,
      body: defBullets.length
        ? rows(defBullets.map(b => ({
            icon: 'notes',
            title: b.text,
            meta: '',
            side: (b.evidence_ids && b.evidence_ids.length) ? pill(b.evidence_ids.join(', '), 'neutral') : ''
          })))
        : empty({ icon: 'history_edu', title: 'No backstory items yet' })
    })}
    ${block({
      title: 'Audience',
      icon: 'groups',
      flush: true,
      body: audience.length
        ? rows(audience.map(a => ({
            icon: 'person',
            title: a.text,
            meta: '',
            side: (a.evidence_ids && a.evidence_ids.length) ? pill(a.evidence_ids.join(', '), 'neutral') : ''
          })))
        : empty({ icon: 'groups', title: 'No audience notes yet' })
    })}
  `)}

  ${block({
    title: 'Voice & wording rules',
    icon: 'record_voice_over',
    flush: true,
    body: voiceRules.length
      ? rows(voiceRules.map(v => ({
          icon: 'campaign',
          title: v.text,
          meta: '',
          side: (v.evidence_ids && v.evidence_ids.length) ? pill(v.evidence_ids.join(', '), 'info') : ''
        })))
      : empty({ icon: 'record_voice_over', title: 'No voice rules recorded yet' })
  })}

  ${block({
    title: 'Features & touchpoints',
    icon: 'devices',
    flush: true,
    body: table({
      cols: [
        { label: 'Touchpoint', key: 'touchpoint', strong: true },
        { label: 'What Mike said', key: 'what_mike_said' },
        { label: 'Evidence', key: 'evidence_label', mute: true },
        { label: 'On site today?', html: true, get: r => statusPillForSite(r.on_site_today) }
      ],
      rows: touchpoints,
      empty: { icon: 'devices', title: 'No touchpoints mapped yet' }
    })
  })}

  ${grid(`
    ${block({
      title: st.journey_inferred ? 'Customer journey (INFERRED order)' : 'Customer journey',
      icon: 'route',
      flush: true,
      body: journey.length
        ? rows(journey.map(j => ({
            icon: 'arrow_forward',
            title: `${j.num}. ${j.stage}`,
            meta: j.text,
            side: (j.evidence_ids && j.evidence_ids.length) ? pill(j.evidence_ids.join(', '), 'neutral') : ''
          })))
        : empty({ icon: 'route', title: 'No journey stages defined yet' })
    })}
    ${block({
      title: 'Visual identity (never duplicated here)',
      icon: 'palette',
      action: { label: 'Open Brand kit', href: '#/brand' },
      body: `
        <p style="margin:0 0 12px;font-size:14.5px;color:var(--on-surface-variant)">
          Logos, colours, fonts and photography live in the main Brand section and canonical brand sheet.
        </p>
        ${visuals.length ? `<ul style="margin:0;padding-left:18px;display:grid;gap:8px;font-size:14px;color:var(--on-surface-variant)">
          ${visuals.map(v => `<li>${esc(v.text)}${v.url && /^https?:\/\//.test(v.url) ? ` <a href="${esc(v.url)}" target="_blank" rel="noopener noreferrer">Open sheet</a>` : ''}</li>`).join('')}
        </ul>` : ''}
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px">
          <a class="btn btn--sm" href="#/brand/logos">${icon('diamond')}<span>Logos</span></a>
          <a class="btn btn--sm" href="#/brand/colors">${icon('palette')}<span>Colours & type</span></a>
          <a class="btn btn--sm" href="#/brand/voice">${icon('record_voice_over')}<span>Voice</span></a>
        </div>`
    })}
  `)}`;
}

function renderPresentBackgroundTab(d) {
  const pb = d.present_background || {};
  const present = Array.isArray(pb.present) ? pb.present : [];
  const background = Array.isArray(pb.background) ? pb.background : [];

  return `
  ${note('Transcripts are thinking out loud (E0029): rephrase before publishing. Background items inform internal decisions and never go live as-is.')}
  ${block({
    title: `Show — worth presenting (${present.length})`,
    icon: 'visibility',
    body: present.length
      ? `<div style="display:grid;gap:14px">${present.map(item => `
        <div class="card" style="padding:18px;background:var(--surface-container-low);border-radius:var(--radius)">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap">
            <div style="font-size:16px;font-weight:600;color:var(--on-surface)">${esc(item.item || '')}${eidPills(item.evidence_ids)}</div>
            ${pill(String(item.status || 'idea').toUpperCase(), stateKind(item.status || 'idea'))}
          </div>
          ${Array.isArray(item.placements) && item.placements.length ? `
            <div style="display:grid;gap:8px;margin-top:12px">
              ${item.placements.map(pl => `
                <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:14px;color:var(--on-surface-variant)">
                  ${pill(pl.channel || 'channel', 'info')}
                  <span>${esc(pl.idea || '')}</span>
                  ${pill(pl.status || 'idea', stateKind(pl.status || 'idea'))}
                </div>`).join('')}
            </div>` : ''}
        </div>`).join('')}</div>`
      : empty({ icon: 'visibility', title: 'No presentation items recorded yet' })
  })}

  ${block({
    title: `Keep back — background & internal context (${background.length})`,
    icon: 'visibility_off',
    flush: true,
    body: background.length
      ? rows(background.map(bg => ({
          icon: 'lock',
          title: bg.item || '',
          meta: bg.where || 'Internal only',
          side: (bg.evidence_ids && bg.evidence_ids.length) ? pill(bg.evidence_ids.join(', '), 'neutral') : ''
        })))
      : empty({ icon: 'visibility_off', title: 'No background items recorded yet' })
  })}`;
}

function renderQuestionsTab(d) {
  const qt = d.questions_tensions || {};
  const qs = Array.isArray(qt.open_questions) ? qt.open_questions : [];
  const cs = Array.isArray(qt.contradictions) ? qt.contradictions : [];

  return `
  ${block({
    title: `Open questions (${qs.length})`,
    icon: 'help_outline',
    flush: true,
    body: qs.length
      ? rows(qs.map(q => ({
          icon: q.owner === 'Mike' ? 'priority_high' : 'engineering',
          title: `${q.id}: ${q.text}`,
          meta: q.owner === 'Mike' ? 'Decision for Mike' : 'Doing lane decides',
          side: pill(q.owner || 'Mike', q.owner === 'Mike' ? 'warn' : 'info')
        })))
      : empty({ icon: 'task_alt', title: 'No open questions' })
  })}

  ${block({
    title: `Contradictions & tensions (${cs.length})`,
    icon: 'compare_arrows',
    flush: true,
    body: cs.length
      ? rows(cs.map(c => ({
          icon: 'warning_amber',
          title: c.title ? `${c.num}. ${c.title}` : `Tension ${c.num || ''}`,
          meta: c.text || '',
          side: (c.evidence_ids && c.evidence_ids.length) ? pill(c.evidence_ids.join(', '), 'warn') : ''
        })))
      : empty({ icon: 'check_circle', title: 'No contradictions logged' })
  })}`;
}

function renderEvidenceTab(d) {
  const ev = Array.isArray(d.evidence) ? d.evidence : [];
  const srcs = Array.isArray(d.sources) ? d.sources : [];
  const byTag = (d.counts && d.counts.by_tag) || {};
  const tagItems = [
    { label: 'All', val: 'all', count: ev.length },
    ...Object.keys(byTag).sort().map(t => ({ label: t, val: t, count: byTag[t] }))
  ];

  return `
  ${block({
    title: `Evidence log (${ev.length} verbatim quotes)`,
    icon: 'format_quote',
    body: `
      <div style="display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap;margin-bottom:14px">
        ${filterbar(tagItems, 0, { group: 'bv-evidence' })}
        <input type="search" class="input" data-bv-search placeholder="Filter quotes, IDs, sources..."
          aria-label="Filter evidence quotes"
          style="min-width:220px;min-height:44px;padding:8px 12px;border-radius:var(--radius);border:1px solid var(--outline-variant);background:var(--surface)">
      </div>
      <div id="bvEvidenceList" style="display:grid;gap:12px">
        ${ev.length ? ev.map(e => `
          <article class="card" data-bv-ev-row data-bv-tag="${esc(e.tag || '')}"
            data-bv-text="${esc(`${e.id} ${e.tag} ${e.who} ${e.source} ${e.quote} ${e.note || ''}`.toLowerCase())}"
            style="padding:16px;background:var(--surface-container-low);border-radius:var(--radius)">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
              <strong>${esc(e.id || '')}</strong>
              ${pill(e.tag || 'note', 'info')}
              ${pill(e.source || '', 'neutral')}
              ${e.verified ? pill('Verified verbatim', 'ok') : pill('Inferred / unverified', 'warn')}
              <span style="font-size:13px;color:var(--outline)">${esc(e.who || '')} · ${esc(e.date || '')}</span>
            </div>
            <blockquote style="margin:0;font-size:15.5px;line-height:1.5;color:var(--on-surface)">"${esc(e.quote || '')}"</blockquote>
            ${e.note ? `<div style="margin-top:8px;font-size:13.5px;color:var(--on-surface-variant)">Note: ${esc(e.note)}</div>` : ''}
          </article>`).join('') : empty({ icon: 'format_quote', title: 'No evidence logged yet' })}
      </div>`
  })}

  ${block({
    title: `Raw sources (${srcs.length})`,
    icon: 'folder_open',
    flush: true,
    body: table({
      cols: [
        { label: 'ID', key: 'id', strong: true },
        { label: 'Captured (UTC)', key: 'captured', mute: true },
        { label: 'Speaker', key: 'who' },
        { label: 'Kind', key: 'kind' },
        { label: 'Quotes', key: 'evidence_count' },
        { label: 'Status', html: true, get: r => pill(r.processed ? 'Processed' : 'Unprocessed', r.processed ? 'ok' : 'warn') },
        { label: 'SHA-256', html: true, get: r => `<code>${esc(String(r.sha256 || '').slice(0, 12))}</code>` }
      ],
      rows: srcs,
      empty: { icon: 'folder_open', title: 'No raw sources registered yet' }
    })
  })}`;
}

/** Strictly server-driven visibility check for Brand > Story & direction.
    - Returns true on 200 with enabled !== false AND on 404 / brand_vision_not_ready
      (enabled tenant whose snapshot is not exported yet — keep the nav link so clicking it
      shows the page's own honest "Nothing exported yet" state).
    - Hides on 403 / brand_vision_not_enabled, 200 { enabled: false }, or server/network errors
      (fail-closed so unenabled tenants never see the link). */
export function shouldProbeBrandVision(tenant) {
  return String(tenant || '').trim().toLowerCase() === 'test-dev';
}

export function isBrandVisionEnabledResponse(res) {
  if (!res || typeof res !== 'object') return false;
  if (res.ok === true) {
    if (!res.data || typeof res.data !== 'object') return false;
    return res.data.enabled !== false;
  }
  const code = res.code || res.error;
  if (res.status === 403 || code === 'brand_vision_not_enabled' || code === 'brand_vision_refused') {
    return false;
  }
  if (res.status === 404 && (!res.code || res.code === 'brand_vision_not_ready')) {
    return true;
  }
  if (code === 'brand_vision_not_ready') return true;
  return false;
}

export async function vision({ api }) {
  const res = await api.get('brand.vision');

  const head = pageHead({
    eyebrow: 'Brand',
    title: 'Story & direction',
    sub: 'What this company is in the owner\'s own words — definition, promise, show vs keep back, open questions, and verbatim evidence.'
  });

  if (!res || !res.ok) {
    const code = res && res.code;
    const errText = res && res.error;
    const notEnabled = res && res.status === 403
      && (code === 'brand_vision_not_enabled' || errText === 'brand_vision_not_enabled');
    const notReady = res && (res.kind === 'not_connected' || (res.status === 404 && (!code || code === 'brand_vision_not_ready')));
    if (notEnabled || notReady) {
      return `${head}${block({
        title: 'Story & direction',
        icon: 'menu_book',
        body: empty({
          icon: notEnabled ? 'lock_open' : 'menu_book',
          title: notEnabled ? 'Not enabled for this business' : 'Nothing exported yet',
          note: notEnabled
            ? 'The deeper brand story and direction workspace is not switched on for this business yet.'
            : 'No brand story snapshot has been exported for this business yet.'
        })
      })}`;
    }
    return `${head}${empty({
      icon: 'cloud_off',
      title: 'Couldn\'t load your brand story, try again',
      note: res && res.error ? `Reason: ${res.error}. Nothing is lost — try again in a minute.`
                             : 'Nothing is lost — try again in a minute.'
    })}`;
  }

  const d = res.data || {};
  if (d.enabled === false) {
    return `${head}${block({
      title: 'Story & direction',
      icon: 'menu_book',
      body: empty({
        icon: 'lock_open',
        title: 'Not enabled for this business',
        note: 'The deeper brand story and direction workspace is not switched on for this business yet.'
      })
    })}`;
  }

  return `
  ${head}
  <section class="brand-vision-tabs" data-bv-root data-bv-tenant="${esc(d.tenant || '')}" data-bv-mode="${esc(d.mode || 'internal')}">
    <div class="filterbar" role="tablist" aria-label="Brand story sections" data-filter-group="bv-tabs" style="margin-bottom:18px">
      ${TABS.map((t, i) => `
        <button type="button" role="tab" class="chip${i === 0 ? ' is-active' : ''}"
          data-bv-tab="${esc(t.id)}" aria-selected="${i === 0}" aria-controls="bv-panel-${esc(t.id)}"
          style="min-height:44px">
          ${icon(t.icon)}<span>${esc(t.label)}</span>
        </button>`).join('')}
    </div>
    <div id="bv-panel-overview"  role="tabpanel" data-bv-panel="overview">${renderOverviewTab(d)}</div>
    <div id="bv-panel-story"     role="tabpanel" data-bv-panel="story" hidden>${renderStoryTab(d)}</div>
    <div id="bv-panel-present"   role="tabpanel" data-bv-panel="present" hidden>${renderPresentBackgroundTab(d)}</div>
    <div id="bv-panel-questions" role="tabpanel" data-bv-panel="questions" hidden>${renderQuestionsTab(d)}</div>
    <div id="bv-panel-evidence"  role="tabpanel" data-bv-panel="evidence" hidden>${renderEvidenceTab(d)}</div>
  </section>`;
}

/* BRAND — pure renderer for GET /api/biz/v1/brand-kit (PR 2, host ruling 763).
   All file scanning, path-traversal guards, and classification (logos, colors/palette,
   docs, other, completeness, checklist, empty state) live in OVU services/biz/brand_kit.py.
   This view only renders the structured payload returned by the backend. */

import { SOURCES } from '../api.js';
import { pageHead, block, rows, pill, btn, note, swatch, progress, empty,
         filterbar, mediaCard, esc, grid, icon, liveBody } from '../ui.js';

// Wire brand.kit to GET /api/biz/v1/brand-kit without editing api.js (keeps PR 1 & PR 2 conflict-free).
if (SOURCES && SOURCES['brand.kit'] && !SOURCES['brand.kit'].live) {
  const bizBase = globalThis.JAMDASH_BIZ_API_BASE || '/api/biz/v1';
  SOURCES['brand.kit'].live = `${bizBase}/brand-kit`;
  SOURCES['brand.kit'].ready = 'live';
  SOURCES['brand.kit'].note = 'Per-tenant brand kit from server-side uploads/ (/api/biz/v1/brand-kit)';
}

function emptyKitCard(b) {
  return block({
    title: 'Your brand kit',
    icon: 'palette',
    body: empty({
      icon: 'folder_open',
      title: 'Nothing uploaded yet',
      note: (b && b.empty_message) ||
        'Add logos, brand colours, or guidelines to your uploads folder to build your brand kit.'
    })
  });
}

function safeDownloadBtn(url, label = 'Download', ic = 'download') {
  if (typeof url === 'string' && url.startsWith('/uploads/')) {
    return `<a class="btn btn--sm" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${icon(ic)}<span>${esc(label)}</span></a>`;
  }
  return pill('On file', 'neutral');
}

function copySwatch(s) {
  const hex = s && s.hex ? String(s.hex) : '';
  return `<button type="button" class="swatch" data-copy-text="${esc(hex)}" aria-label="Copy ${esc(s.name || hex)} (${esc(hex)})" style="text-align:left;cursor:pointer;border:1px solid var(--outline-variant);background:var(--surface)">
    <div class="swatch__chip" style="background:${esc(hex)}"></div>
    <div class="swatch__body"><div class="swatch__name">${esc(s.name)}</div>
    <div class="swatch__hex" data-copy-label>${esc(hex)}</div></div></button>`;
}

export async function overview({ api }) {
  const res = await api.get('brand.kit');
  return `
  ${pageHead({ eyebrow: 'Brand', title: 'Your brand',
    sub: 'Everything that makes you look and sound like you — in one place, so every post, page and advert matches.',
    actions: [{ label: 'Upload an asset', kind: 'primary', icon: 'upload', href: '#/ask' }] })}
  ${liveBody(res, b => {
    if (b && b.empty) return emptyKitCard(b);
    const colorsList = b.colors || b.palette || [];
    const logosList = b.logos || [];
    const docsList = b.docs || [];
    const otherList = b.other || [];
    const pct = b.completeness ?? 0;
    const progressLabel = pct >= 100 ? 'Your brand kit is complete'
      : pct > 0 ? 'Your kit is taking shape' : 'Nothing uploaded yet';
    return `
    ${block({ title: 'Brand completeness', icon: 'health_and_safety', body: `
      ${progress(pct, progressLabel, `${pct}% complete`)}
      <div class="grid grid--3" style="margin-top:18px">
        ${(b.checklist || []).map(c => `<div class="row" style="padding:12px;border:0;
          background:var(--surface-container-low);border-radius:var(--radius)">
          <div class="row__icon" style="background:${c.ok ? 'var(--ok-bg)' : 'var(--warn-bg)'};
            color:${c.ok ? 'var(--ok)' : 'var(--warn)'}">${icon(c.ok ? 'check' : 'priority_high')}</div>
          <div class="row__main"><div class="row__title">${esc(c.label)}</div>
          <div class="row__meta">${esc(c.note)}</div></div></div>`).join('')}
      </div>` })}
    ${grid(`
      ${block({ title: 'Your colours', icon: 'palette', action: { label: 'All', href: '#/brand/colors' },
        body: colorsList.length
          ? `<div class="swatches">${colorsList.slice(0, 6).map(swatch).join('')}</div>`
          : empty({ icon: 'palette', title: 'No colours defined yet', note: 'Add colors to brand-kit.json or palette.json in uploads/.' }) })}
      ${block({ title: 'Your logos', icon: 'diamond', action: { label: 'All', href: '#/brand/logos' },
        flush: true, body: logosList.length
          ? rows(logosList.slice(0, 4).map(l => ({
              icon: 'image',
              title: l.name,
              meta: [...(l.formats || []), l.size_label].filter(Boolean).join(' · '),
              side: safeDownloadBtn(l.url, 'Download', 'download')
            })))
          : empty({ icon: 'diamond', title: 'No logos uploaded yet' }) })}
    `)}
    ${grid(`
      ${block({ title: 'Brand documents', icon: 'folder', action: { label: 'All', href: '#/brand/logos' },
        flush: true, body: docsList.length
          ? rows(docsList.slice(0, 4).map(d => ({
              icon: d.icon || 'description',
              title: d.name,
              meta: [d.kind, d.size_label || d.size].filter(Boolean).join(' · '),
              side: safeDownloadBtn(d.url, 'Open', 'open_in_new')
            })))
          : empty({ icon: 'folder', title: 'No brand documents yet' }) })}
      ${block({ title: 'Other assets', icon: 'perm_media', action: { label: 'All', href: '#/brand/logos' },
        flush: true, body: otherList.length
          ? rows(otherList.slice(0, 4).map(o => ({
              icon: o.kind === 'image' ? 'image' : o.kind === 'video' ? 'movie' : 'draft',
              title: o.name,
              meta: [o.kind, o.size_label].filter(Boolean).join(' · '),
              side: safeDownloadBtn(o.url, 'Open', 'open_in_new')
            })))
          : empty({ icon: 'perm_media', title: 'No other assets yet' }) })}
    `)}`;
  }, { what: 'your brand kit', icon: 'palette' })}`;
}

export async function logos({ api }) {
  const res = await api.get('brand.kit');
  return `
  ${pageHead({ eyebrow: 'Brand', title: 'Logos & assets',
    sub: 'Download-ready in every format you will be asked for.',
    actions: [{ label: 'Upload', kind: 'primary', icon: 'upload', href: '#/ask' }] })}
  ${filterbar([
    { label: 'All', val: 'all' },
    { label: 'Logos', val: 'logos' },
    { label: 'Documents', val: 'docs' },
    { label: 'Other', val: 'other' }
  ], 0, { group: 'brand-assets' })}
  ${liveBody(res, data => {
    if (data && data.empty) return emptyKitCard(data);
    return `
    <div data-brand-asset-sec="logos">
      ${block({ title: 'Logos', icon: 'diamond', flush: true, body: (data?.logos || []).length
        ? rows((data.logos || []).map(l => ({
            icon: 'diamond',
            title: l.name,
            meta: [...(l.formats || []), l.size_label, l.note].filter(Boolean).join(' · '),
            side: safeDownloadBtn(l.url, 'Download', 'download')
          })))
        : empty({ icon: 'diamond', title: 'No logos uploaded yet' }) })}
    </div>
    <div data-brand-asset-sec="docs">
      ${block({ title: 'Documents', icon: 'folder', flush: true, body: (data?.docs || []).length
        ? rows((data.docs || []).map(d => ({
            icon: d.icon || 'description',
            title: d.name,
            meta: [d.kind, d.size_label || d.size].filter(Boolean).join(' · '),
            side: safeDownloadBtn(d.url, 'Open', 'open_in_new')
          })))
        : empty({ icon: 'folder', title: 'No documents uploaded yet' }) })}
    </div>
    <div data-brand-asset-sec="other">
      ${block({ title: 'Other assets', icon: 'perm_media', flush: true, body: (data?.other || []).length
        ? rows((data.other || []).map(o => ({
            icon: o.kind === 'image' ? 'image' : o.kind === 'video' ? 'movie' : 'draft',
            title: o.name,
            meta: [o.kind, o.size_label].filter(Boolean).join(' · '),
            side: safeDownloadBtn(o.url, 'Open', 'open_in_new')
          })))
        : empty({ icon: 'perm_media', title: 'No other assets yet' }) })}
    </div>`;
  }, { what: 'your logos and documents', icon: 'diamond' })}`;
}

export async function colors({ api }) {
  const res = await api.get('brand.kit');
  return `
  ${pageHead({ eyebrow: 'Brand', title: 'Colours & type',
    sub: 'Tap any colour to copy it. Hand these to anyone printing or building something for you.' })}
  ${liveBody(res, b => {
    if (b && b.empty) return emptyKitCard(b);
    const palette = b.colors || b.palette || [];
    const fonts = b.fonts || [];
    return `
    ${block({ title: 'Your palette', icon: 'palette',
      body: palette.length
        ? `<div class="swatches">${palette.map(copySwatch).join('')}</div>`
        : empty({ icon: 'palette', title: 'No colours defined yet', note: 'Add colors to brand-kit.json or palette.json in uploads/.' }) })}
    ${block({ title: 'Your typefaces', icon: 'match_case', body: fonts.length
      ? fonts.map(f => `<div style="margin-bottom:22px">
          <div style="font-size:12px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;
            color:var(--outline);margin-bottom:7px">${esc(f.role)}</div>
          <div style="font-family:${esc(f.stack)};font-size:30px;font-weight:${f.weight};
            color:var(--primary);line-height:1.25">${esc(f.specimen)}</div>
          <div style="font-family:${esc(f.stack)};font-size:14px;color:var(--on-surface-variant);
            margin-top:6px">${esc(f.name)} · ${esc(f.note)}</div>
        </div>`).join('')
      : empty({ icon: 'match_case', title: 'No typefaces defined yet' }) })}`;
  }, { what: 'your colours and typefaces', icon: 'palette' })}`;
}

export async function voice({ api }) {
  const res = await api.get('brand.kit');
  return `
  ${pageHead({ eyebrow: 'Brand', title: 'Your voice',
    sub: 'How you sound. Everything we write for you follows this — change it here and the writing changes.' })}
  ${liveBody(res, b => {
    const v = b?.voice || {};
    const hasVoice = (v.traits && v.traits.length) || v.like || v.avoid || (v.messaging && v.messaging.length);
    if (!hasVoice) {
      return empty({ icon: 'record_voice_over', title: 'Nothing uploaded yet',
        note: 'Add a voice section to brand-kit.json in uploads/ to define your brand tone.' });
    }
    return `
    ${block({ title: 'How you sound', icon: 'record_voice_over', body: `
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:20px">
        ${(v.traits || []).map(t => pill(t, 'info')).join('')}
      </div>
      <div class="grid grid--2">
        <div class="card" style="padding:16px;background:var(--ok-bg)">
          <div style="font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;
            color:var(--ok);margin-bottom:8px">We sound like</div>
          <p style="margin:0;font-size:15px;color:var(--on-surface-variant)">${esc(v.like || '')}</p></div>
        <div class="card" style="padding:16px;background:var(--bad-bg)">
          <div style="font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;
            color:var(--bad);margin-bottom:8px">We never sound like</div>
          <p style="margin:0;font-size:15px;color:var(--on-surface-variant)">${esc(v.avoid || '')}</p></div>
      </div>
      <div style="margin-top:16px">${btn({ label: 'Change how we sound', icon: 'edit', small: true, href: '#/ask' })}</div>` })}
    ${block({ title: 'Approved wording', icon: 'format_quote', body:
      (v.messaging || []).map(m => `<div style="margin-bottom:18px">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:7px">
          <span style="font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;
            color:var(--outline)">${esc(m.label)}</span>${pill('Approved', 'ok')}</div>
        <p style="margin:0 0 8px;font-size:14.5px;color:var(--on-surface-variant);max-width:74ch">
          ${esc(m.text)}</p>
        <button type="button" class="btn btn--ghost btn--sm" data-copy-text="${esc(m.text || '')}">${icon('content_copy')}<span data-copy-label>Copy</span></button>
      </div>`).join('') })}`;
  }, { what: 'your brand voice', icon: 'record_voice_over' })}`;
}

export async function photos({ api }) {
  const res = await api.get('brand.kit');
  return `
  ${pageHead({ eyebrow: 'Brand', title: 'Photography',
    sub: 'Your own job photos beat stock every time — they are the single easiest thing you can send us.',
    actions: [{ label: 'Upload photos', kind: 'primary', icon: 'add_a_photo', href: '#/ask' }] })}
  ${note('Snap before-and-after shots on any job and text them to us. We handle the cropping, captions and where they go.')}
  ${liveBody(res, data => {
    const list = (data?.photos && data.photos.length)
      ? data.photos
      : (data?.other || []).filter(o => o.kind === 'image').map(o => ({
          title: o.name, meta: o.size_label, url: o.url
        }));
    if (!list.length) {
      return block({ title: 'Your photos', icon: 'photo_library',
        body: empty({ icon: 'photo_library', title: 'Nothing uploaded yet',
          note: 'Upload job photos to see them organised here.' }) });
    }
    return block({ title: 'Your photos', icon: 'photo_library', body:
      `<div class="media">${list.map(mediaCard).join('')}</div>` });
  }, { what: 'your photos', icon: 'photo_library' })}`;
}

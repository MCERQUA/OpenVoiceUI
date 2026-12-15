/* api.js — Live-only /api/biz/v1/takeoff client (zero fixture fallback, zero browser storage). */

const API_BASE = (globalThis.JAMBOT_TAKEOFF && globalThis.JAMBOT_TAKEOFF.apiBase) || '/api/biz/v1/takeoff';
const CHUNK_BYTES = 8 * 1024 * 1024; // 8 MB parts (<= 16 MB contract cap, safe under Cloudflare 100 MB ceiling)

// Ephemeral in-memory session key per browser tab (zero localStorage/sessionStorage/cookies)
const SESSION_KEY = 'tk-' + Math.random().toString(36).slice(2) + Date.now().toString(36);

export function getSessionKey() {
  return SESSION_KEY;
}

export class ApiError extends Error {
  constructor(status, code, message, data = null) {
    super(message || code || `HTTP ${status}`);
    this.status = status;
    this.code = code || 'error';
    this.data = data;
  }
}

async function rawFetch(path, opts = {}) {
  const fetcher = typeof globalThis.authFetch === 'function' ? globalThis.authFetch : fetch;
  const headers = Object.assign({}, opts.headers || {});
  const res = await fetcher(`${API_BASE}${path}`, Object.assign({ credentials: 'same-origin' }, opts, { headers }));
  let body = null;
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) {
    try { body = await res.json(); } catch (_) { body = null; }
  }
  if (!res.ok) {
    const code = (body && (body.error || body.code)) || `http_${res.status}`;
    const msg = (body && body.message) || `Request failed (${res.status})`;
    throw new ApiError(res.status, code, msg, body);
  }
  return body;
}

export function listJobs() {
  return rawFetch('/jobs');
}

export function getJob(job) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}`);
}

export function getRevisionDetail(job, rev, expectedHash = null) {
  const qs = expectedHash ? `?expected_revision_hash=${encodeURIComponent(expectedHash)}` : '';
  return rawFetch(`/jobs/${encodeURIComponent(job)}/rev/${encodeURIComponent(rev)}${qs}`);
}

export function getJobStatus(job) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/status`);
}

export function getJobState(job) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/state`);
}

export function saveJobState(job, payload) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/state`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function getViewState() {
  return rawFetch('/view-state');
}

export function saveViewState(payload) {
  return rawFetch('/view-state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function getMarks(job) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/marks`);
}

export function postMark(job, payload) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/marks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function getProposal(job) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/proposals`);
}

export function postProposal(job, payload) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/proposals`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function postFeedback(job, payload) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function prepareQuoteHandoff(job, payload = {}) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/quote-handoff/prepare`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function commitQuoteHandoff(job, payload) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/quote-handoff/commit`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function createDraftJob(payload) {
  return rawFetch('/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function startJob(job, payload = {}) {
  return rawFetch(`/jobs/${encodeURIComponent(job)}/start`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function proofUrl(job, rev, proofId) {
  return `${API_BASE}/jobs/${encodeURIComponent(job)}/rev/${encodeURIComponent(rev)}/proof/${encodeURIComponent(proofId)}`;
}

export function sheetUrl(job, rev, sheetImageId) {
  return `${API_BASE}/jobs/${encodeURIComponent(job)}/rev/${encodeURIComponent(rev)}/sheet/${encodeURIComponent(sheetImageId)}`;
}

export function modelUrl(job, rev) {
  const qs = rev ? `?rev=${encodeURIComponent(rev)}` : '';
  return `${API_BASE}/jobs/${encodeURIComponent(job)}/model${qs}`;
}

async function sha256Hex(buffer) {
  const digest = await crypto.subtle.digest('SHA-256', buffer);
  return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, '0')).join('');
}

export async function uploadFileChunked(job, file, onProgress = null) {
  const lower = (file.name || '').toLowerCase();
  if (lower.endsWith('.dwg') || lower.endsWith('.dxf')) {
    throw new ApiError(415, 'cad_not_supported', "We can't read DWG/DXF files directly yet — please export a PDF sheet set.");
  }
  const buf = await file.arrayBuffer();
  const fullSha = await sha256Hex(buf);
  const init = await rawFetch(`/jobs/${encodeURIComponent(job)}/files/init`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      filename: file.name,
      total_bytes: buf.byteLength,
      sha256: fullSha,
      chunk_bytes: CHUNK_BYTES,
    }),
  });
  const uploadId = init.upload_id;
  const totalParts = Math.max(1, Math.ceil(buf.byteLength / CHUNK_BYTES));
  const fetcher = typeof globalThis.authFetch === 'function' ? globalThis.authFetch : fetch;
  for (let i = 0; i < totalParts; i++) {
    const start = i * CHUNK_BYTES;
    const slice = buf.slice(start, Math.min(buf.byteLength, start + CHUNK_BYTES));
    const partSha = await sha256Hex(slice);
    const res = await fetcher(
      `${API_BASE}/jobs/${encodeURIComponent(job)}/files/${encodeURIComponent(uploadId)}/part/${i + 1}`,
      {
        method: 'PUT',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/octet-stream',
          'X-Part-Sha256': partSha,
        },
        body: slice,
      },
    );
    if (!res.ok) {
      let body = null;
      try { body = await res.json(); } catch (_) { body = null; }
      throw new ApiError(res.status, (body && body.error) || 'upload_part_failed', (body && body.message) || 'Chunk upload failed', body);
    }
    if (onProgress) onProgress((i + 1) / totalParts);
  }
  return rawFetch(`/jobs/${encodeURIComponent(job)}/files/${encodeURIComponent(uploadId)}/complete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
}

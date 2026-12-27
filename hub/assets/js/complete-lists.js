/* Whole-list reads for counts and joins. Requests and tenant routing remain in api.js.
   Store cursors are decimal row offsets. Files and website leads use offset directly. */
import { ShapeError } from './adapters.js';

function requirePage(valid) {
  if (!valid) throw new Error('Could not verify the complete list. Please refresh and try again.');
}
const count = n => Number.isSafeInteger(n) && n >= 0;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function sameOwner(body, tenant) {
  return object(body) && (body.tenant === undefined || body.tenant === tenant)
    && (body.owner_tenant === undefined || body.owner_tenant === tenant);
}

function checkReply(body, tenant) {
  requirePage(sameOwner(body, tenant) && !body.error && (body.ok === undefined || body.ok === true)
    && !body.partial && !body.stale && !body.truncated);
}

/* One page on its own (no total to verify): the reply must be whole and every row must be this business's. */
export function requireOwnRows(body, data, tenant) {
  checkReply(body, tenant);
  requirePage(Array.isArray(data) && data.every(row => sameOwner(row, tenant)));
}

function appendRows(rows, ids, data, tenant) {
  for (const record of data) {
    requirePage(sameOwner(record, tenant));
    const id = record.id;
    requirePage(count(id) || (typeof id === 'string' && id.trim() !== ''));
    requirePage(!ids.has(String(id)));
    ids.add(String(id));
    rows.push(record);
  }
}

export async function readCompleteList(read, query, kind, tenant, ceiling, key) {
  const limit = Number(query.limit);
  requirePage(count(limit) && limit > 0 && !query.cursor && !query.offset);
  const rows = [], ids = new Set();
  let first, expected;
  // Verify optional counts and continuation flags against the same accumulated rows.
  function progress(body, more, filtered = false) {
    if (body.has_more !== undefined) requirePage(body.has_more === more);
    if (filtered) return;
    for (const n of [body.total, body.total_count]) {
      if (n == null) continue;
      requirePage(count(n) && (expected === undefined || n === expected));
      expected = n;
    }
    if (expected !== undefined) requirePage(more ? rows.length < expected : rows.length === expected);
  }
  function complete() {
    const result = { ...first, [kind]: rows };
    if (first.has_more !== undefined) result.has_more = false;
    if (kind === 'records') result.next_cursor = null;
    if (kind === 'leads' && first.pagination) {
      result.pagination = { ...first.pagination, returned: rows.length, has_more: false };
    }
    return result;
  }
  for (let i = 0; i < ceiling; i++) {
    const offset = rows.length;
    const paging = kind === 'records' ? { cursor: String(offset) } : { offset };
    const result = await read(i ? { ...query, ...paging } : query);
    checkReply(result, tenant);
    if (!i) first = result;
    // The estimates adapter also accepts flat items. Never mask a malformed records field.
    const field = key === 'estimates.list' && !('records' in result) && 'items' in result ? 'items' : kind;
    const data = result[field];
    if (!Array.isArray(data)) throw new ShapeError(key, field);
    requirePage(data.length <= limit);
    appendRows(rows, ids, data, tenant);

    if (kind === 'records') {
      // For a filtered read-through the upstream total includes non-spam rows.
      // Its final, empty page is what proves there are no more matching leads.
      const spam = result.read_through === 'platform-leads' && first.read_through === result.read_through
        && query.where === JSON.stringify({ status: 'spam' });
      const next = result.next_cursor;
      progress(result, next != null, spam);
      if (!spam && result.total != null) requirePage(count(result.total) && result.total === first.total);
      if (next == null) {
        if (i) requirePage(next === null && (data.length > 0 || spam));
        else requirePage(next === null || data.length < limit);
        if (!spam && first.total != null) requirePage(rows.length === first.total);
        return complete();
      }
      requirePage(data.length > 0 && (next === String(rows.length) || next === rows.length));
    } else if (kind === 'files') {
      requirePage(result.limit === limit && result.offset === offset && count(result.total)
        && result.total === first.total && rows.length <= result.total);
      progress(result, rows.length < result.total);
      if (rows.length === result.total) return complete();
      requirePage(data.length > 0);
    } else {
      const meta = result.pagination;
      if (meta === undefined && first.pagination === undefined) {
        // Legacy unpaged responses have no metadata. A full page requires another read.
        progress(result, data.length >= limit);
        if (data.length < limit) return complete();
        continue;
      }
      checkReply(meta, tenant);
      requirePage(object(first.pagination) && typeof meta.has_more === 'boolean'
        && meta.offset === offset && meta.limit === limit && meta.returned === data.length
        && meta.total === first.pagination.total);
      progress(result, meta.has_more);
      progress(meta, meta.has_more);
      if (!meta.has_more) {
        requirePage(!i || data.length > 0);
        return complete();
      }
      requirePage(data.length > 0);
    }
  }
  throw new Error('This list is too large to verify in one read. No partial totals are shown.');
}

export function verifyPipeline([contacts, jobs, contactCount, jobCount], tenant) {
  checkReply(contactCount, tenant);
  checkReply(jobCount, tenant);
  requirePage(contacts.records.length === contactCount?.count && jobs.records.length === jobCount?.count);
  // This is the server's independent GROUP BY, from the same aggregate request as the job total.
  if (jobs.records.length === 0 && jobCount.groups === undefined) return;
  requirePage(Array.isArray(jobCount.groups) && jobCount.groups_truncated === false);
  const stages = new Map();
  for (const job of jobs.records) {
    const stage = job.data?.status ?? null;
    stages.set(stage, (stages.get(stage) || 0) + 1);
  }
  for (const group of jobCount.groups) {
    requirePage(sameOwner(group, tenant) && stages.has(group.key) && stages.get(group.key) === group.count);
    stages.delete(group.key);
  }
  requirePage(stages.size === 0);
}

/* The Hub supplies the route. The shared post feed owns the cards and actions.
   Its page switch normally opens a window with POST /series/tick. In the Hub
   visiting, refreshing and polling a route are reads, never scheduling events. */
const states = ['active', 'paused', 'ended'];
const validId = id => typeof id === 'string' && /^[A-Za-z0-9_.-]{1,100}$/.test(id);
const version = n => Number.isSafeInteger(n) && n > 0;
const sameViewer = (a, b) => a && b && a.by === b.by && a.role === b.role;
const signedOut = () => Object.assign(new Error('Sign in again to view repeating posts.'), { status: 401 });
const invalid = () => new Error('Could not verify the repeating posts. Refresh and try again.');
const uncertain = () => new Error('The server did not confirm the change. Refresh and check before trying again.');

function validCard(c) {
  return validId(c?.id) && version(c.record_version) && states.includes(c.state)
    && typeof c.approved === 'boolean' && Array.isArray(c.platforms)
    && validId(c.source_post) && version(c.source_version)
    && typeof c.preview?.content_hash === 'string' && c.preview.content_hash
    && Array.isArray(c.preview.media)
    && c.preview.media.every(m => typeof m?.src === 'string' && /^\/(?!\/)[^\s"'<>\\]+$/.test(m.src));
}

function checkedList(raw, sort, viewer) {
  if (raw?.you && !sameViewer(raw.you, viewer)) throw signedOut();
  if (!raw?.you || !Array.isArray(raw.series) || raw.sort !== sort
      || !raw.series.every(validCard) || new Set(raw.series.map(c => c.id)).size !== raw.series.length
      || !states.every(s => raw.counts?.[s] === raw.series.filter(c => c.state === s).length)) throw invalid();
  return raw;
}

function confirmed(before, after, op, body) {
  if (!validCard(after) || after.id !== before.id || after.source_post !== before.source_post
      || after.source_version !== before.source_version || after.record_version < before.record_version) return false;
  if (after.preview.content_hash !== before.preview.content_hash
      || (op !== 'remix-next' && after.record_version === before.record_version)) return false;
  switch (op) {
    case 'approve': return after.approved && after.preview.content_hash === body.content_hash;
    case 'state': return after.state === body.state;
    case 'skip-next': return after.skip_next === true;
    case 'reroll': return Number.isFinite(Date.parse(after.next_at))
      && (!body.scheduled_at || Date.parse(body.scheduled_at) === Date.parse(after.next_at));
    case 'remix-next': return validId(after.request_id) && validId(after.post);
    case 'update': return Object.entries(body).every(([key, value]) => after[key] === value);
    default: return false;
  }
}

export function mountRepeating(el, component) {
  const api = component.socBackend?.();
  if (!api || !['list', 'series', 'seriesOp', 'seriesBulk', 'reuse'].every(k => typeof api[k] === 'function')) return false;
  let controller, viewer, latest;
  let recountOnly = false;
  const visible = id => controller.state.series.items.find(c => c.id === id);
  const backend = {
    ...api,
    seriesTick: undefined,
    async list() {
      // After a confirmed action the widget calls loadSeries and recount in
      // parallel. The recount only needs the posts, without a second series GET.
      const refresh = !recountOnly;
      recountOnly = false;
      const raw = await api.list();
      if (viewer && !sameViewer(raw?.you, viewer)) throw signedOut();
      if (!Array.isArray(raw?.posts) || !raw.you?.by || !['owner', 'delegate', 'team', 'agent'].includes(raw.you.role)) throw invalid();
      viewer = raw.you;
      // The shared controller reloads posts on refresh and visibility changes.
      // Its initial Hub mode does not load series until asked explicitly.
      const current = controller.state.series;
      if (refresh && el.isConnected !== false && !current.form && !current.busy) {
        await controller.loadSeries();
        // The outer posts load would otherwise reset a nested 401 to success.
        if (controller.state.gate === 'signin') throw signedOut();
      }
      return raw;
    },
    async series(sort = 'next') {
      // An earlier poll or sort can finish after the user changes the sort.
      const request = api.series(sort).then(raw => checkedList(raw, sort, viewer));
      latest = request;
      try {
        const data = await request;
        return request === latest ? data : latest;
      } catch (err) {
        if (request !== latest) return latest;
        throw err;
      }
    },
    async seriesOp(id, op, body = {}) {
      const before = visible(id);
      if (!before || (op === 'approve' && body.content_hash !== before.preview.content_hash)) throw invalid();
      const after = await api.seriesOp(id, op, body);
      if (!confirmed(before, after, op, body)) throw uncertain();
      recountOnly = true;
      return after;
    },
    async seriesBulk(ids, action) {
      const state = { pause: 'paused', resume: 'active', off: 'ended' }[action];
      if (!state || !ids.length || !ids.every(visible)) throw invalid();
      const receipt = await api.seriesBulk(ids, action);
      const rows = receipt?.results;
      if (!Array.isArray(rows) || rows.length !== ids.length || new Set(rows.map(r => r?.id)).size !== ids.length
          || !rows.every(r => ids.includes(r?.id) && (r.ok === false || (r.ok === true && r.state === state)))
          || receipt.changed !== rows.filter(r => r.ok).length) throw uncertain();
      return receipt;
    },
    async reuse(id, body) {
      if (!controller.state.series.items.some(c => c.source_post === id && !c.source_changed && c.source_version === body.version)) throw invalid();
      const copy = await api.reuse(id, body);
      const state = body.mode === 'remix' ? 'changes_requested' : 'draft';
      if (!validId(copy?.id) || copy.id === id || copy.reused_from !== id || copy.mode !== body.mode
          || (copy.effective_state || copy.state) !== state || (body.mode === 'remix' && !validId(copy.request_id))
          || (body.mode === 'repost' && Date.parse(copy.scheduled_at) !== Date.parse(body.scheduled_at))) throw uncertain();
      recountOnly = true;
      return copy;
    }
  };
  controller = component.mount(el, { variant: 'hub', mode: 'repeating', backend });
  return controller?.state?.mode === 'repeating' && typeof controller.loadSeries === 'function';
}

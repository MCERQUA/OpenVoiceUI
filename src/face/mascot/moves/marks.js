/**
 * The marks behind the movement list: what the server holds, and what was tapped or typed here that it has not confirmed yet.
 *
 * Only the changed field is sent (a tap sends the verdict, typing sends the note) and the server merges it into its file
 * (POST ?merge=1), so an old tab or a second phone cannot blank what it did not touch. No device clock decides anything.
 * A field stays `pending` until the server has answered with it; failures are retried with growing pauses. No DOM in here.
 *
 * request(method, body, { signal, keepalive }) -> the parsed answer, or throws.
 */
export const RETRY_MS = [2000, 5000, 15000, 30000, 60000];
export const LIMIT_MS = 15000;

export function createMarks({ request, changed = () => {}, later = (f, ms) => setTimeout(f, ms), cancel = (t) => clearTimeout(t) }) {
  let server = {}, loaded = false, loading = false, sending = false, failed = false, saved = false, tries = 0, timer = null;
  const pending = {}, about = {};      // id -> { field: value }, id -> { name, group }
  const isObject = (v) => !!v && typeof v === 'object' && !Array.isArray(v);
  const waiting = () => Object.keys(pending).length > 0;

  function limited(method, body, keepalive) {
    const ac = new AbortController();
    let t;
    return new Promise((res, rej) => {
      t = later(() => { ac.abort(); rej(new Error('too slow')); }, LIMIT_MS);
      Promise.resolve(request(method, body, { signal: ac.signal, keepalive })).then(res, rej);
    }).finally(() => cancel(t));
  }
  function again(what) {
    cancel(timer);
    timer = later(what, RETRY_MS[Math.min(tries++, RETRY_MS.length - 1)]);
  }

  async function load() {
    if (loaded || loading) return;
    loading = true; cancel(timer);
    try {
      const d = await limited('GET');
      if (!isObject(d) || (d.marks !== undefined && !isObject(d.marks))) throw new Error('not the marks');
      server = d.marks || {}; loaded = true; failed = false; tries = 0;
    } catch (e) { failed = true; again(load); }
    loading = false; changed();
  }

  const copy = () => Object.fromEntries(Object.entries(pending).map(([id, f]) => [id, { ...f }]));
  const bodyOf = (sent) => JSON.stringify({ updated: new Date().toISOString(), marks: Object.fromEntries(Object.entries(sent).map(([id, f]) => [id, { ...f, ...about[id], at: new Date().toISOString() }])) });
  function confirmed(sent, answer) {
    if (!isObject(answer) || !isObject(answer.marks)) throw new Error('not the marks');
    server = answer.marks;
    for (const [id, fields] of Object.entries(sent)) {
      for (const [k, v] of Object.entries(fields)) if (pending[id] && pending[id][k] === v) delete pending[id][k];
      if (pending[id] && !Object.keys(pending[id]).length) delete pending[id];
    }
  }

  async function flush() {
    if (sending || !loaded || !waiting()) return;
    sending = true; cancel(timer);
    const sent = copy();
    changed();
    try {
      confirmed(sent, await limited('POST', bodyOf(sent)));
      failed = false; tries = 0; saved = true;
    } catch (e) { failed = true; }
    sending = false; changed();
    if (failed) again(flush); else flush();
  }

  /** a tap or a typed note; refused (false) until the marks have been read once, and for no movement */
  function set(id, patch, info) {
    if (!loaded || !id) return false;
    pending[id] = { ...pending[id], ...patch }; about[id] = info;
    changed(); flush();
    return true;
  }
  /** the page is closing or being hidden: send everything unconfirmed in a request that outlives it */
  function leave() {
    if (!waiting()) return;
    const sent = copy();
    Promise.resolve(request('POST', bodyOf(sent), { keepalive: true })).then((a) => { confirmed(sent, a); saved = true; if (!waiting()) failed = false; changed(); }, () => {});
  }
  function retry() { cancel(timer); tries = 0; if (loaded) flush(); else load(); }

  return {
    load, set, leave, retry,
    of: (id) => ({ verdict: '', note: '', ...server[id], ...pending[id] }),
    all: () => Object.fromEntries(Object.keys({ ...server, ...pending }).map((id) => [id, { ...server[id], ...pending[id] }])),
    isPending: (id, field) => !!pending[id] && field in pending[id],
    state: () => ({ loaded, failed, waiting: waiting(), saved }),
  };
}

/** what the page says about saving: { text, bad } (bad = stays on screen with a Try again button) */
export function saveLine({ loaded, failed, waiting, saved }) {
  if (!loaded) return failed ? { text: 'Your marks could not be read yet. Check your connection, or sign in again.', bad: true } : { text: 'Reading your marks', bad: false };
  if (waiting) return failed ? { text: 'Not saved yet. Check your connection, or sign in again.', bad: true } : { text: 'Saving', bad: false };
  return { text: saved ? 'Saved' : '', bad: false };
}

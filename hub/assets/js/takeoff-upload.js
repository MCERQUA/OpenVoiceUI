/* Sending a plan set. A retry continues the same job and sends only the files that are not in yet.
   The kept job belongs to exactly this form with this job name (customer, address), this source and these files:
   a new form, another name or other files start a new job, so two customers can never share one.
   Kept in memory only, as long as the form is on screen. */

import { signInFirst } from './ui.js';

/* asked before the page is left while plans are on their way; sendPlans() stops when the form is gone, so it is true */
export const SENDING_QUESTION = 'Your plans are still being sent. If you leave this page now, the files that are not in yet are not sent. Leave anyway?';

/* two different files called image.jpg must both arrive: the server replaces a file of the same name.
   null when no free name is found within `limit`: the caller says so, nothing is sent. */
export function sendNames(files, limit = files.length + 100) {
  const used = new Set();
  const names = [];
  for (const f of files) {
    const name = String(f.name || ''), dot = name.lastIndexOf('.');
    const stem = dot > 0 ? name.slice(0, dot) : name, ext = dot > 0 ? name.slice(dot) : '';
    let out = name, key = asStored(stem, ext);
    for (let n = 2; used.has(key); n++) {
      if (n > limit) return null;
      // shorten first: the server takes 255 characters and writes 120 of them, and would cut the number off again
      const tail = `-${n}`, chars = Array.from(stem);
      while (chars.length && (chars.length + tail.length + ext.length > 255 || cleaned(chars.join('') + tail).length > 120)) chars.pop();
      const short = chars.join('') + tail;
      out = short + ext;
      key = asStored(short, ext);
    }
    used.add(key);
    names.push(out);
  }
  return names;
}

/* the name the server writes a file under: letters, digits, - and _ only, 120 of them, so "a b.pdf" and "a-b.pdf" are one file there */
const cleaned = stem => stem.normalize('NFKD').replace(/[^\x00-\x7F]/g, '').replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^[-_]+|-+$/g, '');
const asStored = (stem, ext) => ((cleaned(stem).slice(0, 120) || 'plans') + ext).toLowerCase();

/* a file this server will not take, now or on the next try: say what to change, never "press the button again" */
const NAME_REFUSED = new Set(['invalid_filename', 'missing_extension', 'double_extension_refused']);
const LOST_ON_THE_WAY = new Set(['part_sha256_mismatch', 'sha256_mismatch', 'size_mismatch', 'missing_parts', 'empty_part']);
function refusedFile(name, up) {
  const again = 'then choose your files again';
  if (NAME_REFUSED.has(up.code)) {
    const dot = name.lastIndexOf('.'), stem = dot > 0 ? name.slice(0, dot) : name.replace(/^\.+/, ''), ext = dot > 0 ? name.slice(dot) : '.pdf';
    const plain = `${cleaned(stem).slice(0, 80) || 'plans'}${ext}`;
    return `“${name}” can’t be sent under this name. A name may hold letters without accents, numbers, spaces and dashes, and one dot before the ending. Rename the file, for example to “${plain}”, ${again}.`;
  }
  if (up.code === 'magic_bytes_mismatch') return `“${name}” is damaged, or it is not the kind of file its ending says. Open it, save it again as a PDF, ${again}.`;
  if (up.code && up.status >= 400 && up.status < 500 && ![401, 408, 429].includes(up.status) && !LOST_ON_THE_WAY.has(up.code)) {
    return `“${name}” can’t be sent: ${String(up.error).replace(/\.+$/, '')}. Sending it again will not change that. Choose another file, or ask your agent in Ask.`;
  }
  return '';
}

const MAX_JOB_BYTES = 1024 * 1024 * 1024;

const fileKey = f => [f.name, f.size, f.lastModified].join('|');

export async function sendPlans({ api, kept, form, title, notes, sourceRef, files, say }) {
  const key = JSON.stringify([title, sourceRef ? [sourceRef.kind, sourceRef.id] : null, files.map(fileKey)]);
  const names = sendNames(files);
  if (!names) {
    say('Some of these files have the same name and could not be numbered. Rename them, choose the files again and press the button.');
    return { ok: false };
  }
  const waiting = ms => say(`The server is busy. Trying again in ${Math.round(ms / 1000)} seconds…`);
  const busyNow = 'The server is busy right now.';
  const chosen = 'your files are still chosen';
  // the owner was asked and left the page: a file that is not in yet is not sent
  const send = (...request) => (form.isConnected === false ? Promise.reject(new Error('left')) : globalThis.fetch(...request));
  let run = kept.get(form);
  if (!run || run.key !== key) {
    say('Creating draft takeoff…');
    const created = await api.createTakeoffDraft(title, notes, send, { ...(sourceRef ? { sourceRef } : {}), onWait: waiting });
    if (!created.ok || !created.job) {
      say(created.busy ? `${busyNow} Your files are still chosen: wait a minute, then press the button again.`
        : created.status === 401 ? signInFirst(chosen)
        : created.status === 404
        ? 'Plan upload is not active on this server yet — you can send your plans to your agent in Ask.'
        : `Could not create takeoff: ${String(created.error).replace(/\.+$/, '')}. Your files are still chosen; press the button again.`);
      return { ok: false };
    }
    run = { key, job: created.job, sent: new Set() };
    kept.set(form, run);
  }
  for (let i = 0; i < files.length; i++) {
    if (run.sent.has(i)) continue;
    say(`Uploading ${names[i]} (${i + 1} of ${files.length})…`);
    const up = await api.uploadTakeoffFile(run.job, files[i], send, names[i], waiting);
    if (!up.ok) {
      const failed = `Upload failed for ${names[i]}: ${String(up.error).replace(/\.+$/, '')}.`;
      const inSoFar = `${run.sent.size} of ${files.length} files are in`;
      // a takeoff that takes no more files, also because unfinished tries still hold its room for some hours:
      // the next press starts a new one. A file or a set that is too big by itself would only fail there again.
      const setTooBig = files.reduce((sum, f) => sum + (f.size || 0), 0) > MAX_JOB_BYTES;
      const full = up.code === 'too_many_open_uploads' || up.code === 'job_size_limit_exceeded';
      const refused = refusedFile(names[i], up);
      if (up.status === 401) say(`${signInFirst(chosen)} ${inSoFar}.`);
      else if (up.busy) say(`${busyNow} ${inSoFar} and your files are still chosen: wait a minute, then press the button again to send the rest.`);
      else if (up.code === 'file_too_large' || (up.code === 'job_size_limit_exceeded' && setTooBig)) say(`${failed} ${inSoFar}. Choose smaller or fewer files.`);
      else if (full || up.status === 404 || up.status === 409) {
        kept.delete(form);
        say(`${failed} This takeoff can't take more files. Press the button again: a new one starts and all ${files.length} files are sent.`);
      } else if (refused) say(refused);
      else say(`${failed} ${inSoFar}; press the button again to send the rest.`);
      return { ok: false };
    }
    run.sent.add(i);
  }
  say('Submitting takeoff…');
  const started = await api.startTakeoffJob(run.job, notes, globalThis.fetch, waiting);
  if (!started.ok) {
    say(started.busy ? `${busyNow} Your files are in: wait a minute, then press the button again.`
      : started.status === 401 ? signInFirst('your files are in')
      : `Could not start takeoff: ${started.error}. Your files are in; press the button again.`);
    return { ok: false };
  }
  kept.delete(form);
  const job = started.data?.job || run.job;
  return {
    ok: true,
    job,
    message: started.data?.next_step_plain || "Received — we'll start as soon as we can.",
    // the server files a plan set it has seen before under the older job
    notice: job === run.job ? '' : `You sent these plans before. ${started.data?.deduped ? 'This is that takeoff.' : 'We are updating that takeoff.'}`
  };
}

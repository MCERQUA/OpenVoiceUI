// songJobs.js — every song being made right now, whoever started it.
//
// The page used to follow one job: the one its own tag started. A song asked for by
// the agent through the API, by another tab or by another device showed nothing, and a
// second song stopped the page following the first.
//
// Three sources fill one Map: this page's own submits (follow), `song_job` frames on the
// push socket (onFrame) and GET /api/suno?action=active on load and on every reconnect
// (sync). A status poll every POLL_MS is the fallback, only while the page is visible:
// it also is what makes the server collect a song when Suno's webhook does not arrive.
//
// Nothing here touches browser storage or the DOM. All dependencies are passed in so
// node can test it (tests/js/song-jobs.test.js).

// Matches ACTIVE_JOB_MAX_AGE_S in routes/suno.py.
export const MAX_AGE_MS = 15 * 60 * 1000;
export const POLL_MS = 10000;
const TITLE_MAX = 40;
const SETTLED_MAX = 100;

const short = (t) => (t.length > TITLE_MAX ? `${t.slice(0, TITLE_MAX - 3)}...` : t);

export class SongJobs {
    constructor({
        getActive,              // () => Promise<[{job_id, title, kind, elapsed_seconds}]>
        getStatus,              // (jobId) => Promise<status answer>
        show,                   // (text | null) => draw or hide the banner (text, never HTML)
        onDone = () => {},      // ({id, title, kind, own})
        onFailed = () => {},    // ({id, title, kind, own, reason})
        onStale = () => {},     // songs may have changed without us being told
        isVisible = () => true,
        setRepeat = (fn, ms) => { const id = setInterval(fn, ms); return () => clearInterval(id); },
        now = () => Date.now(),
    }) {
        Object.assign(this, { getActive, getStatus, show, onDone, onFailed, onStale, isVisible, setRepeat, now });
        this.jobs = new Map();
        this._settled = [];
        this._cancelTick = null;
        this._notice = null;
        this._lastPoll = 0;
        this._polling = false;
        this._syncing = null;
        this._syncAgain = false;
    }

    // A song THIS page asked for: it is the page that says when it is ready.
    follow(id, info = {}) {
        this._add(id, info, true);
    }

    onFrame(frame) {
        const id = frame && frame.job_id;
        if (!id) return;
        if (frame.event === 'started') this._add(id, frame, false);
        else if (frame.event === 'done') this._done(id, frame);
        else if (frame.event === 'failed') this._failed(id, frame);
    }

    // The push socket is (re)connected. After a drop, a song may have started AND
    // finished unseen, so a reconnect refreshes the lists too.
    connected(reconnect) {
        if (reconnect) this.onStale();
        return this.sync();
    }

    sync() {
        if (this._syncing) {
            this._syncAgain = true;
            return this._syncing;
        }
        this._syncing = (async () => {
            do {
                this._syncAgain = false;
                await this._syncOnce();
            } while (this._syncAgain);
        })().finally(() => { this._syncing = null; });
        return this._syncing;
    }

    // A short line that takes the banner over for a while ("ready", "failed").
    notice(text, ms) {
        this._notice = { text, until: this.now() + ms };
        this._render();
    }

    tick() {
        for (const job of [...this.jobs.values()]) {
            if (this.now() - job.startedAt < MAX_AGE_MS) continue;
            this.jobs.delete(job.id);
            if (job.own) {
                this._notice = { text: 'Song timed out. Check the Generated playlist.', until: this.now() + 8000 };
            }
        }
        if (this.jobs.size && this.isVisible() && this.now() - this._lastPoll >= POLL_MS) this.poll();
        this._render();
    }

    async poll() {
        if (this._polling) return;
        this._polling = true;
        this._lastPoll = this.now();
        try {
            for (const id of [...this.jobs.keys()]) await this._check(id);
        } finally {
            this._polling = false;
        }
    }

    async _syncOnce() {
        // Only jobs known BEFORE the request can be judged by their absence from it.
        const before = [...this.jobs.keys()];
        let active;
        try {
            active = await this.getActive();
        } catch (e) {
            return;
        }
        if (!Array.isArray(active)) return;
        for (const j of active) this._add(j.job_id, j, false);
        const running = new Set(active.map((j) => j.job_id));
        for (const id of before) {
            if (!running.has(id)) await this._check(id);
        }
    }

    async _check(id) {
        if (!this.jobs.has(id)) return;
        let data;
        try {
            data = await this.getStatus(id);
        } catch (e) {
            return;
        }
        if (!data || !this.jobs.has(id)) return;
        if (data.action === 'complete' || data.status === 'complete') {
            this._done(id, data);
        } else if (data.action === 'failed' || data.status === 'failed') {
            this._failed(id, data);
        } else if (data.status === 'not_found' || data.status === 'no_jobs') {
            // The server restarted; the song may still be saved by Suno's webhook.
            this.jobs.delete(id);
            this.onStale();
            this._render();
        }
    }

    _add(id, info, own) {
        if (!id || this._settled.includes(id)) return;
        const known = this.jobs.get(id);
        if (known) {
            known.own = known.own || own;
            known.title = known.title || info.title || '';
        } else {
            this.jobs.set(id, {
                id,
                own,
                title: info.title || '',
                kind: info.kind || 'song',
                startedAt: this.now() - (Number(info.elapsed_seconds) || 0) * 1000,
            });
            if (this.jobs.size === 1) this._lastPoll = this.now();
        }
        this._render();
    }

    // One ending per job, however many of frame / poll / sync report it.
    _settle(id, info) {
        if (this._settled.includes(id)) return null;
        this._settled.push(id);
        if (this._settled.length > SETTLED_MAX) this._settled.shift();
        const job = this.jobs.get(id) || { id, own: false, title: '', kind: 'song' };
        this.jobs.delete(id);
        return { id, own: job.own, title: info.title || job.title, kind: info.kind || job.kind };
    }

    _done(id, info) {
        const job = this._settle(id, info);
        if (!job) return;
        this.onDone(job);
        this._render();
    }

    _failed(id, info) {
        const job = this._settle(id, info);
        if (!job) return;
        this.onFailed({ ...job, reason: info.reason || info.response || '' });
        this._render();
    }

    _text() {
        if (this._notice && this.now() < this._notice.until) return this._notice.text;
        this._notice = null;
        if (!this.jobs.size) return null;
        if (this.jobs.size > 1) return `Making ${this.jobs.size} songs`;
        const job = this.jobs.values().next().value;
        const what = job.title ? `'${short(job.title)}'` : `a ${job.kind === 'jingle' ? 'jingle' : 'song'}`;
        return `Making ${what} (${Math.max(0, Math.floor((this.now() - job.startedAt) / 1000))}s)`;
    }

    _render() {
        const text = this._text();
        this.show(text);
        if (text !== null && !this._cancelTick) {
            this._cancelTick = this.setRepeat(() => this.tick(), 1000);
        } else if (text === null && this._cancelTick) {
            this._cancelTick();
            this._cancelTick = null;
        }
    }
}

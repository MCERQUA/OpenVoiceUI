// Song manager popup: tick many songs, one tap, done.
// All state lives on the server (/api/music/manage, /api/music/playlists); this module
// only holds what is on screen. Song titles are user text: they are only ever set with
// textContent, never as HTML.

const ICONS = {
    search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/>',
    play: '<path d="M8 5l11 7-11 7z" fill="currentColor"/>',
    pause: '<path d="M8 5v14M16 5v14" stroke-width="3.2"/>',
    more: '<path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3.6"/>',
    check: '<path d="M5 12.5l4.5 4.5L19 7.5" stroke-width="3"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    note: '<path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>',
    drag: '<path d="M5 8h14M5 12h14M5 16h14"/>',
};
const icon = (name) =>
    `<svg class="sm-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ` +
    `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;

const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
};
const button = (cls, label, iconName) => {
    const b = el('button', cls);
    b.type = 'button';
    if (iconName) b.innerHTML = icon(iconName);
    if (label) b.appendChild(el('span', '', label));
    return b;
};
const plural = (n) => `${n} song${n === 1 ? '' : 's'}`;

const toSeconds = (s) => Number(s.duration_seconds) || 0;
const toTime = (s) => {
    const v = s.created;
    if (typeof v === 'number') return v < 1e12 ? v * 1000 : v;
    return Date.parse(v) || 0;
};
const formatLength = (sec) => sec ? `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, '0')}` : '';
const formatDate = (ms) => {
    if (!ms) return '';
    const d = new Date(ms);
    const opts = { month: 'short', day: 'numeric' };
    if (d.getFullYear() !== new Date().getFullYear()) opts.year = 'numeric';
    return d.toLocaleDateString(undefined, opts);
};

const pathOf = (url) => {
    try { return decodeURIComponent(new URL(url, location.href).pathname); } catch (_) { return ''; }
};

/**
 * hooks: { base, playSong(song), pauseSong(), resumeSong(), currentSrc(), isPlaying(),
 *          audios: [HTMLAudioElement], onRemoved(deletedSongs), onPlaylists(playlists) }
 */
export function createSongManager(hooks) {
    const base = hooks.base || '';
    let playlists = [];
    let songs = [];
    let byId = new Map();
    let view = 'all';
    let query = '';
    let sort = 'newest';
    let visible = [];          // songs on screen, in screen order
    let anchorId = null;       // for shift-click ranges
    const selected = new Set();
    const rows = new Map();    // id -> row element (kept between redraws)
    let root = null;           // overlay element while open
    let ui = {};
    let toast = null;
    let toastTimer = null;
    let menu = null;
    let returnFocus = null;
    let chain = Promise.resolve();   // server changes run one at a time, in order
    let pending = 0;
    let loadSeq = 0;
    let loaded = false;
    let dragging = false;
    let shownNotice = '';

    // ── Server ──────────────────────────────────────────────────────────────
    async function api(method, path, body) {
        let res;
        try {
            res = await fetch(base + path, {
                method,
                headers: body ? { 'Content-Type': 'application/json' } : undefined,
                body: body ? JSON.stringify(body) : undefined,
            });
        } catch (_) {
            throw new Error('The server could not be reached.');
        }
        let data = null;
        try { data = await res.json(); } catch (_) { /* not JSON */ }
        if (!res.ok || !data) {
            const why = res.status >= 500 ? 'Please try again in a moment.'      // what broke inside it says nothing to him
                : data && typeof data.error === 'string' ? data.error
                : res.status === 401 || res.status === 403 ? 'Please sign in again.'
                : 'The server did not accept that.';
            throw new Error(why);
        }
        return data;
    }

    async function load() {
        const seq = ++loadSeq;
        const data = await api('GET', '/api/music/manage');
        // A newer load, or a change still on its way to the server, wins over this answer.
        if (seq !== loadSeq || pending > 0 || dragging) return;
        playlists = data.playlists || [];
        songs = data.songs || [];
        index();
        loaded = true;
        hooks.onPlaylists?.(playlists);
        render();
        if (data.notice && data.notice !== shownNotice) say((shownNotice = data.notice));
    }

    function index() {
        byId = new Map(songs.map((s) => [s.id, s]));
        for (const id of selected) if (!byId.has(id)) selected.delete(id);
        for (const id of rows.keys()) if (!byId.has(id)) rows.delete(id);
        if (!playlists.some((p) => p.id === view)) view = 'all';
    }

    const reload = () => load().catch((e) => say(e.message));

    // ── Model ───────────────────────────────────────────────────────────────
    const playlist = (id) => playlists.find((p) => p.id === id);
    const userPlaylists = () => playlists.filter((p) => p.kind === 'user');
    const isUserView = () => playlist(view)?.kind === 'user';

    function inView(song, id) {
        if (id === 'deleted') return song.place === 'deleted';
        if (id === 'other') return song.place === 'other';
        if (id === 'all') return song.place === 'all';
        return song.place !== 'deleted' && (song.playlists || []).includes(id);
    }
    const countOf = (id) => songs.reduce((n, s) => n + (inView(s, id) ? 1 : 0), 0);

    function sortedView() {
        let list = songs.filter((s) => inView(s, view));
        const q = query.trim().toLowerCase();
        if (q) {
            const words = q.split(/\s+/);
            list = list.filter((s) => {
                const hay = `${s.title || s.filename} ${s.artist || ''} ${s.genre || ''}`.toLowerCase();
                return words.every((w) => hay.includes(w));
            });
        }
        const title = (s) => s.title || s.filename;
        if (sort === 'custom' && isUserView()) {
            const pos = new Map((playlist(view).songs || []).map((id, i) => [id, i]));
            list.sort((a, b) => (pos.get(a.id) ?? 1e9) - (pos.get(b.id) ?? 1e9));
        } else if (sort === 'title') {
            list.sort((a, b) => title(a).localeCompare(title(b)));
        } else if (sort === 'length') {
            list.sort((a, b) => toSeconds(b) - toSeconds(a) || title(a).localeCompare(title(b)));
        } else {
            list.sort((a, b) => toTime(b) - toTime(a) || title(a).localeCompare(title(b)));
        }
        return list;
    }

    // Change the local copy the way the server will, so rows leave at once.
    function applyLocally(body) {
        for (const id of body.songs) {
            const s = byId.get(id);
            if (!s) continue;
            let lists = (s.playlists || []).slice();
            const add = (to) => {
                if (to === 'other') { s.place = 'other'; lists = []; return; }
                if (s.place === 'other') s.place = 'all';
                if (to !== 'all' && !lists.includes(to)) {
                    lists.push(to);
                    const p = playlist(to);
                    if (p?.songs && !p.songs.includes(id)) p.songs.push(id);
                }
            };
            switch (body.action) {
                case 'add': add(body.to); break;
                case 'move': lists = lists.filter((x) => x !== body.from); add(body.to); break;
                case 'remove': lists = lists.filter((x) => x !== body.from); break;
                case 'other': add('other'); break;
                case 'unother': s.place = 'all'; break;
                case 'delete': s.place = 'deleted'; break;
                case 'restore': s.place = 'all'; break;
                case 'rename': s.title = body.title; break;
            }
            s.playlists = lists;
        }
    }

    const snapshot = () => ({
        songs: songs.map((s) => ({ ...s, playlists: (s.playlists || []).slice() })),
        playlists: playlists.map((p) => ({ ...p, songs: p.songs && p.songs.slice() })),
    });
    function restoreSnapshot(snap) {
        songs = snap.songs;
        playlists = snap.playlists;
        index();
        render();
    }

    // ── Actions ─────────────────────────────────────────────────────────────
    function queue(job) {
        pending++;
        const run = chain.then(job).finally(() => { pending--; });
        chain = run.catch(() => {});
        return run;
    }

    function act(body, message, { keepSelection = false } = {}) {
        if (!body.songs.length) return;
        const snap = snapshot();
        const gone = body.action === 'delete' ? body.songs.map((id) => byId.get(id)).filter(Boolean) : [];
        applyLocally(body);
        if (!keepSelection) selected.clear();
        render();
        hooks.onPlaylists?.(playlists);

        const done = queue(() => api('POST', '/api/music/manage', body));
        say(message, () => undo(done));
        done.then((res) => {
            if (gone.length) {
                const refused = new Set((res.skipped || []).map((x) => x.id));
                hooks.onRemoved?.(gone.filter((s) => !refused.has(s.id)).map((s) => ({
                    ...s,
                    // no other live song has this file name, so any copy playing under it is this one
                    onlyCopy: !songs.some((x) => x.place !== 'deleted' && x.filename === s.filename),
                })));
            }
            const skipped = res.skipped || [];
            if (skipped.length) {
                const why = skipped[0].reason || 'the server refused';
                say(`${plural(skipped.length)} stayed as before: ${why}`,
                    res.changed ? () => undo(done) : null);
            }
            if (pending === 0) reload();
        }).catch((e) => {
            restoreSnapshot(snap);
            say(`Nothing changed. ${e.message}`);
            reload();
        });
    }

    function undo(done) {
        say('Undoing…');
        done.then((res) => queue(() => api('POST', '/api/music/manage/undo', { undo: res.undo })))
            .then((res) => {
                const skipped = res.skipped || [];
                say(skipped.length ? `Could not undo ${plural(skipped.length)}: ${skipped[0].reason}` : 'Undone');
                return load();
            })
            .catch((e) => { say(`Could not undo. ${e.message}`); reload(); });
    }

    const nameOf = (id) => (id === 'other' ? 'Other' : id === 'all' ? 'All songs' : playlist(id)?.name || 'the playlist');

    function toOther(ids) {
        act({ action: 'other', songs: ids }, `${plural(ids.length)} moved to Other.`);
    }
    function remove(ids) {
        act({ action: 'delete', songs: ids }, `${plural(ids.length)} deleted.`);
    }
    function putBack(ids) {
        act({ action: 'unother', songs: ids }, `${plural(ids.length)} put back in All songs.`);
    }
    function restore(ids) {
        act({ action: 'restore', songs: ids }, `${plural(ids.length)} restored.`);
    }
    function removeFromList(ids) {
        act({ action: 'remove', from: view, songs: ids }, `${plural(ids.length)} removed from ${nameOf(view)}.`);
    }
    function moveTo(ids, to) {
        // From "All songs" a move is an add: the song stays in All songs.
        if (view === 'all') {
            act({ action: 'add', to, songs: ids }, `${plural(ids.length)} added to ${nameOf(to)}.`);
        } else {
            act({ action: 'move', from: view, to, songs: ids }, `${plural(ids.length)} moved to ${nameOf(to)}.`);
        }
    }

    async function createPlaylist(name) {
        const res = await queue(() => api('POST', '/api/music/playlists', { name }));
        const p = { kind: 'user', count: 0, songs: [], ...res.playlist };
        const at = playlists.findIndex((x) => x.kind === 'other');
        playlists.splice(at < 0 ? playlists.length : at, 0, p);
        hooks.onPlaylists?.(playlists);
        render();
        return p;
    }

    function newPlaylistThen(after) {
        askName('New playlist', '', 'Create', async (name) => {
            const p = await createPlaylist(name);
            if (after) after(p);
            else { setView(p.id); say(`Playlist “${p.name}” created.`); }
        });
    }

    function renamePlaylist(p) {
        askName('Rename playlist', p.name, 'Save', async (name) => {
            const old = p.name;
            const url = `/api/music/playlists/${encodeURIComponent(p.id)}`;
            await queue(() => api('PATCH', url, { name }));
            await load();
            say('Playlist renamed.', () => {
                queue(() => api('PATCH', url, { name: old })).then(load)
                    .catch((e) => say(`Could not undo. ${e.message}`));
            });
        });
    }

    function deletePlaylist(p) {
        const snap = snapshot();
        playlists = playlists.filter((x) => x.id !== p.id);
        for (const s of songs) s.playlists = (s.playlists || []).filter((x) => x !== p.id);
        if (view === p.id) { view = 'all'; selected.clear(); }
        render();
        hooks.onPlaylists?.(playlists);
        const done = queue(() => api('DELETE', `/api/music/playlists/${encodeURIComponent(p.id)}`));
        say(`Playlist “${p.name}” deleted. Its songs stay.`, () => undo(done));
        done.then(() => { if (pending === 0) reload(); }).catch((e) => {
            restoreSnapshot(snap);
            say(`Nothing changed. ${e.message}`);
        });
    }

    function renameSong(song) {
        askName('Rename song', song.title || song.filename, 'Save', (title) => {
            act({ action: 'rename', songs: [song.id], title }, 'Song renamed.', { keepSelection: true });
        });
    }

    function saveOrder(listId, order, previous) {
        const p = playlist(listId);
        if (!p) return;
        const url = `/api/music/playlists/${encodeURIComponent(listId)}/order`;
        p.songs = order;
        render();
        queue(() => api('POST', url, { songs: order })).then(() => {
            say('Order saved.', () => {
                const back = playlist(listId);
                if (back) back.songs = previous;
                render();
                queue(() => api('POST', url, { songs: previous }))
                    .then(() => say('Undone'))
                    .catch((e) => { say(`Could not undo. ${e.message}`); reload(); });
            });
        }).catch((e) => {
            const back = playlist(listId);
            if (back) back.songs = previous;
            render();
            say(`Order not saved. ${e.message}`);
        });
    }

    function step(song, delta) {
        const order = sortedView().map((s) => s.id);
        const i = order.indexOf(song.id);
        const j = i + delta;
        if (i < 0 || j < 0 || j >= order.length) return;
        const previous = order.slice();
        [order[i], order[j]] = [order[j], order[i]];
        saveOrder(view, order, previous);
    }

    // ── Listening ───────────────────────────────────────────────────────────
    const isCurrent = (song) => {
        const now = pathOf(hooks.currentSrc() || '');
        return !!now && !!song.url && now === pathOf(song.url);
    };

    function toggleListen(song) {
        if (isCurrent(song)) {
            if (hooks.isPlaying()) hooks.pauseSong(); else hooks.resumeSong();
        } else {
            Promise.resolve(hooks.playSong(song)).catch(() => say('That song could not be played.'));
        }
        syncPlaying();
    }

    function syncPlaying() {
        if (!root) return;
        const playing = hooks.isPlaying();
        for (const s of visible) {
            const row = rows.get(s.id);
            if (!row) continue;
            const current = isCurrent(s);
            const on = current && playing;
            const state = `${current ? 1 : 0}${on ? 1 : 0}`;
            if (row._playState === state) continue;
            row._playState = state;
            row.classList.toggle('current', current);
            const b = row.querySelector('.sm-play');
            b.innerHTML = icon(on ? 'pause' : 'play');
            b.setAttribute('aria-label', `${on ? 'Pause' : 'Play'} ${s.title || s.filename}`);
        }
    }
    for (const a of hooks.audios || []) {
        for (const type of ['play', 'playing', 'pause', 'ended', 'emptied']) a.addEventListener(type, syncPlaying);
    }

    // ── Rows ────────────────────────────────────────────────────────────────
    function buildRow(song) {
        const row = el('li', 'sm-row');
        row.dataset.id = song.id;

        const handle = button('sm-handle', '', 'drag');
        handle.tabIndex = -1;
        const tick = button('sm-tick');
        tick.setAttribute('role', 'checkbox');
        tick.appendChild(el('span', 'sm-box')).innerHTML = icon('check');

        const art = el('span', 'sm-art');
        if (song.artwork) {
            const img = el('img');
            img.loading = 'lazy';
            img.decoding = 'async';
            img.alt = '';
            img.src = song.artwork;
            img.onerror = () => { art.innerHTML = icon('note'); };
            art.appendChild(img);
        } else {
            art.innerHTML = icon('note');
        }

        const text = el('span', 'sm-text');
        text.append(el('span', 'sm-title'), el('span', 'sm-meta'));
        const play = button('sm-play sm-round', '', 'play');
        const more = button('sm-more sm-round', '', 'more');
        more.setAttribute('aria-haspopup', 'menu');
        row.append(handle, tick, art, text, play, more);
        return row;
    }

    function rowFor(song) {
        let row = rows.get(song.id);
        if (row && row._art !== (song.artwork || '')) row = null;
        if (!row) {
            row = buildRow(song);
            row._art = song.artwork || '';
            rows.set(song.id, row);
        }
        const title = song.title || song.filename;
        const meta = [formatLength(toSeconds(song)),
            view === 'deleted' && song.deleted_at
                ? `deleted ${formatDate(toTime({ created: song.deleted_at }))}`
                : formatDate(toTime(song)),
            song.genre && song.genre !== 'Unknown' ? song.genre : ''].filter(Boolean).join(' · ');
        const t = row.querySelector('.sm-title');
        if (t.textContent !== title) {
            t.textContent = title;
            t.title = title;
            row._playState = null;
            row.querySelector('.sm-tick').setAttribute('aria-label', `Select ${title}`);
            row.querySelector('.sm-more').setAttribute('aria-label', `More for ${title}`);
            row.querySelector('.sm-handle').setAttribute('aria-label', `Drag to move ${title}`);
        }
        const m = row.querySelector('.sm-meta');
        if (m.textContent !== meta) m.textContent = meta;
        markRow(row, selected.has(song.id));
        return row;
    }

    function markRow(row, on) {
        row.classList.toggle('ticked', on);
        row.querySelector('.sm-tick').setAttribute('aria-checked', on ? 'true' : 'false');
    }

    // ── Rendering ───────────────────────────────────────────────────────────
    function render() {
        if (!root || dragging) return;
        renderChips();
        const own = isUserView();
        if (!own && sort === 'custom') sort = 'newest';
        ui.sortCustom.hidden = ui.sortCustom.disabled = !own;
        ui.sort.value = sort;

        visible = loaded ? sortedView() : [];
        const scroll = ui.list.scrollTop;
        ui.list.classList.toggle('can-drag', own && sort === 'custom' && !query.trim());
        ui.list.classList.toggle('deleted', view === 'deleted');
        // Move only the rows that are out of place, so a small change stays cheap.
        let at = ui.list.firstChild;
        for (const s of visible) {
            const row = rowFor(s);
            if (row === at) at = at.nextSibling;
            else ui.list.insertBefore(row, at);
        }
        while (at) { const next = at.nextSibling; at.remove(); at = next; }
        ui.list.scrollTop = scroll;

        ui.empty.hidden = visible.length > 0;
        if (!visible.length) {
            ui.empty.textContent = !loaded ? 'Loading songs…'
                : query.trim() ? 'No songs match that search.'
                : view === 'other' ? 'Nothing in Other. Songs you do not care about go here.'
                : view === 'deleted' ? 'Nothing deleted.'
                : own ? 'This playlist is empty. Tick songs in All songs, then choose Move to.'
                : 'No songs yet.';
        }
        renderBar();
        syncPlaying();
    }

    function renderChips() {
        const focused = ui.chips.contains(document.activeElement) ? document.activeElement.dataset.key : null;
        const scrollLeft = ui.chips.scrollLeft;
        ui.chips.textContent = '';
        for (const p of playlists) {
            const wrap = el('span', `sm-chip-wrap${p.id === view ? ' active' : ''}`);
            const chip = button('sm-chip');
            chip.dataset.key = p.id;
            chip.append(el('span', 'sm-chip-name', p.name), el('span', 'sm-chip-count', String(countOf(p.id))));
            chip.setAttribute('aria-pressed', p.id === view ? 'true' : 'false');
            chip.onclick = () => setView(p.id);
            wrap.appendChild(chip);
            if (p.kind === 'user') {
                const more = button('sm-chip-more', '', 'more');
                more.dataset.key = `${p.id}:menu`;
                more.setAttribute('aria-label', `Rename or delete ${p.name}`);
                more.setAttribute('aria-haspopup', 'menu');
                more.onclick = () => openMenu(more, p.name, [
                    { label: 'Rename', run: () => renamePlaylist(p) },
                    { label: 'Delete playlist', danger: true, run: () => deletePlaylist(p) },
                ]);
                wrap.appendChild(more);
            }
            ui.chips.appendChild(wrap);
        }
        if (loaded) {
            const add = button('sm-chip sm-chip-new', 'New', 'plus');
            add.lastChild.appendChild(el('span', 'sm-wide', ' playlist'));
            add.setAttribute('aria-label', 'New playlist');
            add.dataset.key = 'new';
            add.onclick = () => newPlaylistThen();
            ui.chips.appendChild(add);
        }
        ui.chips.scrollLeft = scrollLeft;
        if (focused) ui.chips.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
    }

    function renderBar() {
        const n = selected.size;
        ui.bar.hidden = n === 0;
        const allOn = visible.length > 0 && visible.every((s) => selected.has(s.id));
        const label = allOn ? 'Select none' : 'Select all';
        if (ui.selectAll.textContent !== label) ui.selectAll.textContent = label;
        ui.selectAll.disabled = visible.length === 0;
        if (!n) return;
        let shown = 0;
        for (const s of visible) if (selected.has(s.id)) shown++;
        ui.barCount.textContent = `${n} selected`;
        ui.barHidden.textContent = n > shown ? `${n - shown} not shown` : '';
        const deleted = view === 'deleted';
        ui.bMove.hidden = deleted;
        ui.bOther.hidden = deleted || view === 'other';
        ui.bDelete.hidden = deleted;
        ui.bRemove.hidden = !isUserView();
        ui.bBack.hidden = view !== 'other';
        ui.bRestore.hidden = !deleted;
        // four actions sit two by two on a phone, not three and a stray one
        ui.actions.classList.toggle('four', [...ui.actions.children].filter((b) => !b.hidden).length === 4);
    }

    function setView(id) {
        if (id === view) return;
        closeMenu();
        view = id;
        selected.clear();
        anchorId = null;
        sort = playlist(id)?.kind === 'user' ? 'custom' : (sort === 'custom' ? 'newest' : sort);
        render();
        ui.list.scrollTop = 0;
        const chip = ui.chips.querySelector('.sm-chip-wrap.active');
        chip?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }

    // ── Selecting (never redraws the list) ──────────────────────────────────
    function setTick(id, on) {
        if (on) selected.add(id); else selected.delete(id);
        const row = rows.get(id);
        if (row) markRow(row, on);
    }

    function tickClick(id, shift) {
        const on = !selected.has(id);
        const a = shift && anchorId ? visible.findIndex((s) => s.id === anchorId) : -1;
        const b = visible.findIndex((s) => s.id === id);
        if (a >= 0 && b >= 0) {
            // A range follows the anchor: all ticked, or all unticked.
            const state = selected.has(anchorId);
            for (let i = Math.min(a, b); i <= Math.max(a, b); i++) setTick(visible[i].id, state);
        } else {
            setTick(id, on);
            anchorId = id;
        }
        renderBar();
    }

    // ── Menus and small dialogs ─────────────────────────────────────────────
    function closeMenu() {
        if (!menu) return;
        const { layer, opener } = menu;
        menu = null;
        const hadFocus = layer.contains(document.activeElement);
        layer.remove();
        if (hadFocus && opener?.isConnected) opener.focus({ preventScroll: true });
    }

    // items: [{label, run, danger, keep}] ; keep = the item opens another menu
    function openMenu(opener, heading, items) {
        closeMenu();
        const layer = el('div', 'sm-layer');
        const box = el('div', 'sm-menu');
        box.setAttribute('role', 'menu');
        box.setAttribute('aria-label', heading);
        box.appendChild(el('div', 'sm-menu-head', heading));
        for (const item of items) {
            const b = button(`sm-menu-item${item.danger ? ' danger' : ''}`, item.label);
            b.setAttribute('role', 'menuitem');
            b.onclick = () => { if (!item.keep) closeMenu(); item.run(); };
            box.appendChild(b);
        }
        layer.appendChild(box);
        layer.addEventListener('click', (e) => { if (e.target === layer) closeMenu(); });
        root.appendChild(layer);
        menu = { layer, opener };

        // Desktop: next to the button. Phone: the stylesheet makes it a bottom sheet.
        if (matchMedia('(min-width: 700px)').matches && opener) {
            const r = opener.getBoundingClientRect();
            const w = box.offsetWidth;
            const h = box.offsetHeight;
            box.style.left = `${Math.max(8, Math.min(r.right - w, innerWidth - w - 8))}px`;
            box.style.top = `${r.bottom + h + 8 > innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4}px`;
        }
        box.querySelector('button')?.focus({ preventScroll: true });
    }

    function destinationMenu(opener, ids, heading) {
        const items = userPlaylists()
            .filter((p) => p.id !== view)
            .map((p) => ({ label: p.name, run: () => moveTo(ids, p.id) }));
        items.push({ label: 'New playlist…', run: () => newPlaylistThen((p) => moveTo(ids, p.id)) });
        openMenu(opener, heading, items);
    }

    function songMenu(opener, song) {
        const ids = [song.id];
        const items = [];
        if (view === 'deleted') {
            items.push({ label: 'Restore', run: () => restore(ids) });
        } else {
            items.push({ label: isCurrent(song) && hooks.isPlaying() ? 'Pause' : 'Play', run: () => toggleListen(song) });
            items.push({ label: 'Add to playlist…', keep: true, run: () => {
                const list = userPlaylists().filter((p) => !(song.playlists || []).includes(p.id))
                    .map((p) => ({ label: p.name, run: () => act(
                        { action: 'add', to: p.id, songs: ids }, `1 song added to ${p.name}.`, { keepSelection: true }) }));
                list.push({ label: 'New playlist…', run: () => newPlaylistThen((p) => act(
                    { action: 'add', to: p.id, songs: ids }, `1 song added to ${p.name}.`, { keepSelection: true })) });
                openMenu(opener, 'Add to playlist', list);
            } });
            if (view === 'other') items.push({ label: 'Put back', run: () => putBack(ids) });
            else items.push({ label: 'Move to Other', run: () => toOther(ids) });
            if (isUserView()) {
                items.push({ label: 'Remove from list', run: () => removeFromList(ids) });
                if (sort === 'custom' && !query.trim()) {
                    items.push({ label: 'Move up', run: () => step(song, -1) });
                    items.push({ label: 'Move down', run: () => step(song, 1) });
                }
            }
            items.push({ label: 'Rename', run: () => renameSong(song) });
            items.push({ label: 'Delete', danger: true, run: () => remove(ids) });
        }
        openMenu(opener, song.title || song.filename, items);
    }

    function askName(heading, value, okLabel, onOk) {
        closeMenu();
        const layer = el('div', 'sm-layer sm-layer-dim');
        const form = el('form', 'sm-prompt');
        const label = el('label', '', heading);
        const input = el('input');
        input.type = 'text';
        input.maxLength = 120;
        input.value = value;
        input.autocomplete = 'off';
        label.appendChild(input);
        const error = el('div', 'sm-prompt-error');
        error.setAttribute('role', 'alert');
        const actions = el('div', 'sm-prompt-actions');
        const cancel = button('sm-btn', 'Cancel');
        const ok = button('sm-btn primary', okLabel);
        ok.type = 'submit';
        cancel.onclick = closeMenu;
        actions.append(cancel, ok);
        form.append(label, error, actions);
        form.onsubmit = async (e) => {
            e.preventDefault();
            const name = input.value.trim();
            if (!name) { error.textContent = 'Type a name first.'; return; }
            ok.disabled = true;
            try {
                await onOk(name);
                if (menu?.layer === layer) closeMenu();
            } catch (err) {
                error.textContent = err.message;
                ok.disabled = false;
            }
        };
        layer.appendChild(form);
        root.appendChild(layer);
        menu = { layer, opener: document.activeElement };
        input.focus();
        input.select();
    }

    // ── Message with Undo ───────────────────────────────────────────────────
    function say(text, onUndo) {
        clearTimeout(toastTimer);
        if (!toast) {
            toast = el('div', 'sm-toast');
            toast.setAttribute('role', 'status');
            toast.addEventListener('keydown', (e) => { if (!root) e.stopPropagation(); });
        }
        toast.textContent = '';
        toast.appendChild(el('span', 'sm-toast-text', text));
        if (onUndo) {
            const b = button('sm-toast-undo', 'Undo');
            b.onclick = () => { hideToast(); onUndo(); };
            toast.appendChild(b);
        }
        // Inside the popup while it is open, so it sits above the list and stays reachable by keyboard.
        const home = root ? ui.toastSlot : document.body;
        if (toast.parentNode !== home) home.appendChild(toast);
        toastTimer = setTimeout(hideToast, 10000);
    }
    function hideToast() {
        clearTimeout(toastTimer);
        toast?.remove();
    }

    // ── Drag to reorder (mouse, touch and pen) ──────────────────────────────
    function startDrag(e, handle) {
        if (dragging || (e.pointerType === 'mouse' && e.button !== 0)) return;
        e.preventDefault();
        const row = handle.closest('.sm-row');
        const list = ui.list;
        const listId = view;
        const previous = visible.map((s) => s.id);
        const pointer = e.pointerId;
        let y = e.clientY;
        let raf = 0;
        dragging = true;
        row.classList.add('dragging');
        try { list.setPointerCapture(pointer); } catch (_) { /* pointer already gone */ }

        const place = () => {
            // Step over neighbours whose middle the pointer has passed.
            let prev = row.previousElementSibling;
            while (prev && y < prev.getBoundingClientRect().top + prev.offsetHeight / 2) {
                list.insertBefore(row, prev);
                prev = row.previousElementSibling;
            }
            let next = row.nextElementSibling;
            while (next && y > next.getBoundingClientRect().top + next.offsetHeight / 2) {
                list.insertBefore(row, next.nextElementSibling);
                next = row.nextElementSibling;
            }
        };
        const scroll = () => {
            const r = list.getBoundingClientRect();
            const edge = 60;
            const speed = y < r.top + edge ? -(r.top + edge - y) / 4
                : y > r.bottom - edge ? (y - r.bottom + edge) / 4 : 0;
            if (speed) { list.scrollTop += Math.max(-18, Math.min(18, speed)); place(); }
            raf = requestAnimationFrame(scroll);
        };
        raf = requestAnimationFrame(scroll);

        const move = (ev) => { if (ev.pointerId === pointer) { y = ev.clientY; place(); } };
        const end = (ev) => {
            if (ev.pointerId !== pointer) return;
            cancelAnimationFrame(raf);
            list.removeEventListener('pointermove', move);
            list.removeEventListener('pointerup', end);
            list.removeEventListener('pointercancel', end);
            row.classList.remove('dragging');
            dragging = false;
            const order = Array.from(list.children, (c) => c.dataset.id);
            if (ev.type === 'pointerup' && order.join('\n') !== previous.join('\n')) saveOrder(listId, order, previous);
            else render();
        };
        list.addEventListener('pointermove', move);
        list.addEventListener('pointerup', end);
        list.addEventListener('pointercancel', end);
    }

    // ── The popup ───────────────────────────────────────────────────────────
    function build() {
        const overlay = el('div', 'sm-overlay');
        const dialog = el('div', 'sm-dialog');
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        dialog.setAttribute('aria-label', 'Songs');
        dialog.tabIndex = -1;

        const head = el('div', 'sm-head');
        const h = el('h2', '', 'Songs');
        const searchWrap = el('label', 'sm-search');
        searchWrap.innerHTML = icon('search');
        const search = el('input');
        search.type = 'search';
        search.placeholder = 'Search';
        search.setAttribute('aria-label', 'Search songs');
        search.autocomplete = 'off';
        search.value = query;
        search.oninput = () => { query = search.value; render(); ui.list.scrollTop = 0; };
        searchWrap.appendChild(search);
        const close_ = button('sm-close', 'Close');
        close_.onclick = close;
        head.append(h, searchWrap, close_);

        const chips = el('nav', 'sm-chips');
        chips.setAttribute('aria-label', 'Playlists');

        const main = el('div', 'sm-main');
        const tools = el('div', 'sm-tools');
        const selectAll = button('sm-btn', 'Select all');
        selectAll.onclick = () => {
            const on = !visible.every((s) => selected.has(s.id));
            for (const s of visible) setTick(s.id, on);
            renderBar();
        };
        const sortLabel = el('label', 'sm-sort');
        sortLabel.appendChild(el('span', '', 'Sort'));
        const sortSel = el('select');
        for (const [value, text] of [['custom', 'My order'], ['newest', 'Newest'], ['title', 'Title'], ['length', 'Length']]) {
            const o = el('option', '', text);
            o.value = value;
            sortSel.appendChild(o);
        }
        sortSel.onchange = () => { sort = sortSel.value; render(); ui.list.scrollTop = 0; };
        sortLabel.appendChild(sortSel);
        tools.append(selectAll, sortLabel);

        const list = el('ul', 'sm-list');
        const empty = el('div', 'sm-empty');

        const bar = el('div', 'sm-bar');
        bar.setAttribute('role', 'toolbar');
        bar.setAttribute('aria-label', 'Selected songs');
        const barInfo = el('div', 'sm-bar-info');
        const barCount = el('strong');
        barCount.setAttribute('aria-live', 'polite');
        const barHidden = el('span');
        const bClear = button('sm-btn quiet sm-clear', 'Clear');
        bClear.onclick = () => {
            for (const id of [...selected]) setTick(id, false);
            renderBar();
        };
        barInfo.append(barCount, barHidden, bClear);
        const actions = el('div', 'sm-bar-actions');
        const barButton = (label, cls, run) => {
            const b = button(`sm-btn ${cls}`, label);
            b.onclick = () => run([...selected], b);
            actions.appendChild(b);
            return b;
        };
        const bMove = barButton('Move to…', 'primary', (ids, b) => destinationMenu(b, ids, `Move ${plural(ids.length)} to`));
        const bBack = barButton('Put back', '', putBack);
        const bRestore = barButton('Restore', 'primary', restore);
        const bOther = barButton('Other', '', toOther);
        const bRemove = barButton('Remove from list', '', removeFromList);
        const bDelete = barButton('Delete', 'danger', remove);
        bar.append(barInfo, actions);

        const toastSlot = el('div', 'sm-toast-slot');
        main.append(tools, list, empty, toastSlot, bar);
        const body = el('div', 'sm-body');
        body.append(chips, main);
        dialog.append(head, body);
        overlay.appendChild(dialog);

        list.addEventListener('click', (e) => {
            const row = e.target.closest('.sm-row');
            if (!row) return;
            const song = byId.get(row.dataset.id);
            if (!song || e.target.closest('.sm-handle')) return;
            if (e.target.closest('.sm-play')) toggleListen(song);
            else if (e.target.closest('.sm-more')) songMenu(e.target.closest('.sm-more'), song);
            else tickClick(song.id, e.shiftKey);
        });
        // Shift-click must tick a range, not highlight text.
        list.addEventListener('mousedown', (e) => { if (e.shiftKey) e.preventDefault(); });
        list.addEventListener('pointerdown', (e) => {
            const handle = e.target.closest('.sm-handle');
            if (handle) startDrag(e, handle);
        });

        // Click outside closes; the press must also have started outside.
        let downOutside = false;
        overlay.addEventListener('pointerdown', (e) => { downOutside = e.target === overlay; });
        overlay.addEventListener('click', (e) => { if (downOutside && e.target === overlay) close(); });

        // Keys stay inside the popup, so typing never triggers the app's own shortcuts.
        overlay.addEventListener('keydown', (e) => { e.stopPropagation(); onKey(e); });
        overlay.addEventListener('keyup', (e) => e.stopPropagation());

        ui = { dialog, toastSlot, chips, list, empty, bar, barCount, barHidden, selectAll, sort: sortSel,
            sortCustom: sortSel.options[0], search, bMove, bOther, bDelete, bRemove, bBack, bRestore, actions };
        return overlay;
    }

    function onKey(e) {
        if (e.key === 'Escape') {
            e.preventDefault();
            if (menu) closeMenu(); else close();
            return;
        }
        const scope = menu ? menu.layer : ui.dialog;
        if (menu && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
            const items = [...scope.querySelectorAll('.sm-menu-item')];
            if (items.length) {
                e.preventDefault();
                const i = items.indexOf(document.activeElement);
                items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
            }
            return;
        }
        if (e.key !== 'Tab') return;
        const all = [...scope.querySelectorAll('button, input, select')]
            .filter((n) => !n.disabled && n.tabIndex >= 0 && n.offsetParent !== null);
        if (!all.length) return;
        const first = all[0];
        const last = all[all.length - 1];
        const inside = scope.contains(document.activeElement) && document.activeElement !== ui.dialog;
        if (e.shiftKey && (!inside || document.activeElement === first)) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && (!inside || document.activeElement === last)) { e.preventDefault(); first.focus(); }
    }

    // Focus can fall to the page when a focused button disappears; Escape must still work.
    function onDocumentKey(e) {
        if (root && !root.contains(e.target)) onKey(e);
    }

    function open() {
        if (root) return;
        returnFocus = document.activeElement;
        selected.clear();
        query = '';
        rows.clear();
        root = build();
        document.body.appendChild(root);
        document.addEventListener('keydown', onDocumentKey);
        render();
        ui.dialog.focus({ preventScroll: true });
        load().catch((e) => {
            if (!root) return;
            say(e.message);
            if (!loaded) ui.empty.textContent = `Songs could not be loaded. ${e.message}`;
        });
    }

    function close() {
        if (!root) return;
        closeMenu();
        hideToast();
        document.removeEventListener('keydown', onDocumentKey);
        root.remove();
        root = null;
        ui = {};
        dragging = false;
        rows.clear();
        if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
    }

    /** Playlists for the player's dropdown, without opening the popup. */
    async function refreshPlaylists() {
        if (root) return;
        try { await load(); } catch (e) { console.warn('[SongManager] playlists not loaded:', e.message); }
    }

    /** A song arrived while the popup is open (load() yields to a change in flight). */
    function refresh() {
        if (root) reload();
    }

    return { open, close, refresh, refreshPlaylists, isOpen: () => !!root };
}

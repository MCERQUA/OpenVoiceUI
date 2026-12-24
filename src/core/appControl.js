// appControl.js: an agent acts in this app without a turn that started here ("open the
// desktop" said in a voice room). The server sends one `app_control` frame to ONE window
// (server.py push_app_control). This runs the tags in it and says what really happened,
// so the agent never claims a page or a song that is not there.
//
// Fixed list, existing pages and songs only: CANVAS, CANVAS_MENU, CANVAS_CLOSE, MUSIC_PLAY,
// MUSIC_STOP, MUSIC_NEXT, MUSIC_MINIMIZE, MUSIC_EXPAND. Everything else is left alone and
// reported. All dependencies are passed in so node can test it (tests/js/app-control.test.js).

const TAG = /\[([A-Z_]+)(?::([^\[\]]*))?\]/g;

// The exact page id or nothing: the menu's own search guesses from spoken words, and a wrong page
// on a shared screen is worse than "there is no such page".
function pageOf(name, d) {
    const pages = d.menu.manifest?.pages || {};
    const id = name.replace(/\.html$/, '');
    return Object.prototype.hasOwnProperty.call(pages, id) ? pages[id] : null;
}

async function openPage(name, d) {
    await d.menu.loadManifest();
    let page = pageOf(name, d);
    if (!page) {                                 // written a moment ago: let the server look at the folder first
        await d.syncPages();
        await d.menu.loadManifest();
        page = pageOf(name, d);
    }
    if (!page) return { ok: false, why: `there is no page with the id "${name}"` };
    const file = page.filename;
    Promise.resolve(d.menu.showPage(file)).catch(() => {});      // the page is set at once; the rest is bookkeeping
    const title = page.display_name || file;
    return d.canvas.isVisible && d.canvasSrc().includes(`/pages/${file}`)
        ? { ok: true, note: `page "${title}" is open` }
        : { ok: false, why: `page "${title}" did not open` };
}

async function playMusic(title, d) {
    const r = await d.music.play(title || undefined);
    if (r?.ok) return { ok: true, note: `playing "${r.title}"` };
    return { ok: false, why: r?.why || 'the music did not start' };
}

const RUN = {
    CANVAS: (v, d) => (v ? openPage(v, d) : { ok: false, why: 'no page name' }),
    CANVAS_MENU: (v, d) => {
        d.canvas.showMenu();
        return d.canvas.isVisible ? { ok: true, note: 'the desktop is open' } : { ok: false, why: 'the desktop did not open' };
    },
    CANVAS_CLOSE: (v, d) => {
        d.canvas.hide();
        return d.canvas.isVisible ? { ok: false, why: 'the page did not close' } : { ok: true, note: 'the page is closed' };
    },
    MUSIC_PLAY: playMusic,
    MUSIC_NEXT: (v, d) => playMusic('', d),
    MUSIC_STOP: (v, d) => {
        d.music.stop();
        return d.music.isPlaying ? { ok: false, why: 'the music did not stop' } : { ok: true, note: 'the music is off' };
    },
    MUSIC_MINIMIZE: (v, d) => panel('collapsePanel', 'mini', d),
    MUSIC_EXPAND: (v, d) => panel('expandPanel', 'full', d),
};

function panel(call, state, d) {
    if (d.music.panelState === 'closed') return { ok: false, why: 'the music player is not open' };
    d.music[call]();
    return d.music.panelState === state ? { ok: true, note: 'the music player changed size' }
        : { ok: false, why: 'the music player did not change size' };
}

// -> {ok, note, why}: note = what happened, why = what did not. ok only when every tag worked.
export async function runAppControl(text, d) {
    const note = [];
    const why = [];
    for (const [, name, value] of String(text || '').matchAll(TAG)) {
        let r;
        try {
            r = RUN[name] ? await RUN[name]((value || '').trim(), d) : { ok: false, why: `${name} is not possible this way` };
        } catch (e) {
            r = { ok: false, why: `${name} failed (${e?.name || 'error'})` };
        }
        (r.ok ? note : why).push(r.ok ? r.note : r.why);
    }
    if (!note.length && !why.length) why.push('nothing to do');
    return { ok: why.length === 0, note: note.join(', '), why: why.join(', ') };
}

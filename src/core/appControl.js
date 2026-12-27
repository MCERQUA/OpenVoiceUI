// appControl.js: an agent acts in this app without a turn that started here ("open the
// desktop" said in a voice room). The server sends one `app_control` frame to ONE window
// (server.py push_app_control). This runs the tags in it and says what really happened,
// so the agent never claims a page or a song that is not there.
//
// Fixed list, existing pages and songs only: CANVAS, CANVAS_MENU, CANVAS_CLOSE, MUSIC_PLAY,
// MUSIC_STOP, MUSIC_NEXT, MUSIC_MINIMIZE, MUSIC_EXPAND, DANCE, DANCE_STOP, MOVE, SLEEP, WAKE, RELOAD (this window,
// alone in the frame), and one outside address: a YouTube video (VIDEO below). Everything else is left alone and reported. All dependencies are passed in so
// node can test it (tests/js/app-control.test.js).

const TAG = /\[([A-Z_]+)(?::([^\[\]]*))?\]/g;

// The whole frame, not a part of it: the video tag comes alone, with nothing after the id but autoplay and mute.
const VIDEO = /^\[CANVAS_URL:(https:\/\/www\.youtube\.com\/embed\/[A-Za-z0-9_-]{11}(\?autoplay=1(&mute=1)?)?)\]$/;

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

function openVideo(text, d) {
    const [, url, plays, muted] = VIDEO.exec(text) || [];
    if (!url) return { ok: false, why: 'only a YouTube video, alone, can be opened this way' };
    d.openUrl(url);
    if (!d.canvas.isVisible || d.canvasSrc() !== url) return { ok: false, why: 'the video did not open' };
    // Browsers start a video with sound only on a page somebody has touched since it was opened (one that cannot tell counts as untouched).
    return { ok: true, note: plays && !muted && !d.touched()
        ? 'the video is open, but nobody has touched this screen since the app was opened, so it may wait for a tap'
        : 'the video is open' };
}

// The window loads the app again, for example to get a new version. The answer goes out first (app.js), so "done"
// means: it reloads now. Never into a call, a song or a video: whoever wants that stops them first.
function reloadWindow(text, d) {
    if (text.trim() !== '[RELOAD]') return { ok: false, why: 'the reload has to come alone' };
    if (d.inCall()) return { ok: false, why: 'a call is open or the microphone listens in this window, so it was not reloaded' };
    if (d.music.isPlaying) return { ok: false, why: 'music is playing, so the window was not reloaded' };
    if (d.canvas.isVisible && /^https:\/\/(?:www\.)?youtube(?:-nocookie)?\.com\//.test(d.canvasSrc())) {
        return { ok: false, why: 'a video is open, so the window was not reloaded' };
    }
    d.reload();
    return { ok: true, note: 'the app window reloads now; until somebody touches it again, sound may wait for a tap' };
}

async function playMusic(title, d) {
    const r = await d.music.play(title || undefined);
    if (r?.ok) return { ok: true, note: `playing "${r.title}"` };
    return { ok: false, why: r?.why || 'the music did not start' };
}

// SLEEP and WAKE (d.voice, app.js outsideVoice). The one fixed rule: an outside command never opens a microphone the
// person had switched off. So WAKE works only out of wake-word mode, and SLEEP never starts it without a conversation.
const WAIT_MS = 4000;                                            // the server waits 5 s for the answer
const yes = (note) => ({ ok: true, note });
const no = (why) => ({ ok: false, why });

// -> what `work` resolves to, or 'late'. A browser nobody has touched may never finish opening sound or a microphone.
function within(work, ms) {
    let timer;
    return Promise.race([work, new Promise((done) => { timer = setTimeout(done, ms, 'late'); })])
        .finally(() => clearTimeout(timer));
}

async function goToSleepNow(d) {
    const v = d.voice;
    if (v.talkButton()) return no('push-to-talk is on, so nothing was changed');
    if (!v.open()) {
        return v.listening() || v.paused() ? yes('already asleep')
            : no('no conversation is open and listen mode is off, so the microphone stays off');
    }
    if (v.otherMode()) return no('this voice mode cannot be put to sleep from outside');
    if (v.speaking()) {                                          // not into a sentence: the app does it after the voice
        v.sleepLater();
        return yes('the app is still speaking, it goes to sleep when the voice has finished');
    }
    if (v.answering()) {                                         // nor before his question is answered
        v.sleepLater();
        return yes('an answer is on its way, the app goes to sleep when it is finished');
    }
    const how = await within(v.sleep(), d.waitMs ?? WAIT_MS);
    if (v.open()) return no('the conversation did not end');
    // A detector may call itself listening while the browser still asks for the microphone.
    if (how === 'late') return no('the conversation ended, but the wake word has not started yet, it may still start');
    return v.listening() ? yes('asleep, the conversation ended and the app waits for the wake word')
        : no('the conversation ended, but the wake word did not start');
}

async function wakeNow(d) {
    const v = d.voice;
    if (v.talkButton()) return no('push-to-talk is on, so the microphone stays off');
    if (v.open()) return yes('already awake');
    if (!v.listening()) {
        return no(v.paused() ? 'the app is speaking just now, try again in a moment'
            : 'the app is not in listen mode, so the microphone stays off');
    }
    const until = Date.now() + (d.waitMs ?? WAIT_MS);
    const how = await within(v.wake(), until - Date.now());
    if (how === 'late') return no('the conversation is not open yet, it may still open');
    if (how === 'blocked') return no('the camera did not recognize the person, so the app stays asleep');
    if (how === 'talk button') return no('push-to-talk was switched on meanwhile, so the microphone stays off');
    if (how === 'off') return no('listen mode was switched off meanwhile, so the microphone stays off');
    while (!v.open() && Date.now() < until) await new Promise((r) => setTimeout(r, 100));     // a mode that opens later
    return v.open() ? yes('awake, the conversation is open') : no('the conversation did not open');
}

const RUN = {
    CANVAS: (v, d) => (v ? openPage(v, d) : { ok: false, why: 'no page name' }),
    CANVAS_URL: (v, d, text) => openVideo(text, d),
    CANVAS_MENU: (v, d) => {
        d.canvas.showMenu();
        return d.canvas.isVisible ? { ok: true, note: 'the desktop is open' } : { ok: false, why: 'the desktop did not open' };
    },
    CANVAS_CLOSE: (v, d) => {
        d.canvas.hide();
        return d.canvas.isVisible ? { ok: false, why: 'the page did not close' } : { ok: true, note: 'the page is closed' };
    },
    DANCE: (v, d) => d.character.dance(v),
    DANCE_STOP: (v, d) => d.character.stopDance(),
    MOVE: (v, d) => d.character.move(v),
    RELOAD: (v, d, text) => reloadWindow(text, d),
    SLEEP: (v, d) => goToSleepNow(d),
    WAKE: (v, d) => wakeNow(d),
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
    const all = String(text || '');
    for (const [, name, value] of all.matchAll(TAG)) {
        let r;
        try {
            r = RUN[name] ? await RUN[name]((value || '').trim(), d, all) : { ok: false, why: `${name} is not possible this way` };
        } catch (e) {
            r = { ok: false, why: `${name} failed (${e?.name || 'error'})` };
        }
        (r.ok ? note : why).push(r.ok ? r.note : r.why);
    }
    if (!note.length && !why.length) why.push('nothing to do');
    return { ok: why.length === 0, note: note.join(', '), why: why.join(', ') };
}

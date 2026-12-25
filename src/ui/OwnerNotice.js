/**
 * OwnerNotice.js: what the app says to its owner when something does not work.
 *
 * The reader is a contractor on a phone. Every text is one to three plain sentences: what happened to HIM (his message
 * was not answered, he cannot be heard), why, and what he can do. It must be true. No error text, no code number, no
 * name of an engine or a provider. Nothing in here is ever spoken.
 *
 * app.js puts the exports on window.OwnerNotice.
 */

// ── The microphone ─────────────────────────────────────────────────────────────────────────────────────────

// What a speech provider or the browser reports -> what it means for the owner. null: not the microphone's fault.
export function micKind(error) {
    const name = typeof error === 'string' ? error : (error && error.name) || '';
    if (['not-allowed', 'NotAllowedError', 'PermissionDeniedError', 'SecurityError'].includes(name)) return 'refused';
    if (['no-device', 'audio-capture', 'NotFoundError', 'DevicesNotFoundError', 'OverconstrainedError'].includes(name)) return 'missing';
    if (['NotReadableError', 'TrackStartError', 'AbortError'].includes(name)) return 'taken';
    if (['service-not-allowed', 'language-not-supported'].includes(name)) return 'service';
    return null;
}

const AGAIN = {
    call: 'tap Talk again', ptt: 'hold the button again', wake: 'turn the wake word on again', listen: 'start listening again',
};

const isApple = () => typeof navigator !== 'undefined' && /iPad|iPhone|iPod/.test(navigator.userAgent || '');

// A call or listen mode that is on goes on, and the app tries the microphone again and again: he is asked only for
// what the app cannot do itself. The card goes away as soon as he can be heard again.
function runningText(kind, apple) {
    const now = "I can't hear you right now.";
    switch (kind) {
        case 'refused': return `${now} Allow the microphone for this page, then tap Try again. Or type below.`;
        case 'missing': return `${now} No microphone was found. I keep trying. Connect one, or type below.`;
        case 'taken': return `${now} Another app may be using the microphone. I keep trying. Close it, or type below.`;
        case 'service': return apple
            ? `${now} The phone does not let this page use speech. Turn on Siri and Dictation in Settings, or type below.`
            : `${now} The browser does not let this page use speech. I keep trying. You can type below.`;
        default: return `${now} The microphone does not answer. I keep trying. You can type below.`;
    }
}

// source: what he wanted to do and could not even begin ('call', 'ptt', 'wake', 'listen'), or 'running'
export function micText(kind, source = 'call', apple = isApple()) {
    if (source === 'running') return runningText(kind, apple);
    const again = AGAIN[source] || AGAIN.call;
    const browser = apple ? 'Safari' : 'Chrome';
    switch (kind) {
        case 'refused': return `I can't hear you yet. Allow the microphone for this page, then ${again}. Or type below.`;
        case 'missing': return `I can't hear you yet. No microphone was found. Connect one, then ${again}. Or type below.`;
        case 'taken': return `I can't hear you yet. Another app may be using the microphone. Close it, then ${again}. Or type below.`;
        case 'unsupported': return `I can't hear you here. This browser cannot turn speech into words. Open this page in ${browser}, or type below.`;
        case 'service': return apple
            ? 'I can\'t hear you yet. The phone does not let this page use speech. Turn on Siri and Dictation in Settings, or type below.'
            : `I can't hear you here. This browser does not let this page use speech. Open this page in ${browser}, or type below.`;
        default: return `I can't hear you yet. The microphone did not start. Try again, or type below.`;
    }
}

// Asking the same browser again cannot help when it has no speech at all. What is on tries by itself; only a
// permission has to come from him.
export const micCanRetry = (kind, source = 'call') => kind !== 'unsupported' && (source !== 'running' || kind === 'refused');

// Some providers say "not allowed" for every failure. Where the browser says the page IS allowed, ask it once for the
// real reason (that cannot open a question to the owner). Otherwise the first answer stands.
export async function micReason(kind) {
    if (kind !== 'refused' && kind !== 'unknown') return kind;
    try {
        const state = (await navigator.permissions.query({ name: 'microphone' })).state;
        if (state === 'denied') return 'refused';
        if (state !== 'granted') return kind;
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((t) => t.stop());
        return kind === 'refused' ? 'unknown' : kind;   // it is allowed and it opens: something else was wrong
    } catch (e) {
        return micKind(e) || kind;
    }
}

const CARD = 'owner-card';

// The one card on the screen. A second problem changes its words, it never adds a second card.
export function showMicCard(kind, { source = 'call', onRetry = null, onType = null } = {}) {
    let card = document.getElementById(CARD);
    if (!card) {
        card = document.createElement('div');
        card.id = CARD;
        card.className = 'owner-card';
        card.setAttribute('role', 'alert');
        document.body.appendChild(card);
    }
    card.setAttribute('data-about', `${kind} ${source}`);
    card.textContent = '';
    const text = document.createElement('p');
    text.className = 'owner-card-text';
    text.textContent = micText(kind, source);
    card.appendChild(text);
    const row = document.createElement('div');
    row.className = 'owner-card-actions';
    const button = (label, cls, run) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = `owner-btn ${cls}`.trim();
        b.textContent = label;
        b.addEventListener('click', () => { hideMicCard(); run?.(); });
        row.appendChild(b);
    };
    if (onRetry && micCanRetry(kind, source)) button('Try again', 'primary', onRetry);
    button('Type instead', '', onType);
    card.appendChild(row);
    return card;
}

export function hideMicCard() {
    document.getElementById(CARD)?.remove();
}

// Is there a card; with kind and source: does it say just this?
export function micCardShown(kind = null, source = 'call') {
    const card = document.getElementById(CARD);
    return !!card && (!kind || card.getAttribute('data-about') === `${kind} ${source}`);
}

// ── An answer that did not come ────────────────────────────────────────────────────────────────────────────

const WHY = {
    offline: 'You have no internet connection right now.',
    away: 'The app cannot reach its server right now.',
    server: 'The app had a problem on its side.',
    many: 'Too many messages came in a short time. Wait a minute first.',
    busy: 'The assistant is busy right now.',
    room: 'The assistant ran out of room before it could answer. A shorter question can help.',
    slow: 'It took longer than the app can wait.',
    assistant: 'The assistant had a problem.',
    signedout: 'You are signed out.',
    long: 'It is too long. Send it in smaller parts.',
    short: 'It is too short to understand. Write a few more words.',
    refused: 'The app could not use it.',
    hungup: 'You ended the call before the answer came.',
    replaced: 'You sent a new message before the answer came.',
    stopped: 'You stopped this answer.',
    // The server lets the work run on when only this connection broke, and brings a finished answer later.
    quiet: 'Nothing came back for 5 minutes. The answer may still show up here later.',
    cut: 'The connection was cut. The answer may still show up here, so wait a moment before you try again.',
    empty: 'The assistant sent nothing back.',
};
const NO_RETRY = ['long', 'short'];            // the same text would fail the same way
const HIS_DOING = ['hungup', 'replaced', 'stopped'];      // he knows; nothing opens for it
// The app's own first line in a call: only what will also stop his next message is worth a word.
const GREETING = ['offline', 'away', 'server', 'many', 'busy', 'slow', 'assistant', 'signedout'];

// What the server's stream says ({type:'error', code}) -> kind.
export const streamKind = (code) => ({ busy: 'busy', budget: 'room', timeout: 'slow' })[code] || 'assistant';

// A request that failed -> kind. `accepted`: the server had already begun to answer.
export function failureKind({ status = 0, accepted = false, length = 0, online = true } = {}) {
    if (status === 401 || status === 403) return 'signedout';
    if (status === 429) return 'many';
    if (status === 413 || (status === 400 && length > 100000)) return 'long';
    if ([502, 503, 504].includes(status) || (status >= 520 && status < 530)) return 'away';
    if (status >= 500) return 'server';
    if (status >= 400) return 'refused';
    if (accepted) return 'cut';
    return online === false ? 'offline' : 'away';
}

// kind -> { text, retry, signIn, open }, or null when there is nothing to say.
//   greeting  the app's own first line failed, the owner has not said anything yet
//   partly    some of the answer is on the screen
//   open      he has to do something about it: the transcript opens for it
export function answerText(kind, { greeting = false, partly = false } = {}) {
    if (kind === 'undelivered') {
        return { text: 'Your message may not have reached the assistant.', retry: true, signIn: false, open: true };
    }
    if (greeting && !GREETING.includes(kind)) return null;
    const why = WHY[kind] || WHY.assistant;
    const lead = greeting || kind === 'stopped' ? '' : partly ? 'Your message was not fully answered. ' : 'Your message was not answered. ';
    return {
        text: lead + why,
        retry: !greeting && !NO_RETRY.includes(kind),
        signIn: kind === 'signedout',
        open: !HIS_DOING.includes(kind),
    };
}

export const FAILURE_KINDS = Object.keys(WHY);

// Added to "You stopped this answer." when the server did not say that the work ended there too.
export const STILL_WORKING = 'The assistant may still finish work it had begun.';

// ── A song that was not made ────────────────────────────────────────────────────────────────────────────────────────

// Without `why` the server said no, or the work failed later: the assistant has the facts and says it in its own words
// with the next answer (routes/suno.py, failed_songs_queue). `why`, a kind from failureKind: the order did not get
// through, so nobody could tell the assistant and the line has to be enough.
export function songText({ kind = 'song', title = '', why = '' } = {}) {
    const name = `Your ${kind === 'jingle' ? 'jingle' : 'song'}${title ? ` "${title}"` : ''}`;
    if (!why) return `${name} was not made. Ask the assistant about it.`;
    const next = { signedout: 'Sign in again, then ask for it once more.', many: 'Then ask for it again.' }[why] || 'Ask for it again later.';
    return `${name} ${why === 'away' ? 'may not have been' : 'was not'} ordered. ${WHY[why] || WHY.server} ${next}`;
}

// ── A file that was not sent ───────────────────────────────────────────────────────────────────────────────

// The most the server takes for one file: _MAX_UPLOAD_BYTES in routes/static_files.py. From somebody who is not signed
// in, also when his sign-in has run out: ANON_MAX_FILE_BYTES in services/upload_gate.py. A test compares them.
export const MAX_UPLOAD_MB = 100;
export const SIGNED_OUT_MB = 25;
export const tooLarge = (file) => file.size > MAX_UPLOAD_MB * 1024 * 1024;

// The same file will be refused every time: too large, or a kind the app does not take.
export const neverTaken = (err) => err.status === 415 || (err.status === 413 && err.code !== 'anon_too_large');

// status and code: what the server answered (0: nothing). name: the file as he knows it.
export function uploadText(status, name, online = true, code = '') {
    if (code === 'anon_too_large') return `${name} was not sent. You are signed out, and then a file can be up to ${SIGNED_OUT_MB} MB only. Sign in again, then send it once more.`;
    if (status === 413) return `${name} is too large. A file can be up to ${MAX_UPLOAD_MB} MB.`;
    if (status === 415) return `${name} was not sent. The app does not take files of this kind.`;
    if (status === 401 || status === 403 || code === 'anon_daily_limit') return `${name} was not sent. You are signed out. Sign in again, then send it once more.`;
    if (status === 507) return `${name} was not sent. There is no room for it on the server right now. Tell the assistant.`;
    if (status === 429) return `${name} was not sent. Too much came in a short time. Wait a minute, then send it once more.`;
    if (status === 400) return `${name} arrived empty. Attach it again.`;
    if (!status || [502, 503, 504].includes(status) || (status >= 520 && status < 530)) {
        return `${name} was not sent. ${online === false ? 'You have no internet connection right now.' : 'The app cannot reach its server right now.'}`;
    }
    return `${name} was not sent. The app had a problem on its side.`;
}

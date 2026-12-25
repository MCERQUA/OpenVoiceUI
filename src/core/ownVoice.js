/**
 * ownVoice.js: was that the app's own voice, or the person?
 *
 * The microphone is closed while the assistant speaks and opens when the voice is over. The loudspeaker may lag a
 * little behind, and then the microphone catches the assistant's last words. Sent on, they would make it answer itself.
 * Closing the ears for a fixed time is no way out: a quick "yes please" falls into that time. So two things decide:
 *
 *   It is the app's own voice when these are the words it has just said, AND they were there sooner than a person can
 *   say them. Everything else is the person.
 *
 * Why the words are not enough: people answer with the words of the question. "Shall I call him or text him?" - "Text
 * him." "Send it to Oak Street?" - "Send it to Oak Street." An echo is over with the voice. A person has to begin first,
 * and needs time for every word.
 */

// Half a second to begin (the browser takes part of it to write down what it hears), a fifth of a second per word.
const BEGIN_MS = 500;
const WORD_MS = 200;

// The rule for a no: a short refusal is always the person, also when the voice ended with the same word ("Should I
// stop?"). Swallowing a "stop" does harm, and a no that nobody said does hardly any. A "yes" gets no such rule: taken
// from the app's own mouth it would let something happen that nobody agreed to, so in doubt it is said twice.
const REFUSALS = new Set(['no', 'nope', 'nah', 'no no', 'no thanks', 'no thank you', 'not now', 'not yet', 'stop',
    'stop it', 'stop that', 'wait', 'hold on', 'hang on', 'cancel', 'cancel it', 'cancel that', 'dont', 'never mind']);

// Words that turn a sentence into an answer. When the voice did not say them there, it was not the voice.
const ANSWERS = new Set(['yes', 'yeah', 'yep', 'yup', 'sure', 'ok', 'okay', 'please', 'no', 'nope', 'nah', 'not', 'dont',
    'never', 'stop', 'wait', 'cancel', 'instead', 'but']);

const NUMBERS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve'];

// The words as they sound: no signs, no capitals, "two" and "2" the same. Code and the target of a link are shown, but
// not read out.
function wordsOf(text) {
    return String(text || '')
        .replace(/```[\s\S]*?(?:```|$)|`[^`]*`|\]\([^)]*\)|https?:\/\/\S+/g, ' ')
        .toLowerCase().replace(/['\u2019]/g, '').replace(/&/g, ' and ')
        .split(/[^\p{L}\p{N}]+/u).filter(Boolean)
        .map((w) => (NUMBERS.includes(w) ? String(NUMBERS.indexOf(w)) : w));
}

// How much of what was heard (words, or letters) is not what the voice said, at the place where it fits best. One
// misheard, left out or put in counts as one. wrong: what a strange one counts. after: at least that much after the end.
function strange(heard, said, wrong = () => 1, after = 0) {
    let row = new Array(said.length + 1).fill(0);              // the echo may begin anywhere in what was said
    for (const one of heard) {
        const cost = wrong(one);
        const next = [row[0] + cost];
        for (let i = 1; i <= said.length; i++) {
            next[i] = Math.min(
                row[i - 1] + (one === said[i - 1] ? 0 : cost),
                row[i] + (i === said.length ? Math.max(cost, after) : cost),
                next[i - 1] + 1);
        }
        row = next;
    }
    return Math.min(...row);
}

/**
 * @param {string} heard    what the microphone brought
 * @param {string} said     what the voice has just said
 * @param {number} afterMs  how long after the end of the voice the last of the heard words was there
 * @param {number} echoMs   how long after its end the voice may still come in (loudspeaker and speech recognition lag)
 */
export function isOwnVoice(heard, said, afterMs, echoMs) {
    const h = wordsOf(heard), s = wordsOf(said);
    if (!h.length || !s.length) return false;
    if (afterMs >= Math.max(echoMs, BEGIN_MS + WORD_MS * h.length)) return false;
    if (REFUSALS.has(h.join(' '))) return false;
    // Its last words, letter by letter: "today" may be written down as "to day".
    const letters = h.join(''), end = s.slice(-h.length - 2);
    if (end.some((_, i) => end.slice(i).join('') === letters)) return true;
    // Sooner than anybody can begin: its end also when a word is cut off or misheard. An answer it did not give is not.
    if (afterMs < BEGIN_MS && !h.some((w) => ANSWERS.has(w) && !end.includes(w)) && strange(letters, end.join('')) <= letters.length / 4) return true;
    // Later than that so few words are the voice only when they are its last ones. Of more, one in four may be misheard;
    // an answer it did not give, or a word after its last one, rules it out.
    const never = h.length + 1;
    return h.length > 3 && strange(h, s, (w) => (ANSWERS.has(w) ? never : 1), never) <= Math.floor(h.length / 4);
}

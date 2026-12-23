/**
 * Lyric words -> what a performer's hands do on them.
 *
 * CONCEPTS lists plain word forms; plurals, past tense, -ing / -in' and comparatives are found by conceptOf(). A word that is not
 * here has NO meaning for the hands: the performer then moves with the delivery (perform.js), he never guesses.
 * `g` = gestures (hands.js) that say it, best first: they take turns when the word keeps coming back. `w` = how much the word
 * deserves a gesture (1 = normal). `neg` = what "not <word>" does: 'drop' (default) the negation alone says it; 'keep' the picture
 * still helps ("no time", "never look back"); or the gesture that says the opposite ("don't stop").
 */
const T = (g, w, words, neg) => ({ g: g.split(' '), w, neg: neg || 'drop', words: words.split(' ') });

export const CONCEPTS = {
  me: T('me meThumb', 0.75, "i me my mine myself i'm i'll i've i'd", 'keep'),
  you: T('you youPalm', 0.95, "you your yours yourself you're you'll you've you'd ya u", 'keep'),
  us: T('us sweep', 0.95, "we us our ours we're we'll we've together team crew gang squad family friend homie brother sister people folk neighbor"),
  all: T('sweep world', 1.05, 'all every everybody everyone everything everywhere whole entire world room crowd city town planet nation street block around'),
  big: T('world lift', 1.2, 'big huge wide giant massive large bigger million billion thousand hundred empire mountain infinite forever ocean'),
  small: T('small', 1.25, 'small little tiny bit bug inch narrow less crumb grain dot'),
  up: T('up grow launch', 1.45, 'up high sky above top climb rise rose rising raise star moon ceiling tower higher heaven roof upper upgrade'),
  grow: T('grow lift', 1.4, 'grow grew growing better improve level bloom increase deepen'),
  build: T('stack', 1.35, 'build built stack brick wall pile layer block load assemble construct tower foundation'),
  down: T('down press', 1.4, 'down low fall fell under below deep drop floor ground beneath bottom bury burial buried grave dirt sink'),
  here: T('here', 1.2, 'here now today tonight'),
  no: T('wag cut stop', 1.6, "no not never don't won't can't ain't didn't doesn't isn't wasn't couldn't wouldn't shouldn't cannot nothing nobody none nah nope without"),
  stop: T('stop', 1.5, 'stop wait stall halt pause freeze enough quit stay delay', 'clench'),
  think: T('think', 1.6, 'think thought mind brain head idea know knew known remember forget forgot smart wise genius memory wonder believe learn learned understand', 'keep'),
  crazy: T('crazy', 1.5, 'crazy mad insane wild chaos madness mess dizzy confused panic lunatic'),
  hear: T('listen', 1.55, 'hear heard listen ear sound noise loud echo', 'keep'),
  see: T('look', 1.45, 'look see saw seen watch eye stare view glance blink peek witness gaze', 'keep'),
  heart: T('heart heartOne', 1.55, 'heart love loved soul feel feeling felt breath breathe chest baby darling honey dear alive proud beloved'),
  money: T('money', 1.7, 'money cash paycheck pay paid dollar dollars bill coin rich profit rent buck wallet bank price cost cents check wage'),
  win: T('fistUp', 1.4, 'win won victory gold golden champion best glory triumph crown king queen boss legend prize trophy'),
  clean: T('brush smooth', 1.3, 'clean clear fresh smooth polish neat tidy dust'),
  go: T('run launch', 1.25, 'run ran go goes move moving rush hustle chase race sprint hurry march accelerate speed', 'stop'),
  fast: T('snap run', 1.3, 'fast quick faster swift instant flash rapid'),
  pushit: T('pushIt', 2, 'push-it'),
  send: T('push launch', 1.4, 'push send sent deliver release publish press forward ahead force shove'),
  ship: T('launch', 1.5, 'ship launch fly flew flight rocket plane wing takeoff shipped'),
  deploy: T('burst', 1.5, 'deploy explode burst bang boom blast pop spread scatter'),
  commit: T('stamp', 1.4, 'commit stamp hammer nail lock locked seal sealed done finish finished final solid'),
  click: T('poke', 1.4, 'click button tap touch poke tab select'),
  type: T('type', 1.5, 'type keys keyboard code coding script program terminal typing cursor command compile syntax prompt'),
  write: T('write', 1.4, 'write wrote written sign draw drew sketch draft pen pencil note scribble mark signature'),
  read: T('read', 1.3, 'read book page story letter map news file document paper plan'),
  call: T('phone', 1.6, 'phone call called ring dial text hello telephone voicemail'),
  talk: T('talk', 1.3, 'talk say said speak spoke tell told word voice ask answer shout yell scream language lip mouth preach'),
  hush: T('hush press', 1.4, 'quiet hush silent silence secret whisper shh'),
  calm: T('press smooth', 1.25, 'slow slowly easy calm steady relax gentle soft softly settle peace rest'),
  drive: T('drive', 1.6, 'drive drove car truck wheel highway engine steer traffic'),
  road: T('road', 1.2, 'road path trail lane route journey runway bridge track river walk step stride'),
  back: T('back', 1.45, 'back behind yesterday past before ago backward', 'keep'),
  away: T('away', 1.3, 'away gone leave throw threw toss lost lose off bye goodbye'),
  take: T('grab', 1.2, 'grab catch caught got take took steal snatch pull hold held keep kept own carry grip'),
  give: T('give', 1.2, 'give gave share offer bring brought serve gift'),
  come: T('come', 1.2, 'come came return'),
  hit: T('punch stamp', 1.45, 'hit hits punch fight fought war battle knock kick strike beat slam attack enemy'),
  break: T('break stamp', 1.45, 'break broke broken smash smashed crash crack crush shatter snap tear burnout fail'),
  strong: T('flex fistUp', 1.5, 'strong power strength muscle tough steel iron mighty hard fierce unstoppable'),
  work: T('hammerBeat run', 1.2, 'work working grind job labor sweat toil shift'),
  time: T('clock', 1.55, 'time clock hour minute second late schedule deadline overtime', 'keep'),
  sleep: T('sleep', 1.6, 'sleep asleep dream dreamed bed tired yawn pillow nap', 'keep'),
  night: T('dark', 1.15, 'night midnight dark shadow evening darkness'),
  light: T('glow', 1.3, 'light glow shine bright sun spark glitter neon lamp dawn morning shone lit sunrise'),
  fire: T('fire', 1.6, 'fire burn burned burning flame hot heat blaze smoke lava'),
  cold: T('cold', 1.6, 'cold ice frozen winter snow shiver chill frost'),
  rain: T('rain', 1.5, 'rain storm tear tears cry cried shower drip'),
  water: T('wave', 1.4, 'wave water sea flow swim drift tide'),
  drink: T('drink', 1.6, 'drink coffee cup beer whiskey wine tea pour sip bottle glass mug toast'),
  round: T('roll', 1.35, 'round roll rolling loop spin spinning circle again repeat cycle'),
  turn: T('flip roll', 1.25, 'turn change flip switch twist swap transform'),
  cut: T('slice', 1.4, 'cut slice split sharp edge blade knife trim divide chop'),
  line: T('line', 1.15, 'line straight level row string wire thread border seam'),
  home: T('roof', 1.4, 'home house cabin shelter'),
  open: T('open', 1.35, 'open door gate window free freedom unfold reveal unlock'),
  close: T('close', 1.25, 'close shut merge meet fold connect join tight squeeze'),
  screen: T('frame', 1.4, 'screen monitor display picture frame photo camera tv'),
  machine: T('tapHead type', 1.6, 'robot machine bot ai computer agent system processor hardware server circuit'),
  true: T('oath', 1.35, 'swear promise truth true honest vow real trust faith fact'),
  yes: T('yes', 1.25, 'yes yeah yep right sure okay ok good great perfect alright correct approve'),
  one: T('one', 1.35, 'one first single once only alone', 'keep'),
  two: T('two', 1.55, 'two twice both pair double', 'keep'),
  three: T('three', 1.6, 'three third triple', 'keep'),
  four: T('four', 1.6, 'four fourth', 'keep'),
  five: T('five', 1.6, 'five fifth', 'keep'),
  ten: T('ten', 1.6, 'ten dozen eleven twelve', 'keep'),
  zero: T('zero', 1.5, 'zero empty blank'),
  number: T('one count', 1.1, 'number count counting'),
  pray: T('pray', 1.6, 'pray prayer god lord bless blessed please thank thankful grateful amen'),
  hey: T('hello', 1.3, 'hey hi welcome'),
  hands: T('palms', 1.15, 'hand hands finger palm'),
  raise: T('raise', 1.6, 'jump'),
  sing: T('mic', 1.4, 'sing sang song mic microphone singing choir melody rap rapping'),
  guitar: T('strum', 1.6, 'guitar strum riff banjo strings'),
  clap: T('clap', 1.6, 'clap applause'),
  why: T('shrug', 1.15, 'why how maybe whatever whoever guess perhaps who what'),
  heavy: T('lift', 1.45, 'heavy lift weight burden lifting'),
  fix: T('twist', 1.3, 'fix repair wrench tool screw bolt patch mend'),
  there: T('pointOut', 0.85, 'there they them those their yonder horizon far'),
};

/** two or three words that mean something else together; checked before the single words */
export const IDIOMS = {
  'push it': 'pushit', 'pushing it': 'pushit', "pushin' it": 'pushit', 'pushed it': 'pushit',
  'look back': 'back', 'looked back': 'back', 'looking back': 'back', 'right here': 'here', 'right now': 'here', 'come back': 'come', 'comes back': 'come', 'came back': 'come', 'hands up': 'raise', 'hand up': 'raise', 'put your hands': 'raise',
  'hold on': 'stop', 'hold up': 'stop', 'let go': 'away', 'wake up': 'up', 'woke up': 'up', 'stand up': 'up', 'get up': 'up', 'no more': 'no', 'turn up': 'raise', 'turn it up': 'raise', 'shut down': 'close', 'slow down': 'calm',
  'step back': 'back', 'blow up': 'deploy', 'heavy lift': 'heavy', 'take off': 'ship', 'took off': 'ship', 'lit up': 'light', 'light up': 'light', 'over again': 'round', 'to the left': 'there',
  'to the right': 'there', 'all night': 'all', 'all day': 'all', 'run it up': 'up', 'my word': 'true', 'your word': 'true', 'the word': 'talk', 'one more': 'one', 'top down': 'drive', 'on time': 'time', 'last one': 'one',
  'pick up': 'heavy', 'give up': 'stop', 'gave up': 'stop', 'giving up': 'stop', 'show up': 'here', 'in love': 'heart', 'hard work': 'work', 'the bank': 'money', 'second hand': 'time', 'got it': 'yes', 'get it': 'yes', 'like that': '', 'of course': 'yes',
};
/** comparatives are only taken apart for these ("faster" yes, "counter" no) */
const ADJ = new Set('fast high low loud big strong hot cold slow hard deep small quick bright smooth wide heavy tough soft clean clear sharp close dark smart rich tight fresh easy calm wild'.split(' '));
/** words whose ending looks like an inflection and is not one */
const PLAIN = new Set("mugged mugging this his hers its as is was us yes less miss pass boss bus plus gas glass class mess press stress across always thing king ring bring spring string sing during morning evening ceiling red bed need speed seed feed hundred news lens does".split(' '));

/** words that carry no stress: articles, prepositions, auxiliaries */
export const LIGHT = new Set("a an the and or but so if as at by for from in into of off on onto to with than then that this these those it it's its is am are was were be been being i'm i i'll i've i'd me my we our us you your you're he she his her him they their them do does did have has had will would can could should shall may might must just like when while where what who that's there there's here's let let's gonna wanna gotta 'cause cause cuz till until some any own got gets get too very oh ooh ah uh yeah hey la na mm".split(' '));

const MAP = new Map();
for (const k of Object.keys(CONCEPTS)) for (const w of CONCEPTS[k].words) if (!MAP.has(w)) MAP.set(w, k);
const LONGEST_IDIOM = 3;

/** "Rollin’," -> "rollin'" ; keeps apostrophes and hyphens inside a word */
export function norm(w) { return String(w || '').toLowerCase().replace(/[\u2018\u2019\u02bc`]/g, "'").normalize('NFC').replace(/[^\p{L}\p{M}\p{N}'-]+/gu, '').replace(/^[-']+(?!cause)|-+$/g, ''); }

const undouble = (s) => (s.length > 3 && s[s.length - 1] === s[s.length - 2] ? s.slice(0, -1) : '');
function find(s) { return s.length > 1 || s === 'i' || s === 'u' ? MAP.get(s) || '' : ''; }
/** "starr-ing" doubles its last letter, "star-ing" lost an e: a short stem that is not doubled is only looked up with the e */
const SHORT = /^[^aeiou]*[aeiou][^aeiouwxy]$/;
function stems(s) { return s.length < 3 ? '' : (SHORT.test(s) ? '' : find(s)) || find(s + 'e') || find(undouble(s)); }

/** words nobody acts out: they mean nothing to the hands, and a line with one of them is sung standing quietly */
const GRAVE = /^(rap(e|es|ed|ing|in'|ist|ists)|molest\p{L}*|incest|suicid\p{L}*|murder\p{L}*|genocide|holocaust|lynch\p{L}*|massacre\p{L}*|overdos\p{L}*|p(a)?edophil\p{L}*)$/u;
export function grave(w) { return w.split('-').some((x) => GRAVE.test(x.replace(/'s$/, ''))); }

/** concept of one normalized word, '' when the hands have nothing to say about it */
export function conceptOf(word) {
  let w = word; if (!w || grave(w)) return '';
  let c = find(w); if (c) return c;
  if (/^\d+$/.test(w)) { const n = +w; return n === 1 ? 'one' : n === 2 ? 'two' : n === 3 ? 'three' : n === 4 ? 'four' : n === 5 ? 'five' : n === 10 ? 'ten' : n === 0 ? 'zero' : 'number'; }
  if (w.endsWith("in'") && w.length > 4) w = w.slice(0, -1) + 'g';
  else if (/'(s|re|ll|ve|d|m)$/.test(w)) w = w.replace(/'[a-z]+$/, '');
  if (w !== word) { c = find(w); if (c) return c; }
  if (w.includes('-')) { for (const part of w.split('-').reverse()) { c = conceptOf(part); if (c && !LIGHT.has(part)) return c; } return ''; }
  if (PLAIN.has(w) || w.length < 4) return '';
  if (w.endsWith('ies')) { c = find(w.slice(0, -3) + 'y'); if (c) return c; }
  if (w.endsWith('s') && !w.endsWith('ss')) { c = find(w.slice(0, -1)) || (/(s|x|z|ch|sh|o)es$/.test(w) ? find(w.slice(0, -2)) : ''); if (c) return c; }
  if (w.endsWith('ed')) { c = stems(w.slice(0, -2)); if (c) return c; }
  if (w.endsWith('ing')) { c = stems(w.slice(0, -3)); if (c) return c; }
  for (const end of ['er', 'est', 'ly', 'ier', 'iest']) if (w.endsWith(end)) { const s = w.slice(0, -end.length), l = [s, s + 'e', undouble(s), s + 'y']; for (const x of l) if (ADJ.has(x)) return find(x); }
  return '';
}

/** idiom starting at word i of a normalized word list: { n: words, c: concept } or null */
export function idiomAt(list, i) {
  for (let n = LONGEST_IDIOM; n >= 2; n--) { if (i + n > list.length) continue; const k = list.slice(i, i + n).join(' '); if (k in IDIOMS) return { n, c: IDIOMS[k] }; }
  return null;
}

/** syllables, near enough for timing */
export function syllables(w) {
  const s = w.replace(/[^a-z]/g, ''); if (!s) return 1;
  let n = (s.match(/[aeiouy]+/g) || []).length; if (/[^aeiouyl]e$/.test(s) && n > 1) n--; if (/[^aeiouytd]ed$/.test(s) && n > 1) n--;
  return Math.max(1, Math.min(5, n));
}
const LATE = /^(a(?=[bcdfghlprstw])|be(?=[a-z]{3})|de(?=[bcflmnpst])|re(?=[a-z]{3})|un(?=[a-z]{3})|to(day|night|morrow|gether)|com(mit|pile|plete|mand)|con(nect|trol|fess)|ma(chine)|ex(?=[a-z]{3})|es(cape)|for(get|ever|give)|hel(lo)|my(self)|your(self)|ho(tel)|un(der(stand)))/;
const EARLY = new Set('every any after answer able apple acre arrow album action angel animal ashes ever even over under better letter ready reason really real reading record river rebel region recent begging devil desert demo dealer decent legend never dozen actor agent extra expert exit army alley atom ally'.split(' '));
/** share of the word that passes before its stressed syllable ("commit" is hit on its second half, "money" at once) */
export function stressAt(w, syl) { return syl < 2 || EARLY.has(w) || !LATE.test(w) ? 0 : 1 / syl; }

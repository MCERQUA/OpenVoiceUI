/**
 * "JamBot" face engine: the full 3D JamBot mascot, with the app's own live eyes face (the same
 * DOM eyes + the original thin waveform mouth) shown on his monitor-head screen.
 *
 * Loaded ONLY when the face is selected (dynamic import from src/face/MascotFullFace.js), together with
 * three-lite.min.js (three@0.187.0, tree-shaken) and jambot-mascot.glb. Other faces pay nothing.
 *
 * Ported from the jam-bot.com companion (components/companion/rig.ts + behaviour.ts), minus everything about
 * the web page (scroll sections, placement, walking, form physics, edge steps): here he stands in one place.
 * Kept from the site: the clip table and how each clip plays (CLIP_PLAY: loops, held poses, made-to-go-together
 * chains, per-clip fades, S-curve fades), the reaction scheduler (priority, cooldowns, chance, "noticing" delay,
 * never the same beat twice), the look-at chain (Spine1/Spine2/Neck/Head) with the aim fading out on clips that
 * turn the head themselves, breathing + weight sway + relaxed arms on the idle loop, the monitor with hands
 * kept outside it (CLIP_FIX headPad), toes never pushed through the floor, the dark neck post.
 * Not ported: the procedural-gesture layer (every step here has a real clip) and the self-collision guard
 * (the maker checked the wrists on every frame of every clip; the guard was for the procedural arms).
 *
 * The face: the app's .face-box (eyes + #waveform-canvas mouth, driven by FaceModule / WaveformModule in app.js,
 * not edited) is sized to the glass aspect and hidden; crt.js reads the live state of its elements each frame and paints
 * the same eyes, eyelids, moods, blinks and sound-reactive mouth into the picture on the monitor's curved tube.
 *
 * Movement (rev12): the clips are the base; on top of them one Pose per frame says what the body does (acting.js: standing, listening,
 * thinking, talking; choreo.js: music, chosen by what song-context.js knows about the song) and body.js puts it on the skeleton from the
 * floor up, feet planted. look.js owns light and materials.
 *
 * Budget: DPR 1.5 (2 on a computer with a fine screen), <= 30 fps, one 1024 shadow map, no post-processing. When frames run long the resolution drops to 1.0 first,
 * (and the picture on the tube is painted every second frame), then the shadow map goes; paused while the tab is hidden or the canvas covers the face, everything disposed on stop.
 * prefers-reduced-motion: one still pose (the eyes and mouth keep working).
 */
import {
  WebGLRenderer, Scene, PerspectiveCamera, AnimationMixer, LoopOnce, LoopRepeat,
  Box3, Vector3, Quaternion, Matrix4, SRGBColorSpace, NeutralToneMapping, Group, TextureLoader, GLTFLoader, MeshoptDecoder,
} from './three-lite.min.js?v=2';
import { MusicDance } from './music-dance.js?v=17';
import { RETIRED } from './dances.js?v=2';
import { CaptureLayer } from './capture-layer.js?v=2';
import { DANCES, DANCE_STYLES, ASKED_DANCE_S, danceWord, pickDance, moveBeat, signWord } from './asked.js?v=3';
import { SignLayer, SIGN_S, SIGN_OUT } from './signs.js?v=2';
import { makePose, mix, copy, fade } from './pose.js?v=6';
import { BodyLayer } from './body.js?v=7';
import { Acting } from './acting.js?v=6';
import { Governor } from './governor.js?v=1';
import { studioEnv, addLights, dress, Ground, screenGlow } from './look.js?v=5';
import { ArmLayer } from './limbs.js?v=8';
import { ContactLayer } from './contact.js?v=7';
import { GripLayer } from './grips.js?v=4';
import { CrtHead, crtUniforms } from './crt.js?v=3';

const DEG = Math.PI / 180;
const X = new Vector3(1, 0, 0);
const Y = new Vector3(0, 1, 0);
const Z = new Vector3(0, 0, 1);
const FOV = 20;
const FRAME_MS = 32;            // <= 30 fps
// No hardware antialiasing: with it, slow frames now and then came out without the monitor (measured: 18 of 420 frames, 0 of 300 without).
// Edges are smoothed by drawing at more than screen resolution instead: at least 1.5 everywhere, 2 on a computer with a fine screen.
const DPR_MIN = 1.5, DPR_MAX = 1.5, DPR_MAX_DESKTOP = 2;
const startDpr = () => Math.max(DPR_MIN, Math.min(window.devicePixelRatio || 1, window.matchMedia && matchMedia('(pointer: fine)').matches ? DPR_MAX_DESKTOP : DPR_MAX));
const MODE = 'mascot-full-mode';
/** head against shoulders as on the site's portrait (1.0 there), a touch bigger so the eyes read on a phone; and set down on the collar */
const HEAD_SCALE = 1.06, HEAD_DROP = 0.022;
/** body turned a touch to one side at rest: a 3/4 reads more alive than dead-on */
const BASE_YAW = -6 * DEG;
/** the eyes + mouth group fills this share of the glass width (the site uses 0.65) */
const FACE_FILL = 0.65;
/** framing: half-width (units, he is 1 tall) the frame must hold. On a narrow face area (phone portrait) the few
 *  clips that reach wider than this (spin, look_down, air_guitar) are skipped, so he can be drawn ~35% larger;
 *  where the area is wide enough every clip plays. */
// framing in the app's free area: px kept clear of the canvas edges / app chrome, body thickness around the tracked
// bone points (sleeves, shoes, finger pads); a clip that needs the camera pulled back further than minZoom x the idle
// scale is skipped on that screen
const FIT = { padTop: 34, padBottom: 4, side: 2, sleeve: 0.04, minZoom: 0.5 };
/** a recorded dance is filmed in one steady shot, the same for the whole song: an arm may pass behind the see-through side buttons and
 *  reach `over` x the width past the edge for a moment, but he never gets smaller than `min` x his idle size for it */
const SHOT = { over: 0.07, min: 0.7 };
/**
 * The close-up (opts.closeup): the same character, seen from the upper chest up. In his own lengths (he is 1 tall), measured from his neck:
 * how much shows above and below it, and how wide the part is that must stay clear of the app's side buttons. The camera goes along with him
 * softly (`follow`, seconds) and never lets his head out of the picture (`slack`). On a tall narrow screen the extra room goes above and below.
 * `skip`: clips that happen below the picture or bend right out of it.
 */
const CLOSE = { up: 0.325, down: 0.135, wide: 0.29, below: 0.2, follow: 0.22, slack: 0.035, skip: new Set(['look_down', 'ladder_flex', 'air_guitar', 'juggle', 'texting', 'typing', 'clipboard']) };
/** close up his head goes with the mouse or finger: how far to the side, up and down (degrees) at the edge of the picture, and how long he keeps looking there (s) */
const FOLLOW = { yaw: 34, up: 16, down: 14, eyeLine: 0.42, hold: 2.5 };
const isDance = (n) => n.startsWith('dance_');
const ARM = { inward: 3.5 * DEG, forward: 4 * DEG, elbow: 16 * DEG };
const CLIP_FIX = { headPad: 0.012, floorTol: 0.002 };
const HAND_PTS = ['Hand', 'HandIndex1', 'HandIndex3', 'HandIndex4', 'HandMiddle1', 'HandMiddle3', 'HandMiddle4', 'HandRing3', 'HandRing4', 'HandPinky3', 'HandPinky4', 'HandThumb2', 'HandThumb3', 'HandThumb4'];
const LOOK = {
  maxYaw: 30, maxPitchUp: 30, maxPitchDown: 14,
  chain: [['Spine1', 0.08], ['Spine2', 0.14], ['Neck', 0.3], ['Head', 0.48]],
  headOmega: 5.5, eyeOmega: 16,
};
/** behaviour.ts CLIP_PLAY (lab rev6 notes): how each clip plays */
const CLIP_PLAY = {
  idle_breathe: { loop: true, fadeIn: 0.25, fadeOut: 0.25 },
  talk_idle: { fadeIn: 0.25, fadeOut: 0.25 },
  pose_logo: { held: true, fadeIn: 0.2, fadeOut: 0.3 },
  peek_in: { held: true, fadeIn: 0.2, fadeOut: 0.3 },
  peek_pose: { loop: true, fadeIn: 0.4, fadeOut: 0.3, after: { peek_in: 0.03 }, ease: true },
  balance: { loop: true, fadeIn: 0.4, fadeOut: 0.25, ease: true },
  squish: { loop: true, fadeIn: 0.5, fadeOut: 0.25, ease: true },
  typing: { loop: true, full: true, fadeIn: 0.25, fadeOut: 0.25 },
  texting: { loop: true, full: true, fadeIn: 0.25, fadeOut: 0.25 },
  juggle: { loop: true, full: true, fadeIn: 0.35, fadeOut: 0.25, ease: true },
  hang: { loop: true, fadeIn: 0.3, fadeOut: 0.1, ease: true },
  fall: { loop: true, fadeIn: 0.3, fadeOut: 0.1, after: { hang: 0.2 }, ease: true },
  land: { fadeIn: 0.25, fadeOut: 0.2, after: { fall: 0.2 }, from: 0.1, ease: true },
  dust_off: { after: { land: 0.15 } },
  doze: { loop: true, fadeIn: 0.4, fadeOut: 0.3 },
  startle: { after: { doze: 0.05 } },
};
/** clips the head aim may ride on (the lab notes); it fades to 0 on every other clip */
const AIM_CLIPS = new Set(['idle_breathe', 'talk_idle', 'weight_shift', 'peek_pose']);

// ── behaviour (behaviour.ts, re-pointed at the app's states instead of page sections) ──────────────────────
const R = (a, b) => [a, b];
const rand = (r) => r[0] + Math.random() * (r[1] - r[0]);
/** beat -> steps. look: user (the person), cursor, down, side (a random side), up */
const BEATS = {
  greet: [{ clip: 'greet', look: 'user' }],
  // listening
  cupEar: [{ clip: 'cup_ear', look: 'user' }],
  notice: [{ clip: 'notice', look: 'user' }],
  // thinking
  typing: [{ clip: 'typing', dur: R(2.6, 3.4), look: 'down' }],
  clipboard: [{ clip: 'clipboard', look: 'down' }],
  texting: [{ clip: 'texting', dur: R(2.4, 3.2), look: 'down' }],
  // speaking
  talk: [{ clip: 'talk_idle', look: 'user' }],
  pointUp: [{ clip: 'point_up', look: 'user' }],
  proud: [{ clip: 'proud', look: 'user' }],
  tieRub: [{ clip: 'tie_rub', look: 'user' }],
  fingerGuns: [{ clip: 'finger_guns', look: 'user' }],
  laugh: [{ clip: 'laugh', look: 'user' }],
  // idle variety
  shift: [{ clip: 'weight_shift', look: 'side' }],
  watch: [{ clip: 'watch_tap', look: 'down' }],
  salute: [{ clip: 'salute', look: 'user' }],
  airGuitar: [{ clip: 'air_guitar', look: 'down' }],
  juggle: [{ clip: 'juggle', dur: R(2.6, 3.1), look: 'side' }],
  ladderFlex: [{ clip: 'ladder_flex', look: 'side' }],
  peerDown: [{ clip: 'look_down', look: 'down' }],
  adjustTie: [{ clip: 'adjust_tie', look: 'user' }],
  spin: [{ clip: 'spin', look: 'user' }],
  tieFlip: [{ clip: 'tie_flip', look: 'user' }],
  phoneCall: [{ clip: 'phone_call', look: 'user' }],
  textIdle: [{ clip: 'texting', dur: R(2.0, 2.6), look: 'down' }],
  dustOff: [{ clip: 'dust_off', look: 'down' }],
  waveBye: [{ clip: 'wave_bye', look: 'user' }],
  dizzy: [{ clip: 'dizzy', look: 'user' }],
  // the site's hero gag without the page portrait: notices something up there, points, strikes the logo pose, cracks up
  hero: [{ clip: 'notice', look: 'up' }, { clip: 'point_up', look: 'up' }, { clip: 'pose_logo', look: 'user' }, { clip: 'laugh', look: 'user' }],
  doze: [{ clip: 'doze', dur: R(600, 600), look: 'down' }],
  startle: [{ clip: 'startle', look: 'user' }],
  glance: [{ dur: R(0.9, 1.4), look: 'cursor' }],
  glanceSide: [{ dur: R(1.0, 1.8), look: 'side' }],
};
const REACTIONS = {
  greet: { beats: ['greet'], priority: 3, cooldown: R(9999, 9999), chance: 1, delay: R(0.5, 0.9) },
  listen: { beats: ['cupEar', 'notice'], priority: 4, cooldown: R(50, 90), chance: 0.3, delay: R(0.1, 0.3) },
  think: { beats: ['typing', 'clipboard'], priority: 4, cooldown: R(7, 12), chance: 0.45, delay: R(2.2, 4) },
// talking has no random clips: acting.js moves him with the voice and asks for a big gesture only when the words call for it ('words')
  words: { beats: ['laugh'], priority: 5, cooldown: R(0, 0), chance: 1, delay: R(0, 0) },
  ambient: {
// only things a person does while waiting; the gags (juggling, spinning, flexing, laughing at nothing) are for clicks and cues
    beats: ['shift', 'shift', 'watch', 'tieRub', 'adjustTie', 'dustOff', 'textIdle', 'peerDown'],
    priority: 0, cooldown: R(14, 26), chance: 0.6, delay: R(0, 0),
  },
  glance: { beats: ['glance', 'glanceSide'], priority: 0, cooldown: R(6, 11), chance: 0.8, delay: R(0, 0.2) },
  still: { beats: ['watch'], priority: 1, cooldown: R(40, 60), chance: 1, delay: R(0, 0.3) },
  doze: { beats: ['doze'], priority: 1, cooldown: R(30, 40), chance: 1, delay: R(0, 0) },
  wake: { beats: ['startle'], priority: 5, cooldown: R(3, 4), chance: 1, delay: R(0.05, 0.12) },
  click: { beats: ['spin', 'salute', 'tieFlip', 'fingerGuns'], priority: 5, cooldown: R(1.4, 1.8), chance: 1, delay: R(0.05, 0.12) },
};
const TIMING = { gap: R(1.6, 3.0), stillAfter: R(24, 32), dozeAfter: R(52, 66), ambientEvery: R(13, 24), glanceEvery: R(7, 13) };
/** every clip a beat can play (the reach of these sets the framing) */
const PLAYED = new Set(['idle_breathe']);
for (const steps of Object.values(BEATS)) for (const s of steps) if (s.clip) PLAYED.add(s.clip);

/** behaviour.ts clipStepLen */
function clipStepLen(clip, st, len) {
  const p = CLIP_PLAY[clip];
  if (p && p.loop) return p.full ? Math.max(len, rand(st.dur || R(2, 3))) : rand(st.dur || R(2, 3));
  return Math.max(0.1, len - ((p && p.from) || 0));
}

/** behaviour.ts Scheduler */
class Scheduler {
  constructor(hasClip, clipLen) { this.hasClip = hasClip; this.clipLen = clipLen; this.nextAllowed = {}; this.quietUntil = 0; this.playing = null; this.lastBeat = {}; }
  resolve(beat) {
    const out = [];
    for (const st of BEATS[beat] || []) {
      if (st.clip) { if (this.hasClip(st.clip)) out.push({ clip: st.clip, dur: clipStepLen(st.clip, st, this.clipLen(st.clip)), step: st }); }
      else out.push({ dur: rand(st.dur), step: st });
    }
    return out;
  }
  request(name, now) {
    const r = REACTIONS[name];
    if (now < (this.nextAllowed[name] || 0)) return null;
    const busy = this.playing && now < this.playing.until;
    if (busy && this.playing.priority >= r.priority) return null;
    if (!busy && now < this.quietUntil && r.priority < 3) return null;
    if (Math.random() > r.chance) { this.nextAllowed[name] = now + rand(r.cooldown) * 0.4; return null; }
    let options = r.beats.filter((b) => this.resolve(b).length);
    if (options.length > 1 && this.lastBeat[name]) options = options.filter((b) => b !== this.lastBeat[name]);
    if (!options.length) return null;
    const beat = options[Math.floor(Math.random() * options.length)];
    const steps = this.resolve(beat);
    if (!steps.length) return null;
    this.lastBeat[name] = beat;
    this.nextAllowed[name] = now + rand(r.cooldown);
    return { beat, steps, reaction: r };
  }
  started(name, now, seconds) {
    this.playing = { key: name, priority: REACTIONS[name].priority, until: now + seconds };
    this.quietUntil = now + seconds + rand(TIMING.gap);
  }
  clear(now) { if (this.playing) this.playing.until = now; }
}

function springStep(s, target, omega, dt) {
  const y = s.x - target, e = Math.exp(-omega * dt), c = s.v + omega * y;
  s.x = target + (y + c * dt) * e;
  s.v = (s.v - omega * c * dt) * e;
}
const drift = (t, a, b, c) => Math.sin(t * a) * 0.5 + Math.sin(t * b + 1.7) * 0.3 + Math.sin(t * c + 4.1) * 0.2;
/** a fade's weight on an S-curve (smootherstep) for the fade the rig marked (rig.ts easedInterpolate) */
function easedInterpolate(i1, t0, t, t1) {
  const r = this.resultBuffer, v = this.sampleValues;
  let k = (t - t0) / (t1 - t0);
  if (t0 === this.__ease0 && t1 === this.__ease1) k = k * k * k * (k * (k * 6 - 15) + 10);
  r[0] = v[i1 - 1] * (1 - k) + v[i1] * k;
  return r;
}

// ── the rig (rig.ts, trimmed to one standing character) ───────────────────────────────────────────────────
export class Rig {
  constructor(canvas, faceBox) {
    this.renderer = new WebGLRenderer({ canvas, antialias: false, alpha: true, powerPreference: 'default', stencil: false });
    this.renderer.outputColorSpace = SRGBColorSpace;
    this.renderer.toneMapping = NeutralToneMapping;
    this.renderer.toneMappingExposure = 1;
    this.renderer.setClearColor(0x000000, 0);
    this.scene = new Scene();
    this.camera = new PerspectiveCamera(FOV, 1, 0.1, 30);
    this.lights = addLights(this.scene, this.renderer);
    this.env = studioEnv(this.renderer);
    this.own = [];
    this.char = new Group();
    this.scene.add(this.char);
    this.ground = new Ground(this.scene);
    this.faceBox = faceBox; this.crt = null;      // the monitor's glass and the picture in it (crt.js)

    this.model = null; this.mixer = null; this.clips = new Map(); this.actions = new Map(); this.bones = {};
    this.loop = null; this.oneShot = null; this.authored = new Set(); this.authoredList = []; this.lastOut = { name: '', a: null, t: -10 };
    this.clipPose = []; this.timers = []; this.time = 0; this.cssW = 1; this.cssH = 1;
    this.screen = null; this.base = new Vector3(); this.lift = 0; this.toeRest = 0; this.fixOn = false;
    this.hull = null; this.headPts = null; this.modelInv = new Matrix4();
    this.aimW = { x: 1, v: 0 }; this.yaw = { x: 0, v: 0 }; this.pitch = { x: 0, v: 0 };
    this.eyeX = { x: 0, v: 0 }; this.eyeY = { x: 0, v: 0 }; this.bodyYaw = { x: BASE_YAW, v: 0 };
    this.lookMode = 'user'; this.side = 1; this.pointer = null; this.pointerV = new Vector3();
    this.reach = null; this.reachByClip = {}; this.halfByClip = {}; this.ptsByClip = {}; this.fitSet = null; this.obs = []; this.sIdle = 0; this.sNeed = {}; this.scale = 0;
    this.cam = { s: 0, from: 0, to: 0, t0: 0, dur: 0 }; this.camP = { visH: 1, dist: 1, cyc: 0.5 }; this.headBase = { yaw: 0, pitch: 0, seen: false }; this.headRaw = { yaw: 0, pitch: 0 }; this.pendingUntil = 0; this.visHalf = 1; this._want = { yaw: 0, pitch: 0, rawYaw: 0 };
    this.tmp = { v: new Vector3(), v2: new Vector3(), q: new Quaternion(), pq: new Quaternion(), d: new Quaternion() };
    this.look = { r: new Quaternion(), p: new Quaternion(), prev: new Quaternion(), next: new Quaternion(), step: new Quaternion() };
    this.ik = { a: new Vector3(), b: new Vector3(), c: new Vector3(), d: new Vector3(), n: new Vector3(), e: new Vector3(), q: new Quaternion(),
      m: new Matrix4(), s: new Vector3(), sc: new Vector3(), save1: new Quaternion(), save2: new Quaternion(), bq: new Quaternion(),
      t1: new Vector3(), t2: new Vector3(), t3: new Vector3(), t5: new Vector3(), pole: new Vector3(), tgt: new Vector3() };
    this.fx = { m: new Matrix4(), mi: new Matrix4(), v: new Vector3(), u: new Vector3(), w: new Vector3(), e: new Vector3(), s: new Vector3(), q: new Quaternion(), q2: new Quaternion(), pts: [] };
    this.quad = new Float32Array(8);
    this.fixStats = { frames: 0, headBefore: 0, headAfter: 0, liftMaxMm: 0 };
    this.cap = null;      // CaptureLayer, made in load() once the idle loop exists
  }

  async load(url) {
    const loader = new GLTFLoader();
    loader.setMeshoptDecoder(MeshoptDecoder);
    // The GLB's textures are embedded, so GLTFLoader hands them to an image loader as blob: URLs. In Chrome its
    // default is ImageBitmapLoader, which fetch()es the blob: URL, and the app's CSP (connect-src 'self' wss: https:)
    // blocks that: the suit and monitor then render untextured (white). An <img> load is covered by img-src blob:,
    // so the parser gets the plain TextureLoader instead (same decode, flipY / colour space still set by GLTFLoader).
    let texExpected = 0;
    loader.register((parser) => {
      parser.textureLoader = new TextureLoader(parser.options.manager);
      texExpected = (parser.json.textures || []).length;
      return { name: 'mf_img_textures' };
    });
    const gltf = await loader.loadAsync(url);   // resolves only after every texture has loaded (or failed)
    const model = gltf.scene;
    const maps = new Set();
    const texSlots = ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'emissiveMap'];
    model.traverse((o) => {
      if (!o.isMesh) return;
      for (const m of [].concat(o.material)) {
        for (const k of texSlots) if (m && m[k] && m[k].image) maps.add(m[k].image);
      }
    });
    this.texStats = { expected: texExpected, loaded: maps.size };
    if (maps.size < texExpected) console.warn('[mascot-full] textures loaded ' + maps.size + ' of ' + texExpected);
    this.model = model;
    const old = [], crt = crtUniforms(); let monitor = null;
    model.traverse((o) => {
      if (o.isBone) this.bones[o.name.replace(/^mixamorig:?/, '')] = o;
      if (!o.isMesh) return;
      o.frustumCulled = false;   // skinned bounds are bind-pose bounds
      const conv = (m) => {
        old.push(m);
        return dress(o, m, { env: this.env.texture, own: this.own, crt, aniso: Math.min(4, this.renderer.capabilities.getMaxAnisotropy()),
          onGlass: (mesh) => { if (!this.screen) this.screen = { mesh, corners: [], aspect: 4 / 3 }; } });
      };
      o.castShadow = true; o.receiveShadow = true; if (!monitor && /plastic/i.test([].concat(o.material)[0].name)) monitor = o;
      o.material = Array.isArray(o.material) ? o.material.map(conv) : conv(o.material);
    });
    old.forEach((m) => m.dispose());
    // bigger head first (the site's readability scale), then the neck post, the screen corners, normalisation
    if (this.bones.Head) { this.bones.Head.scale.setScalar(HEAD_SCALE); this.bones.Head.position.y -= HEAD_DROP; }
    model.updateMatrixWorld(true);
    this.findScreenCorners();
    model.updateMatrixWorld(true);
    const box = new Box3().setFromObject(model, true);
    const size = box.getSize(new Vector3());
    const s = size.y > 0 ? 1 / size.y : 1;
    model.scale.setScalar(s);
    model.position.set(-((box.min.x + box.max.x) / 2) * s, -box.min.y * s, -((box.min.z + box.max.z) / 2) * s);
    this.base.copy(model.position);
    this.char.add(model);
    this.char.updateMatrixWorld(true);
    if (!this.screen || !this.bones.Head) throw new Error('the model has no screen for the face');     // -> the plain eyes face, never a blank tube
    this.crt = new CrtHead({ head: this.bones.Head, screen: this.screen.mesh, monitor, u: crt, env: this.env.texture, box: this.faceBox }); this.own.push(this.crt);
    this.refreshModelInv();
    this.headHull();
    for (const c of gltf.animations) if (!RETIRED.includes(c.name)) this.clips.set(c.name, c);
    this.mixer = new AnimationMixer(model);
    this.measureReach();
    this.loop = this.action('idle_breathe', true);
    this.loop.play();
    this.cap = new CaptureLayer({
      action: (n) => this.action(n, true), has: (n) => this.has(n), fits: (n) => this.fits(n), loop: this.loop,
      onAction: (a) => { if (!this.authored.has(a)) { this.authored.add(a); this.authoredList.push(a); } },
    });
    this.mixer.update(0);
    const touched = ['Hips', 'Spine', 'Spine1', 'Spine2', 'Neck', 'Head'];
    for (const side of ['Left', 'Right']) {
      touched.push(side + 'Shoulder', side + 'Arm', side + 'ForeArm', side + 'Hand',
        side + 'UpLeg', side + 'Leg', side + 'Foot', side + 'ToeBase');
    }
    for (const side of ['Left', 'Right']) for (const f of ['Index', 'Middle', 'Ring', 'Pinky', 'Thumb']) for (let k = 1; k <= 3; k++) touched.push(side + 'Hand' + f + k);
    for (const n of touched) { const b = this.bones[n]; if (b) this.clipPose.push([b, b.quaternion.clone()]); }
    const B = this.bones;
    this.hipClip = B.Hips ? B.Hips.position.clone() : null;
    this.body = new BodyLayer(this); this.contact = new ContactLayer(this, this.body); this.arms = new ArmLayer(this); this.contact.limits = this.arms; this.grips = new GripLayer(this, this.arms);
    this.pose = makePose();
    if (this.screen && B.Head) {
      const m = this.screen.mesh, c = new Vector3(); for (const k of this.screen.corners) c.add(m.getVertexPosition(k, this.fx.v).applyMatrix4(m.matrixWorld)); c.multiplyScalar(1 / this.screen.corners.length);
      c.z += 0.05; c.y -= 0.05; this.glow = screenGlow(B.Head, B.Head.worldToLocal(c));
    }
    if (B.LeftToeBase && B.RightToeBase) this.toeRest = Math.min(this.mpos(B.LeftToeBase, this.fx.v).y, this.mpos(B.RightToeBase, this.fx.v).y);
  }

  /** screen mesh vertices nearest the four UV corners (TL, TR, BR, BL as seen from the front) */
  findScreenCorners() {
    const sc = this.screen;
    if (!sc) return;
    const uv = sc.mesh.geometry.attributes.uv;
    if (!uv) { this.screen = null; return; }
    sc.corners = [[0, 0], [1, 0], [1, 1], [0, 1]].map(([tu, tv]) => {
      let best = 0, bd = Infinity;
      for (let i = 0; i < uv.count; i++) { const d = (uv.getX(i) - tu) ** 2 + (uv.getY(i) - tv) ** 2; if (d < bd) { bd = d; best = i; } }
      return best;
    });
    this.model.updateMatrixWorld(true);
    const p = sc.corners.map((i) => sc.mesh.getVertexPosition(i, new Vector3()).applyMatrix4(sc.mesh.matrixWorld));
    sc.aspect = p[0].distanceTo(p[1]) / Math.max(1e-6, p[0].distanceTo(p[3]));
  }

  /** the monitor's outline as support points in the Head bone's frame (rig.ts headRect / clearHead hull) */
  headHull() {
    const head = this.bones.Head;
    if (!head) return;
    const inv = new Matrix4().copy(head.matrixWorld).invert();
    const pts = [];
    this.model.traverse((m) => {
      if (!m.isMesh || !(/^(Monitor|Screen|Tube)$/i.test(m.name) || /^Monitor$/i.test((m.parent && m.parent.name) || ''))) return;
      const n = m.geometry.attributes.position.count;
      for (let i = 0; i < n; i++) pts.push(m.getVertexPosition(i, new Vector3()).applyMatrix4(m.matrixWorld).applyMatrix4(inv));
    });
    if (!pts.length) return;
    const keep = new Set(), d = [], h = [];
    const lo = new Vector3(Infinity, Infinity, Infinity), hi = new Vector3(-Infinity, -Infinity, -Infinity);
    for (const p of pts) { lo.min(p); hi.max(p); }
    for (let a = -2; a <= 2; a++) for (let b = -2; b <= 2; b++) for (let c = -2; c <= 2; c++) {
      if (!a && !b && !c) continue;
      const n = new Vector3(a, b, c).normalize();
      let best = pts[0], m = -Infinity;
      for (const p of pts) { const t = p.dot(n); if (t > m) { m = t; best = p; } }
      keep.add(best); d.push(n); h.push(m);
    }
    this.headPts = [...keep];
    this.hull = { d, h, c: lo.add(hi).multiplyScalar(0.5) };
  }

  /** once at load: how far every clip the behaviour plays reaches (char space), for the framing */
  measureReach(names = PLAYED, mixer = this.mixer, clips = this.clips) {
    const B = this.bones, head = B.Head, v = this.fx.v;
    const all = new Box3();
    const cy = Math.cos(BASE_YAW), sy = Math.sin(BASE_YAW);
    const add = (box, p) => { const x = p.x * cy + p.z * sy, z = -p.x * sy + p.z * cy; v.set(x, p.y, z); box.expandByPoint(v); };
    const pts0 = ['Hand', ...HAND_PTS.slice(1)];
    const bonesToTrack = [];
    for (const s of ['Left', 'Right']) for (const n of pts0) if (B[s + n]) bonesToTrack.push(B[s + n]);
    for (const n of ['LeftToe_End', 'RightToe_End', 'LeftFoot', 'RightFoot', 'Hips', 'LeftShoulder', 'RightShoulder',
      'LeftArm', 'RightArm', 'LeftForeArm', 'RightForeArm']) if (B[n]) bonesToTrack.push(B[n]);
    const p = new Vector3();
    for (const name of names) {
      const clip = clips.get(name);
      if (!clip) continue;
      const box = new Box3();
      const pts = [];
      const a = mixer.clipAction(clip);
      a.reset(); a.play();
      for (let k = 0; k <= 12; k++) {
        mixer.setTime((clip.duration * k) / 12 - (k === 12 ? 1e-3 : 0));
        head && head.scale.setScalar(HEAD_SCALE);
        this.char.updateMatrixWorld(true);
        for (const b of bonesToTrack) { add(box, p.setFromMatrixPosition(b.matrixWorld)); pts.push(v.x, v.y, v.z); }
        if (head && this.headPts) for (const hp of this.headPts) { add(box, p.copy(hp).applyMatrix4(head.matrixWorld)); pts.push(v.x, v.y, v.z); }
      }
      this.ptsByClip[name] = new Float32Array(pts);   // every sampled point, for the exact fit in setSize
      a.stop();
      this.reachByClip[name] = [box.min.x, box.max.x, box.min.y, box.max.y].map((x) => +x.toFixed(3));
      this.halfByClip[name] = Math.max(-box.min.x, box.max.x);
      all.union(box);
    }
    mixer.stopAllAction();
    mixer.setTime(0);
    if (mixer === this.mixer) this.reach = all;
  }

  /**
   * The recorded dances: a file of their own (animation only), fetched when he already stands there, so they never delay him.
   * One clip at a time is measured for the framing between two frames; the skeleton is put back as it was.
   */
  async loadDances(url, alive) {
    const loader = new GLTFLoader(); loader.setMeshoptDecoder(MeshoptDecoder);
    const gltf = await loader.loadAsync(url);
    for (const c of gltf.animations) {
      await new Promise((r) => setTimeout(r, 40)); if (!alive()) return;
      const keep = [], ch = this.char, m = this.model, cq = ch.quaternion.clone(), cp = ch.position.clone(), mp = m.position.clone();
      m.traverse((o) => keep.push([o, o.position.clone(), o.quaternion.clone(), o.scale.clone()]));
      ch.quaternion.identity(); ch.position.set(0, 0, 0); m.position.copy(this.base);
      try { this.measureReach([c.name], new AnimationMixer(m), new Map([[c.name, c]])); } finally {
      for (const [o, p, q, s] of keep) { o.position.copy(p); o.quaternion.copy(q); o.scale.copy(s); }
      ch.quaternion.copy(cq); ch.position.copy(cp); m.position.copy(mp); this.refreshModelInv(); }
      this.clips.set(c.name, c);
      this.fitClips([c.name]);
    }
  }

  action(name, loop) {
    let a = this.actions.get(name);
    if (!a) { a = this.mixer.clipAction(this.clips.get(name)); this.actions.set(name, a); }
    a.setLoop(loop ? LoopRepeat : LoopOnce, loop ? Infinity : 1);
    a.clampWhenFinished = !loop;
    return a;
  }
  has(name) { return this.clips.has(name); }
  /** the clip's whole reach fits the current frame (a narrow phone frame skips the widest few) */
  fits(name) { return this.close ? !CLOSE.skip.has(name) : !this.fitSet || !this.ptsByClip[name] || this.fitSet.has(name); }
  clipLen(name) { const c = this.clips.get(name); return c ? c.duration : 0; }
  later(sec, fn) { this.timers.push({ at: this.time + sec, fn }); }

  /** rig.ts playAuthored: each clip the way the lab's notes say (loops for the step's duration, held poses,
   *  per-clip fades, the made-to-go-together chains, S-curve fades). Returns its length (s). */
  play(names, opts = {}) {
    if (!this.mixer || !this.loop) return 0;
    const seq = names.filter((n) => this.clips.has(n));
    if (!seq.length) return 0;
    // the camera pulls back to the widest clip's frame first (the clip starts once it is there), so a wide gesture
    // never reaches under the app's side buttons; it comes back in after the clip has faded out (update())
    let delay = 0;
    if (this.sIdle) {
      let need = this.sIdle;
      for (const n of seq) if (this.sNeed[n]) need = Math.min(need, this.sNeed[n]);
      if (need < this.cam.s - 0.5) delay = this.zoomTo(need);
      else if (this.cam.dur > 0 && this.cam.to > need) this.zoomTo(need);
      this.pendingUntil = this.time + delay + 0.05;
    }
    seq.forEach((name, i) => {
      const p = CLIP_PLAY[name] || {};
      const last = i === seq.length - 1;
      const len = this.clips.get(name).duration - (p.from || 0);
      const run = p.loop && last && opts.dur ? opts.dur : len;
      const start = () => {
        const a = this.action(name, !!p.loop);
        if (!this.authored.has(a)) { this.authored.add(a); this.authoredList.push(a); }
        a.reset();
        if (p.from) a.time = p.from;
        a.setEffectiveWeight(1);
        a.timeScale = 0.92 + Math.random() * 0.16;   // never the exact same take twice
        a.play();
        const prev = this.oneShot === a ? null : this.oneShot;
        const recent = this.lastOut.a && this.time - this.lastOut.t < 0.5 ? this.lastOut : null;
        const chain = p.after ? p.after[prev ? prev.getClip().name : (recent ? recent.name : '')] : undefined;
        const fade = Math.max(0.02, chain ?? p.fadeIn ?? 0.2);
        if (chain !== undefined && !prev && recent && recent.a) recent.a.fadeOut(fade);
        (prev || this.loop).crossFadeTo(a, fade, false);
        if (p.ease) this.easeFade(prev || this.loop, a);
        this.oneShot = a;
        if (last) {
          const out = p.fadeOut ?? 0.2;
          const real = p.loop ? run : len / a.timeScale;
          this.later(Math.max(0.1, p.held ? real + 1.5 : real - out), () => {
            if (this.oneShot !== a) return;
            this.loop.enabled = true; this.loop.play();
            a.crossFadeTo(this.loop, out, false);
            this.lastOut = { name, a, t: this.time };
            this.oneShot = null;
          });
        }
      };
      if (delay === 0) start(); else this.later(delay, start);
      delay += last ? run : run - ((CLIP_PLAY[seq[i + 1]] || {}).fadeIn ?? 0.2);
    });
    return delay;
  }
  easeFade(...acts) {
    for (const a of acts) {
      const it = a._weightInterpolant;
      if (!it) continue;
      if (!it.__eased) { it.__eased = true; it.interpolate_ = easedInterpolate; }
      it.__ease0 = it.parameterPositions[0]; it.__ease1 = it.parameterPositions[1];
    }
  }
  /** fade a playing one-shot back to the idle loop now */
  stopClip() {
    const a = this.oneShot;
    if (!a || !this.loop) return;
    this.loop.enabled = true; this.loop.play();
    a.crossFadeTo(this.loop, (CLIP_PLAY[a.getClip().name] || {}).fadeOut ?? 0.2, false);
    this.lastOut = { name: a.getClip().name, a, t: this.time };
    this.oneShot = null;
  }
  // ── captured-dance layer (capture-layer.js) ───────────────────────────────────────────────────────────────────
  /** the dance layer wants clip `name` at playback `rate` ('' = let it go); true = it will play, false = keep the procedural fallback */
  setCapture(name, rate, beat) { return this.cap ? this.cap.setCapture(name, rate, beat) : false; }
  /** weights of idle / dance this frame, and the dolly to the steady shot of the dances (one that is too wide for it is skipped by fits()) */
  driveCapture(dt, music) {
    const c = this.cap;
    if (!c) return;
    c.drive(dt, this.oneShot);
    this.shot = !!((music || this.asked) && this.sDance);      // asked: a dance someone asked for ([DANCE]), framed like one to music
    if (this.shot && !this.oneShot && this.cam.dur === 0 && this.time > this.pendingUntil && Math.abs(this.sDance - this.cam.s) > 0.5) this.zoomTo(this.sDance);
  }
  get capActive() { return !!this.cap && this.cap.active; }
  setLookMode(m) { if (m === 'side' && this.lookMode !== 'side') this.side = Math.random() < 0.5 ? -1 : 1; this.lookMode = m; }

  /** Size + frame. obs = app chrome rects in canvas CSS px ({l,t,r,b}) that sit over the canvas. Every sampled
   *  point of every clip he plays (hands, fingers, arms, feet, monitor corners) is projected through the real
   *  camera at a candidate scale: a clip fits when all its points stay inside the canvas, below the top pad and off
   *  every obstacle. Idle he is framed at the largest scale his idle pose fits; each clip gets the largest scale it
   *  fits at, and play() dollies the camera back to it before the clip starts (feet stay on the bottom pad). */
  setSize(cssW, cssH, dpr, obs) {
    this.cssW = cssW; this.cssH = cssH;
    this.renderer.setPixelRatio(dpr);
    this.renderer.setSize(cssW, cssH, false);
    const aspect = cssW / cssH;
    this.camera.aspect = aspect;
    this.obs = obs || [];
    if (this.close) {
      let l = 0, r = cssW; for (const o of this.obs) if (o.l < cssW / 2) l = Math.max(l, o.r); else r = Math.min(r, o.l);
      const free = 2 * Math.min(cssW / 2 - l, r - cssW / 2), sc = Math.min(cssH / (CLOSE.up + CLOSE.down), free / CLOSE.wide);
      this._fit = null; this.fitSet = null; this.sIdle = 0; this.cam.dur = 0; this.cam.s = this.scale = sc; this.visH = cssH / sc;
      this.camera.updateProjectionMatrix(); this.followHead(0); return;
    }
    const r = this.reach, tanH = Math.tan((FOV / 2) * DEG);
    const y0 = r ? Math.min(r.min.y, 0) : 0;
    const names = Object.keys(this.ptsByClip);
    const idle = this.ptsByClip.idle_breathe;
    const place = (sc, out) => {     // camera for px-per-unit sc: centred on his axis, lowest idle point on the bottom pad
      const visH = cssH / sc, dist = visH / 2 / tanH;
      let cyc = y0 - FIT.padBottom / sc + visH / 2;
      if (idle) for (let it = 0; it < 2; it++) {
        let maxPy = -Infinity;
        for (let i = 0; i < idle.length; i += 3) { const k = dist / (dist - idle[i + 2]); maxPy = Math.max(maxPy, cssH / 2 - (idle[i + 1] - cyc) * sc * k); }
        cyc += (maxPy - (cssH - FIT.padBottom)) / sc;
      }
      out.visH = visH; out.dist = dist; out.cyc = cyc;
      return out;
    };
    const fitsAt = (name, sc, P, why) => {
      const free = isDance(name), pts = this.ptsByClip[name], mg = free ? 0 : FIT.sleeve * sc, o = free ? [] : this.obs, side = free ? -SHOT.over * cssW : FIT.side;
      for (let i = 0; i < pts.length; i += 3) {
        const k = P.dist / (P.dist - pts[i + 2]);
        const px = cssW / 2 + pts[i] * sc * k, py = cssH / 2 - (pts[i + 1] - P.cyc) * sc * k;
        if (py - mg < FIT.padTop || py > cssH + mg || px - mg < side || px + mg > cssW - side) {
          if (why) why.r = py - mg < FIT.padTop ? 'top' : py > cssH + mg ? 'bottom' : 'side';
          return false;
        }
        for (let j = 0; j < o.length; j++) if (py + mg > o[j].t && py - mg < o[j].b && px + mg > o[j].l && px - mg < o[j].r) { if (why) why.r = 'chrome'; return false; }
      }
      return true;
    };
    this._fit = { place, fitsAt, names };
    if (r && idle) {
      // idle frame: the largest scale the idle pose fits (3% steps down from "fills the height")
      const top = this.reachByClip.idle_breathe ? this.reachByClip.idle_breathe[3] : 1;
      let sc = (cssH - FIT.padTop - FIT.padBottom) / Math.max(0.5, top - y0);
      while (sc > 20 && !fitsAt('idle_breathe', sc, place(sc, this.camP))) sc *= 0.97;
      this.sIdle = sc;
      this.sNeed = {}; this.fitSet = new Set();
      this.fitClips(names);
      const cur = this.oneShot ? this.sNeed[this.oneShot.getClip().name] : 0;
      this.cam.dur = 0;
      this.applyCam(Math.min(sc, cur || (this.shot && this.sDance) || sc));
    } else {         // no reach yet: a whole-body frame
      this.fitSet = null; this.sIdle = 0;
      this.applyCam(cssH / Math.max(1.16, (2 * 0.37 * 1.08) / aspect));
    }
  }
  /** each clip's own frame: the largest scale at or under the idle one where all of it fits */
  fitClips(names) {
    const f = this._fit, sc = this.sIdle, P = {}; if (!f || !sc || !this.fitSet) return;
    for (const n of names) for (let k = sc, lo = sc * (isDance(n) ? SHOT.min : FIT.minZoom); k >= lo; k *= 0.97) if (f.fitsAt(n, k, f.place(k, P))) { this.sNeed[n] = k; this.fitSet.add(n); break; }
    this.sDance = sc; for (const n of this.fitSet) if (isDance(n)) this.sDance = Math.min(this.sDance, this.sNeed[n]);
  }
  /** camera for px-per-unit sc (feet held on the bottom pad, centred on his axis); no allocation */
  applyCam(sc) {
    const P = this.camP;
    if (this._fit && this.reach && this.ptsByClip.idle_breathe) this._fit.place(sc, P);
    else { P.visH = this.cssH / sc; P.dist = P.visH / 2 / Math.tan((FOV / 2) * DEG); P.cyc = P.visH / 2 - 0.04; }
    this.cam.s = sc; this.scale = sc;
    this.visH = P.visH;
    this.visHalf = (P.visH * this.camera.aspect) / 2;
    this.camera.position.set(0, P.cyc, P.dist);
    this.camera.lookAt(0, P.cyc, 0);
    this.camera.updateProjectionMatrix();
    this.camera.updateMatrixWorld();
  }
  /** the close-up's camera: on his neck and head, a little behind them, so that a nod or a sway stays a movement */
  followHead(dt) {
    const B = this.bones, c = this.close, n = B.Neck.getWorldPosition(this.tmp.v), h = B.Head.getWorldPosition(this.tmp.v2), x = (n.x + h.x) / 2, y = n.y;
    const go = (from, to) => { const v = from + (to - from) * (1 - Math.exp(-dt / CLOSE.follow)); return Math.max(to - CLOSE.slack, Math.min(to + CLOSE.slack, v)); };
    if (!c.on || !dt) { c.x = x; c.y = y; c.on = true; } else { c.x = go(c.x, x); c.y = go(c.y, y); }
    const spare = this.visH - CLOSE.up - CLOSE.down, bottom = c.y - CLOSE.down - spare * CLOSE.below, cy = bottom + this.visH / 2;
    this.camera.position.set(c.x, cy, this.visH / 2 / Math.tan((FOV / 2) * DEG)); this.camera.lookAt(c.x, cy, 0); this.camera.updateMatrixWorld();
  }
  /** start an eased dolly to scale sc; returns its length (s) */
  zoomTo(sc) {
    const c = this.cam;
    if (Math.abs(sc - c.s) < 0.5) { c.dur = 0; return 0; }
    c.from = c.s; c.to = sc; c.t0 = this.time; c.dur = 0.3 + 0.6 * Math.min(1, Math.abs(1 - sc / c.s));
    return c.dur;
  }
  /** test readout (state() only): per clip, the largest px-per-unit (3% steps) at which it fits this canvas */
  fitReport() {
    const f = this._fit; if (!f) return null;
    if (this._fitRep && this._fitRep.f === f) return this._fitRep.out;
    const out = {};
    const P = {}, P2 = {};
    for (let sc = 900; sc > 120; sc *= 0.97) {
      f.place(sc, P);
      for (const n of f.names) if (!(n in out) && f.fitsAt(n, sc, P)) {
        const why = {}; const s2 = sc / 0.97; f.fitsAt(n, s2, f.place(s2, P2), why);
        out[n] = Math.round(sc) + ':' + (why.r || '-');
      }
    }
    this._fitRep = { f, out };
    return out;
  }
  get pxPerUnit() { return this.scale || this.cssH / (this.visH || 1.16); }

  /** pointer in canvas-local CSS px -> a point on the plane z = 0.8 in front of him */
  setPointer(x, y) {
    if (x === null) { this.pointer = null; return; }
    const v = this.tmp.v2.set((x / this.cssW) * 2 - 1, -(y / this.cssH) * 2 + 1, 0.5).unproject(this.camera);
    const c = this.camera.position;
    v.sub(c).normalize();
    if (Math.abs(v.z) < 1e-6) return;
    const t = (0.8 - c.z) / v.z;
    this.pointer = this.pointerV.copy(c).addScaledVector(v, t);
  }
  /** close up: turn to this place in the picture (canvas-local CSS px) and stay with it for a moment */
  followPointer(x, y) {
    const part = (v) => Math.max(-1, Math.min(1, v)), line = this.cssH * FOLLOW.eyeLine, up = part((line - y) / line);
    this.follow = { yaw: part(x / (this.cssW / 2) - 1) * FOLLOW.yaw * DEG, pitch: up * (up > 0 ? FOLLOW.up : FOLLOW.down) * DEG, till: this.time + FOLLOW.hold };
  }

  /** where his head points as it stands now, in the character's space (radians): to his left and up are positive */
  headAt(out) {
    const f = this.tmp.v2.set(0, 0, 1).applyQuaternion(this.mquat(this.bones.Head, this.tmp.pq));
    out.yaw = Math.atan2(f.x, f.z); out.pitch = Math.atan2(f.y, Math.hypot(f.x, f.z)); return out;
  }

  rotateInChar(bone, q) {
    const pq = this.mquat(bone.parent, this.tmp.pq);
    const d = this.tmp.d.copy(pq).invert().multiply(q).multiply(pq);
    bone.quaternion.premultiply(d);
    bone.updateMatrixWorld(true);
  }
  refreshModelInv() { this.char.updateMatrixWorld(true); this.modelInv.copy(this.model.matrixWorld).invert(); }
  mpos(b, out) { return out.setFromMatrixPosition(b.matrixWorld).applyMatrix4(this.modelInv); }
  mquat(b, out) { this.ik.m.multiplyMatrices(this.modelInv, b.matrixWorld).decompose(this.ik.s, out, this.ik.sc); return out; }
  rot(bone, axis, angle) { if (!bone || angle === 0) return; this.rotateInChar(bone, this.tmp.q.setFromAxisAngle(axis, angle)); }

  /** rig.ts solveArm: two-bone IK for one arm (model space), blended by w */
  solveArm(sideName, target, pole, w) {
    const up = this.bones[sideName + 'Arm'], lo = this.bones[sideName + 'ForeArm'], hd = this.bones[sideName + 'Hand'];
    if (!up || !lo || !hd || w <= 0.001) return;
    const { a, b, c, d, n, e, q } = this.ik;
    this.ik.save1.copy(up.quaternion); this.ik.save2.copy(lo.quaternion);
    this.mpos(up, a); this.mpos(lo, b); this.mpos(hd, c);
    const l1 = a.distanceTo(b), l2 = b.distanceTo(c);
    d.subVectors(target, a);
    let dist = d.length();
    if (dist < 1e-6) return;
    d.divideScalar(dist);
    dist = Math.min(Math.max(dist, Math.abs(l1 - l2) + 1e-4), (l1 + l2) * 0.999);
    n.copy(pole).addScaledVector(d, -pole.dot(d));
    if (n.lengthSq() < 1e-8) n.subVectors(b, a).addScaledVector(d, -this.ik.t1.subVectors(b, a).dot(d));
    n.normalize();
    const cosA = Math.min(1, Math.max(-1, (l1 * l1 + dist * dist - l2 * l2) / (2 * l1 * dist)));
    const sinA = Math.sqrt(1 - cosA * cosA);
    e.copy(a).addScaledVector(d, l1 * cosA).addScaledVector(n, l1 * sinA);
    q.setFromUnitVectors(this.ik.t1.subVectors(b, a).normalize(), this.ik.t2.subVectors(e, a).normalize());
    this.rotateInChar(up, q);
    this.mpos(lo, b); this.mpos(hd, c);
    const tt = this.ik.t3.copy(a).addScaledVector(d, dist);
    q.setFromUnitVectors(this.ik.t1.subVectors(c, b).normalize(), this.ik.t2.subVectors(tt, b).normalize());
    this.rotateInChar(lo, q);
    if (w < 0.999) {
      this.ik.bq.copy(up.quaternion); up.quaternion.copy(this.ik.save1).slerp(this.ik.bq, w);
      this.ik.bq.copy(lo.quaternion); lo.quaternion.copy(this.ik.save2).slerp(this.ik.bq, w);
      up.updateMatrixWorld(true);
    }
  }

  /** rig.ts clearHead (CLIP_FIX): a hand point inside the monitor (grown by headPad) is moved out along the
   *  line from the monitor's middle through the hand, by IK on the wrist; the wrist keeps the clip's orientation */
  /** placed: after contact.js, a hand it put on the monitor is where it belongs and is left alone */
  clearHead(placed) {
    const B = this.bones, head = B.Head;
    if (!head || !this.hull) return;
    const { d, h, c } = this.hull, f = this.fx, st = this.fixStats;
    st.frames++;
    let before = false, after = false;
    for (let si = 0; si < 2; si++) {
      const side = si ? 'Right' : 'Left'; if (placed && this.contact.holds(si)) continue;
      for (let pass = 0; pass < 2; pass++) {
        const mh = f.m.multiplyMatrices(this.modelInv, head.matrixWorld);
        const mi = f.mi.copy(mh).invert();
        const pad = CLIP_FIX.headPad / mh.getMaxScaleOnAxis();
        const pts = f.pts;
        let n = 0;
        const cen = f.u.set(0, 0, 0);
        for (const name of HAND_PTS) {
          const b = B[side + name];
          if (!b) continue;
          if (!pts[n]) pts[n] = new Vector3();
          this.mpos(b, pts[n]).applyMatrix4(mi);
          cen.add(pts[n]); n++;
        }
        if (!n) break;
        const u = cen.multiplyScalar(1 / n).sub(c).normalize();
        let t = 0, inside = false;
        for (let i = 0; i < n; i++) {
          const p = pts[i];
          let inPad = true, inShell = true;
          for (let k = 0; k < d.length; k++) {
            const pd = p.dot(d[k]);
            if (pd >= h[k] + pad) inPad = false;
            if (pd >= h[k]) inShell = false;
            if (!inPad) break;
          }
          if (inShell) inside = true;
          if (!inPad) continue;
          let te = Infinity;
          for (let k = 0; k < d.length; k++) { const ud = u.dot(d[k]); if (ud > 1e-6) te = Math.min(te, (h[k] + pad - p.dot(d[k])) / ud); }
          if (te < Infinity) t = Math.max(t, te);
        }
        if (pass === 0 && inside) before = true;
        if (t <= 0) break;
        const hand = B[side + 'Hand'], arm = B[side + 'Arm'], fore = B[side + 'ForeArm'];
        if (!hand || !arm || !fore) break;
        const w = this.mpos(hand, f.w);
        const tgt = this.ik.tgt.copy(w).applyMatrix4(mi).addScaledVector(u, t * 1.01).applyMatrix4(mh);
        const s0 = this.mpos(arm, f.s), e = this.mpos(fore, f.e);
        const axis = this.ik.t5.subVectors(w, s0).normalize();
        const pole = this.ik.pole.subVectors(e, s0);
        pole.addScaledVector(axis, -pole.dot(axis));
        if (pole.lengthSq() < 1e-10) pole.set(side === 'Left' ? 0.7 : -0.7, -0.25, -0.65);
        pole.normalize();
        const qh = this.mquat(hand, f.q);
        this.solveArm(side, tgt, pole, 1);
        const now = this.mquat(hand, f.q2).invert();
        this.rotateInChar(hand, qh.multiply(now));
      }
    }
    const mh = f.m.multiplyMatrices(this.modelInv, head.matrixWorld);
    const mi = f.mi.copy(mh).invert();
    for (let si = 0; si < 2 && !after; si++) for (const name of HAND_PTS) {
      const b = B[(si ? 'Right' : 'Left') + name];
      if (!b) continue;
      const p = this.mpos(b, f.v).applyMatrix4(mi);
      let inShell = true;
      for (let k = 0; k < d.length && inShell; k++) if (p.dot(d[k]) >= h[k]) inShell = false;
      if (inShell) { after = true; break; }
    }
    if (before) st.headBefore++;
    if (after) st.headAfter++;
  }

  /** rig.ts floorStep (CLIP_FIX): a clip that pushes the toes below their rest height lifts him by that much */
  floorStep() {
    const B = this.bones;
    if (!B.LeftToeBase || !B.RightToeBase) return;
    const y = Math.min(this.mpos(B.LeftToeBase, this.fx.v).y, this.mpos(B.RightToeBase, this.fx.v).y);
    const want = this.fixOn ? Math.max(0, this.toeRest - CLIP_FIX.floorTol - y) : 0;
    if (want === this.lift) return;
    this.lift = want;
    this.model.position.y = this.base.y + want * this.model.scale.y;
    this.model.updateMatrixWorld(true);
    this.modelInv.copy(this.model.matrixWorld).invert();
    this.fixStats.liftMaxMm = Math.max(this.fixStats.liftMaxMm, want * 1000);
  }

  desiredLook() {
    const head = this.bones.Head;
    if (!head) return null;
    this.following = !!this.follow && this.time < this.follow.till;      // the mouse wins, also over a gesture that turns his head
    if (this.following) { this._want.rawYaw = this._want.yaw = this.follow.yaw - this.char.rotation.y; this._want.pitch = this.follow.pitch; return this._want; }
    let p;
    const t = this.tmp.v2;
    if (this.lookMode === 'cursor' && this.pointer) p = this.pointer;
    else if (this.lookMode === 'down') p = t.set(0.25 * this.side, -0.9, 0.9);
    else if (this.lookMode === 'side') p = t.set(1.6 * this.side, 0.95, 0.9);
    else if (this.lookMode === 'up') p = t.set(-0.5, 2.2, 0.9);
    else p = this.camera.position;
    const d = head.getWorldPosition(this.tmp.v).sub(p).negate();
    d.applyAxisAngle(Y, -this.char.rotation.y);
    const yaw = Math.atan2(d.x, d.z), pitch = Math.atan2(d.y, Math.hypot(d.x, d.z));
    this._want.rawYaw = yaw;
    this._want.yaw = Math.max(-LOOK.maxYaw * DEG, Math.min(LOOK.maxYaw * DEG, yaw));
    this._want.pitch = Math.max(-LOOK.maxPitchDown * DEG, Math.min(LOOK.maxPitchUp * DEG, pitch));
    return this._want;
  }

  /** rig.ts update, one standing character. dt in seconds. */
  update(dtRaw, still, dance, acting) {
    if (!this.mixer) return;
    const dt = Math.min(Math.max(dtRaw, 0), 0.05);
    this.time += dt;
    const t = this.time;
    for (let i = this.timers.length - 1; i >= 0; i--) if (this.timers[i].at <= t) { const fn = this.timers[i].fn; this.timers.splice(i, 1); fn(); }
    const c = this.cam;
    if (c.dur > 0) {
      const u = Math.min(1, (t - c.t0) / c.dur), e = u * u * (3 - 2 * u);
      this.applyCam(c.from + (c.to - c.from) * e);
      if (u >= 1) c.dur = 0;
    } else if (this.sIdle && c.s < this.sIdle - 0.5 && !this.oneShot && !this.capActive && !this.shot && t > this.pendingUntil
      && t - this.lastOut.t > ((CLIP_PLAY[this.lastOut.name] || {}).fadeOut ?? 0.2) + 0.15) this.zoomTo(this.sIdle);
    // 1. joints this layer writes back to last frame's clip pose, 2. the clip
    const cp = this.clipPose;
    for (let i = 0; i < cp.length; i++) cp[i][0].quaternion.copy(cp[i][1]);
    if (this.hipClip) this.bones.Hips.position.copy(this.hipClip);
    if (!still) this.driveCapture(dt, !!dance && dance.danceW > 0.3);
    this.mixer.update(still ? 0 : dt);
    for (let i = 0; i < cp.length; i++) cp[i][1].copy(cp[i][0].quaternion);
    if (this.hipClip) this.hipClip.copy(this.bones.Hips.position);
    this.bones.Head && this.bones.Head.scale.setScalar(HEAD_SCALE);
    let aw = 0;
    const al = this.authoredList;
    for (let i = 0; i < al.length; i++) aw += al[i].enabled ? al[i].getEffectiveWeight() : 0;
    this.fixOn = aw > 0.001;

    const want = this.desiredLook();
    let bodyTarget = BASE_YAW;
    if (want) {
      const lim = LOOK.maxYaw * DEG * 0.75, over = want.rawYaw, off = this.bodyYaw.x - BASE_YAW;
      if (Math.abs(over) > lim) bodyTarget = BASE_YAW + off + (over - Math.sign(over) * lim) * 0.5;
      else bodyTarget = BASE_YAW + off * 0.985;
      bodyTarget = Math.max(BASE_YAW - 7 * DEG, Math.min(BASE_YAW + 8 * DEG, bodyTarget));
    }
    if (!still) springStep(this.bodyYaw, bodyTarget, 1.6, dt);
    this.char.rotation.y = this.bodyYaw.x;
    this.refreshModelInv();

    // 3. breathing and the relaxed arms of the idle loop
    const idleW = still ? 1 : Math.min(1, this.loop ? this.loop.getEffectiveWeight() : 1);
    const B = this.bones;
    if (this.body) this.body.readClip();
    if (!still) {
      const breath = Math.sin((t * 2 * Math.PI) / 4.4);
      this.rot(B.Spine1, X, -breath * 0.7 * DEG);
      this.rot(B.Spine2, X, -breath * 1.0 * DEG);
      this.rot(B.LeftShoulder, Z, breath * 0.6 * DEG);
      this.rot(B.RightShoulder, Z, -breath * 0.6 * DEG);
    }
    this.rot(B.LeftArm, Z, -ARM.inward * idleW);
    this.rot(B.RightArm, Z, ARM.inward * idleW);
    this.rot(B.LeftArm, X, -ARM.forward * idleW);
    this.rot(B.RightArm, X, -ARM.forward * idleW);
    this.rot(B.LeftForeArm, X, -ARM.elbow * idleW);
    this.rot(B.RightForeArm, X, -ARM.elbow * idleW);

    // 3b. body language: acting, handed over to the dance as the music takes him; a recorded clip keeps its own body and hands
    if (!still && this.body && acting) {
      const dw = dance && dance.pose ? dance.danceW : 0, P = this.pose;
      if (dw > 0.004) mix(P, acting, dance.pose, dw); else copy(P, acting);
      const ow = this.oneShot || this.time - this.lastOut.t < 0.6 ? Math.min(1, Math.max(0, 1 - idleW - (this.cap ? this.cap.e * (1 - (this.oneShot ? this.oneShot.getEffectiveWeight() : 0)) : 0))) : 0;
      if (ow > 0.004) fade(P, 1 - ow * 0.85);
      this.body.limitX = this.visHalf / this.model.scale.x - 0.17;
      const lead = this.oneShot || (this.capActive ? this.cap.cur : null);
      this.body.apply(P, dt, { clip: lead ? lead.getClip().name : '', fading: (idleW > 0.02 && idleW < 0.98) || (this.capActive && this.cap.changing), arms: 1 - ow, calm: dw * dance.calm });
      const signing = !!this.signs && this.signs.w > 0;
      if (dw > 0.004 && !signing) dance.performer.applyFingers(this.body, P, dw * (1 - ow));      // counting, the phone, the horns: shapes the Pose has no channel for
      if (signing) this.signs.apply(this.body, P);
      this.fixOn = true;
    }

    // 4. look-at shared along the chain; the aim fades out on clips that turn the head themselves
    const os = this.oneShot;
    const aimTo = !this.following && os && this.authored.has(os) && !AIM_CLIPS.has(os.getClip().name) ? 0 : 1;
    if (aimTo < 1 || this.aimW.x !== 1) {
      springStep(this.aimW, aimTo, 6, still ? 0 : dt);
      if (aimTo === 1 && this.aimW.x > 0.9995) { this.aimW.x = 1; this.aimW.v = 0; }
    }
    if (this.close) {      // where the pose alone points his head, smoothed: on top of that a turn to the mouse would come out far on one side and short on the other
      const h = this.headAt(this.headRaw), b = this.headBase, k = still || !b.seen ? 1 : 1 - Math.exp(-dt * 3); b.seen = true; b.yaw += (h.yaw - b.yaw) * k; b.pitch += (h.pitch - b.pitch) * k;
      if (this.following) { want.rawYaw = want.yaw -= b.yaw; want.pitch -= b.pitch; }
    }
    const ty = want ? want.yaw * this.aimW.x : 0, tp = want ? want.pitch * this.aimW.x : 0;
    const dy = still ? 0 : drift(t, 0.37, 0.61, 0.23) * 2.2 * DEG, dp = still ? 0 : drift(t + 11, 0.29, 0.53, 0.41) * 1.4 * DEG;
    if (still) { this.yaw.x = ty; this.pitch.x = tp; }
    else { springStep(this.yaw, ty, LOOK.headOmega, dt); springStep(this.pitch, tp, LOOK.headOmega, dt); }
    const Rq = this.look.r.setFromAxisAngle(Y, this.yaw.x + dy).multiply(this.look.p.setFromAxisAngle(X, -(this.pitch.x + dp)));
    let prev = this.look.prev.identity(), cum = 0;
    for (let i = 0; i < LOOK.chain.length; i++) {
      const b = B[LOOK.chain[i][0]];
      cum += LOOK.chain[i][1];
      const next = this.look.next.identity().slerp(Rq, Math.min(1, cum));
      if (!b) continue;
      const step = this.look.step.copy(prev).invert().premultiply(next);
      this.rotateInChar(b, step);
      prev = this.look.prev.copy(next);
    }
    // 5. hands outside the monitor, toes never through the floor (only while an authored clip shows)
    if (this.fixOn) this.clearHead();
    if (this.arms) {      // elbows, forearms, wrists and thumbs as a body has them; that turns the fingers, so the monitor is checked once more
      const os2 = this.oneShot, P = this.pose; const C = this.touching || (this.touching = { clip: '', weight: 0, flat: 0, touch: null });
      C.clip = os2 ? os2.getClip().name : ''; C.weight = os2 ? os2.getEffectiveWeight() : 0; C.flat = this.fixOn ? P.flat : 0; C.touch = !still && dance && dance.danceW * (1 - C.weight) > 0.5 ? dance.touch : null;
      this.grips.apply(C.clip, C.weight, still ? 0 : dt); this.contact.apply(still ? 0 : dt, C);
      this.arms.update(still ? 0 : dt);
      for (let i = 0; i < 4 && this.contact.settle(i); i++) this.arms.update(0, true);
      if (this.fixOn) { this.clearHead(true); this.arms.update(0, true); }
      this.contact.shown(still ? 0 : dt);
    }
    if (this.fixOn || this.lift !== 0) this.floorStep();
    // the eyes lead the head
    const ex = want ? (want.yaw - this.yaw.x) / (LOOK.maxYaw * DEG) + (want.yaw / (LOOK.maxYaw * DEG)) * 0.35 : 0;
    const ey = want ? (want.pitch - this.pitch.x) / (LOOK.maxPitchUp * DEG) + (want.pitch / (LOOK.maxPitchUp * DEG)) * 0.35 : 0;
    if (still) { this.eyeX.x = ex; this.eyeY.x = ey; }
    else { springStep(this.eyeX, Math.max(-1, Math.min(1, ex)), LOOK.eyeOmega, dt); springStep(this.eyeY, Math.max(-1, Math.min(1, ey)), LOOK.eyeOmega, dt); }
  }

  render(dt = 0) {
    if (this.close) this.followHead(dt);
    const B = this.bones, a = this.tmp.v, b = this.tmp.v2, f = this.fx;
    if (B.LeftFoot && B.LeftToeBase) {      // contact shadows follow the shoes
      const k = this.model.scale.x, at = (s, o) => { B[s + 'Foot'].getWorldPosition(o); B[s + 'ToeBase'].getWorldPosition(f.u); const y = Math.min(o.y - 0.14 * k, f.u.y - 0.035 * k); o.add(f.u).multiplyScalar(0.5); o.y = y; };
      at('Left', a); at('Right', b); B.Hips.getWorldPosition(f.s); this.ground.update(a, b, f.s.x, f.s.z);
    }
    this.renderer.render(this.scene, this.camera);
  }
  /** slow device: stop drawing the shadow map (the baked occlusion and the floor shadows stay) */
  dropShadows() { const k = this.lights.key; if (!k.castShadow) return false; k.castShadow = false; return true; }

  /** screen glass corners TL, TR, BR, BL in canvas CSS px into this.quad; false when the glass faces away */
  screenQuad() {
    const sc = this.screen;
    if (!sc || sc.corners.length !== 4) return false;
    const v = this.tmp.v, q = this.quad;
    for (let k = 0; k < 4; k++) {
      sc.mesh.getVertexPosition(sc.corners[k], v).applyMatrix4(sc.mesh.matrixWorld).project(this.camera);
      q[k * 2] = ((v.x + 1) / 2) * this.cssW; q[k * 2 + 1] = ((1 - v.y) / 2) * this.cssH;
    }
    return (q[2] - q[0]) * (q[7] - q[1]) - (q[3] - q[1]) * (q[6] - q[0]) > 0;
  }

  /** test readout (state() only, never per frame): canvas CSS px of a jacket point on the side away from the pocket square and a point on the
   *  monitor's chin just under the glass, for colour checks */
  anchors() {
    const B = this.bones, v = new Vector3(), q = this.quad, out = {};
    if (B.Spine1) {
      B.Spine1.getWorldPosition(v); v.x -= 0.075; v.y -= 0.04; v.project(this.camera);
      out.jacket = [((v.x + 1) / 2) * this.cssW, ((1 - v.y) / 2) * this.cssH].map((x) => +x.toFixed(1));
    }
    if (this.screenQuad()) {
      const bx = (q[4] + q[6]) / 2, by = (q[5] + q[7]) / 2, tx = (q[0] + q[2]) / 2, ty = (q[1] + q[3]) / 2;
      out.chin = [bx + (bx - tx) * 0.2, by + (by - ty) * 0.2].map((x) => +x.toFixed(1));
    }
    return out;
  }

  /** torso-width body rect in canvas CSS px (click target) */
  bodyRect(out) {
    const r = this.reach;
    if (!r) return null;
    const v = this.tmp.v;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < 4; i++) {
      v.set(i & 1 ? 0.14 : -0.14, i & 2 ? 1 : 0, 0).project(this.camera);
      const px = ((v.x + 1) / 2) * this.cssW, py = ((1 - v.y) / 2) * this.cssH;
      x0 = Math.min(x0, px); x1 = Math.max(x1, px); y0 = Math.min(y0, py); y1 = Math.max(y1, py);
    }
    out.x0 = x0; out.x1 = x1; out.y0 = y0; out.y1 = y1;
    return out;
  }

  dispose() {
    if (this.mixer) { this.mixer.stopAllAction(); this.mixer.uncacheRoot(this.model); }
    this.scene.traverse((o) => {
      if (o.geometry) o.geometry.dispose();
      const mats = o.material ? (Array.isArray(o.material) ? o.material : [o.material]) : [];
      for (const m of mats) { for (const k of ['map', 'normalMap', 'roughnessMap']) if (m[k]) m[k].dispose(); m.dispose(); }
    });
    this.own.forEach((t) => t.dispose()); this.env.dispose(); if (this.lights.key.shadow) this.lights.key.shadow.dispose();
    this.renderer.dispose();
    this.renderer.forceContextLoss();
  }
}

// ── STYLE: the face-box is measured and read, not shown: the picture on the tube is made from it (crt.js) ──
const STYLE = `
.face-box.${MODE}{visibility:hidden;border:0;box-shadow:none;box-sizing:border-box;padding-bottom:0;overflow:hidden}
.face-box.${MODE}.shake{animation:none}
.face-box.${MODE} .side-visualizer,.face-box.${MODE} .visualizer-container{display:none!important}
canvas.mf-stage{position:absolute;left:0;top:0;z-index:2;pointer-events:none;display:block}
canvas.mf-close{-webkit-mask-image:linear-gradient(#000 86%,transparent);mask-image:linear-gradient(#000 86%,transparent)}
`;

/**
 * Mount the character into the face area. Resolves to a controller, or rejects (no WebGL, load error); on any
 * failure nothing is left behind and the plain eyes face keeps showing.
 * opts: { box (.face-box), container (.face-container), glbUrl, dancesUrl, reduced, t0, closeup (head and shoulders only) }
 */
export async function mount(opts) {
  const { box, container, glbUrl, dancesUrl, reduced } = opts;
  const t0 = opts.t0 || performance.now();
  let stopped = false, raf = null, pollT = null, ro = null, styleEl = null, rig = null;
  const canvas = document.createElement('canvas');
  canvas.className = 'mf-stage';
  canvas.setAttribute('aria-hidden', 'true');
  const cleanupDom = () => {
    if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
    box.classList.remove(MODE);
    const s = box.style;
    s.width = ''; s.height = ''; s.paddingTop = '';
    if (styleEl && styleEl.parentNode) styleEl.parentNode.removeChild(styleEl);
  };
  try {
    rig = new Rig(canvas, box); if (opts.closeup) { rig.close = { on: false, x: 0, y: 0 }; canvas.classList.add('mf-close'); }
    await rig.load(glbUrl);
  } catch (e) {
    if (rig) try { rig.dispose(); } catch (_) { /* ignore */ }
    cleanupDom();
    throw e;
  }

  // the eyes + mouth group, measured before the box is re-sized (its sizes are px / vw, not box-relative)
  const eyesEl = box.querySelector('.eyes-container'), mouthEl = box.querySelector('.mouth-container');
  const groupSize = () => {
    const ec = getComputedStyle(eyesEl);
    const gw = Math.max(eyesEl.offsetWidth, mouthEl ? mouthEl.offsetWidth : 0);
    const gh = eyesEl.offsetHeight + parseFloat(ec.marginBottom || '0') + (mouthEl ? mouthEl.offsetHeight : 0);
    return [gw, gh];
  };
  styleEl = document.getElementById('mascot-full-css');
  if (!styleEl) { styleEl = document.createElement('style'); styleEl.id = 'mascot-full-css'; styleEl.textContent = STYLE; document.head.appendChild(styleEl); }
  container.insertBefore(canvas, container.firstChild);

  let W = 0, H = 0, dpr = startDpr(), dprDropped = false;
  /** The face area the app's own chrome leaves clear. The transcript panel across the bottom ends the canvas above
   *  it; the edge-tab columns at the sides only cover part of the height, so they are passed to the fit as obstacles
   *  (he may be wider than the gap between them above and below, never across them). Re-read about once a second,
   *  so a panel that opens or closes re-frames. */
  const NOTICE = '#suno-status', CHROME = ['#transcript-panel', '.controls-left', '.controls-right', NOTICE];
  const GAP = 4;
  let FX = 0, FY = 0, FW = 0, FH = 0, chromeKey = '', OBS = [];
  const freeRect = () => {
    const cw = container.clientWidth, ch = container.clientHeight;
    const cr = container.getBoundingClientRect();
    let y0 = 0, y1 = ch, key = '';
    const obs = [];
    for (const sel of CHROME) {
      const el = document.querySelector(sel);
      if (!el || container.contains(el)) continue;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden' || +cs.opacity === 0) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) continue;
      const l = r.left - cr.left, t = r.top - cr.top, rr = r.right - cr.left, b = r.bottom - cr.top;
      if (rr <= 0 || l >= cw || b <= 0 || t >= ch) continue;
      key += sel + Math.round(l) + ',' + Math.round(t) + ',' + Math.round(r.width) + ',' + Math.round(r.height) + ';';
      if (sel === NOTICE) y0 = Math.min(Math.max(0, b + 8 - FIT.padTop), ch * 0.25);      // the notice about a song in the making stands at the top for minutes: his head stays under it
      else if (r.width > cw * 0.5 && t > ch * 0.45) y1 = Math.min(y1, t - 6);   // a panel across the lower part
      else if (r.width < cw * 0.3) obs.push({ l: l - GAP, t: t - GAP, r: rr + GAP, b: b + GAP });
    }
    y1 = Math.max(y1, ch * 0.55);
    return { x: 0, y: y0, w: cw, h: y1 - y0, obs, key: key + cw + 'x' + ch };
  };
  const layout = () => {
    const cw = container.clientWidth, ch = container.clientHeight;
    if (!cw || !ch) return;
    const fr = freeRect();
    FX = Math.round(fr.x); FY = Math.round(fr.y); FW = Math.round(fr.w); FH = Math.round(fr.h); chromeKey = fr.key;
    OBS = fr.obs.map((o) => ({ l: o.l - FX, t: o.t - FY, r: o.r - FX, b: o.b - FY }));
    const cs = canvas.style;
    cs.left = FX + 'px'; cs.top = FY + 'px'; cs.width = FW + 'px'; cs.height = FH + 'px';
    // face-box = the glass: the group fills FACE_FILL of the width, centred; the original box size comes back on stop
    box.classList.remove(MODE); box.style.width = ''; box.style.height = ''; box.style.paddingTop = '';
    const [gw, gh] = groupSize();
    const aspect = rig.screen ? rig.screen.aspect : 4 / 3;
    W = gw / FACE_FILL; H = W / aspect;
    if (H < gh * 1.04) { H = gh * 1.04; W = H * aspect; }
    box.classList.add(MODE);
    box.style.width = W.toFixed(1) + 'px'; box.style.height = H.toFixed(1) + 'px';
    box.style.paddingTop = ((H - gh) / 2).toFixed(1) + 'px';
    if (rig.crt) { rig.crt.measure(); rig.contact.mouthAt(rig.crt.mouth()); }
    rig.setSize(FW, FH, dpr, OBS);
  };
  layout();

  const st = { frames: 0, ttffMs: 0, dpr, longFrames: 0, lastStateKey: '', tier: 0, dances: 0 };
  let last = 0;
  let mouthTill = 0;
  /** the mouth is moving: his voice, or singing along */
  const mouthMoves = () => readState() === 'speaking' || (window.ttsAmplitude || 0) > 0 || (window.__mascotSingAmp || 0) > 0.02 ? (mouthTill = performance.now() + 700, true) : performance.now() < mouthTill;
  const paintFace = () => (rig.crt ? rig.crt.update(mouthMoves()) : false);

  // ── behaviour driver (Companion.tsx startBeat / fire, re-pointed at the app's state) ──
  const sched = new Scheduler((n) => rig.has(n) && rig.fits(n), (n) => rig.clipLen(n));
  const dance = new MusicDance();
  const acting = new Acting();
  const signs = rig.signs = new SignLayer(() => box.querySelectorAll('.eye'));      // a hand sign asked for by [MOVE:...]
  let voiceBuf = null, voice = 0, said = '', saidAt = 0;
  /** how loud he is speaking right now, 0..1 (the same signal as the mouth) */
  const voiceLevel = () => {
    const an = window.audioAnalyser; if (appState !== 'speaking') return 0;
    if (!an || !an.getByteTimeDomainData) return 0.25 + 0.3 * Math.max(0, Math.sin(rig.time * 9)) * Math.max(0, Math.sin(rig.time * 1.7) + 0.5);
    if (!voiceBuf || voiceBuf.length !== an.fftSize) voiceBuf = new Uint8Array(an.fftSize);
    an.getByteTimeDomainData(voiceBuf); let s = 0; for (let i = 0; i < voiceBuf.length; i += 2) { const v = (voiceBuf[i] - 128) / 128; s += v * v; }
    return Math.min(1, Math.sqrt((2 * s) / voiceBuf.length) * 4.5);
  };
  /** what he is saying: his last message in the transcript (read a few times a second) */
  const saying = () => {
    if (appState !== 'speaking') return ''; if (rig.time - saidAt < 0.3) return said; saidAt = rig.time;
    const l = document.querySelectorAll('.tp-msg.assistant:not(.tp-thinking) .tp-text'); said = l.length ? l[l.length - 1].textContent.trim() : ''; return said;
  };
  const act = (dt) => {
    voice = voiceLevel();
    const P = acting.step(dt, { state: appState, amp: voice, text: saying(), busy: !!rig.oneShot });
    if (acting.wantClip && rig.has(acting.wantClip) && rig.fits(acting.wantClip) && !dancing() && !moving()) { rig.play([acting.wantClip]); sched.started('words', rig.time, rig.clipLen(acting.wantClip)); }
    if (rig.glow) rig.glow.intensity = 0.035 + 0.10 * Math.max(voice, dance.singAmp || 0);
    return signs.step(dt, P);
  };
  const timeline = [], queued = [];
  let cur = null, lookUntil = 0, lastActive = 0, stillFired = false, dozing = false;
  let stillAfter = rand(TIMING.stillAfter), dozeAfter = rand(TIMING.dozeAfter);
  let nextAmbient = rand(TIMING.ambientEvery), nextGlance = rand(TIMING.glanceEvery);
  let appState = 'idle', pointerKnown = false, ptr = { x: 0, y: 0, dirty: false, down: false };
  const leftEye = document.getElementById('left-eye'), statusDot = document.getElementById('status-dot');
  const lp = document.getElementById('left-pupil-container'), rp = document.getElementById('right-pupil-container');
  let pupilKey = '';
  const startBeat = (name, steps) => {
    timeline.length = 0;
    let t = rig.time;
    for (const res of steps) {
      timeline.push({ at: t, res });
      t += res.dur;
    }
    cur = { name, until: t };
    lookUntil = t;
    sched.started(name, rig.time, t - rig.time);
  };
  const runStep = (res) => {
    const look = res.step.look === 'cursor' && !pointerKnown ? 'user' : res.step.look;
    rig.setLookMode(look || 'user');
    if (res.clip) rig.play([res.clip], { dur: res.dur });
  };
  const fire = (name) => {
    if (signs.on) return false;      // nothing of his own on top of a sign that is being shown
    const res = sched.request(name, rig.time);
    if (!res) return false;
    const delay = rand(res.reaction.delay);
    sched.started(name, rig.time, delay + res.steps.reduce((s, x) => s + x.dur, 0));
    if (delay <= 0) startBeat(name, res.steps);
    else queued.push({ at: rig.time + delay, name, steps: res.steps });
    return true;
  };
  const interrupt = () => {
    queued.length = 0; timeline.length = 0; sched.clear(rig.time); cur = null; lookUntil = 0;
  };
  const readState = () => {
    if (statusDot && statusDot.classList.contains('speaking')) return 'speaking';
    if (leftEye && leftEye.classList.contains('thinking')) return 'thinking';
    if (leftEye && leftEye.classList.contains('listening')) return 'listening';
    return 'idle';
  };
  // asked for by a tag ([DANCE], [MOVE]; core/characterMoves.js): a recorded dance on its own clock, or one movement. Both
  // outlast his own reply starting and ending, so they are not cut off by the words that carried the tag.
  let asked = null, moveUntil = 0;
  const dancing = () => dance.active || !!asked;
  const moving = () => rig.time < moveUntil;
  const wake = () => { lastActive = rig.time; stillFired = false; if (dozing) { dozing = false; interrupt(); rig.stopClip(); } };
  const endDance = () => { if (!asked) return; asked = null; rig.asked = false; rig.setCapture('', 1, null); lastActive = rig.time; };
  const holdDance = () => {
    if (!asked) return;
    if (rig.time >= asked.until) { endDance(); return; }
    rig.asked = true; rig.setCapture(asked.clip, 1, null);
  };
  const behave = () => {
    const now = rig.time;
    const s = readState();
    if (s !== appState) {
      const was = appState;
      appState = s;
      lastActive = now; stillFired = false;
      if (dozing) { dozing = false; interrupt(); rig.stopClip(); fire('wake'); }
      if (!moving() && (was === 'speaking' || was === 'thinking' || s !== 'idle')) { interrupt(); if (was !== 'idle') rig.stopClip(); }
      if (s === 'listening' && !dancing() && !moving()) fire('listen');
      else if (s === 'thinking' && !dancing() && !moving()) fire('think');
    }
    if (s !== 'idle') lastActive = now;
    // pointer: glances, clicks, wakes him
    if (ptr.dirty) {
      ptr.dirty = false; pointerKnown = true;
      rig.setPointer(ptr.x, ptr.y); if (rig.close) rig.followPointer(ptr.x, ptr.y);
      lastActive = now; stillFired = false;
      if (dozing) { dozing = false; interrupt(); rig.stopClip(); fire('wake'); }
      if (ptr.down) {
        ptr.down = false;
        const b = rig.bodyRect(hit);
        if (b && ptr.x >= b.x0 && ptr.x <= b.x1 && ptr.y >= b.y0 && ptr.y <= b.y1) fire('click');
      }
    }
    for (let i = queued.length - 1; i >= 0; i--) if (queued[i].at <= now) { const q = queued.splice(i, 1)[0]; startBeat(q.name, q.steps); }
    for (let i = timeline.length - 1; i >= 0; i--) if (timeline[i].at <= now) runStep(timeline.splice(i, 1)[0].res);
    if (cur && now > cur.until + 0.05 && !timeline.length) cur = null;
    if (lookUntil && now > lookUntil) lookUntil = 0;
    if (!lookUntil && !cur) rig.setLookMode(dozing ? 'down' : 'user');
    // a state that lasts keeps him busy with its own beats
    if (!cur && !queued.length && !dancing() && !moving()) {
      if (s === 'thinking') fire('think');
      else if (s === 'listening') fire('listen');
    }
    if (s === 'idle') {
      if (dancing() || moving()) {
        // Music is playing: stay awake & let MusicDance drive the choreography instead of dozing or watch-tapping
        lastActive = now; stillFired = false;
        if (dozing) { dozing = false; interrupt(); rig.stopClip(); }
      } else {
        const idle = now - lastActive;
        if (!stillFired && idle > stillAfter) { stillFired = true; stillAfter = rand(TIMING.stillAfter); fire('still'); }
        if (!dozing && idle > dozeAfter && fire('doze')) { dozing = true; dozeAfter = rand(TIMING.dozeAfter); }
        if (now > nextAmbient) { nextAmbient = now + rand(TIMING.ambientEvery); if (!dozing) fire('ambient'); }
        if (now > nextGlance) { nextGlance = now + rand(TIMING.glanceEvery); if (!dozing) fire('glance'); }
      }
    }
    // the eyes lead the head (the same pupil elements the eyes face moves; ~10 Hz, only on change)
    if (lp && rp) {
      const px = Math.round(rig.eyeX.x * 12), py = Math.round(-rig.eyeY.x * 9);
      const k = px * 100 + py;
      if (k !== pupilKey) { pupilKey = k; const tr = `translate(${px}px,${py}px)`; lp.style.transform = tr; rp.style.transform = tr; }
    }
  };
  const hit = { x0: 0, x1: 0, y0: 0, y1: 0 };
  let crect = canvas.getBoundingClientRect();
  const onPointer = (e) => { ptr.x = e.clientX - crect.left; ptr.y = e.clientY - crect.top; ptr.dirty = true; if (e.type === 'pointerdown') ptr.down = true; };

  const governor = new Governor();
  // hidden under a canvas page, unless he stands in front of it (ui/CharacterOverVideo.js)
  const covered = () => { const c = document.body.classList; return c.contains('canvas-active') && !c.contains('character-over'); };
  const frame = (now) => {
    raf = null;
    if (stopped) return;
    if (document.hidden) return;                                    // visibilitychange restarts it
    if (covered()) {
      pollT = setTimeout(() => { pollT = null; last = 0; if (!stopped && !raf) raf = requestAnimationFrame(frame); }, 250);
      return;
    }
    raf = requestAnimationFrame(frame);
    if (last && now - last < FRAME_MS) return;
    const dt = last ? (now - last) / 1000 : 0;
    // a device that cannot keep up: first the resolution goes to 1, then the shadow map
    if (governor.frame(now, last) && st.tier < 2) {
      if (st.tier === 0 && dpr > 1) { dpr = 1; dprDropped = true; st.dpr = 1; rig.setSize(FW, FH, 1, OBS); st.tier = 1; if (rig.crt) rig.crt.slow = rig.crt.picture.slow = true; } else { rig.dropShadows(); st.tier = 2; }
    }
    last = now;
    if (st.frames % 60 === 44 && rig.crt && rig.crt.picture.themeChanged()) rig.crt.measure();
    if (st.frames % 30 === 29 && freeRect().key !== chromeKey) { layout(); crect = canvas.getBoundingClientRect(); }
    behave();
    dance.step(dt, !!asked || !!rig.signs?.on || appState === 'speaking' || appState === 'thinking', rig);   // 'listening' (open call, mic hot) is passive: music keeps dancing; only a voice turn yields
    holdDance();                                                  // after MusicDance, which lets the recorded layer go when it is not dancing
    rig.update(dt, false, dance, act(dt));
    paintFace();
    rig.render(dt);
    st.frames++;
    if (st.frames === 1) st.ttffMs = performance.now() - t0;
  };
  // back from another tab: the browser held our frame the whole time (raf is still set), so the pause must be forgotten either way
  const onVis = () => { if (document.hidden || stopped || reduced) return; last = 0; if (!raf) raf = requestAnimationFrame(frame); };
  const still = () => {
    rig.setLookMode('user');
    rig.update(0, true);
    paintFace();
    rig.render();
    if (!st.frames) st.ttffMs = performance.now() - t0;
    st.frames++;
  };
  const onResize = () => { layout(); crect = canvas.getBoundingClientRect(); if (reduced) still(); };
  if (window.ResizeObserver) { ro = new ResizeObserver(onResize); ro.observe(container); }
  else window.addEventListener('resize', onResize, { passive: true });

  if (reduced) {      // he stands still, his face does not: draw again whenever the picture changed
    let ticks = 0;
    still(); pollT = setInterval(() => {
      if (document.hidden || covered()) return;
      if (++ticks % 40 === 0 && rig.crt && rig.crt.picture.themeChanged()) rig.crt.measure();      // a new colour theme reaches the tube here too
      if (paintFace()) rig.render();
    }, 50);
  } else {
    window.addEventListener('pointermove', onPointer, { passive: true });
    window.addEventListener('pointerdown', onPointer, { passive: true });
    document.addEventListener('visibilitychange', onVis);
    fire('greet');
    raf = requestAnimationFrame(frame);
    // he is there; now the recorded dances (without them he dances his own moves)
    if (dancesUrl) setTimeout(() => { if (!stopped) rig.loadDances(dancesUrl, () => !stopped).then(() => { st.dances = 1; }, (e) => { st.dances = -1; console.warn('[mascot-full] no recorded dances: ' + ((e && e.message) || e)); }); }, 900);
  }

  return {
    stop() {
      if (stopped) return;
      stopped = true;
      if (raf) cancelAnimationFrame(raf);
      if (pollT) { clearTimeout(pollT); clearInterval(pollT); }
      raf = null; pollT = null;
      window.removeEventListener('pointermove', onPointer);
      window.removeEventListener('pointerdown', onPointer);
      window.removeEventListener('resize', onResize);
      document.removeEventListener('visibilitychange', onVis);
      if (ro) ro.disconnect();
      if (lp) lp.style.transform = '';
      if (rp) rp.style.transform = '';
      if (typeof window !== 'undefined') window.__mascotSingAmp = 0;
      cleanupDom();
      signs.please(false);
      rig.dispose();
    },
    /** start a recorded dance: '' = any, a style ('funk', 'slow'...) or a clip name. -> {ok, note|why} */
    dance(want) {
      if (reduced) return { ok: false, why: 'motion is turned down on this device' };
      if (covered()) return { ok: false, why: 'the character is not on screen' };
      if (st.dances !== 1) return { ok: false, why: st.dances === -1 ? 'the dances did not load' : 'the dances are still loading' };
      const clip = pickDance(want, (n) => rig.has(n) && rig.fits(n), asked ? asked.clip : '');
      if (!clip) return { ok: false, why: DANCE_STYLES.includes(danceWord(want)) || DANCES.includes(danceWord(want)) || !danceWord(want) ? 'that dance does not fit this screen' : `there is no dance called "${want}"` };
      wake(); interrupt(); rig.stopClip(); moveUntil = 0; signs.end();
      dance.release();
      asked = { clip, until: rig.time + ASKED_DANCE_S };
      return { ok: true, note: 'the character is dancing' };
    },
    stopDance() { endDance(); dance.hold(); return { ok: true, note: 'the character stopped dancing' }; },
    /** one movement (MOVES) or hand sign (SIGNS) by name. -> {ok, note|why} */
    move(want) {
      if (reduced) return { ok: false, why: 'motion is turned down on this device' };
      if (covered()) return { ok: false, why: 'the character is not on screen' };
      const sign = signWord(want);
      if (sign) {      // no recorded clip: the hand is posed, he faces the person, and a dance ends first
        if (!rig.body) return { ok: false, why: 'that movement did not load' };
        wake(); endDance(); interrupt(); rig.stopClip(); rig.follow = null; rig.setLookMode('user');
        signs.start(sign);
        moveUntil = rig.time + SIGN_S + SIGN_OUT;
        return { ok: true, note: `the character showed "${String(want).trim()}"` };
      }
      const name = moveBeat(want);
      if (!name) return { ok: false, why: `there is no movement called "${want}"` };
      const len = BEATS[name].reduce((s, x) => s + (x.clip ? rig.clipLen(x.clip) : 0), 0);
      if (!len) return { ok: false, why: 'that movement did not load' };
      wake(); interrupt(); signs.end(); startBeat('click', sched.resolve(name));
      moveUntil = rig.time + len + 0.5;
      return { ok: true, note: `the character did "${String(want).trim()}"` };
    },
    /** test / demo hook: play a beat now (as if its reaction fired) */
    beat(name) { if (!BEATS[name]) return false; interrupt(); startBeat('click', sched.resolve(name)); return true; },
    /** the movement list page (moves/page.js): every movement on demand, frozen or slowed, seen from any side. Never called by the app.
     *  It takes over this one mounted character: nothing starts by itself afterwards. opts.before(dt) runs ahead of each frame. */
    demo(opts) {
      if (rig.demoApi) return rig.demoApi;
      const view = { yaw: 0, hands: false }, cam = rig.camera;
      let speed = 1, gesture = '', rest = '', pose = null, near = null, alone = false;
      sched.request = () => false;                 // no idle fidgets, glances, dozing or click reactions of its own
      // the clips too wide for a phone play as well (the viewer is here to see them); a hand sign is shown alone, with no recorded dance under it
      rig.fits = (n) => !(alone && n.startsWith('dance_'));
      const step = dance.step.bind(dance), update = rig.update.bind(rig), actStep = acting.step.bind(acting), draw = rig.render.bind(rig);
      dance.step = (dt, busy, r) => { if (opts && opts.before) opts.before(dt * speed); if (speed > 0) step(dt * speed, busy, r); };
      rig.update = (dt, still, d, a) => { if (speed > 0) update(dt * speed, still, d, a); };
      acting.step = (dt, s) => {
        if (speed <= 0 && pose) { acting.wantClip = ''; return pose; }
        if (gesture) { acting.nextG = 1e9; if (!acting.ges || acting.ges.name !== gesture) acting._start(gesture, 1e9); }
        if (rest) { acting.nextRest = 1e9; if (acting.rest !== rest) { acting.restPrev = acting.rest; acting.restPM = acting.restM; acting.rest = rest; acting.restM = acting.leg; acting.restK = 0; } }
        return (pose = actStep(dt * speed, s));
      };
      const a = new Vector3(), b = new Vector3(), at = new Vector3(), pos = new Vector3(), quat = new Quaternion();
      rig.render = () => {                          // he is turned (not the lights and not the camera), so every side is lit
        const ch = rig.char, ry = ch.rotation.y, B = rig.bones;
        ch.rotation.y = ry + view.yaw; ch.updateMatrixWorld(true);
        const close = view.hands && B.LeftHandMiddle1 && B.RightHandMiddle1;
        if (close) {
          pos.copy(cam.position); quat.copy(cam.quaternion);
          B.LeftHandMiddle1.getWorldPosition(a); B.RightHandMiddle1.getWorldPosition(b);
          const tall = Math.max(0.3, (Math.abs(a.x - b.x) + 0.17) / cam.aspect, Math.abs(a.y - b.y) + 0.17);
          a.add(b).multiplyScalar(0.5);
          if (!near) near = { p: a.clone(), h: tall };
          near.p.lerp(a, 0.25); near.h += (tall - near.h) * 0.25;
          at.copy(near.p); cam.position.set(at.x, at.y, at.z + near.h / 2 / Math.tan((FOV / 2) * DEG)); cam.lookAt(at); cam.updateMatrixWorld();
        }
        draw();
        if (close) { cam.position.copy(pos); cam.quaternion.copy(quat); cam.updateMatrixWorld(); }
        ch.rotation.y = ry; ch.updateMatrixWorld(true);
      };
      const clear = () => { alone = false; gesture = ''; rest = ''; acting.ges = null; acting.nextG = 0.4; acting.nextRest = 1; dance.choreo.force(''); interrupt(); rig.timers.length = 0; rig.stopClip(); };
      clear();
      return (rig.demoApi = {
        catalog: () => ({ clips: [...rig.clips.keys()], beats: BEATS, reactions: REACTIONS }),
        /** play one recorded clip; returns its length in seconds (0 = there is no such clip) */
        clip(name) {
          if (!rig.has(name)) return 0;
          clear();
          const len = clipStepLen(name, { dur: [3, 3] }, rig.clipLen(name));
          if (rig.loop && rig.loop.getClip().name === name) return rig.clipLen(name);
          rig.play([name], { dur: len });
          return len;
        },
        /** a whole chain (greet, hero, glance ...) as its reaction would play it */
        beat(name) {
          if (!BEATS[name]) return 0;
          clear();
          const steps = sched.resolve(name);
          startBeat('click', steps);
          return steps.reduce((s, x) => s + x.dur, 0);
        },
        /** a dance move ('cap:x' = a recorded dance, 'g:x' = a hand sign); it shows only while music telemetry is active */
        move(name) { clear(); alone = name.startsWith('g:'); return dance.choreo.force(name); },
        /** a talking gesture: shows while the app looks like it is speaking or thinking */
        gesture(name) { clear(); gesture = name; },
        /** where the hands rest while standing */
        rest(name) { clear(); rest = name; },
        stop: clear,
        speed(k) { speed = Math.max(0, +k || 0); },
        view(v) { Object.assign(view, v); if (!view.hands) near = null; return { ...view }; },
        /** where the named bones are now (model space, metres): read by the page's tests */
        bones(names) {
          const v = new Vector3(), out = {};
          rig.refreshModelInv();
          for (const n of names) if (rig.bones[n]) { rig.mpos(rig.bones[n], v); out[n] = [+v.x.toFixed(4), +(v.y + rig.lift).toFixed(4), +v.z.toFixed(4)]; }
          return out;
        },
        info: () => ({
          clip: rig.oneShot ? rig.oneShot.getClip().name : '', capture: rig.cap && rig.cap.e > 0.05 ? rig.cap.name : '', danceWeight: +dance.danceW.toFixed(2),
          move: dance.active ? dance.choreo.move : '', sign: dance.active && dance.choreo.pw > 0.5 ? dance.performer.gesture : '',
          gesture: acting.ges ? acting.ges.name : '', rest: acting.rest, state: appState, time: +rig.time.toFixed(2),
        }),
      });
    },
    musicState() { return dance.state(); },
    /** test hook (never called by the app): advance the rig `frames` steps of `dt` s without rendering, `hook(k)` may set
     *  window.__musicTelemetry first, and return each named bone's model-space position (metres, y above the floor) per step */
    probe(names, frames, dt, hook) {
      const out = { clip: [], danceW: [] }, v = new Vector3();
      for (const n of names) out[n] = [];
      for (let k = 0; k < frames; k++) {
        if (hook) hook(k);
        dance.step(dt, false, rig);
        rig.update(dt, false, dance, act(dt));
        rig.refreshModelInv();
        for (const n of names) {
          const b = rig.bones[n];
          if (!b) { out[n].push([0, 0, 0]); continue; }
          rig.mpos(b, v);
          out[n].push([+v.x.toFixed(5), +(v.y + rig.lift).toFixed(5), +v.z.toFixed(5)]);
        }
        out.clip.push(rig.oneShot ? rig.oneShot.getClip().name : '');
        out.danceW.push(+dance.danceW.toFixed(3));
      }
      return out;
    },
    setDanceStyle(style) { return dance.setStyleOverride(style); },
    /** test hooks: hold one dance move ('' = let him choose); act a state without the app being in it */
    setMove(name) { return dance.choreo.force(name || ''); },
    actingState() { return { gesture: acting.ges ? acting.ges.name : '', rest: acting.rest, env: +acting.env.toFixed(2) }; },
    state() {
      const os = rig.oneShot;
      return {
        status: 'running', frames: st.frames, ttffMs: Math.round(st.ttffMs), dpr: st.dpr, dprDropped, tier: st.tier, body: rig.body && rig.body.stats,
        appState, clip: os ? os.getClip().name : (rig.loop ? rig.loop.getClip().name : ''), look: rig.lookMode, dozing,
        music: dance.state(),
        boxPx: [Math.round(W), Math.round(H)], glassAspect: rig.screen ? +rig.screen.aspect.toFixed(3) : null,
        quad: (rig.screenQuad(), Array.from(rig.quad, (x) => +x.toFixed(1))), clips: rig.clips.size, played: PLAYED.size,
        reach: rig.reach ? [rig.reach.min.x, rig.reach.max.x, rig.reach.min.y, rig.reach.max.y].map((x) => +x.toFixed(3)) : null,
        look: ((h) => [(h.yaw + rig.char.rotation.y) / DEG, h.pitch / DEG].map((x) => +x.toFixed(1)))(rig.headAt({})), frame: [FX, FY, FW, FH], obs: OBS.map((o) => [o.l, o.t, o.r, o.b].map(Math.round)), reachByClip: rig.reachByClip, skipped: [...PLAYED].filter((n) => !rig.fits(n)), visHalf: +rig.visHalf.toFixed(3), fix: rig.fixStats, tex: rig.texStats, anchors: rig.anchors(), fitReport: rig.fitReport(), scale: +(rig.scale || 0).toFixed(1), sIdle: +rig.sIdle.toFixed(1), sNeedMin: Object.entries(rig.sNeed).sort((a, b) => a[1] - b[1]).slice(0, 4).map(([n, v]) => n + ":" + Math.round(v)), pxPerUnit: +rig.pxPerUnit.toFixed(1), reduced: !!reduced,
      };
    },
  };
}

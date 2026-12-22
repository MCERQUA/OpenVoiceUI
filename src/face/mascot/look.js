/**
 * Look: light and surfaces for the character. Same model, same colours; what changes is how light behaves on them.
 *   - one small studio (soft boxes, painted here, no file) lights him and is what the suit, the plastic and the glass reflect
 *   - suit: the model's own normal + roughness maps, a fine weave, and the soft bright edge real wool has against the light
 *   - occlusion is baked in the model's vertices (tools/face-mascot/add-pbr-ao.mjs): free at run time
 *   - one soft shadow map from the key light, so the monitor and the arms shade the body; dropped by the engine on a slow device
 *   - the screen is real glass: it is drawn as a window onto the live face behind the canvas, plus the reflections on top, so a hand
 *     in front of the screen covers it and the highlights slide over the glass when he moves
 */
import {
  Scene, Mesh, BoxGeometry, PlaneGeometry, MeshBasicMaterial, MeshStandardMaterial, Color, BackSide, NoBlending, RepeatWrapping, PMREMGenerator,
  HemisphereLight, DirectionalLight, PointLight, PCFShadowMap, CanvasTexture, BufferAttribute, ShaderChunk, FrontSide,
} from './three-lite.min.js?v=2';

/** the studio, as a pre-filtered environment map (made once, about 1 MB on the GPU) */
export function studioEnv(renderer) {
  const s = new Scene(), box = new BoxGeometry(1, 1, 1), mats = [];
  const add = (hex, k, p, z, side) => { const m = new MeshBasicMaterial({ color: new Color(hex).multiplyScalar(k), side: side || FrontSide }); mats.push(m); const o = new Mesh(box, m); o.position.set(...p); o.scale.set(...z); o.lookAt(0, 0, 0); s.add(o); return o; };
  const room = add('#3b3b40', 0.5, [0, 0, 0.001], [14, 14, 14], BackSide); room.rotation.set(0, 0, 0);
  add('#fff4e6', 11, [-3.1, 3.3, 4.4], [2.5, 1.7, 0.05]);        // key window, front left
  add('#eef2ff', 3.4, [4.6, 1.6, 3.4], [1.0, 3.2, 0.05]);        // fill, front right
  add('#c4dcff', 10, [4.2, 2.4, -4.2], [1.3, 4.2, 0.05]);        // rim, back right
  add('#ffe2c4', 8, [-4.6, 2.2, -3.8], [1.0, 4.2, 0.05]);        // rim, back left
  add('#ffffff', 2.4, [0, 6, -0.5], [4, 0.05, 3]);               // ceiling
  const pm = new PMREMGenerator(renderer), rt = pm.fromScene(s, 0.012, 0.1, 40);
  pm.dispose(); box.dispose(); mats.forEach((m) => m.dispose());
  return rt;
}

/** a tileable twill weave, 64 px: r = light/dark of the threads */
function weaveTexture(aniso) {
  const n = 64, c = document.createElement('canvas'); c.width = c.height = n; const x = c.getContext('2d'), d = x.createImageData(n, n);
  for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
    const w = Math.sin(((i + j) / 8) * Math.PI * 2) * 0.5 + Math.sin(((i - j) / 4) * Math.PI * 2) * 0.22 + (Math.sin(i * 91.7 + j * 47.3) * 43758.5 % 1) * 0.35, v = 128 + w * 84, k = (j * n + i) * 4;
    d.data[k] = d.data[k + 1] = d.data[k + 2] = v; d.data[k + 3] = 255;
  }
  x.putImageData(d, 0, 0); const t = new CanvasTexture(c); t.wrapS = t.wrapT = RepeatWrapping; t.anisotropy = aniso; return t;
}

export function addLights(scene, renderer, group) {
  const hemi = new HemisphereLight(new Color('#e9eefc'), new Color('#3a4256'), 0.75); scene.add(hemi);
  const key = new DirectionalLight(new Color('#fff1e0'), 2.7); key.position.set(-1.15, 2.35, 2.5); key.target.position.set(0, 0.5, 0); scene.add(key, key.target);
  const rim = new DirectionalLight(new Color('#b9d2f5'), 1.5); rim.position.set(1.7, 1.5, -2.0); rim.target.position.set(0, 0.55, 0); scene.add(rim, rim.target);
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = PCFShadowMap;
  key.castShadow = true; key.shadow.mapSize.set(1024, 1024); key.shadow.radius = 3.2; key.shadow.bias = -0.0004; key.shadow.normalBias = 0.006; key.shadow.intensity = 0.82;
  const cam = key.shadow.camera; cam.left = -0.72; cam.right = 0.72; cam.top = 0.75; cam.bottom = -0.75; cam.near = 1; cam.far = 5.5; void group;
  return { hemi, key, rim };
}

const FUZZ = (rgb, pow, k) => `#include <opaque_fragment>
  { float fz = pow(1.0 - clamp(dot(normalize(normal), normalize(vViewPosition)), 0.0, 1.0), ${pow}); gl_FragColor.rgb += vec3(${rgb}) * fz * ${k} * vColor.r * vColor.r; }`;

/** three's GLTF material -> ours. ctx: { env, screenColor, aniso, onGlass(mesh), weave } */
export function dress(mesh, m, ctx) {
  const name = m.name || '';
  if (/screenface/i.test(name)) {
    ctx.onGlass(mesh);
    const g = new MeshStandardMaterial({ color: 0x000000, roughness: 0.09, metalness: 0, envMap: ctx.env, envMapIntensity: 1.25 });
    g.name = 'ScreenFace(glass)'; g.blending = NoBlending; g.transparent = false;
    // alpha 0 = a hole in the canvas (the live face shows through); the reflections are added light with a little cover of their own
    // (his own screen light must not show as a dot on his own screen: no point lights in this shader)
    const lights = ShaderChunk.lights_fragment_begin.replace(/NUM_POINT_LIGHTS/g, '0').replace(/NUM_POINT_LIGHT_SHADOWS/g, '0');
    g.onBeforeCompile = (sh) => { sh.fragmentShader = sh.fragmentShader.replace('#include <lights_fragment_begin>', lights).replace('#include <dithering_fragment>', `#include <dithering_fragment>
      { vec3 c = max(gl_FragColor.rgb - 0.035, 0.0); float l = dot(c, vec3(0.3, 0.55, 0.15)); gl_FragColor = vec4(c * 0.42, clamp(l * 0.4, 0.0, 0.5)); }`); };
    g.customProgramCacheKey = () => 'jb-glass';
    return g;
  }
  const s = new MeshStandardMaterial({
    color: m.color ? m.color.clone() : new Color(1, 1, 1), map: m.map || null, side: m.side === undefined ? FrontSide : m.side, vertexColors: true, metalness: 0,
    roughness: m.roughness === undefined ? 1 : m.roughness, roughnessMap: m.roughnessMap || null, normalMap: m.normalMap || null, envMap: ctx.env, envMapIntensity: 0.5,
  });
  s.name = name; if (s.map) s.map.anisotropy = ctx.aniso;
  if (m.emissive) { s.emissive.copy(m.emissive); s.emissiveIntensity = m.emissiveIntensity === undefined ? 1 : m.emissiveIntensity; }
  if (/^body$/i.test(name) && s.map) {      // (without its texture he is drawn plain, not lost)
    s.envMapIntensity = 0.62; if (s.normalMap) { s.normalScale.set(1.25, 1.25); s.normalMap.anisotropy = ctx.aniso; }
    const weave = weaveTexture(ctx.aniso); s.userData.weave = weave; ctx.own.push(weave);
    const post = new Color(0x26262b), neck = neckMask(mesh);
    s.onBeforeCompile = (sh) => {
      sh.uniforms.uWeave = { value: weave };
      if (neck) sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nattribute float neckPost;\nvarying float vNeckPost;').replace('#include <begin_vertex>', '#include <begin_vertex>\nvNeckPost = neckPost;');
      sh.fragmentShader = sh.fragmentShader
        .replace('#include <common>', `#include <common>\nuniform sampler2D uWeave;\n${neck ? 'varying float vNeckPost;' : ''}`)
        .replace('#include <map_fragment>', `#include <map_fragment>
          float wv = texture2D(uWeave, vMapUv * 24.0).r - 0.5;
          float cloth = 1.0 - smoothstep(0.10, 0.30, dot(diffuseColor.rgb, vec3(0.333)));   // the dark suit only, not the shirt
          diffuseColor.rgb *= 1.0 + wv * (0.12 + 0.75 * cloth); diffuseColor.rgb = mix(diffuseColor.rgb, dot(diffuseColor.rgb, vec3(0.3333)) * vec3(0.84, 0.99, 1.30), 0.8 * cloth) * (1.0 + 0.75 * cloth);   // the texture's faint purple cast is a scan artefact: charcoal navy
          ${neck ? `diffuseColor.rgb = mix(diffuseColor.rgb, vec3(${post.r.toFixed(4)}, ${post.g.toFixed(4)}, ${post.b.toFixed(4)}), vNeckPost);` : ''}`)
        .replace('#include <opaque_fragment>', FUZZ('0.36, 0.38, 0.44', '3.0', '0.42 * cloth'));
    };
    s.customProgramCacheKey = () => 'jb-suit' + (neck ? 1 : 0);
  } else if (/skin/i.test(name)) {
    s.color.multiplyScalar(1.32); s.roughness = 0.52; s.envMapIntensity = 0.6;
    s.onBeforeCompile = (sh) => { sh.fragmentShader = sh.fragmentShader.replace('#include <opaque_fragment>', FUZZ('0.55, 0.20, 0.10', '2.0', '0.55')); }; s.customProgramCacheKey = () => 'jb-skin';
  } else if (/^accent$/i.test(name)) {          // silk: the site's brighter blue, a tight sheen
    s.color.multiplyScalar(1.75); s.roughness = 0.36; s.envMapIntensity = 0.95; if (m.color) { s.emissive.copy(m.color).multiplyScalar(0.12); s.emissiveMap = m.map || null; s.emissiveIntensity = 1; }
  } else if (/plastic/i.test(name)) { s.envMapIntensity = 0.6; }
  return s;
}

/** the Body skin's neck (vertices on the Neck + Head bones) is shaded as the monitor's dark stand */
function neckMask(body) {
  const geo = body.geometry; if (!body.isSkinnedMesh || !geo) return false;
  const si = geo.attributes.skinIndex, sw = geo.attributes.skinWeight; if (!si || !sw) return false;
  const bones = body.skeleton.bones, a = bones.findIndex((b) => /Neck$/.test(b.name)), h = bones.findIndex((b) => /Head$/.test(b.name)); if (a < 0 || h < 0) return false;
  const mask = new Float32Array(si.count); let n = 0;
  for (let i = 0; i < si.count; i++) { let w = 0; for (let k = 0; k < 4; k++) { const j = si.getComponent(i, k); if (j === a || j === h) w += sw.getComponent(i, k); } const t = Math.min(1, Math.max(0, (w - 0.12) / 0.3)); mask[i] = t * t * (3 - 2 * t); if (mask[i] > 0) n++; }
  if (!n) return false; geo.setAttribute('neckPost', new BufferAttribute(mask, 1)); return true;
}

const radial = (stops) => { const c = document.createElement('canvas'); c.width = c.height = 128; const x = c.getContext('2d'), g = x.createRadialGradient(64, 64, 1, 64, 64, 63); for (const [a, s] of stops) g.addColorStop(a, s); x.fillStyle = g; x.fillRect(0, 0, 128, 128); return new CanvasTexture(c); };
/** The floor he stands on: a soft pool of light with a contact shadow under each shoe. Without something to stand on, any character floats. */
export class Ground {
  constructor(scene) {
    const plane = new PlaneGeometry(1, 1), mk = (tex, w, d, order) => { const m = new Mesh(plane, new MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false })); m.rotation.x = -Math.PI / 2; m.scale.set(w, d, 1); m.renderOrder = order; m.position.y = 0.0005 * (order + 5); scene.add(m); return m; };
    this.pool = mk(radial([[0, 'rgba(120,165,235,0.34)'], [0.35, 'rgba(90,135,210,0.17)'], [0.75, 'rgba(60,100,170,0.04)'], [1, 'rgba(40,70,120,0)']]), 1.5, 0.95, -4);
    this.soft = mk(radial([[0, 'rgba(0,0,0,0.62)'], [0.5, 'rgba(0,0,0,0.26)'], [1, 'rgba(0,0,0,0)']]), 0.62, 0.32, -3);
    const t = radial([[0, 'rgba(0,0,0,0.92)'], [0.45, 'rgba(0,0,0,0.6)'], [1, 'rgba(0,0,0,0)']]);
    this.feet = [mk(t, 0.125, 0.225, -2), mk(t, 0.125, 0.225, -2)];
  }
  /** a, b: shoes in scene space (x, height above the floor, z);  body: x,z of the pelvis */
  update(a, b, bx, bz) {
    this.soft.position.x = (a.x + b.x) * 0.3 + bx * 0.4; this.soft.position.z = (a.z + b.z) * 0.3 + bz * 0.4 - 0.01;
    const F = this.feet; for (let i = 0; i < 2; i++) { const p = i ? b : a, h = Math.max(0, p.y), k = 1 / (1 + h * 26); F[i].position.x = p.x; F[i].position.z = p.z; F[i].scale.set(0.125 * (1 + h * 2.5), 0.225 * (1 + h * 2.5), 1); F[i].material.opacity = k; }
  }
}
/** the light his own screen throws on the tie and the chest */
export function screenGlow(headBone, screenCentre) {
  const l = new PointLight(new Color('#86c4ff'), 0, 0.7, 1.7); l.position.copy(screenCentre); headBone.add(l); return l;
}

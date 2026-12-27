// How deep a finger is under the jacket or inside the monitor, measured on the triangles that are drawn (mascot-harness.mjs, `skin`).
// The hulls the harness also has are rounded off: good for "is an elbow in the ribs", too coarse for a fingertip lying on the cloth.

const FINGERS = ['Thumb', 'Index', 'Middle', 'Ring', 'Pinky'];
const LIMB = /Arm|Hand|Head|Leg|Foot|Toe/;      // bones whose skin is not the jacket

/** every mesh `take` accepts, as triangles: the vertices to read each time, and three indices into them per triangle */
function collect(model, take) {
  const out = [];
  model.traverse((m) => {
    if (!m.isMesh) return;
    const n = m.geometry.attributes.position.count, index = m.geometry.index ? m.geometry.index.array : [...Array(n).keys()], keep = take(m);
    if (!keep) return;
    const at = new Map(), verts = [], tris = [];
    for (let i = 0; i < index.length; i += 3) {
      if (![0, 1, 2].every((k) => keep(index[i + k]))) continue;
      for (let k = 0; k < 3; k++) { const v = index[i + k]; if (!at.has(v)) { at.set(v, verts.length); verts.push(v); } tris.push(at.get(v)); }
    }
    if (tris.length) out.push({ m, verts, tris });
  });
  return out;
}

/** does the ray from o along the unit vector d pass through the triangle abc (Moller-Trumbore) */
function crosses(o, d, a, b, c, e1, e2, p, t, q) {
  e1.subVectors(b, a); e2.subVectors(c, a); p.crossVectors(d, e2);
  const det = e1.dot(p);
  if (Math.abs(det) < 1e-14) return false;
  t.subVectors(o, a);
  const u = t.dot(p) / det;
  if (u < 0 || u > 1) return false;
  q.crossVectors(t, e1);
  const w = d.dot(q) / det;
  return w >= 0 && u + w <= 1 && e2.dot(q) / det > 0;
}

/** how far p is from the nearest point of the triangle abc */
function toTriangle(p, a, b, c, ab, ac, ap, n, x) {
  ab.subVectors(b, a); ac.subVectors(c, a); ap.subVectors(p, a); n.crossVectors(ab, ac);
  const nn = n.dot(n);
  if (nn > 1e-20) {
    const w = x.crossVectors(ab, ap).dot(n) / nn, v = x.crossVectors(ap, ac).dot(n) / nn;
    if (v >= 0 && w >= 0 && v + w <= 1) return Math.abs(ap.dot(n)) / Math.sqrt(nn);
  }
  const edge = (from, to) => { x.subVectors(to, from); const k = Math.max(0, Math.min(1, ap.subVectors(p, from).dot(x) / (x.dot(x) || 1))); return ap.addScaledVector(x, -k).length(); };
  return Math.min(edge(a, b), edge(b, c), edge(c, a));
}

/** T: three; model: the loaded figure, its head already at the size it is drawn; bones: by name. Returns a function: one frame's depths */
export function skinMeter(T, model, bones) {
  const v = new T.Vector3(), inv = new T.Matrix4(), mat = new T.Matrix4();
  const read = (mesh, space) => {
    mat.multiplyMatrices(space, mesh.m.matrixWorld);
    const P = new Float64Array(mesh.verts.length * 3);
    for (let i = 0; i < mesh.verts.length; i++) { mesh.m.getVertexPosition(mesh.verts[i], v).applyMatrix4(mat); P[i * 3] = v.x; P[i * 3 + 1] = v.y; P[i * 3 + 2] = v.z; }
    return P;
  };
  const jacket = collect(model, (m) => {
    if (!m.isSkinnedMesh) return null;
    const si = m.geometry.attributes.skinIndex, sw = m.geometry.attributes.skinWeight;
    return (i) => { let best = 0, bone = 0; for (let k = 0; k < 4; k++) if (sw.getComponent(i, k) > best) { best = sw.getComponent(i, k); bone = si.getComponent(i, k); } return !LIMB.test(m.skeleton.bones[bone].name); };
  });
  // the monitor is rigid: its triangles are read once, in the head's own frame
  model.updateMatrixWorld(true);
  inv.copy(bones.Head.matrixWorld).invert();
  const monitor = collect(model, (m) => (/monitor|screen/i.test(m.name) || /monitor/i.test(m.parent.name) ? () => true : null)).map((mesh) => {
    const P = read(mesh, inv), lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (let i = 0; i < P.length; i++) { lo[i % 3] = Math.min(lo[i % 3], P[i]); hi[i % 3] = Math.max(hi[i % 3], P[i]); }
    return { P, tris: mesh.tris, lo, hi };
  });
  const corner = (P, i, out) => out.set(P[i * 3], P[i * 3 + 1], P[i * 3 + 2]);
  const tri = { a: new T.Vector3(), b: new T.Vector3(), c: new T.Vector3() }, w = Array.from({ length: 5 }, () => new T.Vector3());
  const load = (part, i) => { corner(part.P, part.tris[i], tri.a); corner(part.P, part.tris[i + 1], tri.b); corner(part.P, part.tris[i + 2], tri.c); };
  const DIRS = [[1, 0.0131, 0.0071], [0.0093, 1, 0.0117], [0.0067, 0.0103, 1]].map((d) => new T.Vector3(...d).normalize());
  /** inside one of the monitor's closed parts: an odd number of walls on the way out, in two of three directions. Returns the way to the nearest wall (model units) */
  const inCase = (p) => {
    let deep = 0;
    for (const part of monitor) {
      if (p.x < part.lo[0] || p.y < part.lo[1] || p.z < part.lo[2] || p.x > part.hi[0] || p.y > part.hi[1] || p.z > part.hi[2]) continue;
      let votes = 0;
      for (const d of DIRS) {
        let n = 0;
        for (let i = 0; i < part.tris.length; i += 3) { load(part, i); if (crosses(p, d, tri.a, tri.b, tri.c, ...w)) n++; }
        votes += n % 2;
      }
      if (votes < 2) continue;
      let near = Infinity;
      for (let i = 0; i < part.tris.length; i += 3) { load(part, i); near = Math.min(near, toTriangle(p, tri.a, tri.b, tri.c, ...w)); }
      deep = Math.max(deep, near);
    }
    return deep;
  };
  const joints = ['Left', 'Right'].flatMap((s) => FINGERS.flatMap((f) => [1, 2, 3, 4].map((j) => s + 'Hand' + f + j))).filter((n) => bones[n]);

  return () => {
    const chest = bones.Spine2, scale = chest.matrixWorld.getMaxScaleOnAxis(), headScale = bones.Head.matrixWorld.getMaxScaleOnAxis();
    inv.copy(chest.matrixWorld).invert();
    const at = joints.map((n) => ({ n, p: new T.Vector3().setFromMatrixPosition(bones[n].matrixWorld).applyMatrix4(inv), z: -Infinity }));
    for (const mesh of jacket) {
      const P = read(mesh, inv), I = mesh.tris;
      for (let i = 0; i < I.length; i += 3) {
        const a = I[i] * 3, b = I[i + 1] * 3, c = I[i + 2] * 3, ax = P[a], ay = P[a + 1], bx = P[b], by = P[b + 1], cx = P[c], cy = P[c + 1];
        const d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (Math.abs(d) < 1e-12) continue;
        for (const q of at) {
          const x = q.p.x, y = q.p.y;
          if ((x < ax && x < bx && x < cx) || (x > ax && x > bx && x > cx) || (y < ay && y < by && y < cy) || (y > ay && y > by && y > cy)) continue;
          const u = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d, w = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d;
          if (u >= 0 && w >= 0 && u + w <= 1) q.z = Math.max(q.z, u * P[a + 2] + w * P[b + 2] + (1 - u - w) * P[c + 2]);
        }
      }
    }
    let cloth = -99, clothAt = '';
    for (const q of at) { if (q.z === -Infinity || q.p.z * scale < -0.05) continue; const d = (q.z - q.p.z) * scale * 100; if (d > cloth) { cloth = d; clothAt = q.n; } }
    inv.copy(bones.Head.matrixWorld).invert();
    let glass = 0, glassAt = '';
    for (const n of joints) { const d = inCase(v.setFromMatrixPosition(bones[n].matrixWorld).applyMatrix4(inv).clone()) * headScale * 100; if (d > glass) { glass = d; glassAt = n; } }
    return [+cloth.toFixed(2), clothAt, +glass.toFixed(2), glassAt];
  };
}

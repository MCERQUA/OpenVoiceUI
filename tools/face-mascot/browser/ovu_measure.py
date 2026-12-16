"""Rigidity / feet measurement of the REAL app face while music plays (simulated window.__musicTelemetry).
usage: ovu_measure.py <repo-root> out.json [styles]
Steps the real rig (engine probe hook) 30 fps virtual time: 3 s lead-in then 20 s measured, per style."""
import sys, os, json, asyncio
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ovu_page import Static, open_app, async_playwright

NAMES = ['Hips', 'Spine', 'Spine1', 'Spine2', 'Neck', 'Head', 'LeftShoulder', 'RightShoulder', 'LeftArm', 'RightArm', 'LeftForeArm', 'RightForeArm', 'LeftHand', 'RightHand',
         'LeftUpLeg', 'RightUpLeg', 'LeftLeg', 'RightLeg', 'LeftFoot', 'RightFoot', 'LeftToeBase', 'RightToeBase', 'LeftToe_End', 'RightToe_End']
STYLES = {  # style -> (meta, bpm, energy)
    'hiphop': ({'genre': 'Hip-Hop', 'description': 'boom bap'}, 92, 0.55),
    'dance': ({'genre': 'Electronic', 'description': 'upbeat'}, 124, 0.6),
    'chill': ({'genre': 'Jazz', 'description': 'smooth'}, 84, 0.35),
    'guitar': ({'genre': 'Rock', 'description': 'acoustic guitar'}, 100, 0.45),
    # energy 0.34 keeps the random flourishes (spin, juggle...) off: the dance layer alone
    'hiphop_only': ({'genre': 'Hip-Hop', 'description': 'boom bap'}, 92, 0.34),
    'dance_only': ({'genre': 'Electronic', 'description': 'upbeat'}, 124, 0.34),
    'chill_only': ({'genre': 'Jazz', 'description': 'smooth'}, 84, 0.34),
}
FPS = 30; LEAD = 3 * FPS; MEAS = 20 * FPS
HOOK = """([meta,bpm,energy,dt])=>{
  let s=1234567; Math.random=()=>{s=(s*1664525+1013904223)>>>0; return s/4294967296;};
  const T={active:true,track:'sim.mp3',meta,bass:0.55,subBass:0.6,lowMid:0.3,mid:0.3,highMid:0.2,treble:0.2,fullBass:0.55,energy,isBeat:false,beatCount:0,bpm,currentTime:10,duration:180};
  window.__musicTelemetry=T; let last=-1;
  return (k)=>{const t=k*dt; T.currentTime=10+t; const b=Math.floor(t*bpm/60); T.isBeat=b!==last; if(T.isBeat){T.beatCount=b+1; last=b;} };}"""

def kabsch_share(X):
    n = X.shape[0]; mean = X.mean(0); mc = mean - mean.mean(0); tot = res = 0.0
    for k in range(n):
        x = X[k]; xc = x - x.mean(0)
        U, S, Vt = np.linalg.svd(xc.T @ mc); d = np.sign(np.linalg.det(U @ Vt)); R = U @ np.diag([1, 1, d]) @ Vt
        fit = (R @ mc.T).T + x.mean(0); res += ((x - fit) ** 2).sum(); tot += ((x - mean) ** 2).sum()
    return float(1 - res / tot) if tot > 0 else 1.0

def ang(a, b, c):  # angle at b (deg)
    u = a - b; v = c - b
    return np.degrees(np.arccos(np.clip((u * v).sum(-1) / (np.linalg.norm(u, axis=-1) * np.linalg.norm(v, axis=-1) + 1e-9), -1, 1)))

def analyse(P, fps=FPS):
    A = {k: np.array(v) for k, v in P.items() if k not in ('clip', 'danceW')}
    out = {}
    H = A['Hips']; out['hips_range_cm'] = {a: float(np.ptp(H[:, i]) * 100) for i, a in enumerate('xyz')}
    kn = {}
    for s in ('Left', 'Right'):
        fl = 180 - ang(A[s + 'UpLeg'], A[s + 'Leg'], A[s + 'Foot']); kn[s] = float(np.ptp(fl)); kn[s + '_max'] = float(fl.max())
    out['knee_flex_range_deg'] = kn; out['knee_flex_range_min_deg'] = min(kn['Left'], kn['Right'])
    # pelvis hip line
    hl = A['LeftUpLeg'] - A['RightUpLeg']; out['pelvis_yaw_range_deg'] = float(np.degrees(np.ptp(np.unwrap(np.arctan2(-hl[:, 2], hl[:, 0])))))
    out['pelvis_roll_range_deg'] = float(np.degrees(np.ptp(np.arctan2(hl[:, 1], hl[:, 0]))))
    sl = A['LeftShoulder'] - A['RightShoulder']; out['shoulder_yaw_range_deg'] = float(np.degrees(np.ptp(np.unwrap(np.arctan2(-sl[:, 2], sl[:, 0])))))
    tw = np.degrees(np.unwrap(np.arctan2(-sl[:, 2], sl[:, 0])) - np.unwrap(np.arctan2(-hl[:, 2], hl[:, 0]))); out['waist_twist_range_deg'] = float(np.ptp(tw))
    tr = A['Neck'] - A['Hips']; out['trunk_pitch_range_deg'] = float(np.degrees(np.ptp(np.arctan2(tr[:, 2], tr[:, 1])))); out['trunk_roll_range_deg'] = float(np.degrees(np.ptp(np.arctan2(tr[:, 0], tr[:, 1]))))
    sp = A['Spine2'] - A['Spine']; hd = A['Head'] - A['Neck']
    out['spine_bend_range_deg'] = float(np.degrees(np.ptp(np.arctan2(sp[:, 2], sp[:, 1]))))
    trunk = ['Hips', 'Spine1', 'Spine2', 'Neck', 'Head', 'LeftArm', 'RightArm', 'LeftUpLeg', 'RightUpLeg']
    body = trunk + ['LeftForeArm', 'RightForeArm', 'LeftHand', 'RightHand', 'LeftLeg', 'RightLeg', 'LeftFoot', 'RightFoot']
    out['pendulum_share_trunk'] = kabsch_share(np.stack([A[n] for n in trunk], 1)); out['pendulum_share_body'] = kabsch_share(np.stack([A[n] for n in body], 1))
    out['hand_height_range_cm'] = {s: float(np.ptp(A[s + 'Hand'][:, 1]) * 100) for s in ('Left', 'Right')}
    out['wrist_travel_cm_per_s'] = float(np.mean([np.linalg.norm(np.diff(A[s + 'Hand'], axis=0), axis=1).mean() * fps * 100 for s in ('Left', 'Right')]))
    # feet
    FL = 0.0315; thr = 0.02
    res = {}
    for s in ('Left', 'Right'):
        low = np.minimum(A[s + 'ToeBase'][:, 1], A[s + 'Toe_End'][:, 1]); res[s] = dict(low=low, ball=A[s + 'ToeBase'])
    g = {s: res[s]['low'] < FL + thr for s in res}
    out['share_any_foot_down'] = float((g['Left'] | g['Right']).mean()); out['share_both_down'] = float((g['Left'] & g['Right']).mean())
    sl_ = {}; drift = 0.0
    for s in res:
        b = res[s]['ball'][:, [0, 2]]; v = np.linalg.norm(np.diff(b, axis=0), axis=1) * fps; m = g[s][:-1] & g[s][1:]
        sl_[s] = float(np.percentile(v[m], 99)) if m.sum() > 3 else 0.0
        i = 0; n = len(b)
        while i < n:
            if g[s][i]:
                j = i
                while j + 1 < n and g[s][j + 1]: j += 1
                drift = max(drift, float(np.linalg.norm(b[i:j + 1] - b[i], axis=1).max())); i = j + 1
            else: i += 1
    out['foot_slide_p99_mps'] = max(sl_.values()); out['planted_drift_max_cm'] = drift * 100
    out['foot_lift_max_cm'] = float(max((res[s]['low'] - FL).max() for s in res) * 100); out['toe_min_cm'] = float(min(res[s]['low'].min() for s in res) * 100)
    # frame to frame smoothness: worst single-frame hips / head jump (cm)
    out['hips_max_step_cm'] = float(np.linalg.norm(np.diff(H, axis=0), axis=1).max() * 100)
    out['head_max_step_cm'] = float(np.linalg.norm(np.diff(A['Head'], axis=0), axis=1).max() * 100)
    j = np.linalg.norm(np.diff(A['LeftHand'], 2, axis=0), axis=1).max() * 100; out['hand_max_accel_cm'] = float(j)
    cl = P['clip']; out['clips_seen'] = sorted(set(cl)); out['danceW_mean'] = float(np.mean(P['danceW'])); out['frames'] = len(H)
    return out

async def run(root, out_path, styles, query=''):
    st = Static(root); res = {}
    try:
        async with async_playwright() as p:
            br, ctx, pg, errs = await open_app(p, st.url, 1280, 800, query=query)
            await pg.wait_for_timeout(2500)
            for sname in styles:
                meta, bpm, en = STYLES[sname]
                # fresh seed + telemetry per style; lead-in (not measured) then measured window in one probe call
                P = await pg.evaluate("([names,frames,dt,args,hookSrc])=>{const h=eval(hookSrc)(args);return window.MascotFullFace.probe(names,frames,dt,h)}", [NAMES, LEAD + MEAS, 1 / FPS, [meta, bpm, en, 1 / FPS], HOOK])
                P2 = {k: (v[LEAD:] if isinstance(v, list) else v) for k, v in P.items()}
                res[sname] = analyse(P2)
                json.dump({k: v for k, v in P2.items()}, open(out_path.replace('.json', '_raw_%s.json' % sname), 'w'))
                await pg.evaluate("()=>{window.__musicTelemetry.active=false}"); await pg.wait_for_timeout(300)
            res['_errors'] = [e for e in errs if 'WebSocket' not in e and 'Service Worker' not in e and '[SW]' not in e and 'pointer-lock' not in e and 'sandbox' not in e]
            await br.close()
    finally: st.stop()
    json.dump(res, open(out_path, 'w'), indent=1); return res

if __name__ == '__main__':
    styles = sys.argv[3].split(',') if len(sys.argv) > 3 else list(STYLES)
    r = asyncio.run(run(os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), styles))
    for s in styles:
        a = r[s]; print(s, {k: (round(v, 2) if isinstance(v, float) else v) for k, v in a.items() if not isinstance(v, (dict, list))}); print('   knee', {k: round(v, 1) for k, v in a['knee_flex_range_deg'].items()}, 'hips cm', {k: round(v, 1) for k, v in a['hips_range_cm'].items()}, a['clips_seen'])
    print('errors', r['_errors'])

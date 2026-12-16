"""Frame rate of the REAL app face while music plays, rev10 vs rev11 on the same machine, alternating runs.
usage: ovu_fps.py <rev10-root> <rev11-root> out.json [rounds]"""
import sys, os, json, asyncio, statistics
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ovu_page import Static, open_app, async_playwright
from ovu_record import SIM, STYLES  # noqa  (module guards main below)
SIZES = {'desktop': (1280, 800, 1), 'phone': (390, 844, 2)}
async def run_one(root, size, style):
    w, h, dpr = SIZES[size]; st = Static(root)
    try:
        async with async_playwright() as p:
            br, ctx, pg, errs = await open_app(p, st.url, w, h, dpr=dpr)
            await pg.wait_for_timeout(1500)
            meta, bpm, en = STYLES[style]; await pg.evaluate(SIM, [meta, bpm, en])
            await pg.wait_for_timeout(3000)
            f0 = (await pg.evaluate('window.MascotFullFace._state().frames')); t0 = await pg.evaluate('performance.now()')
            await pg.wait_for_timeout(10000)
            f1 = (await pg.evaluate('window.MascotFullFace._state().frames')); t1 = await pg.evaluate('performance.now()')
            # update-only CPU cost per frame (no render): probe 300 steps, 3 times, median ms/frame
            cost = await pg.evaluate("""()=>{const r=[];for(let i=0;i<3;i++){const t=performance.now();window.MascotFullFace.probe(['Hips'],300,1/30,null);r.push((performance.now()-t)/300)}r.sort();return r[1]}""")
            s = await pg.evaluate('window.MascotFullFace._state()')
            await br.close()
            return dict(fps=(f1 - f0) / ((t1 - t0) / 1000), update_ms=cost, dpr=s['dpr'], dprDropped=s['dprDropped'])
    finally: st.stop()
async def main():
    r10, r11, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), sys.argv[3]; rounds = int(sys.argv[4]) if len(sys.argv) > 4 else 3
    res = {}
    for size in SIZES:
        for rd in range(rounds):
            for ver, root in (('rev10', r10), ('rev11', r11)) if rd % 2 == 0 else (('rev11', r11), ('rev10', r10)):
                r = await run_one(root, size, 'hiphop'); res.setdefault(size, {}).setdefault(ver, []).append(r); print(size, rd, ver, r, flush=True)
    summ = {sz: {v: dict(fps_median=statistics.median(x['fps'] for x in rs), fps_runs=[round(x['fps'], 1) for x in rs], update_ms_median=statistics.median(x['update_ms'] for x in rs)) for v, rs in d.items()} for sz, d in res.items()}
    json.dump(dict(runs=res, summary=summ), open(out, 'w'), indent=1); print(json.dumps(summ, indent=1))
asyncio.run(main())

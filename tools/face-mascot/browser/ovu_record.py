"""Record the REAL app face (static repo checkout, /api mocked) dancing to simulated music telemetry, real time.
usage: ovu_record.py <repo-root> <outdir> <tag> [styles] [sizes]"""
import sys, os, json, asyncio, time, shutil, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ovu_page import Static, open_app, async_playwright
SIM = """([meta,bpm,energy])=>{
  const T={active:true,track:'sim.mp3',meta,bass:0.55,subBass:0.6,lowMid:0.3,mid:0.3,highMid:0.2,treble:0.2,fullBass:0.55,energy,isBeat:false,beatCount:0,bpm,currentTime:10,duration:180};
  window.__musicTelemetry=T; const t0=performance.now(); let last=-1;
  const f=()=>{ if(!window.__musicTelemetry||!window.__musicTelemetry.active) return; const t=(performance.now()-t0)/1000; T.currentTime=10+t; const b=Math.floor(t*bpm/60); T.isBeat=b!==last; if(T.isBeat){T.beatCount=b+1;last=b;} requestAnimationFrame(f)}; requestAnimationFrame(f); return t0 }"""
STYLES = {
    'hiphop': ({'genre': 'Hip-Hop', 'description': 'boom bap'}, 92, 0.5),
    'dance_groove': ({'genre': 'Pop', 'description': 'upbeat'}, 112, 0.4),
    'dance_goofy': ({'genre': 'Electronic', 'description': 'upbeat'}, 126, 0.7),
    'chill': ({'genre': 'Jazz', 'description': 'smooth'}, 84, 0.35),
    'guitar': ({'genre': 'Rock', 'description': 'acoustic guitar'}, 100, 0.45),
}
SIZES = {'desktop': (1280, 800, 1), 'phone': (390, 844, 2)}
async def one(root, outdir, tag, style, size):
    w, h, dpr = SIZES[size]; st = Static(root); vd = os.path.join(outdir, '_v_%s_%s_%s' % (tag, style, size)); os.makedirs(vd, exist_ok=True)
    try:
        async with async_playwright() as p:
            t_start = time.time()
            br, ctx, pg, errs = await open_app(p, st.url, w, h, record_dir=vd, dpr=1 if False else 1)
            await pg.wait_for_timeout(1500)
            meta, bpm, en = STYLES[style]
            t_music = time.time()
            await pg.evaluate(SIM, [meta, bpm, en])
            await pg.wait_for_timeout(7800)
            state = await pg.evaluate('window.MascotFullFace._state()')
            ms = await pg.evaluate('window.MascotFullFace.musicState()')
            vid = pg.video; await ctx.close(); path = await vid.path(); await br.close()
            off = t_music - t_start
            out = os.path.join(outdir, '%s_%s_%s.mp4' % (tag, style, size))
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-ss', '%.2f' % (off + 0.9), '-t', '6', '-i', path, '-c:v', 'libx264', '-crf', '18', '-pix_fmt', 'yuv420p', '-r', '30', out])
            return dict(style=style, size=size, out=out, music_state=ms, errors=[e for e in errs if 'WebSocket' not in e and 'Service Worker' not in e and '[SW]' not in e and 'pointer-lock' not in e and 'sandbox' not in e], skipped=state.get('skipped'), scale=state.get('scale'), sNeedMin=state.get('sNeedMin'))
    finally: st.stop()
async def main():
    root, outdir, tag = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), sys.argv[3]
    styles = sys.argv[4].split(',') if len(sys.argv) > 4 else list(STYLES); sizes = sys.argv[5].split(',') if len(sys.argv) > 5 else list(SIZES)
    os.makedirs(outdir, exist_ok=True); res = []
    for sz in sizes:
        for sn in styles:
            r = await one(root, outdir, tag, sn, sz); res.append(r); print(json.dumps({k: v for k, v in r.items() if k != 'music_state'}), r['music_state'].get('capture'), r['music_state'].get('captureRate'), r['music_state'].get('style'), flush=True)
    json.dump(res, open(os.path.join(outdir, '%s_record.json' % tag), 'w'), indent=1)
if __name__ == '__main__': asyncio.run(main())

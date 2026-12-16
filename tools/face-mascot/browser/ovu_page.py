"""Open the REAL OpenVoiceUI front end (repo checkout served statically, /api mocked) with the mascot face."""
import os, sys, json, time, subprocess, asyncio, socket
from playwright.async_api import async_playwright

def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p

class Static:
    def __init__(self, root):
        self.port = free_port()
        self.p = subprocess.Popen([sys.executable if False else '/usr/bin/python3', '-m', 'http.server', str(self.port), '--bind', '127.0.0.1'], cwd=root,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.8)
    @property
    def url(self): return 'http://127.0.0.1:%d' % self.port
    def stop(self):
        self.p.terminate()
        try: self.p.wait(5)
        except Exception: self.p.kill()

GPU = ['--ignore-gpu-blocklist', '--enable-gpu', '--use-angle=metal']

async def api_mock(route):
    u = route.request.url
    if '/api/' in u or u.endswith('/manifest.json'):
        await route.fulfill(status=200, content_type='application/json', body='{}')
    else:
        await route.continue_()

async def open_app(p, base_url, w, h, record_dir=None, dpr=1, args=GPU, mode='mascot-full', query=''):
    br = await p.chromium.launch(args=args)
    kw = dict(viewport={'width': w, 'height': h}, device_scale_factor=dpr, service_workers='block')
    if record_dir: kw['record_video_dir'] = record_dir; kw['record_video_size'] = {'width': w, 'height': h}
    ctx = await br.new_context(**kw)
    pg = await ctx.new_page(); errs = []
    pg.on('console', lambda m: errs.append(m.type + ': ' + m.text[:300]) if m.type in ('error', 'warning') else None)
    pg.on('pageerror', lambda e: errs.append('pageerror: ' + str(e)[:300]))
    await pg.route('**/*', api_mock)
    await pg.goto(base_url + '/index.html' + query)
    await pg.wait_for_function('window.FaceRenderer && window.FaceRenderer.setMode && document.querySelector(".face-box")', timeout=60000)
    await pg.evaluate("m=>window.FaceRenderer.setMode(m,null,{skipPersist:true})", mode)
    await pg.wait_for_function('window.MascotFullFace && window.MascotFullFace._state && (window.MascotFullFace._state().status==="fallback" || window.MascotFullFace._state().ready!==undefined || window.MascotFullFace._state().fps!==undefined || Object.keys(window.MascotFullFace._state()).length>3)', timeout=90000)
    return br, ctx, pg, errs

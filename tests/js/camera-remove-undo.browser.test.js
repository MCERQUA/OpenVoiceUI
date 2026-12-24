// camera-remove-undo.browser.test.js — removing job photos in default-pages/camera-capture.html, in a real browser.
//
//   node tests/js/camera-remove-undo.browser.test.js
//
// Needs puppeteer-core (or puppeteer) and Chrome; without them it prints SKIP and exits 0.
// PUPPETEER=/path/to/node_modules/puppeteer-core  CHROME=/path/to/chrome  PAGE=/path/to/page.html
// The page and every server answer come from a small web server in this file, so that leaving the
// page is real: what the browser does not send before it goes is never received.
const fs = require('fs');
const http = require('http');
const path = require('path');

const PAGE = process.env.PAGE || path.join(__dirname, '..', '..', 'default-pages/camera-capture.html');
const CHROME = process.env.CHROME || '/usr/bin/google-chrome';
let puppeteer;
try { puppeteer = require(process.env.PUPPETEER || 'puppeteer-core'); } catch (e) {
  try { puppeteer = require('puppeteer'); } catch (e2) { console.log('SKIP  no puppeteer on this machine'); process.exit(0); }
}
if (!fs.existsSync(CHROME)) { console.log('SKIP  no Chrome at ' + CHROME); process.exit(0); }

const sleep = ms => new Promise(r => setTimeout(r, ms));
let failed = 0;
const check = (name, ok, got) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + got}`); if (!ok) failed++; };

const ALL = [1, 2, 3, 4, 5, 6, 7, 8, 9].map(i => 'p' + i);
let photos, deletes, deleteStatus;
function reset(status = 200) {
  photos = ALL.map(id => ({ id, type: 'photo', filename: id + '.jpg', tags: [], folder: '', captured_at: new Date().toISOString() }));
  deletes = [];
  deleteStatus = status;
}

// the app gives every page authFetch; here it is plain fetch
const BRIDGE = '<script>window.authFetch=function(u,o){return fetch(u,o||{})}</script>';
const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://x');
  const send = (status, type, body) => { res.writeHead(status, { 'Content-Type': type, 'Cache-Control': 'no-store' }); res.end(body); };
  const json = (body, status = 200) => send(status, 'application/json', JSON.stringify(body));
  if (u.pathname === '/pages/camera-capture.html') return send(200, 'text/html; charset=utf-8', fs.readFileSync(PAGE, 'utf8').replace('<head>', '<head>' + BRIDGE));
  if (u.pathname === '/elsewhere') return send(200, 'text/html', '<p>gone</p>');
  if (req.method === 'DELETE') {
    const id = u.pathname.split('/').pop();
    deletes.push(id);
    if (deleteStatus < 300) photos = photos.map(p => (p.id === id ? { ...p, deleted: true } : p));
    return setTimeout(() => json({ ok: deleteStatus < 300 }, deleteStatus), 700);   // a phone on a slow line
  }
  const live = photos.filter(p => !p.deleted);
  if (u.pathname === '/api/capture/albums') {   // the list carries a count and a cover, not the photos
    return json([{ id: 'a1', name: 'Sample job', status: 'in_progress', photo_count: live.length,
      cover_url: live.length ? `/api/capture/albums/a1/thumb/${live[0].id}` : null }]);
  }
  if (u.pathname === '/api/capture/albums/a1') return json({ id: 'a1', name: 'Sample job', status: 'in_progress', photos });
  if (u.pathname.includes('/thumb/')) return send(200, 'image/svg+xml', '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>');
  return json({}, 404);
});

(async () => {
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await puppeteer.launch({ executablePath: CHROME, headless: true, args: ['--disable-gpu', '--no-sandbox'] });
  let dialogs = 0;
  try {
    const open = async (status) => {
      reset(status);
      const page = await browser.newPage();
      await page.setViewport({ width: 390, height: 800, isMobile: true, hasTouch: true });
      page.on('dialog', d => { dialogs++; d.dismiss(); });
      await page.goto(base + '/pages/camera-capture.html', { waitUntil: 'networkidle0' });
      await page.evaluate(() => openAlbumDetail('a1'));
      return page;
    };
    const count = page => page.evaluate(() => document.getElementById('backCount').textContent);
    const remove = (page, ids) => page.evaluate(chosen => {
      chosen.forEach(id => toggleSelect(id));
      [...document.querySelectorAll('.batch-btn.danger')][0].click();
    }, ids);
    const undoShown = page => page.evaluate(() => { const b = document.querySelector('#toast button'); return !!b && b.getBoundingClientRect().height >= 43.5; });

    let page = await open();
    check('the album shows its nine photos', (await count(page)) === '9 photos', await count(page));
    await page.evaluate(() => goHome());
    await sleep(500);
    const card = await page.evaluate(() => {
      const c = document.querySelector('.album-card');
      return c ? [c.querySelector('.album-ct-badge').textContent, (c.querySelector('img') || {}).src || 'no picture'] : ['no card', ''];
    });
    check('the album list shows the count and the cover the server gives', card[0] === '9' && card[1].endsWith('/thumb/p1'), card.join(' '));
    await page.evaluate(() => openAlbumDetail('a1'));

    await remove(page, ['p1', 'p2']);
    await sleep(400);
    check('removing hides the photos at once', (await count(page)) === '7 photos', await count(page));
    check('nothing is sent to the server yet', deletes.length === 0, deletes.join());
    const early = await page.evaluate(() => document.getElementById('toastMsg').textContent);
    check('nothing is called removed before the server answers', /^Removing 2 photos$/.test(early), early);
    check('an Undo button of touch size is offered', await undoShown(page), 'no button');
    await page.evaluate(() => { const b = document.querySelector('#toast button'); if (b) b.click(); });
    check('Undo puts them back', (await count(page)) === '9 photos', await count(page));
    await sleep(8600);
    check('after Undo the server is never asked to remove them', deletes.length === 0, deletes.join());

    await remove(page, ['p1', 'p2']);
    await page.evaluate(() => openAlbumDetail('a1'));
    check('opening the album again within the Undo time does not bring them back', (await count(page)) === '7 photos', await count(page));
    await sleep(9600);
    check('without Undo the two chosen photos are removed', deletes.slice().sort().join() === 'p1,p2', deletes.join());
    const late = await page.evaluate(() => document.getElementById('toastMsg').textContent);
    check('after the answer it says removed', /^Removed 2 photos$/.test(late), late);
    await page.evaluate(() => openAlbumDetail('a1'));
    check('a removed photo stays gone when the album is opened later', (await count(page)) === '7 photos', await count(page));
    await page.close();

    // nine is more than the browser sends to one server at a time: the rest have to outlive the page
    page = await open();
    await remove(page, ALL);
    await page.goto(base + '/elsewhere', { waitUntil: 'load' });
    await sleep(3000);
    check('leaving the page removes every chosen photo', deletes.slice().sort().join() === ALL.join(), `${deletes.length} of 9: ${deletes.join()}`);
    await page.close();

    page = await open();
    await remove(page, ['p1', 'p2']);
    await remove(page, ['p3']);      // sends the first two, holds the third
    await sleep(1600);
    check('an earlier answer does not take away the Undo of a newer removal', await undoShown(page), 'no button');
    await page.close();

    page = await open(500);
    await remove(page, ['p1', 'p2']);
    await remove(page, ['p3']);      // sends the first two, which are refused, while the third waits
    await page.waitForFunction(() => /could not be removed/.test(document.getElementById('toastMsg').textContent), { timeout: 30000 });
    await page.click('#toast button').catch(() => {});      // a real tap, not a call of the button
    const tapped = await page.evaluate(() => document.getElementById('toastMsg').textContent);
    check('the Undo beside a refusal can be tapped', tapped === 'Put back', tapped);
    const order = await page.evaluate(() => albumPhotos.map(p => p.id).join());
    check('that Undo shows every photo again, in order', order === ALL.join(), order);
    await page.close();

    for (const [status, words] of [[500, /^2 photos could not be removed\.$/], [401, /sign-in ran out: 2 photos could not be removed/]]) {
      page = await open(status);
      await remove(page, ['p1', 'p2']);
      await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
      await sleep(1600);
      const said = await page.evaluate(() => document.getElementById('toastMsg').textContent);
      check(`a removal refused with ${status} is said out loud`, words.test(said), said);
      check(`photos refused with ${status} come back into view`, (await count(page)) === '9 photos', await count(page));
      await page.close();
    }
    check('no browser pop-up appeared', dialogs === 0, dialogs);
  } finally { await browser.close(); server.close(); }
  console.log(failed ? `${failed} failed` : 'all passed');
  process.exit(failed ? 1 : 0);
})().catch(e => { console.log('FAIL  ' + e.message); process.exit(1); });

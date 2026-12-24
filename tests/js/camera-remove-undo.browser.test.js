// camera-remove-undo.browser.test.js — removing job photos in default-pages/camera-capture.html, in a real browser.
//
//   node tests/js/camera-remove-undo.browser.test.js
//
// Needs puppeteer-core (or puppeteer) and Chrome; without them it prints SKIP and exits 0.
// PUPPETEER=/path/to/node_modules/puppeteer-core  CHROME=/path/to/chrome  PAGE=/path/to/page.html
// The page is served from disk and every server answer is made up here.
const fs = require('fs');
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

(async () => {
  const browser = await puppeteer.launch({ executablePath: CHROME, headless: true, args: ['--disable-gpu', '--no-sandbox'] });
  try {
    const open = async (deleteStatus) => {
      const photos = [1, 2, 3, 4, 5].map(i => ({ id: 'p' + i, filename: 'p' + i + '.jpg', tags: [], folder: '', captured_at: new Date().toISOString() }));
      const album = { id: 'a1', name: 'Sample job', status: 'in_progress', photos };
      const page = await browser.newPage();
      const seen = { deletes: [], dialogs: 0 };
      await page.setViewport({ width: 390, height: 800, isMobile: true, hasTouch: true });
      page.on('dialog', d => { seen.dialogs++; d.dismiss(); });
      await page.setRequestInterception(true);
      page.on('request', req => {
        const u = new URL(req.url());
        const json = (body, status = 200) => req.respond({ status, contentType: 'application/json', body: JSON.stringify(body) });
        if (u.pathname === '/pages/camera-capture.html') return req.respond({ status: 200, contentType: 'text/html', body: fs.readFileSync(PAGE, 'utf8') });
        if (req.method() === 'DELETE') { seen.deletes.push(u.pathname.split('/').pop()); return json({ ok: deleteStatus < 300 }, deleteStatus); }
        if (u.pathname === '/api/capture/albums') return json({ albums: [album] });
        if (u.pathname === '/api/capture/albums/a1') return json(album);
        if (u.pathname.includes('/thumb/')) return req.respond({ status: 200, contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>' });
        return json({}, 404);
      });
      await page.goto('http://rig.test/pages/camera-capture.html', { waitUntil: 'networkidle0' });
      await page.evaluate(() => openAlbumDetail('a1'));
      return { page, seen };
    };
    const count = page => page.evaluate(() => document.getElementById('backCount').textContent);
    const removeTwo = page => page.evaluate(() => {
      toggleSelect('p1'); toggleSelect('p2');
      [...document.querySelectorAll('.batch-btn.danger')][0].click();
    });
    const undoShown = page => page.evaluate(() => { const b = document.querySelector('#toast button'); return !!b && b.getBoundingClientRect().height >= 43.5; });

    let { page, seen } = await open(200);
    check('the album shows its five photos', (await count(page)) === '5 photos', await count(page));

    await removeTwo(page);
    await sleep(400);
    check('removing hides the photos at once', (await count(page)) === '3 photos', await count(page));
    check('nothing is sent to the server yet', seen.deletes.length === 0, seen.deletes.join());
    check('an Undo button of touch size is offered', await undoShown(page), 'no button');
    await page.evaluate(() => { const b = document.querySelector('#toast button'); if (b) b.click(); });
    check('Undo puts them back', (await count(page)) === '5 photos', await count(page));
    await sleep(8600);
    check('after Undo the server is never asked to remove them', seen.deletes.length === 0, seen.deletes.join());

    await removeTwo(page);
    await sleep(8600);
    check('without Undo the two chosen photos are removed', seen.deletes.join() === 'p1,p2', seen.deletes.join());
    await page.close();

    ({ page, seen } = await open(200));
    await removeTwo(page);
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    await sleep(400);
    check('closing the page does not lose the removal', seen.deletes.join() === 'p1,p2', seen.deletes.join() || 'nothing sent');
    await page.close();

    ({ page, seen } = await open(500));
    await removeTwo(page);
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    await sleep(600);
    const said = await page.evaluate(() => document.getElementById('toastMsg').textContent);
    check('a refused removal is said out loud', /could not be removed/.test(said), said);
    check('no browser pop-up appeared', seen.dialogs === 0, seen.dialogs);
    await page.close();
  } finally { await browser.close(); }
  console.log(failed ? `${failed} failed` : 'all passed');
  process.exit(failed ? 1 : 0);
})().catch(e => { console.log('FAIL  ' + e.message); process.exit(1); });

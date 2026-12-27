// Exercises every package that package.json "overrides" forces to a newer major, through the
// package that asks for the older one. `npm run build` does not reach all of them (the blog is off,
// no dev server, no SSG threads), so a broken override would otherwise show up much later.
'use strict';

const assert = require('node:assert');
const http = require('node:http');
const path = require('node:path');
const {isMainThread} = require('node:worker_threads');

// tinypool loads this same file as its worker.
if (!isMainThread) {
  module.exports = (n) => n * 2;
  return;
}

const checks = {
  'css-what, through svgo': () => {
    const {optimize} = require('svgo');
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><style>.a > rect{fill:red}</style><g class="a"><rect width="5" height="5"/></g></svg>';
    assert.match(optimize(svg, {plugins: ['inlineStyles']}).data, /<rect[^>]*style="fill:red"/);
  },

  'parse5 and css-what, through cheerio': () => {
    const $ = require('cheerio').load('<main><div class="x"><p data-a="b">hi</p><p>no</p></div></main>');
    assert.strictEqual($('div.x > p[data-a="b"]').text(), 'hi');
    assert.strictEqual($('p:not([data-a])').text(), 'no');
    assert.match($.html(), /<p data-a="b">hi<\/p>/);
  },

  'domutils, through every package that asks for an older one': () => {
    const $ = require('cheerio').load('<ul><li class="a">one<b>x</b></li><li>two</li></ul><p></p>');
    assert.strictEqual($('li').first().children().length, 1); // isTag, through cheerio-select
    assert.strictEqual($('li:has(b)').text(), 'onex');
    assert.strictEqual($('li:contains("two")').prev().attr('class'), 'a');
    assert.strictEqual($('p:empty').length, 1);
    assert.strictEqual($('li:last-child').index(), 1);

    // css-select 4 and htmlparser2 6: the error page of html-webpack-plugin.
    const PrettyError = require(require.resolve('pretty-error', {paths: [require.resolve('html-webpack-plugin')]}));
    const page = new PrettyError().withoutColors().render(new Error('broken page'));
    assert.match(page, /broken page/);

    const deep = require('domutils');
    assert.strictEqual(typeof deep.isTag, 'function');
    assert.strictEqual(typeof deep.hasChildren, 'function');
  },

  'serialize-javascript, through css-minimizer-webpack-plugin': () => {
    const from = path.dirname(require.resolve('css-minimizer-webpack-plugin'));
    const serialize = require(require.resolve('serialize-javascript', {paths: [from]}));
    const back = new Function('return ' + serialize({re: /a+/g, list: [1, 'two']}))();
    assert.strictEqual(back.re.source, 'a+');
    assert.deepStrictEqual(back.list, [1, 'two']);
  },

  'tinypool, with the options Docusaurus passes': async () => {
    const Tinypool = (await import('tinypool')).default;
    const pool = new Tinypool({
      filename: __filename,
      minThreads: 1,
      maxThreads: 1,
      concurrentTasksPerWorker: 1,
      runtime: 'worker_threads',
      isolateWorkers: false,
      workerData: {params: {}},
      maxMemoryLimitBeforeRecycle: 1_000_000_000,
    });
    assert.strictEqual(await pool.run(21), 42);
    await pool.destroy();
  },

  'websocket-driver and uuid, through sockjs (dev server)': async () => {
    const echo = require('sockjs').createServer({log: () => {}});
    echo.on('connection', (conn) => conn.on('data', (data) => conn.write(conn.id.length + ':' + data)));
    const server = http.createServer();
    echo.installHandlers(server, {prefix: '/echo'});
    await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
    const {port} = server.address();
    const reply = await new Promise((resolve, reject) => {
      const socket = new WebSocket(`ws://127.0.0.1:${port}/echo/websocket`);
      socket.onopen = () => socket.send('hi');
      socket.onmessage = (event) => {
        resolve(String(event.data));
        socket.close();
      };
      socket.onerror = () => reject(new Error('websocket failed'));
    });
    assert.strictEqual(reply, '36:hi'); // 36 = length of a uuid
    server.closeAllConnections();
    server.close();
  },
};

(async () => {
  const limit = setTimeout(() => {
    console.error('FAIL timed out');
    process.exit(1);
  }, 60_000);
  let failed = 0;
  for (const [name, check] of Object.entries(checks)) {
    try {
      await check();
      console.log('PASS ' + name);
    } catch (error) {
      failed += 1;
      console.log('FAIL ' + name + ': ' + (error && error.stack ? error.stack : error));
    }
  }
  clearTimeout(limit);
  process.exit(failed ? 1 : 0); // sockjs keeps timers running
})();

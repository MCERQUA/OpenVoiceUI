// admin-start.test.js: the admin page starts even when a proxy runs its scripts late.
//
//   node tests/js/admin-start.test.js
//
// Cloudflare's Rocket Loader holds inline scripts back until DOMContentLoaded has passed. A start that waits for that
// event never comes then, and /admin#connections stayed on an empty Agent Profiles.
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(path.join(__dirname, '..', '..', 'src/admin.html'), 'utf8');
let failed = 0;
const check = (name, ok) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}`); if (!ok) failed++; };

const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
const last = scripts[scripts.length - 1];
check('nothing listens for DOMContentLoaded', !/addEventListener\(\s*['"]DOMContentLoaded/.test(html));
check('the last script starts the page itself, as its last line', /\nstartAdmin\(\);\s*$/.test(last));
const from = last.indexOf('async function startAdmin(){');
check('the start opens the screen named in the address', from > 0 && /show\(valid\.includes\(hash\)\?hash:'agents'\)/.test(last.slice(from)));
process.exit(failed ? 1 : 0);

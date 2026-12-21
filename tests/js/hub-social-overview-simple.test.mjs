// Social Overview "simple" setting (per business, server-side soc.settings.overview_simple, default off).
// Positive: on -> dials, cadence graph, pipeline donut are not rendered. Negative: off/absent -> all still render.
// Run: node tests/js/hub-social-overview-simple.test.mjs
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'hub', 'assets', 'js');
const imp = f => import(pathToFileURL(join(ROOT, f)).href);
let bad = 0; const rec = (n, ok, d = '') => { console.log(`${ok ? 'PASS' : 'FAIL'} ${n} ${d}`); if (!ok) bad++; };

const apiMod = await imp('api.js');
const social = await imp('views/social.js');
const { normalize } = await imp('adapters.js');

const posts = { counts: { needs_me: 2, approved: 1, scheduled: 3, published: 4, drafts: 1, all: 11 }, approval_rate_pct: 60,
  scheduled_share_pct: 40, platforms: [{ platform: 'Facebook', count: 5 }], series: [{ count: 1 }, { count: 2 }, { count: 3 }], posts: [] };
const mkApi = settings => ({
  isLive: true,
  metric: apiMod.metric,
  unknownMetric: apiMod.unknownMetric,
  async get(k) {
    if (k === 'biz.packs') return { ok: true, data: { social_enabled: true } };
    if (k === 'soc.posts') return { ok: true, data: posts };
    if (k === 'soc.integrations') return { ok: true, data: { connected: true, accounts: [{ connected: true, name: 'A', platform: 'facebook' }] } };
    if (k === 'soc.settings') return { ok: true, data: settings };
    return { ok: false };
  }
});
const has = (h, s) => h.includes(s);
const full = await social.overview({ api: mkApi({ paused: false }) });
const simple = await social.overview({ api: mkApi({ paused: false, overview_simple: true }) });
const off = await social.overview({ api: mkApi({ paused: false, overview_simple: false }) });

for (const w of ['Approval readiness', 'Schedule coverage', 'Publishing cadence', 'Pipeline breakdown'])
  rec(`positive: simple view hides "${w}"`, !has(simple, w));
for (const w of ['Approval readiness', 'Schedule coverage', 'Publishing cadence', 'Pipeline breakdown'])
  rec(`negative: default (setting absent) still shows "${w}"`, has(full, w));
rec('negative: setting explicitly false still shows all four', ['Approval readiness', 'Schedule coverage', 'Publishing cadence', 'Pipeline breakdown'].every(w => has(off, w)));
for (const w of ['Waiting for approval', 'Scheduled in queue', 'Published posts', 'Connected accounts', 'Posts by platform', 'Recent social activity', 'Calendar &amp; Queue', 'Approvals'])
  rec(`simple view keeps "${w}"`, has(simple, w) || has(simple, w.replace('&amp;', '&')));

// adapter: only a real boolean true turns it on
const norm = v => normalize('soc.settings', { overview_simple: v });
rec('adapter: true -> true', norm(true).overview_simple === true);
rec('adapter: "true"/1/undefined -> false (strict)', [norm('true'), norm(1), norm(undefined)].every(r => r.overview_simple === false));
rec('no browser storage in the view', !/localStorage|sessionStorage|indexedDB/i.test(readFileSync(join(ROOT, 'views', 'social.js'), 'utf8')));
process.exit(bad ? 1 : 0);

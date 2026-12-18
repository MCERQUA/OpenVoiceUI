# JamBot client backend — SDK v1 (for agents and page builders)

Served at `/jb/v1/sdk.md` on every OpenVoiceUI that runs the business backend. Contract `v1`.

**The rule.** A page that shows or saves business data (customers, leads, jobs, quotes, invoices,
costs, materials, crew, files) is *only layout*. Its data lives in this business's own backend and
goes through `/jb/v1/jb.js`. Never `/api/canvas/data`, never `_data/*.json`, never workspace JSON,
never `localStorage` / `sessionStorage` / IndexedDB. Every business has the same backend, its own
separate database; improve the backend once and every business gets it.

A company page has three parts:

| Part | Who makes it | Where |
|---|---|---|
| Layout and styling | you (the business's own look, unless the owner asks for another) | the page HTML |
| Menu | the platform | `/jb/v1/shell.js`, added automatically once the page is registered |
| Data | the platform | `/jb/v1/jb.js` calling `/api/biz/v1` |

---

## 1. Include

```html
<script src="/jb/v1/jb.js"></script>
```

Nothing else. Do not copy `jb.js` into the page folder: it is served from the platform so fixes reach
every page. The menu shell is added by the server to registered pages (section 4); you do not include it.

## 2. Auth

| Caller | Credential | Recorded as |
|---|---|---|
| The owner in a browser (canvas page) | their signed-in session, automatic (the page's `authFetch` bridge) | `clerk:<user id>` |
| The business's own agent | header `X-Agent-Key: <this business's AGENT_API_KEY>` | `agent:<business>` |

* No request ever names a business. The business is fixed by the server it runs on. Sending `tenant`
  (query, body or header) is refused with 400.
* A wrong agent key is 403, never retried as anything else.
* **Agent writes must say where the data came from**: `source = {channel, ref, confidence, words}`,
  `channel` one of `sms | voice | email | photo | web`. Missing source = 422 `source_required`.

## 3. Data calls

```js
// read
const page  = await jb.list('job', { where: { status: 'scheduled' }, sort: '-scheduled_at', limit: 50 });
//            -> { records: [...], next_cursor }      record = { id, version, data: {...}, created_at, ... }
const all   = await jb.listAll('contact');            // every page of a list
const one   = await jb.get('job', id);
const tl    = await jb.timeline('job', id);           // who changed what, when

// write
const job   = await jb.create('job', { title: 'Attic re-insulation', address: '100 Example St' });
await jb.update('job', job.id, { status: 'scheduled' }, job.version);   // the version you read
await jb.archive('job', job.id);                       // nothing is ever hard-deleted
const n     = await jb.nextNumber('job_number', { prefix: '26', pad: 3 });   // one counter per business

// numbers on tiles: counted by the SERVER over every matching record (a page of jb.list undercounts)
const open  = await jb.count('job', { where: { status: { $in: ['scheduled', 'in_progress'] } } });
const money = await jb.aggregate('cost_entry', { where: { job_id: j.id }, sum: ['amount'], group_by: 'kind' });
//            -> { count, sum: { amount: 1234.5 }, groups: [{ key: 'material', count: 4, sum: { amount: 900 } }] }

// "needs check": values an agent wrote with source.flags, until a person confirms them
const queue = await jb.list('cost_entry', { flagged: true });            // or jb.count(..., { flagged: true })
await jb.confirm('cost_entry', rec.id, ['amount'], 'matches the receipt'); // owner sessions only (agents get 403)

// deep links: a text or a tile opens the record, not the home page
const url   = await jb.recordUrl('job', j.id);       // '/pages/<page that lists jobs>?record=job:<id>'
const url2  = await jb.recordUrl('job', null, { job_number: '26107' });
const rec   = jb.currentRecord();                     // on the opened page: { collection: 'job', id } or null

// live pages
const stop  = jb.on('job', ev => reload());           // change feed (polling, pauses when hidden)

// shape
const schema = await jb.schema();                      // every collection and field this business has
await jb.addFields('job', { x_gate_code: { type: 'string', label: 'Gate code' } });  // additive only
await jb.adopt('job', '<library key>');                // a shared-library field (jb.library())
const brand  = await jb.brand();                       // { name, logo, colors, fonts } from the company record
```

Errors are `jb.JbError` with `status`, `code`, `message`:

| code | status | what to do |
|---|---|---|
| `version_conflict` | 409 | someone saved first; `err.current` is the saved record: show it, let the user redo |
| `if_match_required` | 428 | pass the `version` you read |
| `validation_failed`, `unknown_collection`, `ref_not_found` | 422 / 404 | fix the data or call `jb.schema()` |
| `source_required`, `bad_source` | 422 | agent writes need `source` |
| `auth_required` | 401 | the page is not signed in |
| `biz_read_only` | 503 | the backend is migrating or protecting data; show a notice, retry later |

**Deep-link convention.** A record's link is `/pages/<file>?record=<collection>:<id>`, where `<file>` is the
registered page whose `collections` include that collection (kind list, then tool, form, dashboard, report).
For a text to the owner, put the business's domain in front: `https://<business domain>/pages/...`.
A page that can show one record reads `jb.currentRecord()` on load and opens it.

**Counts and money are never `0` on failure.** A failed call is "could not load", never an empty list.

Core collections: `company` (one record), `contact`, `lead` (read-through, see 3.0), `job`,
`estimate`, `line_item`, `invoice`, `payment`, `cost_entry`, `time_entry`, `product`, `stock_move`
(append-only: correct with a reversing entry), `document`, `event`, `task`, `person`.
Custom fields are named `x_<name>`, custom collections `c_<name>`.

### 3.0 Leads: read through from the platform lead system

Leads live in the platform lead system (the one web forms already fill) and are never copied into this
business's database. The usual calls work on `lead`, for this business only:

```js
const page = await jb.list('lead', { where: { status: 'new' }, limit: 50 });   // newest first; where: status, lead_source
const one  = await jb.get('lead', page.records[0].id);
await jb.create('lead', { lead_source: 'permit', name: 'Dan', address: '9 Oak Ave', description: 'Permit 2026-1234' });
await jb.update('lead', one.id, { status: 'contacted', notes: 'Left a voicemail' }, one.version);  // status + notes only
const r = await jb.leads.convert(one.id, { job: { status: 'quoted' }, lead_status: 'won' });
// r.contact and r.job are now this business's own records (job.lead_ref = 'platform-leads:<id>');
// the lead's notes say which job it became. Calling convert again returns the same job (r.already = true).
```

`lead_source` is required on create (a few lower-case words: `permit`, `phone call`); web-site leads arrive on
their own. Leads have no archive: set `status` to `lost` or `spam`. `quoted` is the platform's `proposal` step.
If the lead system cannot be reached the call fails with a 503 (`lead_system_unreachable` and friends): show
"could not load", never an empty list. In a dev sandbox leads answer `read_through_not_in_sandbox` (409).

### 3.1 The Hub overview: `jb.hub.summary()`

One read-only call for a dashboard home: every section of the business with its counts, the last time
anything happened there and a verdict the tile colours by. Counted by the server; no rows come back.

```js
const hub = await jb.hub.summary();          // GET /api/biz/v1/hub/summary
// hub.overall  -> { verdict, reason, unknown_sections: ['site', ...] }
// hub.order    -> ['customers','jobs','money','team','inventory','leads','seo','site']
// hub.sections.jobs ->
//   { label: 'Jobs', verdict: 'warn', reason: '1 scheduled job is past its date', state: 'live',
//     source: 'business', counts: { jobs: 5, open: 3, scheduled: 2, in_progress: 1, done: 2, late: 1,
//     needs_check: 0 }, last_activity: '2026-11-18T15:02:11.120Z' }
```

| field | meaning |
|---|---|
| `verdict` | `ok` · `warn` (needs attention) · `bad` (money or customers at risk) · `unknown` (not measured: show "unknown", **never 0**) |
| `state` | `live` (measured) · `empty` (nothing recorded yet) · `unreachable` (the source did not answer) · `not_built` (no measurement exists yet) · `sandbox` (not shown in a dev sandbox) |
| `source` | `business` (this business's own records) or `platform` (leads / SEO / site, read through the platform service for this business only) |
| `counts` | numbers and money totals for the section (see the response contract); absent keys mean not measured |
| `last_activity` | newest change in the section (ISO UTC), or `null` |

The business is decided by the server (the page's own sign-in, or the agent's key). The call takes no
parameters; a `?tenant=` is refused (400) like everywhere else in `/api/biz/v1`.

### 3.2 The business feed: `jb.feed` and `/jb/v1/feed.js`

One card per thing that happened in the business, and one per thing that waits for the owner (a course step
to approve, a value an agent wrote that needs a person's check). The server builds the cards on every call
from records that already exist; it keeps only what the owner did to a card (saved, folders, read, done,
approved). **The owner's Home page shows it.** Put the feed on a Home page with two lines:

```html
<div data-jb-feed data-title="What's new"></div>
<script src="/jb/v1/feed.js"></script>
```

Register that page in section `home` (section 4) and it is the company menu's Home. `feed.js` draws the cards,
the tabs (Needs you, Recent, Saved, Done, All) and the buttons each card allows. It stores nothing in the browser.

By hand:

```js
const f = await jb.feed.list({ view: 'needs' });     // needs | recent | favorites | done | all; limit, cursor
// f.cards[i]   -> { id, kind, title, body, author, at, status, needs_you, verbs, mine, state_version, source, ... }
// f.counts     -> { needs, all, done, favorites, needs_not_shown }
// f.header     -> { logo, name, logo_height }  the business-logo header: logo is this business's own
//                 /uploads/ or /pages/ path or null (null = draw no header); logo_height in px
//                 (company brand.feed_logo_height, default 44, clamped 24-160)
// f.sources    -> { records|course|canvas|social|promises|deliverables: { status, reason, cards } }
//                 status: live | empty | unreachable | refused | not_connected | sandbox
const r = await jb.feed.act(card.id, 'favorite', card.state_version);   // -> { card, state_version, receipt, replayed }
```

* Verbs: `favorite` `unfavorite` `read` `archive` (Done: hidden from the main views, kept) `unarchive`
  `folder` (`{ folders: ['Jobs'] }`), `approve` (only on a card whose `verbs` has it) and `comment`
  (`{ text }`, 1-2000 characters: the owner's words go to the business's own assistant). `edit` and `withdraw`
  are not owner verbs here (501): the assistant changes or withdraws its own posts. There is no delete.
* `act` needs the card's `state_version`. A stale one is 409 `version_conflict` (reload the card, never retry blindly).
* Retrying one tap: pass the same `{ idem }` again and the server answers it once (`replayed: true`).
* Only a person acts on a card. An agent key may read the feed; it gets 403 `owner_only` on actions.
* A source that could not be read says so in `f.sources` (`unreachable` / `refused` with a reason). Show it;
  never treat it as "nothing happened".
* Another business's session gets 403 `not_this_business`; a card id that is not this business's is 404.

### 3.3 For the assistant: post to your owner's feed (`jb-feed`)

You (the business's agent, with this business's `X-Agent-Key`) put things in front of your owner by posting a
card. Then tell your owner yourself, in your own words, from your own number or mailbox, with the link to the Home
page. The platform never messages your owner for you.

```
jb-feed post --kind deliverable --title "Your new quote page" --url /pages/quote.html --why "owner asked by text"
jb-feed post --kind approval --title "OK to post this picture?" --image /uploads/holiday.png --topic social --why "..."
jb-feed responses --unanswered                    # what your owner said back: comments and approvals
jb-feed post --kind notice --title "Logo is bigger now" --body "Have a look." --reply-to c-0123456789 --why "..."
jb-feed withdraw <post id> --reason "wrong picture" --version 1 --why "..."
```

Same thing over HTTP: `POST /api/biz/v1/feed/posts` `{kind, title, body?, url?, media?, topic?, reply_to?,
supersedes?, claim_check?, idem, source}` (201 `{post, card_id}`; the same `idem` again answers 200 `replayed`),
`POST /api/biz/v1/feed/posts/<id>/withdraw` (`If-Match: <version>`, `{reason, source}`),
`GET /api/biz/v1/feed/responses?unanswered=1&since=<iso>`.

* `kind`: `deliverable` (something made for them), `notice`, `approval` (shows in "Needs you" with an Approve
  button; their yes comes back in `responses`), `media`. Title: plain words, up to 90 characters.
* Links and media are paths on this business's own site only: `/pages/<file>`, `/uploads/<file>`. Anything else
  is 422 `bad_link`.
* **A post that names money** (a $ figure, or a number with dollars / USD / CAD) is refused (422
  `claim_check_required`) until a second reader, a sonnet or opus model, checked every figure against its source:
  `claim_check = {by, model, verdict: "PASS", at}` (`--check-by --check-model --check-at`).
* `reply_to: <card id>` answers a card (yours or any other in this feed): it shows as an update on that card.
* `supersedes: <post id>` replaces an older post of yours; the old one shows as withdrawn. Nothing is deleted.
* Only you post (an owner session gets 403 `agent_only`). The generic record routes refuse `feed_post`
  (409 `use_feed_route`).

Follow-ups you promised (the promise system) and social posts being prepared for the owner appear in the feed on
their own (host snapshots, this business only). You do not post those.

### 3.4 Social posts: the post feed, calendar and composer (`/jb/v1/social-approvals.js`)

With `pack:social` on, one component draws a business's social posts wherever it is mounted. It is the same module
on the same `/api/biz/v1/soc` records in both places, so a post approved or planned in one shows in the other:

- the **Post Feed** page seeded on every desktop (`/pages/post-feed.html`), and
- the Hub, under Social Media: **Approvals** and **Calendar & Queue**.

```html
<div data-jb-soc data-variant="page"></div>            <!-- data-mode="calendar" opens on the calendar -->
<script src="/jb/v1/social-approvals.js"></script>
```

It draws the tabs (Needs you, Waiting on owner, Changes, Approved, Scheduled, Published, Drafts, All), each post as
it will go out per platform, the buttons the server says this person may use (Approve, Ask for changes, Add a note,
Set a date), a month and week calendar, and a "New post" composer. Facebook is offered first; another platform
appears once it is connected and switched on for the business. It uses the Hub's design tokens
(`/shared/jamdash.css`), declares no colour of its own, and stores nothing in the browser.

What it calls (all under `/api/biz/v1/soc`, signed in as a person; an agent key gets a read-only view):

| Call | Used for |
|---|---|
| `GET /posts?view=all` | the feed, the tab counts, `you.role`, `settings.platforms_enabled` |
| `GET /posts/<id>` | notes and history of one post |
| `POST /posts` `{title, caption, platforms, media?, scheduled_at?, tz?, send}` | the composer (`send: true` asks for approval) |
| `POST /posts/<id>/approve` `{version}` | Approve (409 `stale_version` if the post changed) |
| `POST /posts/<id>/request-changes` `{version, kind, notes}` | Ask for changes |
| `POST /posts/<id>/comment` `{text}` | Add a note |
| `POST /posts/<id>/schedule` `{scheduled_at, tz?}` | Set or change the date |
| `GET /calendar?from=YYYY-MM-DD&to=YYYY-MM-DD` | the calendar: `{days: {"YYYY-MM-DD": [post...]}, postiz_items}` |
| `GET /integrations` | which accounts are connected: `{connected, accounts: [{id, name, platform, connected}]}` |
| `POST /api/upload` (multipart `file`) | a picture or video for a new post; the answer's `url` must be this site's `/uploads/` |

The scheduler's own calendar arrives in `postiz_items`, apart from `days` (the posts planned and approved here):

```json
{"state": "connected", "says": "...", "platforms": ["facebook"], "as_of": "2026-01-05T14:00:00Z",
 "items": [{"id": "...", "platform": "facebook", "channel_id": "...", "state": "scheduled",
            "publish_at": "2026-01-06T15:00:00Z", "preview": "first words of the post", "url": "https://..."}]}
```

`state` is `connected`, `not_connected` (no linked account), `not_synced` (linked, calendar not read yet) or `unknown`
(could not be read). Items are drawn on their day, marked "In your scheduler", only when the state is `connected`;
every other state is said in a sentence under the calendar and nothing is drawn for it. A server that predates the
scheduler sync answers `{"state": "not_connected"}`, which reads the same way.

## 4. The company system: register the page, get the menu

When a page is a business tool (quotes, invoices, jobs, schedule, costs, materials, customers, crew,
reports), register it **after the page file exists**. From then on every registered page shows one
shared menu, and the menu grows as the business adds tools.

```js
const page = await jb.pages.register({
  file: 'quote-tool.html',        // the page file in this business's canvas folder (no folders, no URLs)
  label: 'Quotes',                // the owner's own word for it, up to 60 characters
  section: 'sales',               // home customers sales jobs money stock team files reports
  kind: 'tool',                   // tool dashboard list form report
  collections: ['estimate', 'contact'],   // what it reads/writes (must exist in jb.schema())
  icon: 'document',               // optional; one of the names in the 400 message, default = the section's
  order: 10,                      // optional, 0-9999, lower first inside its section
  tab: true,                      // optional, wanted on the phone bottom bar (max 5 tabs)
  verb: 'New quote',              // optional quick-action button in the top bar
  verb_href: 'quote-tool.html#new',
  shell: 'office',                // office (default) | field (crew phone pages) | off (no menu on this page)
  legacy_nav: '#old-nav'          // optional: the page's own old menu, hidden while the shell is on
}, { source: { channel: 'voice', ref: 'owner asked for a quote tool' } });  // source: agents only
// -> 201 { id: 'quote-tool', version: 1, first_of_system: true|false, url: '/pages/quote-tool.html', ... }
```

* `first_of_system: true` means this is the business's **first** company tool. Tell the owner, in your own
  words: this is the first piece of their company system; it has its own menu now, and each new tool
  (quotes, jobs, costs) joins that menu and shares the same customer and job list.
* Change it: `jb.pages.update(id, { label: 'Estimates' }, page.version)` (409 on a stale version).
* Remove it from the menu: `jb.pages.archive(id)` (the page file is untouched; `unarchive` brings it back).
* Already registered: 409 `page_registered` with `current`. Missing page file: 422 `page_not_found`.
* List: `jb.pages.list()`. What the menu will draw: `jb.shell(pageId)`.

**Menu sections are fixed** so every business's menu reads the same way:
Home · Customers · Sales · Jobs · Money · Stock · Team · Files · Reports. Only sections with a page show.

**Variants.** `office`: left rail grouped by section and a top bar (section, page title, quick action) on
desktop; top bar plus a bottom tab bar (up to 5) and a "More" drawer on phones. `field`: a slim top bar
(back, title, menu) and the whole screen for the task, for crews with gloves on.

**Look.** The menu uses the business's canvas style and the colours in the `company` record
(`brand.colors.primary`, `secondary`, `background`, `surface`, `text`; `brand.fonts.body`, `display`;
`brand.logo` as a `/uploads/...` path). Your page CSS always wins over the platform base.
The page keeps its own padding: the shell only adds room for itself (top, left rail, bottom bar).

**Do not** draw your own copy of the menu, and do not paste nav code into pages. A page that includes
`/jb/v1/shell.js` itself is left alone by the server (no double menu).

## 5. Raw HTTP (agents, scripts)

Base: `https://<business domain>/api/biz/v1` (inside the platform network the OpenVoiceUI service URL works too).

| Method + path | Body / query |
|---|---|
| `GET /health` | engine, api, schema, mode, counts, `registered_pages` |
| `GET /schema`, `GET /schema/<collection>` | |
| `GET /<collection>` | `where=<json>&sort=-field&limit=&cursor=&include=a,b&archived=1&flagged=1` |
| `GET /<collection>/aggregate` | `where=<json>&sum=a,b&group_by=field&flagged=1&archived=1` -> `{count, sum, groups}` |
| `POST /<collection>/<id>/confirm` | `{fields: [flagged names], note}` (owner only) |
| `POST /<collection>` | `{data, source}` |
| `GET /<collection>/<id>`, `GET /<collection>/<id>/timeline` | |
| `PATCH /<collection>/<id>` | header `If-Match: <version>`; `{data, clear:[field], source}` |
| `POST /<collection>/<id>/archive` / `unarchive` | `{source}` |
| `POST /counters/<name>/next` | `{prefix, pad}` |
| `GET /events?since=<id>` | change feed |
| `GET /registry/pages` | `?archived=1` |
| `POST /registry/pages` | the fields in section 4, plus `source` for agents |
| `GET /registry/pages/<id>` | |
| `PATCH /registry/pages/<id>` | header `If-Match: <version>` |
| `POST /registry/pages/<id>/archive` / `unarchive` | |
| `GET /registry/shell?page=<id>` | the menu model |
| `GET /registry/resolve?collection=&id=` (or `&job_number=`) | `{url}`: the deep link that opens the record |

```bash
curl -s -H "X-Agent-Key: $KEY" https://<business>/api/biz/v1/health
curl -s -H "X-Agent-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"data":{"name":"Sample Customer"},"source":{"channel":"sms","ref":"msg-123"}}' \
  https://<business>/api/biz/v1/contact
```

Never print or paste a key into a page, a chat or a file another business can read.

## 6. Dev sandboxes (dev server only)

A dev server can host **sandboxes**: separate databases for testing before a business's own server has
the backend. A sandbox key is used exactly like an agent key (`X-Agent-Key`) and reaches only
`/api/biz/` on that server, only its own sandbox database. Extra calls for sandboxes:

| Method + path | |
|---|---|
| `PUT /dev/pages/<file>` | `{html, source}` publishes a page into the sandbox (`/pages/sandbox/<name>/<file>`) |
| `GET /dev/pages` | the sandbox's page files and whether each is registered |
| `GET /dev/pages/<file>` | the file plus the menu tags the server injects when it is served |

Pages in a sandbox use the same `jb.js` and read the sandbox's own data automatically. On a business's
own server these calls do not exist (404), so nothing written for a sandbox needs changing later
except the base URL and key.

## Packs and the private file store (engine 1.2)

A **pack** is a set of collections that ships with the engine (`default-schemas/packs/<name>/`) and a
business turns on. It is never turned off; its collections and the fields it adds to core collections
are named `<prefix>_...`.

```js
await jb.packs.list();                       // {available: [...], enabled: [...]}
await jb.packs.enable('risk-transfer');      // a person, or an agent with a source
const book = await jb.pack('crt').get('book');            // GET  /api/biz/v1/crt/book
await jb.pack('crt').post('confirm', {...});              // POST /api/biz/v1/crt/confirm
```

Some collections and fields are **staff-only** (`"staff_only": true` in `jb.schema()`): only a person's
session creates, edits, archives or unarchives them. An agent key gets `403 staff_only` /
`403 staff_only_field`.

**Files are never public.** Store them in the backend-private file store, not `/uploads`:

```js
const f = await jb.files.upload(fileInput.files[0], { source });  // {id, url: 'biz-file:<sha256>', ...}
await jb.create('document', { title: 'COI', file_url: f.url });
const blobUrl = await jb.files.open(jb.files.idOf(doc.data.file_url));  // a person's session only
```

### Platform staff pages (engine 1.4, host rulings H4 + R1)

A pack whose verdict trusts what a *person* wrote (risk-transfer) ships its staff pages in the image and serves
them on the business's **own staff origin**, `BIZ_STAFF_ORIGIN` (e.g. `https://crt-staff-<tenant>.jam-bot.com`),
at `GET /api/biz/v1/crt/staff/<page>` (sandbox: `?sandbox=<name>`). The tenant origin never serves them (a
navigation there is redirected to the staff origin): it is where canvas pages, which the agent can write, run,
and OVU hands those pages the staff member's Clerk JWT.

* **Signing in** happens on the staff origin (`/api/biz/v1/crt/staff/signin`): Clerk mints a session token
  there whose `azp` is the staff origin, and `POST .../crt/staff/session` exchanges it for an httpOnly,
  Secure, `SameSite=Strict`, host-only `__Host-jb_staff` cookie (8 h). A JWT with any other `azp` (every
  token a canvas page can get) is `403 staff_origin_token_refused`. The staff origin accepts no bearer token,
  no `__session` cookie and no agent key, and serves nothing but the staff pages, their JSON API and
  `/jb/v1/jb.js` (`404 not_on_staff_origin`). It grants no CORS. An expired session sends a page to sign-in.
* **Every write** there also carries the page's per-render token: `jb.js` sends it (`X-JB-Staff-Surface`),
  drops it from `window` and removes its boot script node at load. No token: `403 staff_surface_required`;
  a token from another user, another sandbox, another site (`Sec-Fetch-Site`, `Origin`) or a tampered or
  expired one: `403 staff_surface_invalid`.
* Where the pack is on, `crt_*` records and `/crt/...` actions are written **only** from the staff origin
  (`403 staff_surface_required` anywhere else). `contact`, `document` and `company` stay writable from any
  page; the backend stamps each write with whether it came from the staff surface, and the pack's verdict
  counts a person's write only when it did (otherwise the field reads "Can't tell", like an agent's).
* The staff page is minted only for `Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document`, carries
  `frame-ancestors 'none'`, `Cross-Origin-Opener-Policy: same-origin` and a nonce-only `script-src`.
* A platform page name is reserved: the sandbox `PUT /dev/pages/<file>` and `POST /api/canvas/pages` refuse
  it (`409 platform_page_reserved`), and `/pages/<that name>` is never served. The agent may keep its own read
  view under another name. `jb.staffBase` is the staff pages' base URL on a platform page and `null`
  elsewhere: link staff pages with it.

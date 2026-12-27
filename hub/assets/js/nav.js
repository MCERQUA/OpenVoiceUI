/* ==========================================================================
   nav.js — THE SINGLE SOURCE OF TRUTH FOR THE MENU.
   The rail, the mobile drawer, the bottom tab bar, the router's valid-route
   table and every breadcrumb all read from this one array. Adding a page here
   makes it appear everywhere, correctly, with no other edit.

   This exists because the Stitch reference had SIX different sidebars where
   10 labels resolved to 7 destinations. That cannot happen by construction here.

   Shape:
     id      route segment  (#/id or #/id/pageId)
     label   what the client sees — plain language, never jargon
     icon    Material Symbols ligature
     badge   optional key into the badge feed (api.badges()) for a count
     pages   [{id,label,view}] — first entry is the section's Overview
     tab     true => also appears in the mobile bottom bar (max 5)
   ========================================================================== */

export const NAV_GROUPS = [
  { id: 'overview', label: 'Overview' },
  { id: 'growth',   label: 'Growth & Brand' },
  { id: 'ops',      label: 'Operations & Money' },
  { id: 'tools',    label: 'Tools & Support' }
];

export const NAV = [
  {
    id: 'home', label: 'Home', icon: 'space_dashboard', tab: true, group: 'overview',
    pages: [{ id: '', label: 'Home', view: 'home' }]
  },
  {
    id: 'plan', label: 'Your Plan', icon: 'route', badge: 'yourTurn', tab: true, group: 'overview',
    pages: [
      { id: '',         label: 'Overview',    view: 'plan.overview' },
      { id: 'your-turn',label: 'Your Turn',   view: 'plan.yourTurn' },
      { id: 'modules',  label: 'The 12 steps',view: 'plan.modules' },
      { id: 'wins',     label: 'Wins',        view: 'plan.wins' },
      { id: 'spam',     label: 'Spam checklist', view: 'plan.spam' },
      { id: 'spam-folder', label: 'Spam folder', view: 'plan.spamFolder' }
    ]
  },
  {
    id: 'found', label: 'Get Found', icon: 'travel_explore', group: 'growth',
    pages: [
      { id: '',          label: 'Overview',            view: 'found.overview' },
      { id: 'rankings',  label: 'Rankings',            view: 'found.rankings' },
      { id: 'local',     label: 'Google Business',     view: 'found.local' },
      { id: 'ai',        label: 'AI visibility',       view: 'found.ai' },
      { id: 'backlinks', label: 'Links to your site',  view: 'found.backlinks' },
      { id: 'reports',   label: 'Reports',             view: 'found.reports' }
    ]
  },
  {
    id: 'customers', label: 'Customers', icon: 'groups', badge: 'newLeads', tab: true, group: 'ops',
    pages: [
      { id: '',         label: 'Overview',        view: 'customers.overview' },
      { id: 'leads',    label: 'Leads',           view: 'customers.leads' },
      { id: 'contacts', label: 'Contacts',        view: 'customers.contacts' },
      { id: 'pipeline', label: 'Job stages',      view: 'customers.pipeline' },
      { id: 'jobs',     label: 'Jobs & quotes',   view: 'customers.jobs' }
    ]
  },
  {
    id: 'quotes', label: 'Quotes & estimates', icon: 'request_quote', group: 'ops',
    pages: [
      { id: '', label: 'Quotes & estimates', view: 'quotes.index' }
    ]
  },
  {
    id: 'takeoffs', label: 'Takeoffs', icon: 'architecture', group: 'ops',
    pages: [
      { id: '',    label: 'Overview',    view: 'takeoffs.list' },
      { id: 'new', label: 'New takeoff', view: 'takeoffs.new' }
    ]
  },
  {
    id: 'content', label: 'Content', icon: 'auto_awesome', tab: true, group: 'growth',
    pages: [
      { id: '',          label: 'Feed',       view: 'content.feed' },
      { id: 'overview',  label: 'Overview',   view: 'content.overview' },
      { id: 'calendar',  label: 'Publishing dates', view: 'content.calendar' },
      { id: 'approvals', label: 'Approvals',        view: 'content.approvals', moved: true },
      { id: 'social',    label: 'Social',           view: 'content.social', moved: true },
      { id: 'articles',  label: 'Articles',   view: 'content.articles' },
      { id: 'media',     label: 'Media',      view: 'content.media' }
    ]
  },
  {
    id: 'social', label: 'Social Media', icon: 'share', badge: 'approvals', group: 'growth',
    pages: [
      { id: '',          label: 'Overview',         view: 'social.overview' },
      { id: 'accounts',  label: 'Accounts',         view: 'social.accounts' },
      { id: 'calendar',  label: 'Post queue',       view: 'social.calendar' },
      { id: 'approvals', label: 'Approvals',        view: 'social.approvals' },
      { id: 'repeating', label: 'Repeating',        view: 'social.repeating' }
    ]
  },
  {
    id: 'ads', label: 'Advertising', icon: 'campaign', group: 'growth',
    pages: [
      { id: '',           label: 'Overview',      view: 'ads.overview' },
      { id: 'results',    label: 'Leads & spend', view: 'ads.results' },
      { id: 'terms',      label: 'Search terms',  view: 'ads.terms' },
      { id: 'funnel',     label: 'Funnel & share', view: 'ads.funnel' },
      { id: 'whenwhere',  label: 'When & where',  view: 'ads.whenwhere' },
      { id: 'keywords',   label: 'Keywords',      view: 'ads.keywords' },
      { id: 'bids',       label: 'Bid ladder',    view: 'ads.bids' },
      { id: 'adquality',  label: 'Ads & quality', view: 'ads.adquality' },
      { id: 'tracking',   label: 'Tracking',      view: 'ads.tracking' },
      { id: 'requests',   label: 'Requests',      view: 'ads.requests' },
      { id: 'updates',    label: 'Updates',       view: 'ads.updates' },
      { id: 'tests',      label: 'Ideas we try',    view: 'ads.tests' },
      { id: 'golive',     label: 'Go live',       view: 'ads.golive' },
      { id: 'facebook',   label: 'Facebook',      view: 'ads.facebook' },
      { id: 'instagram',  label: 'Instagram',  view: 'ads.instagram' }
    ]
  },
  {
    id: 'finances', label: 'Finances', icon: 'account_balance', group: 'ops',
    pages: [
      { id: '',          label: 'Overview',          view: 'finances.overview' },
      { id: 'pnl',       label: 'Profit by month',   view: 'finances.pnl' },
      { id: 'invoices',  label: 'Invoices',          view: 'finances.invoices', moved: true },
      { id: 'expenses',  label: 'Expenses',          view: 'finances.expenses' },
      { id: 'vendors',   label: 'Vendors',           view: 'finances.vendors' },
      { id: 'tax',       label: 'Tax & compliance',  view: 'finances.tax' }
    ]
  },
  {
    id: 'payments', label: 'Payments', icon: 'credit_card', group: 'ops',
    pages: [
      { id: '',         label: 'Getting paid',  view: 'payments.overview' },
      { id: 'invoices', label: 'Invoices',      view: 'payments.invoices' },
      { id: 'links',    label: 'Payment links', view: 'payments.links' },
      { id: 'payouts',  label: 'Payouts',       view: 'payments.payouts' }
    ]
  },
  {
    id: 'inventory', label: 'Inventory', icon: 'inventory_2', group: 'ops',
    pages: [
      { id: '',         label: 'Overview',      view: 'inventory.overview' },
      { id: 'products', label: 'Products',      view: 'inventory.products' },
      { id: 'stock',    label: 'Stock alerts',  view: 'inventory.stock' }
    ]
  },
  {
    id: 'schedule', label: 'Calendar', icon: 'calendar_month', group: 'ops',
    pages: [
      { id: '',             label: 'Jobs and visits', view: 'schedule.overview' },
      { id: 'appointments', label: 'Online booking', view: 'schedule.appointments' }
    ]
  },
  {
    id: 'team', label: 'Team', icon: 'diversity_3', group: 'ops',
    pages: [
      { id: '',      label: 'Your team',    view: 'team.overview' },
      { id: 'chat',  label: 'Chat',         view: 'team.chat' },
      { id: 'files', label: 'Shared files', view: 'team.files' }
    ]
  },
  {
    id: 'website', label: 'Website', icon: 'language', group: 'growth',
    pages: [
      { id: '',        label: 'Overview',      view: 'website.overview' },
      { id: 'pages',   label: 'Pages',         view: 'website.pages' },
      { id: 'blog',    label: 'Blog',          view: 'website.blog' },
      { id: 'map',     label: 'Topic map',     view: 'website.map' },
      { id: 'forms',   label: 'Forms',         view: 'website.forms' }
    ]
  },
  {
    id: 'brand', label: 'Brand', icon: 'palette', group: 'growth',
    pages: [
      { id: '',       label: 'Overview',        view: 'brand.overview' },
      { id: 'logos',  label: 'Logos and files',  view: 'brand.logos' },
      { id: 'colors', label: 'Colors and lettering',  view: 'brand.colors' },
      { id: 'voice',  label: 'Voice',           view: 'brand.voice' },
      { id: 'photos', label: 'Photography',     view: 'brand.photos' },
      { id: 'vision', label: 'Story & direction', view: 'brand.vision' }
    ]
  },
  {
    id: 'ask', label: 'Ask', icon: 'forum', group: 'tools',
    pages: [
      { id: '',         label: 'Ask your agent', view: 'ask.chat' },
      { id: 'requests', label: 'Requests',       view: 'ask.requests' },
      { id: 'history',  label: 'History',        view: 'ask.history' }
    ]
  },
  {
    id: 'support', label: 'Support', icon: 'support_agent', group: 'tools',
    pages: [
      { id: '',         label: 'Overview', view: 'support.overview' },
      { id: 'tickets',  label: 'Tickets',  view: 'support.tickets' }
    ]
  },
  {
    id: 'tools', label: 'Your Tools', icon: 'apps', group: 'tools',
    pages: [
      { id: '',        label: 'Featured tools', view: 'tools.index' },
      { id: 'starred', label: 'Starred',        view: 'tools.starred' },
      { id: 'all',     label: 'All pages',      view: 'tools.all' }
    ]
  },
  {
    id: 'account', label: 'Account', icon: 'settings', group: 'tools',
    pages: [
      { id: '',          label: 'Your business',    view: 'account.company' },
      { id: 'company',   label: 'Your business',    view: 'account.company', moved: true },
      { id: 'platforms', label: 'Connected apps',   view: 'account.platforms' },
      { id: 'autonomy',  label: 'How much we do',   view: 'account.autonomy' },
      { id: 'team',      label: 'Staff logins',     view: 'account.team' },
      { id: 'schedule',  label: 'Staff scheduling', view: 'account.schedule' },
      { id: 'locations', label: 'Locations',        view: 'account.locations' },
      { id: 'billing',   label: 'Billing',          view: 'account.billing' },
      { id: 'help',      label: 'Help',             view: 'account.help' }
    ]
  }
];

/** Every valid route, flattened. The router validates against this. */
export function routes() {
  const out = [];
  for (const s of NAV) {
    for (const p of s.pages) {
      out.push({
        path: p.id ? `${s.id}/${p.id}` : s.id,
        section: s, page: p, view: p.view
      });
    }
  }
  return out;
}

/* In-memory lookup for deep-linked tool pages (#/tools/<slug>) so the sidebar stays fixed at 3 items
   and never dumps hundreds of canvas pages into the left rail. Zero browser storage. */
const toolLookup = new Map();

/* One thing, one place. A page marked `moved` is not in the menu; its address opens where the thing lives now. */
export const FORWARD = {
  'account/company': 'account',              // one "Your business" page
  'finances/invoices': 'payments/invoices',  // invoices are where you get paid
  'content/approvals': 'social/approvals',   // the same approval list was in two places
  'content/social': 'social'                 // social posts live under Social Media
};

export function resolve(path) {
  const asked = String(path || '').replace(/^#?\/?/, '').split('?')[0].replace(/\/$/, '');
  const clean = FORWARD[asked] || asked;
  const all = routes();
  const exact = all.find(r => r.path === clean);
  if (exact) return exact;
  if (clean.startsWith('takeoffs/')) {
    const parts = clean.split('/').filter(Boolean);
    const sec = NAV.find(s => s.id === 'takeoffs');
    const TAKEOFF_TABS = new Set(['measurements', 'plans', 'questions', 'revisions', 'export']);
    if (sec && parts.length >= 2 && parts[1] !== 'new' && !TAKEOFF_TABS.has(parts[1])) {
      let jobId = parts[1];
      try { jobId = decodeURIComponent(parts[1]); } catch (_) { /* keep raw */ }
      const tab = parts[2] && TAKEOFF_TABS.has(parts[2]) ? parts[2] : 'measurements';
      const tabPage = sec.pages.find(p => p.id === tab);
      return {
        path: parts.length >= 3 && TAKEOFF_TABS.has(parts[2]) ? `takeoffs/${parts[1]}/${tab}` : `takeoffs/${parts[1]}`,
        section: sec,
        page: { id: parts[1], label: tabPage ? `${jobId} · ${tabPage.label}` : jobId, view: 'takeoffs.list', jobId, tab },
        view: 'takeoffs.list',
        params: { jobId, tab }
      };
    }
  }
  if (clean.startsWith('tools/')) {
    const rawSlug = clean.slice('tools/'.length);
    let slug = rawSlug;
    try { slug = decodeURIComponent(rawSlug); } catch (_) { /* keep raw */ }
    const toolsSec = NAV.find(s => s.id === 'tools');
    if (toolsSec && slug && !slug.includes('/')) {
      const matched = toolLookup.get(slug) || toolLookup.get(rawSlug) || null;
      const label = (matched && (matched.display_name || matched.label)) || slug;
      return {
        path: `tools/${slug}`,
        section: toolsSec,
        page: { id: slug, label, view: 'tools.page', toolSlug: slug, tool: matched },
        view: 'tools.page'
      };
    }
  }
  if (clean.startsWith('quotes/')) {
    const rawId = clean.slice('quotes/'.length);
    if (rawId && !rawId.includes('/')) {
      const sec = NAV.find(s => s.id === 'quotes');
      if (sec) {
        let quoteId = rawId;
        try { quoteId = decodeURIComponent(rawId); } catch (_) { /* keep raw */ }
        return {
          path: clean,
          section: sec,
          page: { id: rawId, label: 'Quote detail', view: 'quotes.detail', quoteId },
          view: 'quotes.detail',
          params: { id: quoteId }
        };
      }
    }
  }
  /* Hub extension sections (registered at boot from /hub/ext/manifest.json): <route>/<rest...> opens the
     extension's view with the extra segments handed over as params.rest (extension-owned deep links). */
  if (clean.includes('/')) {
    const head = clean.split('/')[0];
    const extSec = NAV.find(s => s.ext && s.id === head);
    if (extSec) {
      const rest = clean.split('/').slice(1).filter(Boolean).map(seg => {
        try { return decodeURIComponent(seg); } catch (_) { return seg; }
      });
      const page = extSec.pages[0];
      return {
        path: clean, section: extSec,
        page: { id: rest.join('/'), label: page.label, view: page.view },
        view: page.view,
        params: { rest }
      };
    }
  }
  return all.find(r => r.path === clean.split('/')[0])
      || all[0];
}

export const TABS = NAV.filter(s => s.tab).slice(0, 4);

/* "Your Tools": register the business's tool metadata in memory for breadcrumbs and deep-links (#/tools/<slug>).
   NEVER mutates NAV[tools].pages — the sidebar entry stays fixed at 3 items regardless of catalog size. */
export function setTools(pages) {
  toolLookup.clear();
  if (!Array.isArray(pages)) return;
  for (const p of pages) {
    if (!p || typeof p !== 'object') continue;
    const key = String(p.slug || p.id || '').trim();
    if (key) toolLookup.set(key, p);
    if (p.id && String(p.id) !== key) toolLookup.set(String(p.id), p);
  }
}

export function getRegisteredTool(slug) {
  const key = String(slug || '').trim();
  return key ? (toolLookup.get(key) || null) : null;
}

/* Server-driven visibility for Brand > Story & direction (brand.vision):
   hidden when /api/biz/v1/brand/vision answers 403 brand_vision_not_enabled or 200 enabled:false;
   kept visible when enabled (200) or not-yet-exported (404 brand_vision_not_ready) so the page
   can show its own honest "Nothing exported yet" state. Never keys on tenant names. */
export function setBrandVisionVisible(visible) {
  const brandSec = NAV.find(s => s.id === 'brand');
  if (!brandSec || !Array.isArray(brandSec.pages)) return;
  const page = brandSec.pages.find(p => p.id === 'vision' || p.view === 'brand.vision');
  if (page) page.hidden = !visible;
}

/* ---- Hub extension registry (nav side) ----
   Adds one rail section per accepted extension view. `views` are manifest rows already validated by ext.js
   ({id, extension, label, icon, route, section, order, admin_only}). Built-in sections always win a route
   collision, so an extension can never shadow or replace a core page; admin_only rows are dropped unless
   `admin` is true (fail-closed). Returns {added:[view], skipped:[{id, reason}]}. Idempotent per route. */
export function registerExtSections(views, { admin = false } = {}) {
  const added = [], skipped = [];
  const taken = new Set(NAV.map(s => s.id));
  const accepted = [];
  for (const v of Array.isArray(views) ? views : []) {
    if (!v || typeof v !== 'object') continue;
    if (v.admin_only && !admin) { skipped.push({ id: v.id, reason: 'admin_only' }); continue; }
    if (taken.has(v.route)) { skipped.push({ id: v.id, reason: 'route_taken' }); continue; }
    taken.add(v.route);
    accepted.push(v);
  }
  accepted.sort((a, b) => (a.order - b.order) || String(a.id).localeCompare(String(b.id)));
  for (const v of accepted) {
    const group = NAV_GROUPS.some(g => g.id === v.section) ? v.section : 'tools';
    // Keep ext sections after the built-ins of the same group, ordered by `order`.
    NAV.push({
      id: v.route, label: v.label, icon: v.icon || 'extension', group, ext: true, extension: v.extension,
      pages: [{ id: '', label: v.label, view: `ext.${v.id}` }]
    });
    added.push(v);
  }
  return { added, skipped };
}

/* ---------- what stands in front ----------
   A page with nothing behind it for THIS business moves to one closed group at the end of the menu and comes back
   by itself when there is something. Decided only from the company summary the menu already reads. A page is moved
   only when every count it rests on is a known zero: unknown, unreadable or an older server leaves it in place. */
/* A page moves only on a zero that is known now: an unread or out-of-date part is unknown, and it stays. */
const num = (S, name, key) => {
  const sec = S[name];
  const v = sec && !sec.stale && (sec.state === 'live' || sec.state === 'empty') ? sec.counts?.[key] : null;
  return Number.isInteger(v) && v >= 0 ? v : null;
};
const nothing = (...v) => v.every(x => x === 0);
const suppliers = S => num(S, 'customers', 'suppliers') ?? (num(S, 'customers', 'customers') === null ? null : 0);
/* "empty" for advertising is the server's "no account connected": no rows and never a run. Work that could not be
   counted, or ads already set up for this business, keeps the page where it is. */
const noAds = S => S.ads?.state === 'empty' && !S.ads.stale && !S.ads.work?.unknown && !S.ads.work?.settings
  && !['owner_requests', 'updates_open', 'go_live_steps', 'tests'].some(k => S.ads.work?.[k] > 0);
const noSite = S => nothing(num(S, 'site', 'sites'), num(S, 'site', 'domains'));
const stockless = S => nothing(num(S, 'inventory', 'products'), num(S, 'inventory', 'stock_moves'));

/* path -> [name, what it does, how to start, nothing-behind-it test] */
const LATER = {
  'customers/contacts': ['Contacts', 'Your customer list.', 'Starts with your first customer.',
    S => nothing(num(S, 'customers', 'customers'), suppliers(S))],
  'customers/pipeline': ['Job stages', 'Each job from first call to paid.', 'Starts with your first job.',
    S => nothing(num(S, 'jobs', 'jobs'))],
  'customers/jobs': ['Jobs', 'Your jobs and their prices.', 'To start: ask your agent to add a job.',
    S => nothing(num(S, 'jobs', 'jobs'), num(S, 'money', 'estimates'))],
  'quotes': ['Quotes', 'Prices you send to customers.', 'To start: ask your agent to write one.',
    S => nothing(num(S, 'money', 'estimates'))],
  'finances': ['Money in and out', 'What you earned and spent.', 'Starts with your first payment or expense.',
    S => nothing(num(S, 'money', 'payments'), num(S, 'money', 'invoices'), num(S, 'money', 'cost_entries'))],
  'finances/pnl': ['Profit by month', 'What was left after costs.', 'Starts with your first payment or expense.',
    S => nothing(num(S, 'money', 'payments'), num(S, 'money', 'cost_entries'))],
  'finances/expenses': ['Expenses', 'What you spent.', 'To start: ask your agent to record a receipt.',
    S => nothing(num(S, 'money', 'cost_entries'))],
  'finances/vendors': ['Suppliers', 'Who you buy from.', 'To start: ask your agent to add one.',
    S => nothing(suppliers(S))],
  'finances/tax': ['Tax dates', 'What is due and when.', 'To start: ask your agent to add your tax dates.',
    S => nothing(num(S, 'money', 'tax_filings'), num(S, 'money', 'invoices'), num(S, 'money', 'cost_entries'))],
  'payments': ['Getting paid', 'What came in and what is still owed.', 'Starts with your first invoice.',
    S => nothing(num(S, 'money', 'invoices'), num(S, 'money', 'payments'))],
  'payments/invoices': ['Invoices', 'The bills you send.', 'To start: ask your agent to make one.',
    S => nothing(num(S, 'money', 'invoices'))],
  'inventory': ['Materials and stock', 'What you keep on hand.', 'To start: ask your agent to add your materials.', stockless],
  'inventory/products': ['Materials', 'Your products and materials.', 'To start: ask your agent to add them.', stockless],
  'inventory/stock': ['Low stock', 'Warns you before you run out.', 'Starts once materials are added.', stockless],
  'schedule': ['Calendar', 'Jobs and visits by day.', 'Starts with your first booked job.',
    S => nothing(num(S, 'jobs', 'jobs'), num(S, 'jobs', 'events'))],
  'team': ['Your team', 'Who works for you.', 'To start: ask your agent to add your crew.',
    S => nothing(num(S, 'team', 'people'))],
  'team/chat': ['Team chat', 'Messages from your crew.', 'Starts with the first message.',
    S => nothing(num(S, 'team', 'messages'))],
  'account/schedule': ['Staff hours', 'Who worked when.', 'To start: ask your agent to record hours.',
    S => nothing(num(S, 'team', 'time_entries'))]
};
/* Whole sections that rest on one thing. [name, what it does, how to start, test, pages] */
const LATER_SECTION = {
  social: ['Social posts', 'Posts for your pages. Nothing goes out without your OK.', 'To start: ask your agent.',
    // no posts is not nothing: accounts may be connected, and today's summary does not say
    S => nothing(num(S, 'social', 'posts'), num(S, 'social', 'accounts'))],
  ads: ['Advertising', 'Google ads and the calls they bring.', 'To start: ask your agent about ads.', noAds],
  website: ['Website', 'Your pages and contact forms.', 'To start: ask your agent about a website.', noSite]
};
/* No system behind these yet: named in the group, never offered as a page to open. */
export const NOT_YET = {
  'payments/links': ['Payment links', 'A link a customer can pay from.'],
  'payments/payouts': ['Payouts', 'Money moved to your bank.'],
  'schedule/appointments': ['Online booking', 'Customers pick a time themselves.'],
  'ads/facebook': ['Facebook ads', 'Ads on Facebook.'],
  'ads/instagram': ['Instagram ads', 'Ads on Instagram.'],
  'account/billing': ['Your JamBot bill', 'What you pay for JamBot.']
};
const pathOf = (s, p) => (p.id ? `${s.id}/${p.id}` : s.id);

/** Set p.later on every page from the company summary (or null: only the not-yet pages move). */
export function arrange(summary) {
  const S = summary?.sections || null;
  for (const s of NAV) {
    const whole = S && LATER_SECTION[s.id] ? LATER_SECTION[s.id][3](S) : false;
    for (const p of s.pages) {
      const path = pathOf(s, p);
      p.later = Boolean(NOT_YET[path]) || whole || Boolean(S && LATER[path] && LATER[path][3](S));
    }
  }
}
arrange(null);

/** The pages of a section that stand in the menu. The page being looked at is always shown. */
export const frontPages = (s, activePath) => s.pages.filter(p => !p.hidden && !p.moved
  && (!p.later || pathOf(s, p) === activePath));

/** What waits in "More you can use": [{path, name, what, how}] then the not-yet ones ({name, what, soon:true}). */
export function moreItems() {
  const out = [];
  for (const s of NAV) {
    const whole = LATER_SECTION[s.id];
    if (whole && s.pages.every(p => p.later || p.moved)) {
      out.push({ path: s.id, name: whole[0], what: whole[1], how: whole[2] });
      continue;
    }
    for (const p of s.pages) {
      const path = pathOf(s, p), e = LATER[path];
      if (p.later && !p.hidden && e && !NOT_YET[path]) out.push({ path, name: e[0], what: e[1], how: e[2] });
    }
  }
  for (const [name, what] of Object.values(NOT_YET)) out.push({ name, what, soon: true });
  return out;
}

/** The closed group at the end of the menu. Its words are all fixed above: nothing from a server or a user. */
export function moreHtml(activePath, open) {
  const items = moreItems();
  if (!items.length) return '';
  const row = it => (it.soon
    ? `<div class="rail__later"><b>${it.name}</b><span>Not available yet. ${it.what}</span></div>`
    : `<a class="rail__later" href="#/${it.path}"${it.path === activePath ? ' aria-current="page"' : ''}><b>${it.name}</b><span>${it.what} ${it.how}</span></a>`);
  return `<details class="rail__more"${open ? ' open' : ''}><summary>More you can use</summary>${items.map(row).join('')}</details>`;
}

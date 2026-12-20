/* View registry. nav.js names a view; this maps the name to a renderer.
   A renderer is async ({api, section, page}) => HTML string. */

import home from './home.js';
import * as plan from './plan.js';
import * as found from './found.js';
import * as customers from './customers.js';
import * as content from './content.js';
import * as social from './social.js';
import * as website from './website.js';
import * as brand from './brand.js';
import * as brandVision from './brand-vision.js';
import * as ask from './ask.js';
import * as account from './account.js';
import * as ads from './ads.js';
import * as adsx from './ads-insights.js';
import * as finances from './finances.js';
import * as inventory from './inventory.js';
import * as schedule from './schedule.js';
import * as support from './support.js';
import * as team from './team.js';
import * as payments from './payments.js';
import * as quotes from './quotes.js';
import * as tools from './tools.js';
import * as takeoffs from './takeoffs.js';
import { spamPage } from './spam-caught.js';
import { spamFolderPage } from './spam-folder.js';

export const VIEWS = {
  'home': home,

  'plan.overview': plan.overview,
  'plan.yourTurn': plan.yourTurn,
  'plan.modules':  plan.modules,
  'plan.wins':     plan.wins,
  'plan.spam':     spamPage,
  'plan.spamFolder': spamFolderPage,

  'found.overview':  found.overview,
  'found.rankings':  found.rankings,
  'found.local':     found.local,
  'found.ai':        found.ai,
  'found.backlinks': found.backlinks,
  'found.reports':   found.reports,

  'customers.overview': customers.overview,
  'customers.leads':    customers.leads,
  'customers.contacts': customers.contacts,
  'customers.pipeline': customers.pipeline,
  'customers.jobs':     customers.jobs,

  'quotes.index':       quotes.index,
  'quotes.detail':      quotes.detail,

  'content.feed':      content.feed,
  'content.overview':  content.overview,
  'content.calendar':  content.calendar,
  'content.approvals': content.approvals,
  'content.social':    content.social,
  'content.articles':  content.articles,
  'content.media':     content.media,

  'social.overview':   social.overview,
  'social.accounts':   social.accounts,
  'social.calendar':   social.calendar,
  'social.approvals':  social.approvals,
  'social.repeating':  social.repeating,

  'website.overview': website.overview,
  'website.pages':    website.pages,
  'website.blog':     website.blog,
  'website.map':      website.map,
  'website.forms':    website.forms,

  'brand.overview': brand.overview,
  'brand.logos':    brand.logos,
  'brand.colors':   brand.colors,
  'brand.voice':    brand.voice,
  'brand.photos':   brand.photos,
  'brand.vision':   brandVision.vision,

  'tools.index':   tools.index,
  'tools.starred': tools.starred,
  'tools.all':     tools.all,
  'tools.page':    tools.page,

  'ask.chat':     ask.chat,
  'ask.requests': ask.requests,
  'ask.history':  ask.history,

  'account.business':  account.business,
  'account.company':   account.company,
  'account.platforms': account.platforms,
  'account.autonomy':  account.autonomy,
  'account.team':      account.team,
  'account.schedule':  account.schedule,
  'account.locations': account.locations,
  'account.billing':   account.billing,
  'account.help':      account.help,

  'ads.overview':  ads.overview,
  'ads.results':   ads.results,
  'ads.terms':     ads.terms,
  'ads.funnel':    adsx.funnel,
  'ads.whenwhere': adsx.whenWhere,
  'ads.bids':      adsx.bids,
  'ads.adquality': adsx.adQuality,
  'ads.keywords':  adsx.keywords,
  'ads.tracking':  adsx.tracking,
  'ads.requests':  ads.requests,
  'ads.updates':   ads.updates,
  'ads.tests':     ads.tests,
  'ads.golive':    ads.golive,
  'ads.facebook':  ads.facebook,
  'ads.instagram': ads.instagram,

  'finances.overview': finances.overview,
  'finances.pnl':      finances.pnl,
  'finances.invoices': finances.invoices,
  'finances.expenses': finances.expenses,
  'finances.vendors':  finances.vendors,
  'finances.tax':      finances.tax,

  'inventory.overview': inventory.overview,
  'inventory.products': inventory.products,
  'inventory.stock':    inventory.stock,

  'schedule.overview':     schedule.overview,
  'schedule.appointments': schedule.appointments,

  'support.overview': support.overview,
  'support.tickets':  support.tickets,

  'team.overview': team.overview,
  'team.chat':     team.chat,
  'team.files':    team.files,

  'payments.overview': payments.overview,
  'payments.invoices': payments.invoices,
  'payments.links':    payments.links,
  'payments.payouts':  payments.payouts,

  'takeoffs.list':         takeoffs.list,
  'takeoffs.measurements': takeoffs.sectionMeasurements,
  'takeoffs.plans':        takeoffs.sectionPlans,
  'takeoffs.questions':    takeoffs.sectionQuestions,
  'takeoffs.revisions':    takeoffs.sectionRevisions,
  'takeoffs.export':       takeoffs.sectionExport,
  'takeoffs.new':          takeoffs.newTakeoff
};

/* LIVE MODE (a tenant's own /hub/): Customers, Payments and Team swap to the live-sections
   renderers, which read /api/biz/v1 and never show fixture data. Same routes, same menu. */
import { isLive } from '../api.js';
import * as live from './live-sections.js';
if (isLive) {
  for (const [section, impl] of Object.entries({ customers: live.customers, payments: live.payments, team: live.team, account: live.account, ask: live.ask, inventory: live.inventory })) {
    for (const [page, fn] of Object.entries(impl)) {
      const key = `${section}.${page}`;
      if (key in VIEWS) VIEWS[key] = fn;
    }
  }
}

/* ---- Hub extension registry (view side) ----
   Each accepted manifest view becomes VIEWS['ext.<id>']: a lazy renderer that loads the extension's module the
   first time its route opens (module_url, plus optional css_url) and then calls the module's render(ctx).
   `loader(view)` is supplied by ext.js (it validates URLs and does the dynamic import). Built-in view keys are
   never overwritten. Returns the keys registered. */
export function registerExtViews(views, loader) {
  const keys = [];
  for (const v of Array.isArray(views) ? views : []) {
    const key = `ext.${v.id}`;
    if (key in VIEWS) continue;
    VIEWS[key] = async ctx => {
      const render = await loader(v);
      return render(ctx);
    };
    keys.push(key);
  }
  return keys;
}

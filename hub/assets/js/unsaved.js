/* Nothing an owner typed is lost without being asked.
   A page has unsaved typing when a field on it differs from what it was drawn with, wherever the field is (in a
   form or not), or when a part of the page that keeps its own draft says so (registerDraft). While it does:
   a menu tap, a link, the back button and the search box ask once; closing the window asks the browser's question;
   coming back to the tab and a reload of data leave the page alone. The text stays in the page: no browser storage. */

export const LEAVE_QUESTION = 'Leave without saving? What you typed on this page will be lost.';

/* search boxes, filters and the site chooser change what is shown; there is nothing in them to save */
const NOT_TYPING = 'input[type="hidden"], input[type="search"], input[type="button"], input[type="submit"], [data-seo-domain-select], [data-no-unsaved]';

const drafts = new Map();   // fn -> the question that fits it
/** fn(root) -> true while the draft it keeps, shown inside root, differs from what is saved. question = what to ask when
    "what you typed will be lost" is not what would happen (plans that are still being sent). */
export function registerDraft(fn, question = LEAVE_QUESTION) { drafts.set(fn, question); return () => drafts.delete(fn); }

function changed(field) {
  if (field.type === 'file') return Boolean(field.files?.length);
  if (field.type === 'radio' || field.type === 'checkbox') return field.checked !== field.defaultChecked;
  if (field.tagName === 'SELECT') {
    const options = Array.from(field.options);
    if (field.multiple) return options.some(o => o.selected !== o.defaultSelected);
    return options.length > 0 && field.selectedIndex !== Math.max(0, options.findIndex(o => o.defaultSelected));
  }
  // a suggestion the page put in with one tap, left as it was, is not something the owner typed
  if (field.dataset?.suggested !== undefined && field.value === field.dataset.suggested) return false;
  return field.value !== field.defaultValue;
}

export function typedIn(root) {
  if (!root?.querySelectorAll) return false;
  for (const field of root.querySelectorAll('input, textarea, select')) {
    if (field.matches?.(NOT_TYPING)) continue;
    if (changed(field)) return true;
  }
  return false;
}

/** What to ask before this page is left; '' when leaving loses nothing. */
export function leaveQuestion(root) {
  const open = root ? [...drafts].filter(([fn]) => fn(root)).map(([, question]) => question) : [];
  return open.find(q => q !== LEAVE_QUESTION) || (open.length || typedIn(root) ? LEAVE_QUESTION : '');
}
export const hasUnsaved = root => leaveQuestion(root) !== '';

/** The one place that asks. go() draws the page the address now names; left() runs first when the owner chose to
    drop what was typed, to close anything that holds it outside the page (a pop-up). */
export function leaveGuard({ win, root, go, left = () => {}, ask = q => win.confirm(q) }) {
  let shown = win.location.hash;   // the address of the page on screen
  /* every address gets its place in the tab's history written on it, so that "no" can step back to where the
     owner was, instead of adding the page again after the one he turned down */
  const history = win.history;
  const place = () => (Number.isInteger(history.state?.hubAt) ? history.state.hubAt : null);
  const stamp = n => history.replaceState?.({ ...(history.state || {}), hubAt: n }, '');
  let at = place() ?? 0;
  if (place() === null) stamp(at);
  return {
    drawn() { shown = win.location.hash; if (place() === null) stamp(at); else at = place(); },
    ok() { const question = leaveQuestion(root); return !question || ask(question); },
    onHashChange() {
      const to = win.location.hash;
      let n = place();
      if (n === null) { n = at + 1; stamp(n); }   // never seen: a new step forward
      const question = leaveQuestion(root);
      if (question) {
        if (to === shown) { at = n; return; }   // a re-read of the same page: leave what is typed where it is
        if (!ask(question)) {
          if (n !== at && history.go) history.go(at - n);
          else history.replaceState?.({ ...(history.state || {}), hubAt: at }, '', shown || '#/home');
          return;
        }
        left();
      }
      at = n;
      go();
    },
    onBeforeUnload(e) {
      if (!hasUnsaved(root)) return;
      e.preventDefault();
      e.returnValue = '';
    }
  };
}

/** The mouse wheel over a focused number box changes the number without a word. Let it scroll the page instead. */
export function guardWheel(doc) {
  doc.addEventListener('wheel', e => {
    const t = e.target;
    if (t && t.tagName === 'INPUT' && t.type === 'number' && doc.activeElement === t) t.blur();
  }, { passive: true, capture: true });
}

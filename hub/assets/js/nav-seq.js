/* nav-seq.js — a navigation token. Every route() takes the next number; once a newer navigation has started, an
   older, slower one is STALE and must not touch the screen. Pure (no DOM, no storage) so it is tested on its own. */
export function makeNavGuard() {
  let seq = 0;
  return {
    /** Start a navigation. Returns { id, stale() } — stale() is true as soon as a newer navigation exists. */
    begin() { const id = ++seq; return { id, stale: () => id !== seq }; },
    current: () => seq
  };
}

/* What the first drawing waits for. On Home: nothing. The tools list, the brand page's switch and the saved menu state
   are filled into the menu when they come. Other pages (a tool, a takeoff's active job) need them first; each read has
   a time limit. */
export const beforeFirstDraw = (path, reads, menuState) => Promise.all(path === 'home' ? [] : [...reads, menuState]);

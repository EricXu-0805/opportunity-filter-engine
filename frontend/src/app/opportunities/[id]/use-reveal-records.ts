import { useEffect } from 'react';

const SETTLES_WITHIN_MS = 10_000;
const STUDENT_MOVES = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;

function showRecords() {
  const panel = document.getElementById('tracker-records');
  const scroller = panel?.parentElement;
  if (!panel || !scroller) return;
  if (!window.matchMedia('(min-width: 1024px)').matches) {
    panel.scrollIntoView({ block: 'start', behavior: 'instant' });
    return;
  }
  // The desktop card is sticky and scrolls inside itself: aligning the panel
  // with the window would drag the page along without moving the panel.
  scroller.scrollTop += panel.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
  scroller.scrollIntoView({ block: 'nearest', behavior: 'instant' });
}

/**
 * Bring the student's records into view for a `#tracker-records` link.
 *
 * The browser's own jump is too early: the panel opens after hydration, the
 * similar records above it on a phone stream in, and the panel is a new
 * element once the account is known. So it is placed again whenever the page
 * changes, until the student moves or the page has had time to settle.
 */
export function useRevealRecords() {
  useEffect(() => {
    let stop = () => {};
    const start = () => {
      stop();
      if (window.location.hash !== '#tracker-records') return;
      const observer = new MutationObserver(showRecords);
      const release = () => {
        observer.disconnect();
        clearTimeout(timer);
        for (const type of STUDENT_MOVES) window.removeEventListener(type, release, true);
      };
      const timer = setTimeout(release, SETTLES_WITHIN_MS);
      for (const type of STUDENT_MOVES) window.addEventListener(type, release, { capture: true, passive: true });
      stop = release;
      observer.observe(document.body, { childList: true, subtree: true });
      showRecords();
    };
    start();
    window.addEventListener('hashchange', start);
    return () => {
      window.removeEventListener('hashchange', start);
      stop();
    };
  }, []);
}

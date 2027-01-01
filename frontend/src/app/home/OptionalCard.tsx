'use client';

import { useEffect, useRef, type ReactNode } from 'react';
import { Check, ChevronDown, ListChecks, Share2 } from 'lucide-react';
import Card from '@/components/Card';
import type { TFunc } from './types';

const hashTarget = () => document.getElementById(window.location.hash.slice(1));

/** Opens every closed row around the element a link's hash names, then
 *  scrolls to it: inside a closed row the element has no place to scroll to. */
function revealHashTarget() {
  const target = hashTarget();
  let opened = false;
  for (let row = target?.closest('details'); row; row = row.parentElement?.closest('details')) {
    if (!row.open) {
      row.open = true;
      opened = true;
    }
  }
  if (opened) target?.scrollIntoView();
}

/**
 * Everything the form does not need to rank a list, one closed row each.
 * Native <details> keep their content mounted, so a row closes without losing
 * what is half typed inside it.
 */
export function OptionalCard({ ready, canShare, shareCopied, onShare, t, children }: {
  /** The profile has been read: what stands above this card has its height. */
  ready: boolean;
  canShare: boolean;
  shareCopied: boolean;
  onShare: () => void;
  t: TFunc;
  children: ReactNode;
}) {
  // Links into a row arrive three ways: with the page, from another link on it
  // (hashchange), and from the same link a second time, which changes no hash.
  const arrivedInRowRef = useRef(false);
  useEffect(() => {
    revealHashTarget();
    // Whether or not the row was still closed: browsers open it themselves.
    arrivedInRowRef.current = !!hashTarget()?.closest('details');
    const onClick = (event: MouseEvent) => {
      const link = event.target instanceof Element ? event.target.closest('a[href^="#"]') : null;
      if (link && link.getAttribute('href') === window.location.hash) revealHashTarget();
    };
    window.addEventListener('hashchange', revealHashTarget);
    document.addEventListener('click', onClick);
    return () => {
      window.removeEventListener('hashchange', revealHashTarget);
      document.removeEventListener('click', onClick);
    };
  }, []);

  // A link that came with the page can lose its scroll while the page is still
  // settling. It goes there once more when the form is ready, unless the
  // student has started to do something else. The target is looked up again:
  // the cards are replaced when the identity is settled.
  useEffect(() => {
    if (ready) {
      if (arrivedInRowRef.current) hashTarget()?.scrollIntoView();
      arrivedInRowRef.current = false;
      return;
    }
    const events = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
    const forget = () => { arrivedInRowRef.current = false; };
    for (const name of events) window.addEventListener(name, forget, { passive: true });
    return () => { for (const name of events) window.removeEventListener(name, forget); };
  }, [ready]);

  return (
    <Card padding="p-5 sm:p-8">
      <div className="flex items-center gap-3">
        <div className="w-10 h-10 shrink-0 rounded-xl bg-indigo-50 flex items-center justify-center">
          <ListChecks className="w-5 h-5 text-indigo-600" />
        </div>
        <div>
          <h2 className="text-xl font-bold text-gray-900">{t('home.optional.title')}</h2>
          <p className="text-sm text-gray-500">{t('home.optional.subtitle')}</p>
        </div>
      </div>
      {children}
      {canShare && (
        <div className="mt-4 border-t border-gray-100 pt-3">
          <button
            type="button"
            onClick={onShare}
            className="inline-flex min-h-11 items-center gap-2 text-[13px] font-medium text-indigo-600 hover:text-indigo-700"
          >
            {shareCopied
              ? <Check className="h-4 w-4 text-emerald-600" aria-hidden="true" />
              : <Share2 className="h-4 w-4" aria-hidden="true" />}
            {t(shareCopied ? 'home.actions.shareCopied' : 'home.actions.shareProfile')}
          </button>
        </div>
      )}
    </Card>
  );
}

export function OptionalGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-5">
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">{title}</h3>
      <div className="divide-y divide-gray-100">{children}</div>
    </section>
  );
}

export function OptionalRow({ id, title, effect, state, filled = false, children }: {
  id: string;
  title: string;
  /** What filling this in changes, in one sentence. */
  effect: string;
  /** What it holds now. */
  state: string;
  filled?: boolean;
  children: ReactNode;
}) {
  return (
    <details data-testid={`optional-${id}`} className="group/row">
      <summary className="min-h-11 cursor-pointer list-none rounded-lg py-2.5 [&::-webkit-details-marker]:hidden">
        <span className="flex items-center justify-between gap-3">
          <span className="text-sm font-medium text-gray-900">{title}</span>
          <span className="flex min-w-0 items-center gap-1.5 text-xs">
            <span data-testid={`optional-${id}-state`} className={`truncate ${filled ? 'font-medium text-gray-900' : 'text-gray-500'}`}>{state}</span>
            <ChevronDown aria-hidden="true" className="h-4 w-4 shrink-0 text-gray-400 transition-transform group-open/row:rotate-180" />
          </span>
        </span>
        <span className="mt-0.5 block text-xs text-gray-500">{effect}</span>
      </summary>
      {/* The card inside keeps its own markup; the row is already its box. */}
      <div className="pb-5 pt-2 [&_.rounded-3xl]:rounded-none [&_.rounded-3xl]:p-0 [&_.rounded-3xl]:shadow-none">
        {children}
      </div>
    </details>
  );
}

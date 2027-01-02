'use client';

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { TopicToggles } from '@/components/TopicToggles';
import { suggestInterests } from '@/lib/interest-suggestions';
import type { TFunc } from './types';

const BUTTON = 'inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 text-sm font-medium text-white hover:bg-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500 sm:min-h-9';

/**
 * Asks a student who gave no interests for some where it shows what they are
 * for: the list below is put in order again once they are saved. On a phone it
 * is one sentence and a button until it is opened, so that the first result is
 * on the first screen.
 */
export function TopicPicks({ major, college, text, onTextChange, busy, failed, conflict, disabled, onApply, locale, t }: {
  major?: string;
  college?: string;
  text: string;
  onTextChange: (next: string) => void;
  busy: boolean;
  /** The last attempt was not saved. */
  failed: boolean;
  /** It met interests given on another device. */
  conflict: boolean;
  /** Nothing can be saved right now. */
  disabled: boolean;
  onApply: (interests: string) => void;
  locale: string;
  t: TFunc;
}) {
  const [opened, setOpened] = useState(false);
  const fieldsRef = useRef<HTMLDivElement | null>(null);
  // The button that opened the fields is gone with the keyboard focus.
  useEffect(() => {
    if (opened) fieldsRef.current?.querySelector('button')?.focus({ preventScroll: true });
  }, [opened]);
  // Sending them took it from the button, and while the list was read again a
  // phone went back to the top of the page, where the message is off screen.
  const sendRef = useRef<HTMLButtonElement | null>(null);
  const messageRef = useRef<HTMLParagraphElement | null>(null);
  useEffect(() => {
    if (!failed) return;
    if (document.activeElement === document.body) sendRef.current?.focus({ preventScroll: true });
    messageRef.current?.scrollIntoView({ block: 'nearest' });
  }, [failed]);
  const open = opened || failed;
  return (
    <form
      data-testid="topic-picks"
      onSubmit={(event) => {
        event.preventDefault();
        if (text.trim() && !busy && !disabled) onApply(text.trim());
      }}
      className="mb-3 rounded-2xl bg-white px-4 py-3 shadow-[0_1px_4px_rgba(0,0,0,0.04)]"
    >
      {!failed && (
        <div className="flex items-center gap-3">
          <p className="min-w-0 flex-1 text-sm text-gray-700">
            <span className="font-medium text-gray-900">{t('results.picks.title')}</span>{' '}
            <span className={open ? '' : 'max-sm:hidden'}>{t('results.picks.hint')}</span>
          </p>
          {!open && (
            <button type="button" onClick={() => setOpened(true)} className={`${BUTTON} sm:hidden`}>
              {t('results.picks.open')}
            </button>
          )}
        </div>
      )}
      <div ref={fieldsRef} className={`mt-2 space-y-2 ${open ? '' : 'max-sm:hidden'}`}>
        <TopicToggles topics={suggestInterests(major, college)} text={text} onChange={onTextChange}
          label={t('home.form.interestSuggestLabel')} locale={locale} disabled={busy} />
        <div className="flex gap-2">
          <input
            type="text"
            value={text}
            onChange={(event) => onTextChange(event.target.value)}
            disabled={busy}
            aria-label={t('home.form.interestsLabel')}
            placeholder={t('results.picks.placeholder')}
            className="min-h-11 min-w-0 flex-1 rounded-xl border border-gray-200 px-3 text-sm text-gray-700 outline-none placeholder:text-gray-500 focus:border-indigo-300 focus:ring-2 focus:ring-indigo-500/20 sm:min-h-9"
          />
          <button ref={sendRef} type="submit" disabled={!text.trim() || busy || disabled} className={BUTTON}>
            {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            {t(busy ? 'results.picks.applying' : 'results.picks.apply')}
          </button>
        </div>
        {failed && (
          <p ref={messageRef} role="alert" className="scroll-mb-4 text-sm text-red-700">
            {t(conflict ? 'results.picks.conflict' : 'results.picks.failed')}
            {conflict && (
              <>
                {' '}
                <Link href="/#research_interests" className="inline-flex min-h-11 items-center underline underline-offset-2 sm:min-h-0">
                  {t('results.picks.review')}
                </Link>
              </>
            )}
          </p>
        )}
      </div>
    </form>
  );
}

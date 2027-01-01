'use client';

import { useState } from 'react';
import { Loader2 } from 'lucide-react';
import { TopicToggles } from '@/components/TopicToggles';
import { suggestInterests } from '@/lib/interest-suggestions';
import type { TFunc } from './types';

/** As many as fill two rows on a phone, so the first result stays near. */
const ON_A_PHONE = 5;

/**
 * Asks a student who gave no interests for some where it shows what they are
 * for: the list below is put in order again once they are saved.
 */
export function TopicPicks({ major, college, text, onTextChange, busy, failed, disabled, onApply, locale, t }: {
  major?: string;
  college?: string;
  text: string;
  onTextChange: (next: string) => void;
  busy: boolean;
  /** The last attempt was not saved. */
  failed: boolean;
  /** Nothing can be saved right now. */
  disabled: boolean;
  onApply: (interests: string) => void;
  locale: string;
  t: TFunc;
}) {
  const [all, setAll] = useState(false);
  const topics = suggestInterests(major, college);
  return (
    <form
      data-testid="topic-picks"
      onSubmit={(event) => {
        event.preventDefault();
        if (text.trim() && !busy && !disabled) onApply(text.trim());
      }}
      className="mb-3 rounded-2xl bg-white px-4 py-3 shadow-[0_1px_4px_rgba(0,0,0,0.04)]"
    >
      <p className="text-sm text-gray-700">
        <span className="font-medium text-gray-900">{t('results.picks.title')}</span>{' '}
        {t('results.picks.hint')}
      </p>
      <div className="mt-2">
        <TopicToggles topics={topics} text={text} onChange={onTextChange} label={t('home.form.interestSuggestLabel')}
          locale={locale} hiddenOnPhone={all ? undefined : ON_A_PHONE} disabled={busy}>
          {!all && topics.length > ON_A_PHONE && (
            <button type="button" onClick={() => setAll(true)}
              className="min-h-11 px-1 text-[13px] font-medium text-indigo-600 underline hover:text-indigo-700 sm:hidden">
              {t('results.picks.more')}
            </button>
          )}
        </TopicToggles>
      </div>
      <div className="mt-2 flex gap-2">
        <input
          type="text"
          value={text}
          onChange={(event) => onTextChange(event.target.value)}
          disabled={busy}
          aria-label={t('home.form.interestsLabel')}
          placeholder={t('results.picks.placeholder')}
          className="min-h-11 min-w-0 flex-1 rounded-xl border border-gray-200 px-3 text-sm text-gray-700 outline-none placeholder:text-gray-500 focus:border-indigo-300 focus:ring-2 focus:ring-indigo-500/20 sm:min-h-9"
        />
        <button
          type="submit"
          disabled={!text.trim() || busy || disabled}
          className="inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 text-sm font-medium text-white hover:bg-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500 sm:min-h-9"
        >
          {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
          {t(busy ? 'results.picks.applying' : 'results.picks.apply')}
        </button>
      </div>
      <p role="status" className={failed ? 'mt-2 text-[13px] text-red-700' : 'sr-only'}>
        {failed ? t('results.picks.failed') : ''}
      </p>
    </form>
  );
}

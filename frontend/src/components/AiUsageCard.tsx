'use client';

import { useId } from 'react';
import Link from 'next/link';
import { useT } from '@/i18n/client';
import type { AiAction } from '@/lib/ai-usage';
import { formatCents, formatMoment, formatResetDate, refreshAiUsage, useAiUsage } from '@/lib/use-ai-usage';

/** The account's AI writing: what is left, when it returns, and what each action used. */
export default function AiUsageCard() {
  const state = useAiUsage();
  const { t: translate, locale } = useT();
  const headingId = useId();
  const t = (key: string, vars?: Record<string, string | number>) => translate(`aiUsage.account.${key}`, vars);
  if (state.status === 'off' || state.status === 'checking') return null;

  const usedBy = (action: AiAction) => action.state === 'held' ? t('source.held')
    : action.state === 'released' ? t('source.none')
      : action.source === 'balance' ? formatCents(action.cents)
        : t(action.source === 'included' ? 'source.included' : `source.${action.source}.${action.kind}`);
  const usage = state.status === 'on' ? state.usage : null;
  const bought = usage && usage.package.email + usage.package.resume > 0 ? usage.package : null;

  return (
    <section aria-labelledby={headingId} className="mt-4 pt-4 border-t border-gray-100" data-testid="ai-usage-card">
      <h3 id={headingId} className="text-sm font-semibold text-gray-900">{t('title')}</h3>
      {!usage ? (
        <p role="status" className="text-[13px] text-gray-600 mt-1">
          {t(state.status === 'guest' ? 'guest' : 'unavailable')}
          {state.status === 'unavailable' && (
            <button type="button" onClick={() => { void refreshAiUsage(); }}
              className="ml-2 font-medium text-indigo-600 hover:text-indigo-700 underline underline-offset-2">
              {translate('common.retry')}
            </button>
          )}
        </p>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-4 mt-3">
            {([['freeEmails', usage.gift.email], ['freeResumes', usage.gift.resume]] as const).map(([label, left]) => (
              <div key={label}>
                <dt className="text-[13px] text-gray-500">{t(label)}</dt>
                <dd className="text-lg font-bold text-gray-900 tabular-nums">{left}</dd>
              </div>
            ))}
          </dl>
          <p className="text-[13px] text-gray-600 mt-2">{t('resets', { date: formatResetDate(usage.gift.resetsAt, locale) })}</p>
          {bought && (
            <p className="text-[13px] text-gray-600 mt-1">
              {t(bought.nextExpiresAt ? 'packageUntil' : 'packageLeft', { emails: bought.email, resumes: bought.resume,
                date: bought.nextExpiresAt ? formatMoment(bought.nextExpiresAt, locale) : '' })}
            </p>
          )}
          {usage.balanceCents > 0 && <p className="text-[13px] text-gray-600 mt-1">{t('balance', { balance: formatCents(usage.balanceCents) })}</p>}
          {usage.actions.length === 0 ? <p className="text-[13px] text-gray-600 mt-3">{t('empty')}</p> : (
            <details className="mt-3">
              <summary className="cursor-pointer text-[13px] font-medium text-indigo-600">{t('history', { n: usage.actions.length })}</summary>
              <p className="text-[12px] text-gray-500 mt-2">{t('historyHint')}</p>
              <ul className="mt-2 divide-y divide-gray-100 max-h-80 overflow-y-auto" tabIndex={0} aria-label={t('historyHint')}>
                {usage.actions.map((action) => (
                  <li key={action.id} className="py-2 text-[13px] text-gray-700 flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
                    <span className="font-medium text-gray-900">{t(`kind.${action.kind}`)}</span>
                    <time dateTime={action.createdAt} className="text-gray-500">{formatMoment(action.createdAt, locale)}</time>
                    <span>{usedBy(action)}</span>
                    {action.opportunityId && (
                      <Link href={`/opportunities/${encodeURIComponent(action.opportunityId)}`} prefetch={false}
                        className="sm:ml-auto text-indigo-600 hover:text-indigo-700 underline underline-offset-2">{t('view')}</Link>
                    )}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}

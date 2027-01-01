'use client';

import { AlertTriangle } from 'lucide-react';
import { useState } from 'react';
import type { InteractionType } from '@/lib/supabase';
import { INTERACTION_OPTIONS, INTERACTION_PILL } from './types';
import type { TFunc } from './types';

export function InteractionPills({
  interaction,
  statusSaving = false,
  statusError = false,
  /** True until the interaction read for the current generation has
   *  confirmed a value (including a confirmed null) — a still-loading or
   *  failed read must disable every pill, since we don't yet know whether
   *  a real status already exists (see use-opportunity-detail.ts). */
  interactionUnready = false,
  onTrack,
  onRetryTrack,
  t,
}: {
  interaction: InteractionType | undefined;
  /** True while a status add/change/remove write is in flight — pills are
   *  disabled and must not show a not-yet-persisted status as active. */
  statusSaving?: boolean;
  /** True after a status write fails — interaction still reflects the
   *  last known-persisted value; onRetryTrack replays the failed attempt. */
  statusError?: boolean;
  interactionUnready?: boolean;
  onTrack: (type: InteractionType) => void;
  onRetryTrack?: () => void;
  t: TFunc;
}) {
  const pillsDisabled = statusSaving || interactionUnready;
  const [confirmingRemove, setConfirmingRemove] = useState(false);
  return (
    <div className="border-t border-gray-100 px-5 sm:px-6 pt-3 space-y-2">
      <div className="grid grid-cols-3 gap-2" role="group" aria-label={t('detail.trackAriaLabel')}>
        <span className="col-span-full text-[12px] text-gray-600">{t('detail.track')}</span>
        {INTERACTION_OPTIONS.map((type) => {
          const active = interaction === type;
          return (
            <button
              key={type}
              type="button"
              aria-pressed={active}
              aria-busy={statusSaving}
              disabled={pillsDisabled}
              onClick={() => {
                // Re-clicking the highlighted pill used to remove the whole
                // tracker row — status, notes, reminder and the
                // last_contacted_at that Confirm Contact wrote — with no
                // confirmation, because it reads as an on-toggle. Destructive
                // removal is reachable only through the confirmed control
                // below, exactly as InteractionStatusMenu already decided for
                // the results and tracker surfaces.
                if (active) return;
                onTrack(type);
              }}
              className={`min-h-11 px-1.5 py-1 rounded-lg text-[12px] leading-tight font-medium border transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:opacity-50 disabled:cursor-wait ${
                active ? INTERACTION_PILL[type] : 'bg-white border-gray-200 text-gray-600 hover:border-gray-300'
              }`}
            >
              {t(`detail.interactions.${type}`)}
            </button>
          );
        })}
        {interaction && !confirmingRemove && (
          <button
            type="button"
            disabled={pillsDisabled}
            onClick={() => setConfirmingRemove(true)}
            className="col-span-full min-h-11 justify-self-start text-[12px] text-gray-600 underline underline-offset-2 hover:text-red-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded disabled:opacity-50"
          >
            {t('results.statusMenu.remove')}
          </button>
        )}
      </div>
      {confirmingRemove && interaction && (
        <div role="dialog" aria-label={t('results.statusMenu.remove')} className="rounded-lg border border-gray-200 bg-white p-3">
          <p className="mb-3 text-[12px] leading-relaxed text-gray-600">
            {t('results.statusMenu.removeConfirmBody')}
          </p>
          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => setConfirmingRemove(false)}
              className="min-h-11 rounded-lg px-3 py-1.5 text-[12px] font-medium text-gray-600 hover:bg-gray-100"
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              onClick={() => {
                setConfirmingRemove(false);
                // The same same-type callback the REMOVE contract already
                // expects — only the trigger changed, not the write path.
                onTrack(interaction);
              }}
              className="min-h-11 rounded-lg bg-red-600 px-3 py-1.5 text-[12px] font-medium text-white hover:bg-red-700"
            >
              {t('results.statusMenu.removeConfirmYes')}
            </button>
          </div>
        </div>
      )}
      {statusError && (
        <p role="alert" className="flex items-center gap-2 text-[12px] text-red-700">
          <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
          {t('detail.trackSaveError')}
          <button
            type="button"
            onClick={onRetryTrack}
            className="font-semibold text-indigo-600 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded"
          >
            {t('common.retry')}
          </button>
        </p>
      )}
    </div>
  );
}

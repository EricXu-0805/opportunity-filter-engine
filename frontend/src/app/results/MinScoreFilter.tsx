'use client';

import { useEffect, useEffectEvent, useState } from 'react';
import type { TFunc } from './types';

export function MinScoreFilter({
  value,
  onChange,
  t,
}: {
  value: number;
  onChange: (v: number) => void;
  t: TFunc;
}) {
  const [open, setOpen] = useState(false);
  // The position under the thumb. Every applied value is a request, and the
  // page unmounts this rail while one loads, so a drag is applied once, after
  // the thumb is let go.
  const [draft, setDraft] = useState<number | null>(null);
  const [held, setHeld] = useState(false);
  const shown = draft ?? value;
  // Not the draft: the panel hangs off this button, and a changing label would
  // move the track from under the pointer.
  const active = value > 0;
  const apply = useEffectEvent((next: number) => {
    setDraft(null);
    onChange(next);
  });
  useEffect(() => {
    if (draft === null || held) return;
    const timer = setTimeout(() => apply(draft), 250);
    return () => clearTimeout(timer);
  }, [draft, held]);
  useEffect(() => {
    if (!held) return;
    const release = () => setHeld(false);
    window.addEventListener('pointerup', release);
    window.addEventListener('pointercancel', release);
    return () => {
      window.removeEventListener('pointerup', release);
      window.removeEventListener('pointercancel', release);
    };
  }, [held]);
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        className={`w-full min-h-11 sm:w-auto sm:min-h-0 px-3 py-1.5 rounded-lg text-[12px] font-medium border transition-colors cursor-pointer outline-none ${
          active
            ? 'bg-indigo-50 border-indigo-200 text-indigo-700'
            : 'bg-white border-gray-200 text-gray-500 hover:border-gray-300'
        }`}
      >
        {active ? t('results.minScore.buttonActive', { value }) : t('results.minScore.button')}
      </button>
      {open && (
        <div className="absolute z-20 mt-2 right-0 bg-white rounded-xl shadow-lg border border-gray-200 p-4 w-64">
          <div className="flex items-center justify-between text-[11px] text-gray-500 mb-2">
            <span>{t('results.minScore.label')}</span>
            <span className="font-semibold tabular-nums text-gray-700">{shown}</span>
          </div>
          <input
            type="range"
            min={0}
            max={100}
            step={5}
            value={shown}
            onChange={(e) => setDraft(Number(e.target.value))}
            // WebKit sends no pointerup after a press that opens the context menu,
            // and reports a Ctrl-click as button 0.
            onPointerDown={(e) => { if (e.button === 0 && !e.ctrlKey) setHeld(true); }}
            className="h-11 sm:h-auto w-full accent-indigo-600"
          />
          <div className="flex justify-between mt-3">
            <button
              type="button"
              onClick={() => { setDraft(null); onChange(0); }}
              className="min-h-11 min-w-11 sm:min-h-0 sm:min-w-0 text-[12px] text-gray-500 hover:text-gray-700"
            >
              {t('results.minScore.reset')}
            </button>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="min-h-11 min-w-11 sm:min-h-0 sm:min-w-0 text-[12px] font-medium text-indigo-600 hover:text-indigo-700"
            >
              {t('results.minScore.done')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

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
  // The position under the thumb. Every applied value is a request, so a drag
  // is applied once, when it pauses.
  const [draft, setDraft] = useState<number | null>(null);
  const shown = draft ?? value;
  const active = shown > 0;
  const apply = useEffectEvent((next: number) => {
    setDraft(null);
    onChange(next);
  });
  useEffect(() => {
    if (draft === null) return;
    const timer = setTimeout(() => apply(draft), 250);
    return () => clearTimeout(timer);
  }, [draft]);
  return (
    <div className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        className={`px-3 py-1.5 rounded-lg text-[12px] font-medium border transition-colors cursor-pointer outline-none ${
          active
            ? 'bg-indigo-50 border-indigo-200 text-indigo-700'
            : 'bg-white border-gray-200 text-gray-500 hover:border-gray-300'
        }`}
      >
        {active ? t('results.minScore.buttonActive', { value: shown }) : t('results.minScore.button')}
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
            className="w-full accent-indigo-600"
          />
          <div className="flex justify-between mt-3">
            <button
              type="button"
              onClick={() => { setDraft(null); onChange(0); }}
              className="text-[11px] text-gray-500 hover:text-gray-700"
            >
              {t('results.minScore.reset')}
            </button>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="text-[11px] font-medium text-indigo-600 hover:text-indigo-700"
            >
              {t('results.minScore.done')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

'use client';

import type { ResultType } from '../home/types';
import type { TFunc } from './types';

/** Which kinds the list shows. In plain sight: it is the first thing to narrow. */
export function TypePills({ value, types, onChange, t }: {
  value: ResultType | undefined;
  types: readonly ResultType[];
  onChange: (next: ResultType | undefined) => void;
  t: TFunc;
}) {
  return (
    <div
      role="group"
      aria-label={t('results.kinds.aria')}
      className="no-scrollbar -mx-4 flex items-center gap-1.5 overflow-x-auto px-4 py-0.5 sm:mx-0 sm:flex-wrap sm:px-0.5"
    >
      {[undefined, ...types].map((type) => (
        <button
          key={type ?? 'all'}
          type="button"
          aria-pressed={value === type}
          onClick={() => onChange(type)}
          className={`min-h-11 min-w-11 shrink-0 whitespace-nowrap rounded-full border px-3 text-[12px] font-medium sm:min-h-8 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors ${
            value === type
              ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
              : 'border-gray-200 bg-white text-gray-600 hover:border-gray-300'
          }`}
        >
          {t(`results.kinds.${type ?? 'all'}`)}
        </button>
      ))}
    </div>
  );
}

'use client';

import type { ReactNode } from 'react';
import { BookmarkPlus, Cloud, Search, X } from 'lucide-react';
import type { FilterPreset } from '@/lib/filter-presets';
import { PresetPill } from './PresetPill';
import { SEARCH_ALIASES_FOR_HINT, type TFunc } from './types';

export interface ResultsSearchProps {
  searchQuery: string;
  onSearchQueryChange: (next: string) => void;
  debouncedQuery: string;
  presets: FilterPreset[];
  activePresetId: string | null;
  activeFilterCount: number;
  filteredCount: number;
  /** Matches under the other tabs, when this one has none. */
  elsewhere: number;
  onApplyPreset: (preset: FilterPreset) => void;
  onDeletePreset: (id: string) => void;
  onSavePreset: () => void;
  onSaveSearch: () => void;
  onClearFilters: () => void;
  /** The sort and the filter button, beside the search box. */
  toolbar: ReactNode;
  t: TFunc;
}

export function ResultsSearch({
  searchQuery,
  onSearchQueryChange,
  debouncedQuery,
  presets,
  activePresetId,
  activeFilterCount,
  filteredCount,
  elsewhere,
  onApplyPreset,
  onDeletePreset,
  onSavePreset,
  onSaveSearch,
  onClearFilters,
  toolbar,
  t,
}: ResultsSearchProps) {
  const hasActiveFilters = activeFilterCount > 0 || !!debouncedQuery.trim();
  return (
    <>
      <div className="flex items-center gap-2">
        <div className="relative min-w-0 flex-1">
          <Search className="absolute left-4 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
          <input
            id="results-search-input"
            type="text"
            value={searchQuery}
            onChange={(e) => onSearchQueryChange(e.target.value)}
            placeholder={t('results.search.placeholder')}
            className="w-full h-11 pl-11 pr-11 sm:pr-20 bg-white rounded-xl border-0 shadow-[0_1px_4px_rgba(0,0,0,0.04)] text-[14px] text-gray-700 placeholder:text-gray-400 focus:ring-2 focus:ring-indigo-500/20 outline-none transition-all duration-300"
          />
          <kbd className="absolute right-10 top-1/2 -translate-y-1/2 hidden sm:inline-flex items-center justify-center h-5 px-1.5 text-[10px] font-mono text-gray-600 bg-gray-100 border border-gray-200 rounded">
            /
          </kbd>
          {searchQuery && (
            <button
              type="button"
              onClick={() => onSearchQueryChange('')}
              className="absolute right-0 top-0 grid h-11 w-11 place-items-center rounded-full hover:bg-gray-100 transition-colors"
              aria-label={t('results.clearSearchAria')}
            >
              <X className="w-3.5 h-3.5 text-gray-400" />
            </button>
          )}
        </div>
        {toolbar}
      </div>
      {(presets.length > 0 || hasActiveFilters) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {presets.map(p => (
            <PresetPill
              key={p.id}
              preset={p}
              active={p.id === activePresetId}
              onApply={onApplyPreset}
              onDelete={onDeletePreset}
              t={t}
            />
          ))}
          {hasActiveFilters && (
            <>
              <button
                type="button"
                onClick={onSavePreset}
                className="inline-flex items-center gap-1 min-h-11 sm:min-h-0 px-2.5 py-1 rounded-full text-[12px] font-medium text-indigo-600 bg-indigo-50 hover:bg-indigo-100 transition-colors"
                title={t('results.savePresetTitle')}
              >
                <BookmarkPlus className="w-3 h-3" />
                {t('results.savePresetButton')}
              </button>
              <button
                type="button"
                onClick={onSaveSearch}
                className="inline-flex items-center gap-1 min-h-11 sm:min-h-0 px-2.5 py-1 rounded-full text-[12px] font-medium text-indigo-600 bg-indigo-50 hover:bg-indigo-100 transition-colors"
                title={t('results.saveSearchTitle')}
              >
                <Cloud className="w-3 h-3" />
                {t('results.saveSearchButton')}
              </button>
              {activeFilterCount > 0 && (
                <button
                  type="button"
                  onClick={onClearFilters}
                  className="min-h-11 sm:min-h-0 px-2.5 py-1 text-[12px] font-medium text-red-600 hover:text-red-700 transition-colors"
                >
                  {t(activeFilterCount > 1 ? 'results.clearNFilters' : 'results.clearNFilter', { count: activeFilterCount })}
                </button>
              )}
            </>
          )}
        </div>
      )}
      {hasActiveFilters && (
        <p className="text-[13px] text-gray-600">
          {filteredCount === 0
            ? t(elsewhere > 0 ? 'results.search.noResultsHere' : 'results.search.noResults')
            : t('results.search.resultsFound', { count: filteredCount })}
          {debouncedQuery.trim() && (
            <span> {t('results.resultsForPrefix')} <span className="font-medium text-gray-800">&ldquo;{debouncedQuery}&rdquo;</span>
              {SEARCH_ALIASES_FOR_HINT[debouncedQuery.toLowerCase()] && (
                <span className="text-gray-600"> ({t('results.alsoMatching', { terms: SEARCH_ALIASES_FOR_HINT[debouncedQuery.toLowerCase()]?.join(', ') ?? '' })})</span>
              )}
            </span>
          )}
        </p>
      )}
    </>
  );
}

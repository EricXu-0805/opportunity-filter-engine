'use client';

import { ArrowUpDown, ChevronDown, EyeOff, GraduationCap, SlidersHorizontal } from 'lucide-react';
import { FilterSelect } from './FilterSelect';
import { MinScoreFilter } from './MinScoreFilter';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import type { Filters, SortKey, TFunc } from './types';

export interface FilterRailProps {
  filters: Filters;
  onFiltersChange: (next: Filters) => void;
  /** The student said they are an international student. Only then is there
   *  something for the third choice to add (see intlNo). */
  international: boolean;
  showDismissed: boolean;
  onShowDismissedChange: (next: boolean) => void;
  dismissedCount: number;
  /** [value, label] pairs derived from the sources actually present in the
   *  results (first entry is the "All" option). Replaces a hardcoded list that
   *  omitted simplify_internships (the 2nd-largest source) and others. */
  sourceOptions: Array<[string, string]>;
  topicSuggestions?: string[];
  /** Deadline facet options, derived like sourceOptions from what the server
   *  counted rather than hardcoded. "All" and "rolling" are always present;
   *  the day-windows and "passed" appear only when a record would come back. */
  deadlineOptions: Array<[string, string]>;
  /** Discovery-scope facet options (PR #187), derived like sourceOptions:
   *  empty when no result carries school/audience metadata (pre-#189 cached
   *  data) so the facet hides itself rather than filtering on nothing. */
  scopeOptions: Array<[string, string]>;
  /** Profile-level cross-school opt-in (server-side re-rank, unlike the
   *  client-side facets above). Default off: home school first. */
  includeCrossSchool: boolean;
  /** True when this page cannot pair the displayed value with the snapshot
   *  a click would write against. Disabled beats guessing: the alternative is
   *  sending a flip the person made against values they were not shown. */
  crossSchoolDisabled: boolean;
  /** The last flip did not reach storage. Shown, never swallowed: a toggle
   *  that snaps back with no explanation reads as a broken control, and one
   *  that stays flipped is a lie about what was saved. */
  crossSchoolFailed: boolean;
  onCrossSchoolRetry: () => void;
  onIncludeCrossSchoolChange: (next: boolean) => void;
  t: TFunc;
}

/** What orders the list, and the button that opens the other filters. */
export function FilterToolbar({ sortBy, onSortByChange, open, onOpenChange, activeCount, t }: {
  sortBy: SortKey;
  onSortByChange: (next: SortKey) => void;
  open: boolean;
  onOpenChange: (next: boolean) => void;
  /** Filters set in the panel. The type is a row of its own, in plain sight. */
  activeCount: number;
  t: TFunc;
}) {
  const sorts: [SortKey, string][] = [
    ['score', t('results.filters.sortScore')],
    ['deadline', t('results.filters.sortDeadline')],
    ['newest', t('results.filters.sortNewest')],
  ];
  return (
    <div className="flex shrink-0 items-center gap-2">
      {/* On a phone the select lies over an icon, so the search keeps its width. */}
      <label className={`relative block h-11 w-11 sm:w-auto rounded-xl border bg-white has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-indigo-500 ${sortBy === 'score' ? 'border-gray-200 text-gray-600' : 'border-indigo-200 text-indigo-700'}`}>
        <ArrowUpDown className="absolute left-3.5 top-3.5 w-4 h-4 sm:left-3" aria-hidden="true" />
        <select
          aria-label={t('results.filters.sortAria')}
          value={sortBy}
          onChange={(event) => onSortByChange(event.target.value as SortKey)}
          className="absolute -inset-px h-11 w-11 cursor-pointer opacity-0 sm:static sm:h-full sm:w-auto sm:bg-transparent sm:pl-9 sm:pr-2 sm:text-[13px] sm:font-medium sm:opacity-100 sm:outline-none"
        >
          {sorts.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <button
        type="button"
        onClick={() => onOpenChange(!open)}
        aria-expanded={open}
        aria-controls="filter-rail-chips"
        aria-label={t(open ? 'results.filtersMobileCollapseAria' : 'results.filtersMobileExpandAria')
          + (activeCount > 0 ? ` (${t('results.filtersMobileActive', { count: activeCount })})` : '')}
        className="inline-flex h-11 items-center gap-1.5 rounded-xl border border-gray-200 bg-white px-3 text-[13px] font-medium text-gray-700 hover:border-gray-300 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors"
      >
        <SlidersHorizontal className="w-4 h-4" aria-hidden="true" />
        <span>{t('results.filtersMobileToggle')}</span>
        {activeCount > 0 && (
          <span className="inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-indigo-100 px-1 text-[11px] font-semibold text-indigo-700">
            {activeCount}
          </span>
        )}
        <ChevronDown className={`hidden sm:block w-3.5 h-3.5 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
    </div>
  );
}

/** The filters the toolbar's button opens. The page holds whether it is open:
 *  it takes the rail away while a list loads, and every choice loads one. */
export function FilterRail({
  filters,
  onFiltersChange,
  international,
  showDismissed,
  onShowDismissedChange,
  dismissedCount,
  sourceOptions,
  topicSuggestions = [],
  deadlineOptions,
  scopeOptions,
  includeCrossSchool,
  crossSchoolDisabled,
  crossSchoolFailed,
  onCrossSchoolRetry,
  onIncludeCrossSchoolChange,
  t,
}: FilterRailProps) {
  return (
    <div
      id="filter-rail-chips"
      className="grid grid-cols-2 items-center gap-2 rounded-xl bg-white p-3 shadow-[0_1px_4px_rgba(0,0,0,0.04)] sm:flex sm:flex-wrap"
    >
      <form
        key={filters.researchTopic ?? ''}
        className="col-span-2 flex items-center gap-1"
        onSubmit={event => {
          event.preventDefault();
          const topic = String(new FormData(event.currentTarget).get('topic') ?? '').trim();
          onFiltersChange({ ...filters, researchTopic: topic || undefined });
        }}
      >
        <input name="topic" list="match-research-topics" maxLength={100}
          aria-label={t('results.filters.topicTag')} placeholder={t('results.filters.topicTag')}
          defaultValue={filters.researchTopic ?? ''}
          className="min-h-11 sm:min-h-0 min-w-0 flex-1 sm:w-40 sm:flex-none px-3 py-1.5 rounded-lg border border-gray-200 text-xs focus-visible:outline-indigo-500" />
        <datalist id="match-research-topics">
          {topicSuggestions.map(label => <option key={label} value={label} />)}
        </datalist>
        <button type="submit" className="min-h-11 sm:min-h-0 rounded-lg border border-gray-200 px-2 py-1.5 text-xs focus-visible:outline-indigo-500">
          {t('results.filters.applyTopic')}
        </button>
      </form>
      <FilterSelect
        label={t('results.filters.paidAria')}
        value={filters.paid}
        onChange={(v) => onFiltersChange({ ...filters, paid: v as Filters['paid'] })}
        options={[['', t('results.filters.paidAll')], ['yes', t('results.filters.paidYes')], ['no', t('results.filters.paidNo')]]}
      />
      <FilterSelect
        label={t('results.filters.intlAria')}
        value={filters.intl}
        onChange={(v) => onFiltersChange({ ...filters, intl: v as Filters['intl'] })}
        options={[['', t('results.filters.intlAll')], ['yes', t('results.filters.intlYes')],
          ...(international ? [['no', t('results.filters.intlNo')] as [string, string]] : [])]}
      />
      <FilterSelect
        label={t('results.filters.sourceAria')}
        value={filters.source}
        onChange={(v) => onFiltersChange({ ...filters, source: v })}
        options={sourceOptions}
      />
      {scopeOptions.length > 0 && (
        <FilterSelect
          label={t('results.filters.scopeAria')}
          value={filters.scope}
          onChange={(v) => onFiltersChange({ ...filters, scope: v as Filters['scope'] })}
          options={scopeOptions}
        />
      )}
      {RELEASE_SCOPE.crossSchoolMatching && (
        <button
          type="button"
          onClick={() => onIncludeCrossSchoolChange(!includeCrossSchool)}
          disabled={crossSchoolDisabled}
          aria-pressed={includeCrossSchool}
          className={`inline-flex items-center justify-center gap-1 min-h-11 sm:min-h-0 px-3 py-1.5 rounded-lg text-[12px] font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
            includeCrossSchool
              ? 'bg-indigo-50 border-indigo-300 text-indigo-700'
              : 'bg-white border-gray-200 text-gray-500 hover:border-gray-300'
          }`}
        >
          <GraduationCap className="w-3 h-3" />
          {t('results.filters.crossSchool')}
        </button>
      )}
      {RELEASE_SCOPE.crossSchoolMatching && crossSchoolFailed && (
        <span data-testid="cross-school-failed" className="inline-flex items-center gap-1 text-[12px] text-red-600">
          {t('results.filters.crossSchoolFailed')}
          <button
            type="button"
            onClick={onCrossSchoolRetry}
            className="underline font-medium"
          >
            {t('common.retry')}
          </button>
        </span>
      )}
      <FilterSelect
        label={t('results.filters.locAria')}
        value={filters.onCampus}
        onChange={(v) => onFiltersChange({ ...filters, onCampus: v as Filters['onCampus'] })}
        options={[['', t('results.filters.locAll')], ['yes', t('results.filters.locYes')], ['no', t('results.filters.locNo')]]}
      />
      <FilterSelect
        label={t('results.filters.deadlineAria')}
        value={filters.deadline}
        onChange={(v) => onFiltersChange({ ...filters, deadline: v as Filters['deadline'] })}
        options={deadlineOptions}
      />
      <MinScoreFilter
        value={filters.minScore}
        onChange={(v) => onFiltersChange({ ...filters, minScore: v })}
        t={t}
      />
      {dismissedCount > 0 && (
        <button
          type="button"
          onClick={() => onShowDismissedChange(!showDismissed)}
          className={`inline-flex items-center justify-center gap-1 min-h-11 sm:min-h-0 px-3 py-1.5 rounded-lg text-[12px] font-medium border transition-colors ${
            showDismissed
              ? 'bg-gray-100 border-gray-300 text-gray-700'
              : 'bg-white border-gray-200 text-gray-500 hover:border-gray-300'
          }`}
          title={showDismissed ? t('results.hideDismissedTitle') : t('results.showDismissedTitle')}
        >
          <EyeOff className="w-3 h-3" />
          {showDismissed
            ? t('results.hideDismissedLabel', { count: dismissedCount })
            : t('results.showDismissedLabel', { count: dismissedCount })}
        </button>
      )}
    </div>
  );
}

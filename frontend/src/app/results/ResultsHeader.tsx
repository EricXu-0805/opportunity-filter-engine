'use client';

import type { ReactNode } from 'react';
import { ChevronDown, Download, Sparkles } from 'lucide-react';
import EmailMeButton from '@/components/EmailMeButton';
import { MORE_ITEM_CLASS, MoreMenu } from '@/components/MoreMenu';
import { sendMatchesEmail } from '@/lib/api';
import { opportunityRecordKind } from '@/lib/match-utils';
import { opportunityCitationUrl } from '@/lib/target-truth';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import type { MatchResult, MatchesResponse } from '@/lib/types';
import { SemanticToggle } from './SemanticToggle';
import type { Tab, TFunc } from './types';

export interface ResultsHeaderProps {
  loading: boolean;
  showSlowHint: boolean;
  /** A cross-school first page is still loading after a short delay. */
  showCrossSchoolHint?: boolean;
  /** Rule-ranked list on screen, paid refine still running. */
  refining: boolean;
  /** The list on screen came back refined. */
  refined: boolean;
  /** The refine failed; the rule-ranked list on screen is what the student gets. */
  refineFailed: boolean;
  data: MatchesResponse | null;
  filteredTotal: number;
  counts: { all: number };
  favs: Set<string>;
  activeTab: Tab;
  semanticRerank: boolean;
  onSemanticChange: (v: boolean) => void;
  onOpenHelp: () => void;
  onExport: () => void;
  loadEmailMatches: () => Promise<MatchResult[]>;
  loadingMessage?: string;
  /** "How this list is built", under the line of counts. */
  notes: ReactNode;
  notesId: string;
  notesOpen: boolean;
  onNotesOpenChange: (next: boolean) => void;
  locale: string;
  t: TFunc;
}

const KIND_COUNTS = [
  ['summer_programs', 'summerPrograms'],
  ['internships', 'internships'],
  ['research_postings', 'researchPostings'],
  ['other_kinds', 'other'],
] as const;

/** What is on the list, by kind. A professor is a person, not an opportunity. */
function countLine(data: MatchesResponse, total: number, locale: string, t: TFunc): string {
  const counts = data.view_counts;
  const number = (value: number) => value.toLocaleString(locale);
  const parts: string[] = [];
  const professors = counts?.professors ?? 0;
  if (professors > 0) {
    const near = counts?.professors_on_topic ?? 0;
    parts.push(near > 0 && near < professors
      ? t('results.counts.professorsNear', { count: number(professors), near: number(near) })
      : t(professors === 1 ? 'results.counts.professorsOne' : 'results.counts.professors', { count: number(professors) }));
  }
  for (const [field, name] of KIND_COUNTS) {
    const count = counts?.[field] ?? 0;
    if (count > 0) parts.push(t(`results.counts.${name}${count === 1 ? 'One' : ''}`, { count: number(count) }));
  }
  // An older backend counts no kinds.
  return parts.length > 0 ? parts.join(' · ') : t('results.counts.matches', { count: number(total) });
}

export function ResultsHeader({
  loading,
  showSlowHint,
  showCrossSchoolHint = false,
  refining,
  refined,
  refineFailed,
  data,
  filteredTotal,
  counts,
  favs,
  activeTab,
  semanticRerank,
  onSemanticChange,
  onOpenHelp,
  onExport,
  loadEmailMatches,
  loadingMessage,
  notes,
  notesId,
  notesOpen,
  onNotesOpenChange,
  locale,
  t,
}: ResultsHeaderProps) {
  return (
    <div className="mb-2">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
        <h1 className="shrink-0 text-2xl font-bold text-gray-900 tracking-tight">
          {t('results.title')}
        </h1>
        <div className="flex items-center gap-2">
          {RELEASE_SCOPE.matchAiRefine && (
            <SemanticToggle value={semanticRerank} onChange={onSemanticChange} disabled={loading || refining} t={t} />
          )}
          {!loading && data && (
            <button
              type="button"
              onClick={onOpenHelp}
              className="hidden md:inline-flex items-center justify-center h-6 px-2 text-[10px] font-mono text-gray-600 bg-gray-100 border border-gray-200 rounded hover:bg-gray-200 hover:text-gray-800 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors"
              aria-label={t('results.keyboardHelp.open_aria_show')}
              title={t('results.keyboardHelp.open_title')}
            >
              ?
            </button>
          )}
          {!loading && data && filteredTotal > 0 && (
            <MoreMenu label={t('results.menu')} ariaLabel={t('results.menu')}>
              {(close) => (
                <>
                  {/* The digest takes the first page in the active view’s sort order. */}
                  <EmailMeButton
                    className={MORE_ITEM_CLASS}
                    label={
                      filteredTotal > 50
                        ? t('email.sendMatchesTop', { count: 50 })
                        : t('email.sendMatches')
                    }
                    title={
                      filteredTotal > 50
                        ? `${t('email.matchesCapNote')} — ${t('email.subtitle')}`
                        : t('email.subtitle')
                    }
                    onSend={async (emailAddr) => {
                      const top = (await loadEmailMatches()).slice(0, 50);
                      // ROLLOUT BRIDGE: `opportunity_id` is the only field the new
                      // backend reads — it rehydrates the rest from the corpus. The
                      // legacy fields stay until backend and frontend are on the same
                      // SHA, because Render may still be running the version that
                      // renders from them. See EmailMatchItem.
                      const items = top.map((m) => {
                        const recordKind = opportunityRecordKind(m.opportunity);
                        return {
                          opportunity_id: m.opportunity.id,
                          title: m.opportunity.title,
                          // source_url first, so an old renderer cannot present an
                          // application URL as the source link.
                          url: opportunityCitationUrl(m.opportunity) || '',
                          score: m.final_score,
                          source: m.opportunity.source || '',
                          deadline: recordKind === 'listing'
                            ? m.opportunity.deadline || null
                            : null,
                          organization: m.opportunity.organization || '',
                          record_kind: recordKind,
                        };
                      });
                      const hint = t('email.subjectMatches', { count: items.length });
                      return sendMatchesEmail(emailAddr, items, hint);
                    }}
                  />
                  {favs.size > 0 && (
                    <button
                      type="button"
                      onClick={() => { close(); onExport(); }}
                      className={MORE_ITEM_CLASS}
                      title={t('results.exportStarredTitle')}
                    >
                      <Download className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      {activeTab === 'starred'
                        ? t('results.exportLabelFiltered', { count: filteredTotal })
                        : t('results.exportLabelStarred')}
                    </button>
                  )}
                </>
              )}
            </MoreMenu>
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-x-3 text-[13px] text-gray-700">
        <p
          data-testid="results-counts"
          className="transition-opacity duration-200"
          aria-busy={loading}
          aria-live="polite"
        >
          {loading
            ? loadingMessage || (RELEASE_SCOPE.matchAiRefine && semanticRerank
              ? t('results.analyzingAi')
              : t('results.analyzing'))
            : data
              ? (
                <>
                  {countLine(data, counts.all, locale, t)}
                  {RELEASE_SCOPE.matchAiRefine && (refining || refined) && (
                    // The badge describes the list underneath it, not the
                    // toggle beside it. While the refine runs the student is
                    // reading the rule ranking, and if the refine never
                    // returns they keep reading it — neither is an AI-refined
                    // list, so neither may wear the badge that says so.
                    <span
                      className={`ml-2 inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold align-middle ${
                        refining ? 'bg-gray-100 text-gray-600' : 'bg-violet-50 text-violet-700'
                      }`}
                    >
                      <Sparkles
                        className={`w-2.5 h-2.5${refining ? ' animate-pulse' : ''}`}
                        aria-hidden="true"
                      />
                      {refining ? t('results.aiRefining') : t('results.aiBadge')}
                    </span>
                  )}
                </>
              )
              : null}
        </p>
        {!loading && data && (
          <button
            type="button"
            onClick={() => onNotesOpenChange(!notesOpen)}
            aria-expanded={notesOpen}
            aria-controls={notesOpen ? notesId : undefined}
            className="inline-flex items-center gap-1 min-h-11 sm:min-h-7 rounded font-medium text-indigo-600 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
          >
            {t('results.built.title')}
            <ChevronDown className={`w-3.5 h-3.5 transition-transform duration-200 ${notesOpen ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>
        )}
      </div>
      {!loading && data && notesOpen && notes}
      {!loading && refineFailed && (
        <p className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-amber-700 bg-amber-50 border border-amber-200 rounded-full px-2.5 py-1">
          <span className="w-1.5 h-1.5 rounded-full bg-amber-500" aria-hidden="true" />
          {t('results.refineFailed')}
        </p>
      )}
      {/* Mounted empty before the hint fills it, so the live region exists
          when its text arrives and screen readers announce it. */}
      <div role="status" data-testid="results-cross-school-hint">
        {loading && showCrossSchoolHint && (
          <p className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-indigo-700 bg-indigo-50 border border-indigo-200 rounded-full px-2.5 py-1">
            <span className="w-1.5 h-1.5 rounded-full bg-indigo-500 animate-pulse" aria-hidden="true" />
            {t('results.crossSchoolSlowHint')}
          </p>
        )}
      </div>
      {loading && showSlowHint && !showCrossSchoolHint && (
        <p className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-amber-700 bg-amber-50 border border-amber-200 rounded-full px-2.5 py-1">
          <span className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse" aria-hidden="true" />
          {t('results.slowHint')}
        </p>
      )}
    </div>
  );
}

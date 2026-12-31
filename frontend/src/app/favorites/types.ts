import { importSourceInfo, type ImportSourceInfo } from '@/lib/import-source';
import { importSuggestions } from '@/lib/import-suggestions';
import type { CustomImport } from '@/lib/custom-imports';
import { savedSearchToUrl, type SavedSearch, type SavedSearchDigest } from '@/lib/saved-searches';
import { readInitialFiltersFromUrl } from '../results/use-results-url';
import { deadlineFilterLabel, sourceLabel, TABS, typeLabel } from '../results/types';
import { humanizeTime } from '@/lib/humanize-time';
import type { ContactEmailStatus, FacultyAvailabilityStatus, PublicTargetTruth } from '@/lib/types';

export interface Opp {
  id: string;
  title: string;
  organization?: string;
  department?: string;
  opportunity_type?: string;
  paid?: string;
  /** Absent means the program stated it; 'inferred' means our pipeline read it
   *  off the posting text. The badges hedge the second kind, the same way the
   *  detail page does. */
  paid_attribution?: 'inferred' | null;
  international_attribution?: 'inferred' | null;
  international_basis?: 'no_sponsorship' | null;
  skills_attribution?: 'inferred' | null;
  keywords_attribution?: 'inferred' | null;
  // 'institution': the host school's city, not where the work happens.
  location_attribution?: 'institution' | 'inferred' | null;
  location?: string;
  url?: string;
  // The page the collector actually read. A historical record may carry only
  // this, so a card that reads `url` alone can end up keeping the card while
  // losing the one link it is still allowed to offer.
  source_url?: string;
  faculty_page?: { kind: 'profile' | 'directory'; url: string } | null;
  source?: string;
  source_type?: string;
  // Carried through the saved-view projection: a target can close after it was
  // favorited, and the card gates its actions on this. Absent/null resolves to
  // `unknown`, which suspends them.
  target_truth?: PublicTargetTruth | null;
  faculty_availability_status?: FacultyAvailabilityStatus;
  contact_email_status?: ContactEmailStatus;
  school?: string;
  on_campus?: boolean | null;
  deadline?: string;
  // NSF-style projected date marker — DeadlineBadge must not assert a
  // confident "passed"/countdown on an estimated date.
  deadline_is_estimate?: boolean | null;
  description_clean?: string;
  description_raw?: string;
  keywords?: string[];
  pi_name?: string;
  lab_or_program?: string;
  eligibility?: {
    international_friendly?: string;
    skills_required?: string[];
    years?: string[];
  };
  _customId?: string;
  import_source?: ImportSourceInfo;
  import_suggestions?: { skills: string[]; summary: string };
}

export const MIN_COMPARE = 2;
export const MAX_COMPARE = 3;

export type TFunc = (
  key: string,
  vars?: Record<string, string | number>,
) => string;

export function customImportToOpp(c: CustomImport): Opp {
  const e = c.opportunity;
  const extra = (e.extra_fields ?? {}) as Record<string, unknown>;
  const oppType = typeof extra.opportunity_type === 'string' ? extra.opportunity_type : undefined;
  const paid = typeof extra.paid === 'string' ? extra.paid : undefined;
  const onCampus = typeof extra.on_campus === 'boolean' ? extra.on_campus : undefined;
  const intl = typeof extra.international_friendly === 'string' ? extra.international_friendly : undefined;
  const suggestions = importSuggestions(extra);
  return {
    id: c.id,
    _customId: c.id,
    title: e.title || 'Untitled import',
    organization: e.organization || undefined,
    opportunity_type: oppType,
    paid,
    location: e.location || undefined,
    // Kept as two distinct fields rather than collapsed into `url`: every
    // source citation uses opportunityCitationUrl, which prefers source_url, and
    // flattening them here would silently hand it the display link instead.
    url: e.url || undefined,
    source_url: e.source_url || undefined,
    source: undefined,
    on_campus: onCampus,
    deadline: e.deadline || undefined,
    description_raw: e.description_raw || undefined,
    eligibility: intl ? { international_friendly: intl } : undefined,
    import_suggestions: suggestions,
    import_source: importSourceInfo(extra, e.description_raw || ''),
  };
}

export function summarizeSavedSearchFilters(search: SavedSearch, t: TFunc): string {
  const parts: string[] = [];
  // Old rows can predate a facet or carry a value that results no longer accepts.
  const params = new URLSearchParams(savedSearchToUrl(search).split('?')[1]);
  const { filters, searchQuery, activeTab, sortBy } = readInitialFiltersFromUrl(params);
  const { researchTopic, opportunityType, paid, intl, onCampus, deadline, scope, minScore, source, allProfessors } = filters;
  if (researchTopic) parts.push(researchTopic);
  if (opportunityType) parts.push(typeLabel(opportunityType, t));
  if (searchQuery) parts.push(`"${searchQuery}"`);
  if (paid) parts.push(t(paid === 'yes' ? 'results.filters.paidYes' : 'results.filters.paidNo'));
  if (intl) parts.push(t(intl === 'yes' ? 'results.filters.intlYes' : 'results.filters.intlNo'));
  if (onCampus) parts.push(t(onCampus === 'yes' ? 'results.filters.locYes' : 'results.filters.locNo'));
  if (deadline) parts.push(deadlineFilterLabel(deadline, t));
  if (scope) parts.push(t(scope === 'campus' ? 'results.filters.scopeMySchool' : 'results.filters.scopeOpen'));
  if (allProfessors) parts.push(t('results.offTopic.summary'));
  if (minScore > 0) parts.push(t('results.minScore.buttonActive', { value: minScore }));
  if (source) parts.push(sourceLabel(source, t));
  const tab = TABS.find(({ key }) => key === activeTab);
  if (tab && tab.key !== 'all') parts.push(t(tab.labelKey));
  if (sortBy === 'deadline') parts.push(t('results.filters.sortDeadline'));
  if (sortBy === 'newest') parts.push(t('results.filters.sortNewest'));
  return parts.length > 0 ? parts.join(' · ') : t('favorites.savedSearches.filtersFallback');
}

export function formatSavedSearchTimestamp(iso: string | null, t: TFunc): string {
  const ago = savedSearchAgo(iso, t);
  return ago === null ? t('favorites.savedSearches.pendingSync') : t('favorites.savedSearches.checkedAgo', { ago });
}

/** The row's latest email state: unsubscribed through the email's link, or
 *  when the last digest went out. Null when neither has happened. */
export function formatSavedSearchEmailState(
  digest: SavedSearchDigest | undefined,
  t: TFunc,
): string | null {
  if (!digest) return null;
  if (digest.unsubscribedAt && !digest.optIn) return t('favorites.savedSearches.emailUnsubscribed');
  const ago = savedSearchAgo(digest.lastSentAt ?? null, t);
  return ago === null ? null : t('favorites.savedSearches.lastEmailedAgo', { ago });
}

function savedSearchAgo(iso: string | null, t: TFunc): string | null {
  const result = humanizeTime(iso);
  if (!result) return null;
  let ago: string;
  switch (result.kind) {
    case 'just-now':
      ago = t('favorites.savedSearches.justNow');
      break;
    case 'minutes':
      ago = t('favorites.savedSearches.minutesAgo', { n: result.n });
      break;
    case 'hours':
      ago = t('favorites.savedSearches.hoursAgo', { n: result.n });
      break;
    case 'days':
      ago = t('favorites.savedSearches.daysAgo', { n: result.n });
      break;
    case 'date':
      ago = t('favorites.savedSearches.onDate', { date: result.iso });
      break;
  }
  return ago;
}

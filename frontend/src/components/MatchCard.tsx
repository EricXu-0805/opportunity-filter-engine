'use client';

import MatchUnknowns from '@/components/MatchUnknowns';
import { profileInputMessage } from '@/lib/profile-input';

import { useCallback, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import Link from 'next/link';
import {
  ChevronDown,
  ExternalLink,
  Mail,
  CheckCircle2,
  AlertTriangle,
  ArrowRight,
  MapPin,
  Building2,
  BellRing,
  Globe,
  DollarSign,
  Star,
  FileText,
  Clock,
  BookOpen,
  Loader2,
  Sparkles,
  ThumbsUp,
  ThumbsDown,
} from 'lucide-react';
import Badge from './Badge';
import ResponsivenessBadge from './ResponsivenessBadge';
import ScoreBar from './ScoreBar';
import { InteractionStatusMenu } from './InteractionStatusMenu';
import { getGapAnalysis } from '@/lib/api';
import type { GapAnalysis } from '@/lib/api';
import type { MatchResult, ProfileData } from '@/lib/types';
import type { InteractionType } from '@/lib/supabase';
import type { MatchVerdict, MatchFeedbackContext } from '@/lib/match-feedback';
import { useT } from '@/i18n/client';
import { localizeMatchReasons } from '@/lib/match-reasons';
import { getIntlBadge, getPaidBadge } from '@/lib/badge-utils';
import { sourceLabel, typeLabel } from '@/app/results/types';
import { homeSchoolOf, scopeChipFor, type ScopeChip } from '@/lib/discovery-scope';
import {
  facultySafeInternational,
  getDeadlineUrgency,
  opportunityRecordKind,
} from '@/lib/match-utils';
import {
  opportunityApplicationUrl,
  facultyDirectoryUrl,
  opportunitySourceUrl,
  pendingApplicationOpening,
  targetPosture,
  targetStatusReason,
  type TargetStatusReason,
} from '@/lib/target-truth';
import { facultyOutreachLabel, facultyPageLeads } from '@/lib/record-kind';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { useResultModalHistory, type ModalCloseRequest } from '@/app/results/use-result-modal-history';
import { cleanCompensation } from '@/app/opportunities/[id]/detail-utils';

// R71 PR-2: client-only modal (matches ColdEmailModal SSR-disabled pattern
// to keep this card a server-cheap leaf until the user opens the panel).
const TailorModal = dynamic(() => import('./CheckedTailorModal'), { ssr: false });
const ResumeRenovationModal = dynamic(() => import('./ResumeWorkspaceModal'), { ssr: false });

export interface MatchCardProps {
  detailHref?: string;
  isViewed?: boolean;
  onViewOpportunity?: (id: string) => void;
  match: MatchResult;
  profile?: ProfileData | null;
  onDraftEmail: (opportunityId: string) => void;
  /** True only while the page would open a draft for a Draft email click (see
   *  writingEntryReady in results/page.tsx). Until then the button is disabled
   *  and busy, like Tailor before ownerReady, rather than live but ignored.
   *  Renovate resume waits for it too when the page opens that editor
   *  (onOpenResume). Defaults to false (fail-closed) when omitted. */
  draftEmailReady?: boolean;
  /** Results owns the persistent editor; other callers may retain the local fallback. */
  onOpenResume?: (opportunityId: string) => void;
  isFavorited?: boolean;
  onToggleFavorite?: (opportunityId: string) => void;
  /** True while this card's favorite is unwritable — a write already in
   *  flight for it, or the owner identity isn't primed yet. Disables the
   *  star control without affecting any other card. */
  favoritePending?: boolean;
  /** True when THIS card's own last favorite write failed — per-id (see
   *  favSaveErrors in use-results-interactions.ts), independent of any
   *  other card's error/pending/success. */
  favSaveError?: boolean;
  onRetryFavSave?: (opportunityId: string) => void;
  interaction?: InteractionType;
  onTrackInteraction?: (opportunityId: string, type: InteractionType) => void;
  /** Same as favoritePending, for the status menu — a write in flight for
   *  this opportunity, or the bulk interaction read isn't ready yet. */
  trackPending?: boolean;
  /** Same as favSaveError, for the status/track write. */
  trackSaveError?: boolean;
  onRetryTrackSave?: (opportunityId: string) => void;
  /** False until the shared owner primitive is primed for the CURRENT
   *  identity — see ownerReady in use-results-interactions.ts. Fail-closed
   *  gate for the Tailor CTA: opening it (and everything downstream —
   *  Generate, Extract, draft persistence) requires a confirmed owner, so
   *  the trigger itself is disabled rather than opening into an unready
   *  state. Defaults to false (fail-closed) when omitted. */
  ownerReady?: boolean;
  /** The exact current resolved uid, or null — see ownerScopeKey in
   *  use-results-interactions.ts. Forwarded to TailorModal so its draft
   *  persists under an owner-scoped key rather than a bare opportunity-only
   *  one (which a different owner opening the same opportunity could read). */
  ownerScopeKey?: string | null;
  isNew?: boolean;
  feedbackVerdict?: MatchVerdict | null;
  onFeedback?: (opportunityId: string, verdict: MatchVerdict | null, context: MatchFeedbackContext) => void;
  // 1-based rank in the full results list — persisted with each vote so the
  // offline feedback analysis can measure position bias.
  position?: number;
}

function getBucketLabel(
  bucket: string,
  t: (key: string) => string,
): { label: string; variant: 'green' | 'blue' | 'yellow' | 'gray' } {
  switch (bucket) {
    case 'high_priority':
      return { label: t('results.tabs.highPriority'), variant: 'green' };
    case 'good_match':
      return { label: t('results.tabs.goodMatch'), variant: 'blue' };
    case 'reach':
      return { label: t('results.tabs.reach'), variant: 'yellow' };
    case 'low_fit':
      return { label: t('results.tabs.lowFit'), variant: 'gray' };
    default:
      // An unrecognized bucket (future vocabulary, corrupted cache) renders as
      // an explicit dash, never as an asserted "Low Fit" — the canonical
      // policy forbids silently converting unknown into a verdict.
      return { label: '—', variant: 'gray' };
  }
}

// R70-E: getIntlBadge + getPaidBadge moved to `lib/badge-utils.ts` so
// `OpportunityCard.tsx` can reuse the same logic (it previously duplicated
// the ternary inline, complete with the R70-D paid='unknown' mislabel).

// R69-C: the inline INTERACTION_COLORS map and INTERACTION_OPTIONS list moved
// into ./InteractionStatusMenu.tsx together with the disclosure UI they fed
// into. MatchCard now delegates the entire status-tracker surface to that
// menu component (single trigger + 5 menuitem options + Clear), which
// collapses ~5 status pills × 608 cards = ~3000 inline buttons in the worst
// case down to one trigger per card.

function isNewPosting(opp: MatchResult['opportunity']): boolean {
  const posted = opp.posted_date;
  if (!posted) return false;
  const diff = Date.now() - new Date(posted).getTime();
  return diff < 14 * 86400000;
}

// Deadline urgency comes from `lib/match-utils.getDeadlineUrgency` (the card
// previously kept a drifted inline copy that ignored `deadline_is_estimate`).

function scopeChipText(chip: ScopeChip, t: (key: string, vars?: Record<string, string | number>) => string): string {
  if (chip.kind === 'foreignCampus') return t('card.scope.campusOnly', { host: chip.host! });
  if (chip.kind === 'unknown') {
    return chip.host ? t('card.scope.unknownWithHost', { host: chip.host }) : t('card.scope.unknown');
  }
  return chip.host ? t('card.scope.openWithHost', { host: chip.host }) : t('card.scope.open');
}

/** The one sentence a card may say about a target it cannot offer.
 *
 * Two of these point at labels the card already carries for a different
 * reason — the faculty stop and the unreviewed-kind label — so those cases
 * skip the badge rather than print the same sentence twice; see
 * `showStatusReason` below. The other four had no expression here at all: a
 * closed listing used to announce itself only through a red "Deadline passed"
 * countdown, which is exactly the offer term that no longer renders.
 *
 * The `compare.` keys are borrowed deliberately. They are the same claims,
 * already written and already translated, and this batch is scoped to three
 * files — adding `card.status.*` means editing the dictionaries, which is a
 * rename worth doing on its own rather than smuggling in here.
 */
const CARD_STATUS_KEY: Record<TargetStatusReason, string> = {
  listing_closed: 'compare.status.closed',
  reference_only: 'compare.status.reference',
  faculty_not_accepting: 'card.facultyNotAcceptingUndergraduates',
  inactive: 'compare.status.inactive',
  record_kind_unverified: 'card.recordTypeUnconfirmed',
  status_unverified: 'compare.status.unverified',
};

const URGENCY_BORDER: Record<string, string> = {
  urgent: 'before:absolute before:inset-y-0 before:left-0 before:w-1 before:bg-red-400 before:rounded-l-2xl',
  soon: 'before:absolute before:inset-y-0 before:left-0 before:w-1 before:bg-amber-400 before:rounded-l-2xl',
  passed: 'before:absolute before:inset-y-0 before:left-0 before:w-1 before:bg-gray-300 before:rounded-l-2xl',
};

export default function MatchCard({ detailHref, isViewed, onViewOpportunity, match, profile, onDraftEmail, draftEmailReady = false, onOpenResume, isFavorited, onToggleFavorite, favoritePending, favSaveError, onRetryFavSave, interaction, onTrackInteraction, trackPending, trackSaveError, onRetryTrackSave, ownerReady = false, ownerScopeKey = null, isNew, feedbackVerdict, onFeedback, position }: MatchCardProps) {
  const [expanded, setExpanded] = useState(false);
  const [gaps, setGaps] = useState<GapAnalysis | null>(null);
  const [gapLoading, setGapLoading] = useState(false);
  const [gapError, setGapError] = useState<unknown>(null);
  // R71 PR-2: local tailor-modal state — parent doesn't need to know.
  // We only mount the heavy modal once the user clicks the CTA, and
  // the button itself only renders when a profile exists (the route
  // would still work without one, but the tailor UX without a profile
  // is empty).
  const [tailorOpen, setTailorOpen] = useState(false);
  const [renovationOpen, setRenovationOpen] = useState(false);
  const resumeCloseRequest = useRef<ModalCloseRequest | null>(null);
  const registerResumeCloseRequest = useCallback((request: ModalCloseRequest | null) => {
    resumeCloseRequest.current = request;
  }, []);
  useResultModalHistory(tailorOpen || renovationOpen, () => {
    setTailorOpen(false);
    setRenovationOpen(false);
  }, ownerScopeKey, () => {
    if (renovationOpen && resumeCloseRequest.current) return resumeCloseRequest.current();
    setTailorOpen(false);
    setRenovationOpen(false);
    return true;
  });

  const { t, locale } = useT();
  // The served English lines, or the zh lines rendered from their keys (M107).
  const fitLines = localizeMatchReasons(locale, match.reasons_fit, match.reasons_fit_keys);
  const gapLines = localizeMatchReasons(locale, match.reasons_gap, match.reasons_gap_keys);

  const { opportunity: opp } = match;
  // Three kinds, not two. `!isFaculty` treated an unreviewed source_type as a
  // listing, so a record we have never confirmed IS one showed a pay badge, a
  // deadline countdown, "New", and application requirements — every term of an
  // offer, on a row whose type we cannot vouch for. Being actionable is not
  // the same as being a confirmed listing.
  const recordKind = opportunityRecordKind(opp);
  const isFaculty = recordKind === 'faculty_contact';
  const isConfirmedListing = recordKind === 'listing';
  // Two independent facts, and every term of an offer needs both of them.
  // Kind alone still printed a pay badge, an audience chip and a deadline
  // countdown on a posting the server had already stopped calling actionable
  // — the card said "closed" nowhere and "$32/hr, due Friday" twice. The CSV
  // export already draws the line exactly here (lib/match-utils `openListing`);
  // this is the card agreeing with the spreadsheet it exports.
  const posture = targetPosture(opp);
  const isCurrentListing = isConfirmedListing && posture === 'actionable';
  const facultyUnavailable = isFaculty
    && opp.faculty_availability_status === 'not_accepting_undergraduates';
  const statusReason = posture === 'actionable' ? null : targetStatusReason(opp);
  // Skipped only where a badge below already states this exact sentence.
  const showStatusReason = statusReason !== null
    && !(statusReason === 'faculty_not_accepting' && facultyUnavailable)
    && !(statusReason === 'record_kind_unverified' && !isConfirmedListing && !isFaculty);
  const compensation = cleanCompensation(opp.compensation_details);
  const tier = getBucketLabel(match.bucket, t);
  const effectiveIntl = facultySafeInternational(opp) ?? 'unknown';
  const intl = getIntlBadge(effectiveIntl, t, opp.international_attribution, opp.international_basis);
  const paid = getPaidBadge(opp.paid, t, opp.paid_attribution);
  // Home-campus records get no chip (the majority — avoid noise); only
  // open/unknown/foreign-campus records carry the host+audience chip. Who may
  // apply is a term of an application, so a target with no current application
  // has no audience to state — including a faculty row, whose `audience` came
  // from the collector and was never about an opening.
  const scopeChip = isCurrentListing
    ? scopeChipFor(opp, homeSchoolOf(profile ?? null))
    : null;
  // Urgency is a claim about an application window. Only a record we have
  // confirmed IS an application, and still call live, makes it.
  const urgency = !isCurrentListing
    ? null
    : getDeadlineUrgency(
        opp.deadline,
        undefined,
        opp.deadline_is_estimate ?? undefined,
      );
  const urgencyBorder = urgency ? URGENCY_BORDER[urgency] ?? '' : '';

  // A faculty record's application_url is a directory page, not an application
  // form. Keep drafting and opening that page as separate actions: neither one
  // proves contact, and the page must never be labelled "Apply now".
  // opportunityApplicationUrl folds in both facts: the record must be a
  // listing AND the server must still call it actionable. Faculty rows and
  // closed listings therefore fall through to the source link below.
  const applyUrl = opportunityApplicationUrl(opp);
  const opening = isCurrentListing ? pendingApplicationOpening(opp) : null;
  const facultyPageUrl = isFaculty ? opportunitySourceUrl(opp) : undefined;
  const facultyDirectory = isFaculty && !facultyPageUrl ? facultyDirectoryUrl(opp) : undefined;
  const sourcePageUrl = !isFaculty && !applyUrl ? opportunitySourceUrl(opp) : undefined;
  const showApplyNow = !!applyUrl;
  const facultyPageIsPrimary = facultyPageLeads(opp, facultyPageUrl || facultyDirectory, posture === 'actionable');
  const emailIsPrimary = (isFaculty || !showApplyNow) && !facultyPageIsPrimary;
  // The person's own page is the "Faculty page"; a roster they are listed on is
  // named as the department directory. It leads the actions only when there is
  // no confirmed contact to draft to; otherwise it is the secondary link.
  const facultyLink = isFaculty && (facultyPageUrl || facultyDirectory) ? (
    <a
      href={facultyPageUrl || facultyDirectory}
      target="_blank"
      rel="noopener noreferrer"
      className={facultyPageIsPrimary
        ? 'inline-flex items-center gap-2 px-5 py-2.5 text-[13px] font-semibold text-white bg-indigo-600 rounded-xl hover:bg-indigo-700 shadow-sm hover:shadow transition-all duration-200'
        : 'inline-flex items-center gap-2 px-4 py-2 text-[13px] font-medium text-gray-600 bg-black/[0.04] rounded-xl hover:bg-black/[0.08] transition-colors duration-200'}
    >
      <ExternalLink className="w-3.5 h-3.5" />
      {t(facultyPageUrl ? 'card.viewFacultyPage' : 'card.viewDepartmentDirectory')}
    </a>
  ) : null;
  // The page's résumé editor (onOpenResume) opens on the same check as a
  // draft; the card's own fallback editor needs only the owner.
  const renovateReady = ownerReady && (!onOpenResume || draftEmailReady);

  return (
    <>
    <div className={`relative bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] hover:shadow-[0_4px_20px_rgba(0,0,0,0.08)] transition-shadow duration-300 overflow-hidden ${urgencyBorder}`}>
      <div className="p-4 sm:p-6">
          <div className="flex items-start justify-between gap-4 mb-3">
          <div className="flex-1 min-w-0">
            <div className="flex items-start gap-2">
              {onToggleFavorite && (
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); onToggleFavorite(opp.id); }}
                  disabled={favoritePending}
                  aria-busy={favoritePending}
                  className="mt-0.5 shrink-0 p-1 -ml-1 rounded-lg hover:bg-amber-50 transition-colors duration-200 disabled:opacity-50 disabled:cursor-wait"
                  aria-label={t(isFavorited ? 'detail.favoriteRemove' : 'detail.favoriteAdd')}
                >
                  <Star className={`w-4 h-4 transition-colors duration-200 ${isFavorited ? 'fill-amber-400 text-amber-400' : 'text-gray-300 hover:text-amber-300'}`} />
                </button>
              )}
              <h3 className="text-[17px] font-semibold text-gray-900 leading-snug line-clamp-2">
                <Link
                  href={detailHref ?? `/opportunities/${encodeURIComponent(opp.id)}`}
                  prefetch={false}
                  onClick={e => { e.stopPropagation(); onViewOpportunity?.(opp.id); }}
                  onAuxClick={e => { if (e.button === 1) onViewOpportunity?.(opp.id); }}
                  className="hover:text-indigo-600 focus:outline-none focus-visible:underline decoration-indigo-500 underline-offset-4 transition-colors"
                >
                  {opp.title}
                </Link>
              </h3>
            </div>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mt-2 text-[12px] sm:text-[13px] text-gray-500">
              {isViewed && <span data-testid="match-viewed" className="text-gray-600">{t('card.viewed')}</span>}
              {opp.organization && (
                <span className="inline-flex items-center gap-1 min-w-0">
                  <Building2 className="w-3.5 h-3.5 shrink-0" />
                  <span className="truncate max-w-[180px] sm:max-w-none">{opp.organization}</span>
                </span>
              )}
              {/* A listing located only by its host school's city shows no
                  pin: the school's location is not where the work happens. */}
              {opp.location && (isFaculty || opp.location_attribution !== 'institution') && (
                <span className="inline-flex items-center gap-1 min-w-0">
                  <MapPin className="w-3.5 h-3.5 shrink-0" />
                  <span className="truncate max-w-[160px] sm:max-w-none">
                    {isFaculty
                      ? t('card.facultyAffiliationLocation', { location: opp.location })
                      : opp.location_attribution === 'inferred'
                        ? t('detail.locationInferred', { location: opp.location })
                        : opp.location}
                  </span>
                </span>
              )}
            </div>
          </div>
          <Badge variant={tier.variant} dot>
            {tier.label}
          </Badge>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 mb-5">
          {isCurrentListing && isNew && (
            <Badge variant="orange" dot>
              <BellRing className="w-3 h-3" />
              {t('results.newMatchBadge')}
            </Badge>
          )}
          {isCurrentListing && isNewPosting(opp) && (
            <Badge variant="green" dot>{t('badges.new')}</Badge>
          )}
          {/* The type is the record's own claim about what it is, and we
              publish it only where it describes something still on offer. An
              unreviewed record gets a badge saying exactly that instead; a
              closed one gets its reason below. */}
          {isCurrentListing && <Badge variant="indigo">{typeLabel(opp.opportunity_type, t)}</Badge>}
          {!isConfirmedListing && !isFaculty && (
            <Badge variant="gray">{t('card.recordTypeUnconfirmed')}</Badge>
          )}
          {/* Why this target is not one to act on. Without it a closed listing
              said so nowhere at all: its only signal used to be the red
              "Deadline passed" countdown, which is itself an offer term and no
              longer renders. */}
          {showStatusReason && statusReason && (
            <Badge variant="red">{t(CARD_STATUS_KEY[statusReason])}</Badge>
          )}
          {isFaculty && statusReason !== 'inactive' && !facultyUnavailable && opp.faculty_availability_status !== 'research_inactive' && (
            <Badge variant="orange">{t(facultyOutreachLabel(opp))}</Badge>
          )}
          {isFaculty && opp.faculty_availability_status === 'not_accepting_undergraduates' && (
            <Badge variant="red">{t('card.facultyNotAcceptingUndergraduates')}</Badge>
          )}
          {isFaculty && opp.faculty_availability_status === 'research_inactive' && (
            <Badge variant="red">{t('card.facultyResearchInactive')}</Badge>
          )}
          {/* Who may apply, and whether it pays, are terms of an application.
              A record whose type we have not confirmed — or that we no longer
              call live — has no application to state terms for. */}
          {isCurrentListing && (
            <Badge variant={intl.variant} dot>
              <Globe className="w-3 h-3" />
              {intl.label}
            </Badge>
          )}
          {isCurrentListing && (
            <Badge variant={paid.variant} dot>
              <DollarSign className="w-3 h-3" />
              {paid.label}
            </Badge>
          )}
          {RELEASE_SCOPE.professorSignals && <ResponsivenessBadge opportunityId={opp.id} />}
          {opp.source && <Badge variant="gray">{sourceLabel(opp.source, t)}</Badge>}
          {scopeChip && (
            <Badge variant={scopeChip.kind === 'open' ? 'green' : 'gray'} dot>
              {scopeChipText(scopeChip, t)}
            </Badge>
          )}
          {isCurrentListing && opp.deadline && (() => {
            // An estimated date (NSF projected deadlines) must never yield a
            // confident "Deadline passed" / countdown claim — always the
            // neutral gray date with an explicit estimate marker.
            if (opp.deadline_is_estimate) {
              const marker = opp.opportunity_type === 'summer_program'
                ? `${t('badges.estimated')} · ${t('badges.deadlineToCheck')}`
                : t('badges.estimated');
              return <Badge variant="gray"><Clock className="w-3 h-3" />{`${opp.deadline} · ${marker}`}</Badge>;
            }
            const dl = new Date(opp.deadline + 'T00:00:00');
            const now = new Date();
            const daysLeft = Math.ceil((dl.getTime() - now.getTime()) / 86400000);
            if (daysLeft < 0) return <Badge variant="red"><Clock className="w-3 h-3" />{t('badges.deadlinePassed')}</Badge>;
            if (daysLeft <= 14) return <Badge variant="orange"><Clock className="w-3 h-3" />{t('badges.dueInDays', { count: daysLeft })}</Badge>;
            return <Badge variant="gray"><Clock className="w-3 h-3" />{opp.deadline}</Badge>;
          })()}
          {/* The ranker keeps a program without a confirmed date out of High
              Priority; the card says why. */}
          {isCurrentListing && opp.opportunity_type === 'summer_program' && !opp.deadline && (
            <Badge variant="gray"><Clock className="w-3 h-3" />{t(opp.deadline_note_rolling ? 'badges.rolling' : 'badges.deadlineToCheck')}</Badge>
          )}
          {opening && (
            <Badge variant="blue"><Clock className="w-3 h-3" />{t('badges.applicationsOpenOn', { date: opening.text })}</Badge>
          )}
        </div>

        {match.ai_reason && (
          <p className="flex items-start gap-2 mb-3 text-[13px] leading-relaxed text-indigo-900/80 bg-indigo-50/60 rounded-xl px-3 py-2">
            <Sparkles className="w-3.5 h-3.5 text-indigo-400 mt-0.5 shrink-0" />
            <span>{match.ai_reason}</span>
          </p>
        )}

        {/* Publication trust boundary: a paper renders only with explicitly
            verified attribution. The backend already serves verified-only,
            but stale caches / older payloads must fail closed here too. */}
        {opp.publication_attribution_status === 'verified_author_id' &&
          opp.recent_works?.[0]?.title && (
          <p className="flex items-center gap-1.5 mb-4 text-[12px] text-gray-500 min-w-0">
            <FileText className="w-3 h-3 shrink-0 text-gray-300" />
            <span className="truncate">
              {t('card.recentWork')}: {opp.recent_works[0].title}
              {opp.recent_works[0].year ? ` (${opp.recent_works[0].year})` : ''}
            </span>
          </p>
        )}

        {isCurrentListing && (compensation || opp.duration || opp.application?.requires_resume === 'yes' || opp.application?.requires_recommendation === 'yes') && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-gray-500 mb-4">
            {compensation && (
              <span className="inline-flex items-center gap-1">
                <DollarSign className="w-3 h-3 text-emerald-400" />
                {/* A program spec's prose its page does not state is ours. */}
                {opp.compensation_attribution === 'inferred'
                  ? t('card.compensationInferred', { compensation })
                  : compensation}
              </span>
            )}
            {opp.duration && (
              <span className="inline-flex items-center gap-1">
                <Clock className="w-3 h-3 text-indigo-400" />
                {opp.duration}
              </span>
            )}
            {opp.application?.requires_resume === 'yes' && (
              <span className="inline-flex items-center gap-1">
                <FileText className="w-3 h-3 text-orange-400" />
                {t('card.resumeRequired')}
              </span>
            )}
            {opp.application?.requires_recommendation === 'yes' && (
              <span className="inline-flex items-center gap-1">
                <Mail className="w-3 h-3 text-violet-400" />
                {t('card.recLetterNeeded')}
              </span>
            )}
          </div>
        )}

        <div className="flex items-center gap-3 mb-4">
          <span className="text-xs font-medium text-gray-500 uppercase tracking-wider w-14 shrink-0">
            {t('card.matchLabel')}
          </span>
          <div className="flex-1">
            <ScoreBar score={match.final_score} size="md" bucket={match.bucket} />
          </div>
          {onFeedback && (
            <div className="flex items-center gap-0.5 shrink-0">
              <span className="hidden sm:inline text-[11px] text-gray-500 mr-1">
                {t('card.feedback.prompt')}
              </span>
              <button
                type="button"
                onClick={() => onFeedback(opp.id, feedbackVerdict === 'up' ? null : 'up', { bucket: match.bucket, finalScore: match.final_score, position })}
                disabled={!ownerReady}
                aria-label={t('card.feedback.up')}
                aria-pressed={feedbackVerdict === 'up'}
                className={`p-1 rounded-lg transition-colors duration-200 ${feedbackVerdict === 'up' ? 'text-emerald-500 bg-emerald-50' : 'text-gray-300 hover:text-emerald-400 hover:bg-emerald-50'}`}
              >
                <ThumbsUp className={`w-3.5 h-3.5 ${feedbackVerdict === 'up' ? 'fill-emerald-200' : ''}`} />
              </button>
              <button
                type="button"
                onClick={() => onFeedback(opp.id, feedbackVerdict === 'down' ? null : 'down', { bucket: match.bucket, finalScore: match.final_score, position })}
                disabled={!ownerReady}
                aria-label={t('card.feedback.down')}
                aria-pressed={feedbackVerdict === 'down'}
                className={`p-1 rounded-lg transition-colors duration-200 ${feedbackVerdict === 'down' ? 'text-red-500 bg-red-50' : 'text-gray-300 hover:text-red-400 hover:bg-red-50'}`}
              >
                <ThumbsDown className={`w-3.5 h-3.5 ${feedbackVerdict === 'down' ? 'fill-red-200' : ''}`} />
              </button>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {facultyPageIsPrimary && facultyLink}
          {showApplyNow ? (
            <a
              href={applyUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 px-5 py-2.5 text-[13px] font-semibold text-white bg-emerald-700 rounded-xl hover:bg-emerald-800 shadow-sm hover:shadow transition-all duration-200"
            >
              <ExternalLink className="w-3.5 h-3.5" />
              {t('card.applyNow')}
            </a>
          ) : null}
          {posture === 'actionable' && !facultyUnavailable && (
            <button
              type="button"
              onClick={() => { if (draftEmailReady && posture === 'actionable') { onViewOpportunity?.(opp.id); onDraftEmail(opp.id); } }}
              disabled={!draftEmailReady}
              aria-busy={!draftEmailReady}
              className={`inline-flex items-center gap-2 px-4 py-2 text-[13px] font-semibold rounded-xl transition-all duration-200 disabled:opacity-50 disabled:cursor-wait ${
                emailIsPrimary
                  ? 'text-white bg-indigo-600 hover:bg-indigo-700 shadow-sm hover:shadow px-5 py-2.5'
                  : 'text-gray-600 bg-black/[0.04] hover:bg-black/[0.08]'
              }`}
            >
              <Mail className="w-3.5 h-3.5" />
              {/* This action only opens a draft. It never proves that a message
                  was sent, even for a faculty contact profile. */}
              {t('card.draftEmail')}
            </button>
          )}
          {profile && posture === 'actionable' && (
            <button
              type="button"
              // The posture check is repeated in the handler on purpose: a
              // control that is merely not rendered is safe, but a callback
              // reachable some other way (a retained ref, a future refactor
              // that keeps the button and disables it) must refuse too.
              onClick={() => { if (ownerReady && posture === 'actionable') { onViewOpportunity?.(opp.id); setTailorOpen(true); } }}
              disabled={!ownerReady}
              aria-busy={!ownerReady}
              className="inline-flex items-center gap-2 px-4 py-2 text-[13px] font-medium text-indigo-600 bg-indigo-50 rounded-xl hover:bg-indigo-100 disabled:opacity-50 disabled:cursor-wait transition-colors duration-200"
            >
              <Sparkles className="w-3.5 h-3.5" />
              {t('card.tailorResume')}
            </button>
          )}
          {RELEASE_SCOPE.resumeRenovate && profile && posture === 'actionable' && (
            <button
              type="button"
              onClick={() => { if (renovateReady && posture === 'actionable') { onViewOpportunity?.(opp.id); if (onOpenResume) onOpenResume(opp.id); else setRenovationOpen(true); } }}
              disabled={!renovateReady}
              aria-busy={!renovateReady}
              className="inline-flex items-center gap-2 px-4 py-2 text-[13px] font-medium text-fuchsia-700 bg-fuchsia-50 rounded-xl hover:bg-fuchsia-100 disabled:opacity-50 disabled:cursor-wait transition-colors duration-200"
            >
              <FileText className="w-3.5 h-3.5" />
              {t('card.renovateResume')}
            </button>
          )}
          {/* Non-faculty with no apply portal: "Details". */}
          {facultyLink ? !facultyPageIsPrimary && facultyLink : sourcePageUrl ? (
            <a
              href={sourcePageUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 px-4 py-2 text-[13px] font-medium text-gray-600 bg-black/[0.04] rounded-xl hover:bg-black/[0.08] transition-colors duration-200"
            >
              <FileText className="w-3.5 h-3.5" />
              {t('card.viewDetails')}
            </a>
          ) : null}
          {onTrackInteraction && (
            <InteractionStatusMenu
              opportunityId={opp.id}
              opportunityTitle={opp.title}
              interaction={interaction}
              onTrackInteraction={onTrackInteraction}
              disabled={trackPending}
            />
          )}
        </div>

        {/* Per-card save failures — see favSaveErrors/trackSaveErrors in
            use-results-interactions.ts. Each id owns its own error/retry;
            a different card's success or failure never touches this one. */}
        {favSaveError && (
          <p role="alert" className="mt-2 flex items-center gap-1.5 text-[11px] text-red-700">
            {t('results.favSaveError')}
            <button
              type="button"
              onClick={() => onRetryFavSave?.(opp.id)}
              className="font-semibold text-indigo-600 hover:text-indigo-700"
            >
              {t('common.retry')}
            </button>
          </p>
        )}
        {trackSaveError && (
          <p role="alert" className="mt-2 flex items-center gap-1.5 text-[11px] text-red-700">
            {t('results.trackSaveError')}
            <button
              type="button"
              onClick={() => onRetryTrackSave?.(opp.id)}
              className="font-semibold text-indigo-600 hover:text-indigo-700"
            >
              {t('common.retry')}
            </button>
          </p>
        )}
      </div>

      <div className="border-t border-black/[0.04]">
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          className="flex items-center justify-between w-full px-4 sm:px-6 py-3 text-[13px] font-medium text-gray-500 hover:text-gray-600 transition-colors duration-300"
        >
          <span>{expanded ? t('card.hideDetails') : t('card.showDetails')}</span>
          <ChevronDown
            className={`w-4 h-4 transition-transform duration-300 ${expanded ? 'rotate-180' : ''}`}
          />
        </button>

        {expanded && (
          <div className="px-4 sm:px-6 pb-5 sm:pb-6 space-y-5 animate-in">
            {fitLines.length > 0 && (
              <div>
                <h4 className="text-xs font-semibold text-emerald-700 uppercase tracking-widest mb-2.5">
                  {t('card.whyItFits')}
                </h4>
                <ul className="space-y-2">
                  {fitLines.map((s, i) => (
                    <li key={i} className="flex items-start gap-2.5 text-[13px] text-gray-600 leading-relaxed">
                      <CheckCircle2 className="w-4 h-4 text-emerald-400 mt-0.5 shrink-0" />
                      <span>{s}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {gapLines.length > 0 && (
              <div>
                <h4 className="text-xs font-semibold text-amber-700 uppercase tracking-widest mb-2.5">
                  {t('card.potentialConcerns')}
                </h4>
                <ul className="space-y-2">
                  {gapLines.map((c, i) => (
                    <li key={i} className="flex items-start gap-2.5 text-[13px] text-gray-600 leading-relaxed">
                      <AlertTriangle className="w-4 h-4 text-amber-400 mt-0.5 shrink-0" />
                      <span>{c}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <MatchUnknowns fields={match.unknowns} currentListing={isCurrentListing} />

            {match.next_steps.length > 0 && (
              <div>
                <h4 className="text-xs font-semibold text-indigo-600 uppercase tracking-widest mb-2.5">
                  {t('card.nextSteps')}
                </h4>
                <ul className="space-y-2">
                  {localizeMatchReasons(locale, match.next_steps, match.next_step_keys).map((n, i) => (
                    <li key={i} className="flex items-start gap-2.5 text-[13px] text-gray-600 leading-relaxed">
                      <ArrowRight className="w-4 h-4 text-indigo-400 mt-0.5 shrink-0" />
                      <span>{n}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {isCurrentListing && opp.eligibility?.skills_required?.length > 0 && (
              <div className="pt-1">
                <h4 className="text-xs font-semibold text-indigo-600 uppercase tracking-widest mb-2">
                  {t(opp.skills_attribution === 'inferred' ? 'favorites.skillsMentioned' : 'favorites.requiredSkills')}
                </h4>
                <div className="flex flex-wrap gap-1.5">
                  {opp.eligibility?.skills_required?.map((skill) => (
                    <span key={skill} className="px-2.5 py-1 rounded-lg bg-indigo-50 text-indigo-700 text-[12px] font-medium">
                      {skill}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {RELEASE_SCOPE.roadmap && profile && posture === 'actionable' && !gaps && (
              <button
                type="button"
                disabled={gapLoading}
                onClick={async () => {
                  // The server refuses this target with a 409 anyway; not
                  // calling is the difference between a clean no-op and a
                  // spinner that ends in an error the user cannot act on.
                  if (posture !== 'actionable') return;
                  setGapLoading(true);
                  setGapError(null);
                  try {
                    const data = await getGapAnalysis(profile, opp.id);
                    setGaps(data);
                  } catch (error) { setGapError(error); }
                  finally { setGapLoading(false); }
                }}
                className="inline-flex items-center gap-2 px-4 py-2 text-[12px] font-medium text-teal-700 bg-teal-50 rounded-xl hover:bg-teal-100 transition-colors"
              >
                {gapLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <BookOpen className="w-3.5 h-3.5" />}
                {gapLoading ? 'Analyzing...' : 'Show preparation plan'}
              </button>
            )}

            {RELEASE_SCOPE.roadmap && profileInputMessage(gapError, t) && <p role="alert" className="text-sm text-amber-700">{profileInputMessage(gapError, t)}</p>}
            {RELEASE_SCOPE.roadmap && gaps && (
              <div className="space-y-4 pt-1">
                {gaps.missing_skills.length > 0 && (
                  <div>
                    <h4 className="text-xs font-semibold text-red-600 uppercase tracking-widest mb-2">
                      {t('card.skillsToLearn')}
                    </h4>
                    <div className="flex flex-wrap gap-1.5">
                      {gaps.missing_skills.map((s) => (
                        <span key={s} className="px-2.5 py-1 rounded-lg bg-red-50 text-red-700 text-[12px] font-medium">{s}</span>
                      ))}
                    </div>
                  </div>
                )}

                {gaps.suggested_coursework.length > 0 && (
                  <div>
                    <h4 className="text-xs font-semibold text-teal-700 uppercase tracking-widest mb-2">
                      {t('card.recommendedCourses')}
                    </h4>
                    <div className="flex flex-wrap gap-1.5">
                      {gaps.suggested_coursework.map((c) => (
                        <span key={c} className="px-2.5 py-1 rounded-lg bg-teal-50 text-teal-700 text-[12px] font-medium">{c}</span>
                      ))}
                    </div>
                  </div>
                )}

                {gaps.preparation_timeline.length > 0 && (
                  <div>
                    <h4 className="text-xs font-semibold text-violet-600 uppercase tracking-widest mb-2">
                      {t('card.preparationTimeline')}
                    </h4>
                    <div className="space-y-1.5">
                      {gaps.preparation_timeline.map((item) => (
                        <div key={item.skill} className="flex items-center gap-3 text-[13px]">
                          <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${item.priority === 'high' ? 'bg-red-400' : 'bg-amber-400'}`} />
                          <span className="font-medium text-gray-700">{item.skill}</span>
                          <span className="text-gray-500">—</span>
                          <span className="text-gray-500">{item.estimated_time}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {gaps.resume_tips.length > 0 && (
                  <div>
                    <h4 className="text-xs font-semibold text-orange-700 uppercase tracking-widest mb-2">
                      Resume tips
                    </h4>
                    <ul className="space-y-1.5">
                      {gaps.resume_tips.map((tip, i) => (
                        <li key={i} className="text-[13px] text-gray-600 leading-relaxed pl-4 relative before:content-['•'] before:absolute before:left-0 before:text-orange-400">
                          {tip}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {gaps.missing_skills.length === 0 && gaps.suggested_coursework.length === 0 && (
                  <p className="text-[13px] text-emerald-700 flex items-center gap-2">
                    <CheckCircle2 className="w-4 h-4" />
                    Your profile already covers the requirements for this position.
                  </p>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
    {/* Not mounted at all for a historical or unverified target. A modal that
        exists but is closed still ships its effects, its prefetches and a
        `isOpen` prop one state change away from opening. */}
    {profile && posture === 'actionable' && (
      <TailorModal
        target={opp}
        isOpen={tailorOpen}
        onClose={() => setTailorOpen(false)}
        profile={profile}
        opportunityId={opp.id}
        opportunityTitle={opp.title}
        ownerReady={ownerReady}
        ownerScopeKey={ownerScopeKey}
      />
    )}
    {!onOpenResume && RELEASE_SCOPE.resumeRenovate && profile && posture === 'actionable' && (
      <ResumeRenovationModal
        isOpen={renovationOpen}
        onClose={() => setRenovationOpen(false)}
        profile={profile}
        opportunity={opp}
        onCloseRequestChange={registerResumeCloseRequest}
      />
    )}
    </>
  );
}

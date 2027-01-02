'use client';

import { useCallback, useId, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import Link from 'next/link';
import {
  BellRing, ChevronDown, Clock, ExternalLink, FileText, Globe, Mail, Sparkles, Star, ThumbsDown, ThumbsUp,
} from 'lucide-react';
import Badge from './Badge';
import MatchCardDetails from './MatchCardDetails';
import { MORE_ITEM_CLASS, MoreMenu } from './MoreMenu';
import ResponsivenessBadge from './ResponsivenessBadge';
import { InteractionStatusMenu } from './InteractionStatusMenu';
import type { MatchResult, ProfileData } from '@/lib/types';
import type { InteractionType } from '@/lib/supabase';
import type { MatchVerdict, MatchFeedbackContext } from '@/lib/match-feedback';
import { useT } from '@/i18n/client';
import { facultyBasis, facultyReason, isMajorsDepartment, isTopic, studentTopics } from '@/lib/match-basis';
import { localizeMatchReasons } from '@/lib/match-reasons';
import { deadlineTerm, internationalTerm, listedBy, payTerm, type TermTone } from '@/lib/program-terms';
import { typeLabel } from '@/app/results/types';
import { homeSchoolOf, scopeChipFor, type ScopeChip } from '@/lib/discovery-scope';
import { getDeadlineUrgency, opportunityRecordKind, readableTitle } from '@/lib/match-utils';
import {
  opportunityApplicationUrl,
  facultyDirectoryUrl,
  opportunitySourceUrl,
  pendingApplicationOpening,
  targetPosture,
  targetStatusReason,
  type TargetStatusReason,
} from '@/lib/target-truth';
import { facultyPageLeads } from '@/lib/record-kind';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { useResultModalHistory, type ModalCloseRequest } from '@/app/results/use-result-modal-history';

// R71 PR-2: client-only modal (matches ColdEmailModal SSR-disabled pattern
// to keep this card a server-cheap leaf until the user opens the panel).
const TailorModal = dynamic(() => import('./CheckedTailorModal'), { ssr: false });
const ResumeRenovationModal = dynamic(() => import('./ResumeWorkspaceModal'), { ssr: false });

export interface MatchCardProps {
  detailHref?: string;
  isViewed?: boolean;
  onViewOpportunity?: (id: string) => void;
  match: MatchResult;
  /** The topics the small model added to the student's for this list. */
  addedTopics?: readonly string[];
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
  /** Say the tier on the row: the list on screen mixes tiers. */
  showTier?: boolean;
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

function isNewPosting(opp: MatchResult['opportunity']): boolean {
  const posted = opp.posted_date;
  if (!posted) return false;
  const diff = Date.now() - new Date(posted).getTime();
  return diff < 14 * 86400000;
}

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
  urgent: 'before:absolute before:inset-y-0 before:left-0 before:w-1 before:bg-red-400 before:rounded-l-xl',
  soon: 'before:absolute before:inset-y-0 before:left-0 before:w-1 before:bg-amber-400 before:rounded-l-xl',
  passed: 'before:absolute before:inset-y-0 before:left-0 before:w-1 before:bg-gray-300 before:rounded-l-xl',
};

const TERM_CLASS: Record<TermTone, string> = {
  good: 'text-emerald-700', bad: 'text-red-700', check: 'text-amber-800', plain: 'text-gray-600',
};

// Which of a listing's reasons says best why it is here: the student's own
// topics and work first, then skills, then the major.
const WHY_KEYS = [
  'interest_lab_work', 'interest_their_work', 'interests_match', 'interests_match_ours', 'interests_lab_focus', 'interests_lab_ours',
  'interests_added', 'interests_added_ours', 'added_lab_ours', 'added_lab_focus',
  'experience_topic_method', 'experience_method', 'skills_fit_required', 'skills_fit', 'skills_preferred', 'skills_mentioned',
  'major_direct', 'major_close', 'major_may_fit', 'major_may_relate', 'major_field_may_fit', 'major_field_may_relate', 'major_all', 'major_all_listing',
  'year_accepts', 'year_may_fit',
];
const CLOSE_DEPARTMENT_KEYS = new Set(['major_department_aligns', 'major_department_related']);

const PRIMARY = 'inline-flex items-center justify-center gap-1.5 min-h-11 sm:min-h-9 px-2.5 sm:px-3.5 text-[13px] font-semibold text-white rounded-lg shadow-sm disabled:opacity-50 disabled:cursor-wait focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-indigo-500 transition-colors';
const SECONDARY = 'inline-flex items-center justify-center gap-1.5 min-h-11 sm:min-h-9 px-2.5 sm:px-3 text-[13px] font-medium text-gray-700 bg-black/[0.04] rounded-lg hover:bg-black/[0.08] disabled:opacity-50 disabled:cursor-wait focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors';

export default function MatchCard({ detailHref, isViewed, onViewOpportunity, match, addedTopics, profile, onDraftEmail, draftEmailReady = false, onOpenResume, isFavorited, onToggleFavorite, favoritePending, favSaveError, onRetryFavSave, interaction, onTrackInteraction, trackPending, trackSaveError, onRetryTrackSave, ownerReady = false, ownerScopeKey = null, isNew, feedbackVerdict, onFeedback, position, showTier }: MatchCardProps) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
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
  const tier = getBucketLabel(match.bucket, t);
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
  const facultyPageIsPrimary = facultyPageLeads(opp, facultyPageUrl || facultyDirectory, posture === 'actionable');
  // The person's own page is the "Faculty page"; a roster they are listed on is
  // named as the department directory. It leads the actions only when there is
  // no confirmed contact to draft to; otherwise it is the secondary link.
  const facultyLink = isFaculty && (facultyPageUrl || facultyDirectory) ? (
    <a
      href={facultyPageUrl || facultyDirectory}
      target="_blank"
      rel="noopener noreferrer"
      className={facultyPageIsPrimary ? `${PRIMARY} bg-indigo-600 hover:bg-indigo-700` : SECONDARY}
    >
      {t(facultyPageUrl ? 'card.viewFacultyPage' : 'card.viewDepartmentDirectory')}
      <ExternalLink className="hidden sm:block w-3.5 h-3.5" aria-hidden="true" />
    </a>
  ) : null;
  // The page's résumé editor (onOpenResume) opens on the same check as a
  // draft; the card's own fallback editor needs only the owner.
  const renovateReady = ownerReady && (!onOpenResume || draftEmailReady);

  // Why this row is here, in one line.
  const fitKeys = match.reasons_fit_keys?.length === match.reasons_fit.length ? match.reasons_fit_keys : [];
  const basis = isFaculty
    ? facultyBasis({
      researchAreas: opp.research_areas, keywords: opp.keywords, keywordsAttribution: opp.keywords_attribution,
      department: opp.department, name: opp.pi_name,
    }, studentTopics(profile?.research_interests), { topics: addedTopics, placed: match.model_placed })
    : null;
  const department = !fitKeys.some((line) => !!line && CLOSE_DEPARTMENT_KEYS.has(line.key)) ? null
    : isMajorsDepartment(opp.department, profile?.major) ? 'majorDepartment' : 'department';
  // The matcher names the interest it met as the student typed it, and that
  // can be a whole sentence.
  const whyKey = WHY_KEYS.find((key) => fitKeys.some((line) => line?.key === key
    && (line.params?.terms ?? line.params?.interest ?? '').split(', ').every((text) => !text || isTopic(text))));
  const reason = basis
    ? facultyReason(basis, department, t)
    : whyKey
      ? localizeMatchReasons(locale, match.reasons_fit, match.reasons_fit_keys)[fitKeys.findIndex((line) => line?.key === whyKey)]
      // The class years are the list's word, like the terms below them.
      + (whyKey === 'year_accepts' ? ` · ${listedBy(opp.source, t)}` : '')
      : null;

  const reasonLine = reason && (
    <span data-testid="match-reason" className="text-[13px] leading-snug text-gray-800 line-clamp-3 sm:line-clamp-2 [overflow-wrap:anywhere]">{reason}</span>
  );

  const international = !!profile?.is_international;
  const whoMayApply = isCurrentListing ? internationalTerm(opp, international, t) : null;
  const deadline = isCurrentListing ? deadlineTerm(opp, locale, t) : null;
  const isInternship = opp.opportunity_type === 'internship';
  // Every row of the student's own school would repeat its name.
  const otherSchool = !!opp.school && opp.school !== homeSchoolOf(profile ?? null);
  const who = isFaculty
    ? [readableTitle(opp.faculty_title), opp.department, (otherSchool || !opp.department) && opp.organization]
    : [
      opp.organization,
      // A listing located only by its host school's city shows no place: where
      // the school is, is not where the work happens.
      opp.location && opp.location_attribution !== 'institution'
        && (opp.location_attribution === 'inferred' ? t('detail.locationInferred', { location: opp.location }) : opp.location),
      isCurrentListing && opp.duration,
      isCurrentListing && payTerm(opp, t),
    ];

  const canDraft = posture === 'actionable' && !facultyUnavailable;
  const draftEmail = (className: string, onDone?: () => void) => (
    <button
      type="button"
      onClick={() => { if (draftEmailReady && posture === 'actionable') { onDone?.(); onViewOpportunity?.(opp.id); onDraftEmail(opp.id); } }}
      disabled={!draftEmailReady}
      aria-busy={!draftEmailReady}
      className={className}
    >
      <Mail className={onDone ? 'w-3.5 h-3.5' : 'hidden sm:block w-3.5 h-3.5'} aria-hidden="true" />
      {/* This action only opens a draft. It never proves that a message
          was sent, even for a faculty contact profile. */}
      {t('card.draftEmail')}
    </button>
  );
  // A program is applied to on its own page; writing to it is the exception.
  const draftOnRow = canDraft && (isFaculty || !applyUrl);

  const row = (
    <div className="flex flex-col gap-2 p-3 sm:flex-row sm:items-start sm:gap-4 sm:px-4">
      <div className="flex min-w-0 flex-1 items-start gap-1">
        {onToggleFavorite && (
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); onToggleFavorite(opp.id); }}
            disabled={favoritePending}
            aria-busy={favoritePending}
            className="-ml-2.5 -mt-2.5 grid h-11 w-11 shrink-0 place-items-center rounded-lg hover:bg-amber-50 sm:-ml-1.5 sm:-mt-1 sm:h-8 sm:w-8 transition-colors duration-200 disabled:opacity-50 disabled:cursor-wait focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
            aria-label={t(isFavorited ? 'detail.favoriteRemove' : 'detail.favoriteAdd')}
          >
            <Star className={`w-4 h-4 transition-colors duration-200 ${isFavorited ? 'fill-amber-400 text-amber-400' : 'text-gray-400 hover:text-amber-400'}`} />
          </button>
        )}
        <div className="min-w-0 flex-1 space-y-0.5">
          <div className="leading-snug [&>*+*]:mr-1.5 [&>*+*]:align-middle">
            <h3 className="inline text-[16px] font-semibold leading-snug text-gray-900">
              <Link
                href={detailHref ?? `/opportunities/${encodeURIComponent(opp.id)}`}
                prefetch={false}
                onClick={e => { e.stopPropagation(); onViewOpportunity?.(opp.id); }}
                onAuxClick={e => { if (e.button === 1) onViewOpportunity?.(opp.id); }}
                className="tap-area hover:text-indigo-600 focus:outline-none focus-visible:underline decoration-indigo-500 underline-offset-4 transition-colors"
              >
                {opp.title}
              </Link>
            </h3>{' '}
            {showTier && <Badge variant={tier.variant} className="!py-0.5">{tier.label}</Badge>}
            {isCurrentListing && isNew && (
              <Badge variant="orange" className="!py-0.5"><BellRing className="w-3 h-3" aria-hidden="true" />{t('results.newMatchBadge')}</Badge>
            )}
            {isCurrentListing && isNewPosting(opp) && <Badge variant="green" className="!py-0.5">{t('badges.new')}</Badge>}
            {/* Why this target is not one to act on. */}
            {showStatusReason && statusReason && (
              <Badge variant="red" className="!py-0.5">{t(CARD_STATUS_KEY[statusReason])}</Badge>
            )}
            {!isConfirmedListing && !isFaculty && (
              <Badge variant="gray" className="!py-0.5">{t('card.recordTypeUnconfirmed')}</Badge>
            )}
            {facultyUnavailable && <Badge variant="red" className="!py-0.5">{t('card.facultyNotAcceptingUndergraduates')}</Badge>}
            {isFaculty && opp.faculty_availability_status === 'research_inactive' && (
              <Badge variant="red" className="!py-0.5">{t('card.facultyResearchInactive')}</Badge>
            )}
            {RELEASE_SCOPE.professorSignals && <ResponsivenessBadge opportunityId={opp.id} />}
            {interaction && <Badge variant="indigo" className="!py-0.5" dot>{t(`detail.tracker.statusLabels.${interaction}`)}</Badge>}
            {isViewed && <span data-testid="match-viewed" className="text-[12px] text-gray-600">{t('card.viewed')}</span>}
          </div>
          <p className="text-[13px] leading-snug text-gray-600 line-clamp-2 sm:line-clamp-1">
            {who.filter(Boolean).join(' · ')}
          </p>
          {isCurrentListing && (
            <p className="flex flex-wrap gap-x-4 gap-y-0.5 text-[13px] leading-snug">
              {whoMayApply && (
                <span className={`inline-flex items-start gap-1 ${TERM_CLASS[whoMayApply.tone]}`}>
                  <Globe className="mt-0.5 w-3.5 h-3.5 shrink-0" aria-hidden="true" />{whoMayApply.text}
                </span>
              )}
              {deadline && (
                <span className={`inline-flex items-start gap-1 ${TERM_CLASS[deadline.tone]}`}>
                  <Clock className="mt-0.5 w-3.5 h-3.5 shrink-0" aria-hidden="true" />{deadline.text}
                </span>
              )}
              {opening && <span className="text-indigo-700">{t('badges.applicationsOpenOn', { date: opening.text })}</span>}
              {scopeChip && scopeChip.kind !== 'open' && (
                <span className="text-gray-600">{scopeChipText(scopeChip, t)}</span>
              )}
              {reasonLine}
            </p>
          )}
          {!isCurrentListing && reasonLine}
        </div>
      </div>

      <div className={`flex flex-wrap items-center gap-1.5 sm:shrink-0 sm:justify-end ${isFaculty ? 'sm:w-[17rem]' : 'sm:w-48'}`}>
        {facultyPageIsPrimary && facultyLink}
        {applyUrl && (
          <a
            href={applyUrl}
            target="_blank"
            rel="noopener noreferrer"
            className={`${PRIMARY} bg-emerald-700 hover:bg-emerald-800`}
          >
            {t(isInternship ? 'card.applyNow' : 'card.officialPage')}
            <ExternalLink className="w-3.5 h-3.5" aria-hidden="true" />
          </a>
        )}
        {draftOnRow && draftEmail(facultyPageIsPrimary ? SECONDARY : `${PRIMARY} bg-indigo-600 hover:bg-indigo-700`)}
        {facultyLink ? !facultyPageIsPrimary && facultyLink : sourcePageUrl ? (
          <a href={sourcePageUrl} target="_blank" rel="noopener noreferrer" className={SECONDARY}>
            {t('card.viewDetails')}
            <ExternalLink className="hidden sm:block w-3.5 h-3.5" aria-hidden="true" />
          </a>
        ) : null}
        <div className="ml-auto flex items-center sm:ml-0 sm:w-full sm:justify-end">
          <MoreMenu label={t('card.more')} ariaLabel={t('card.moreAria', { title: opp.title })}>
            {(close) => (
              <>
                {canDraft && !draftOnRow && draftEmail(MORE_ITEM_CLASS, close)}
                {profile && posture === 'actionable' && (
                  <button
                    type="button"
                    // The posture check is repeated in the handler on purpose: a
                    // control that is merely not rendered is safe, but a callback
                    // reachable some other way must refuse too.
                    onClick={() => { if (ownerReady && posture === 'actionable') { close(); onViewOpportunity?.(opp.id); setTailorOpen(true); } }}
                    disabled={!ownerReady}
                    aria-busy={!ownerReady}
                    className={MORE_ITEM_CLASS}
                  >
                    <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                    {t('card.tailorResume')}
                  </button>
                )}
                {RELEASE_SCOPE.resumeRenovate && profile && posture === 'actionable' && (
                  <button
                    type="button"
                    onClick={() => { if (renovateReady && posture === 'actionable') { close(); onViewOpportunity?.(opp.id); if (onOpenResume) onOpenResume(opp.id); else setRenovationOpen(true); } }}
                    disabled={!renovateReady}
                    aria-busy={!renovateReady}
                    className={MORE_ITEM_CLASS}
                  >
                    <FileText className="w-3.5 h-3.5" aria-hidden="true" />
                    {t('card.renovateResume')}
                  </button>
                )}
                {onTrackInteraction && (
                  <div className="px-1.5 py-1">
                    <InteractionStatusMenu
                      opportunityId={opp.id}
                      opportunityTitle={opp.title}
                      interaction={interaction}
                      onTrackInteraction={onTrackInteraction}
                      disabled={trackPending}
                    />
                  </div>
                )}
                {onFeedback && (
                  <div className="flex items-center gap-1 border-t border-gray-100 pl-3 pt-1 text-[13px] text-gray-600">
                    <span className="flex-1">{t('card.feedback.prompt')}</span>
                    {(['up', 'down'] as const).map((verdict) => {
                      const Thumb = verdict === 'up' ? ThumbsUp : ThumbsDown;
                      const chosen = feedbackVerdict === verdict;
                      return (
                        <button
                          key={verdict}
                          type="button"
                          onClick={() => onFeedback(opp.id, chosen ? null : verdict, { bucket: match.bucket, finalScore: match.final_score, position })}
                          disabled={!ownerReady}
                          aria-label={t(`card.feedback.${verdict}`)}
                          aria-pressed={chosen}
                          className={`grid h-11 w-11 place-items-center rounded-lg sm:h-9 sm:w-9 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors duration-200 ${
                            !chosen ? 'text-gray-500 hover:bg-gray-50'
                              : verdict === 'up' ? 'text-emerald-600 bg-emerald-50' : 'text-red-600 bg-red-50'
                          }`}
                        >
                          <Thumb className="w-4 h-4" aria-hidden="true" />
                        </button>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </MoreMenu>
          <button
            type="button"
            onClick={() => setExpanded(!expanded)}
            aria-expanded={expanded}
            aria-controls={expanded ? detailsId : undefined}
            className="inline-flex items-center justify-center gap-1 min-h-11 min-w-11 sm:min-h-8 sm:min-w-0 px-2 rounded-lg text-[12px] font-medium text-gray-600 hover:bg-black/[0.05] focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors"
          >
            <span className="sr-only sm:not-sr-only">{expanded ? t('card.hideDetails') : t('card.showDetails')}</span>
            <ChevronDown className={`w-4 h-4 transition-transform duration-300 ${expanded ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>
  );

  return (
    <>
    <div className={`relative bg-white rounded-xl shadow-[0_1px_6px_rgba(0,0,0,0.06)] hover:shadow-[0_3px_14px_rgba(0,0,0,0.09)] transition-shadow duration-300 has-[[data-more-panel]]:z-20 ${urgencyBorder}`}>
      {row}

      {/* Per-card save failures — see favSaveErrors/trackSaveErrors in
          use-results-interactions.ts. Each id owns its own error/retry;
          a different card's success or failure never touches this one. */}
      {favSaveError && (
        <p role="alert" className="flex items-center gap-1.5 px-4 pb-3 text-[12px] text-red-700">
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
        <p role="alert" className="flex items-center gap-1.5 px-4 pb-3 text-[12px] text-red-700">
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
      {expanded && (
        <MatchCardDetails
          id={detailsId}
          match={match}
          profile={profile}
          tier={tier}
          namesTopic={basis?.kind === 'names'}
          reasonOnRow={!basis ? whyKey : basis.kind === 'added' ? 'interests_added' : undefined}
        />
      )}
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

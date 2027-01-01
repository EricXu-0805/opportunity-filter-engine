'use client';

import dynamic from 'next/dynamic';
import { Suspense, useSyncExternalStore, type ReactNode } from 'react';
import { useSearchParams } from 'next/navigation';
import { resultSessionUrl, publicResultsUrl, RESULT_SESSION_PARAM } from '@/lib/result-session';
import Link from 'next/link';
import { ArrowLeft, ExternalLink } from 'lucide-react';
import { useCheckedWritingProfile } from '@/lib/use-checked-writing-profile';
import { useProfileRefresh } from '@/lib/use-profile-refresh';
import { useRetainedWritingProfile } from '@/lib/use-retained-writing-profile';
import ProfileRefreshBanner from '@/components/ProfileRefreshBanner';
import StorageStatusBanner from '@/components/StorageStatusBanner';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { useLocalStorageJSON } from '@/lib/use-local-storage-json';
import type { Opportunity, ProfileData } from '@/lib/types';
import { sourceLabel } from '@/app/results/types';
import type { SimilarOpportunity } from '@/lib/api-server';
import { useT } from '@/i18n/client';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { isNoSponsorshipListing, opportunityRecordKind } from '@/lib/match-utils';
import { canDeliverReminder } from '@/lib/reminders';
import { useSignedOut } from '@/lib/use-signed-out';
import { pendingApplicationOpening, targetPosture } from '@/lib/target-truth';
import { contactEmailBlock } from '@/lib/contact-instructions';
import ContactInstructionsPanel from '@/components/ContactInstructionsPanel';
import { readDate, readDetailFields, safeHttpUrl } from '@/lib/detail-fields';
import { localizedFacultyDescription } from '@/lib/faculty-profile-copy';

import { ChatDrawer } from './ChatDrawer';
import { ContactRevealSection } from './ContactRevealSection';
import { ConciergeRequestSection } from './ConciergeRequestSection';
import { DetailFactsSection } from './DetailFactsSection';
import {
  ApplicationSection,
  AtAGlanceSection,
  DescriptionSection,
  EligibilitySection,
  FoldedDescription,
  KeywordsSection,
  recentWorks,
  RecentWorksSection,
  Section,
} from './DetailSections';
import { currentFacts, deadlineCountdown, OFFICIAL_PAGE_LABEL, officialPage } from './detail-utils';
import { InteractionPills } from './InteractionPills';
import { mainAction, MainActionButton, NextStepPanel, SignInToRecord, type NextStepActions } from './NextStepPanel';
import { OpportunityHeader, StarButton } from './OpportunityHeader';
import { ProfessorFollowToggle } from './ProfessorFollowToggle';
import { SimilarOpportunities } from './SimilarOpportunities';
import { TrackerPanel } from './TrackerPanel';
import ApplicationRecordForm from '@/components/ApplicationRecordForm';
import { useOpportunityDetail } from './use-opportunity-detail';
import { useRevealRecords } from './use-reveal-records';

const ColdEmailModal = dynamic(() => import('@/components/CheckedColdEmailModal'), { ssr: false });
// R71 PR-3: second entry point for the tailor modal (first was MatchCard).
// Keeping the same dynamic-ssr-off pattern so this leaf doesn't pull the
// modal bundle into the server render.
const TailorModal = dynamic(() => import('@/components/CheckedTailorModal'), { ssr: false });
const ResumeRenovationModal = dynamic(() => import('@/components/ResumeWorkspaceModal'), { ssr: false });
const OpportunityChatbot = dynamic(() => import('@/components/OpportunityChatbot'), { ssr: false });

/** This link carries no authority: /results validates the opaque ticket against
 * the accepted owner, profile and server cursor. It must be correct before
 * private favorites/interaction hydration completes (including after reload). */
function ResultsReturnLink({ label }: { label: string }) {
  const params = useSearchParams();
  const publicReturn = publicResultsUrl(params.get('returnTo') ?? '') ?? '/results';
  const id = params.get(RESULT_SESSION_PARAM);
  const href = id ? resultSessionUrl(publicReturn, id) : publicReturn;
  return (
    <Link href={href} scroll={false} data-testid="return-to-results"
      className="-my-3 inline-flex min-h-11 items-center gap-2 text-sm text-gray-600 hover:text-gray-700 mb-1 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded">
      <ArrowLeft className="w-4 h-4" aria-hidden="true" />
      {label}
    </Link>
  );
}

const subscribeNever = () => () => {};

export default function OpportunityDetail({
  opp,
  similar = [],
  similarContent,
}: {
  opp: Opportunity;
  similar?: SimilarOpportunity[];
  similarContent?: ReactNode;
}) {
  const { t, locale } = useT();
  useRevealRecords();
  const rawProfile = useLocalStorageJSON<ProfileData>(STORAGE_KEYS.PROFILE);
  const {
    identityGeneration,
    ownerScopeKey,
    isFavorited,
    favoriteLoading,
    favoriteError,
    retryFavoriteHydration,
    favoriteSaving,
    favoriteSaveError,
    ownerReady,
    interactionDetail,
    contactHistoryRevision,
    applicationHistoryRevision,
    noteApplicationConfirmed,
    noteContactConfirmed,
    noteReminderSet,
    interaction,
    interactionLoading,
    interactionError,
    retryInteractionHydration,
    statusSaving,
    statusError,
    retryTrack,
    emailModalOpen,
    setEmailModalOpen,
    shareCopied,
    chatDrawerOpen,
    setChatDrawerOpen,
    tailorOpen,
    setTailorOpen,
    renovationOpen,
    setRenovationOpen,
    handleStar,
    handleTrack,
    saveDetails,
    handleShare,
  } = useOpportunityDetail(opp);

  const writingScope = `${ownerScopeKey}:${identityGeneration}:${opp.id}`;
  const { profile, acceptHydration } = useCheckedWritingProfile(rawProfile, writingScope);
  const profileRefresh = useProfileRefresh(ownerReady, acceptHydration);
  const actionable = targetPosture(opp) === 'actionable';
  const emailAllowed = actionable && !contactEmailBlock(opp);
  // Only an editor opened while actionable may retain its draft after the
  // target closes. Target readiness, separate from profile availability, stops actions.
  const emailProfile = useRetainedWritingProfile(actionable ? profile : null, emailModalOpen, writingScope);
  const resumeProfile = useRetainedWritingProfile(actionable ? profile : null, renovationOpen, writingScope);
  const tailorProfile = useRetainedWritingProfile(actionable ? profile : null, tailorOpen, writingScope);

  // One read, used by every action surface on this page. Historical and
  // unverified both resolve to false: the page stays readable either way,
  // but nothing on it may act on the target.
  // Which body sections may exist at all. Each of the four gated below is a
  // block of offer terms — what it pays, when it closes, who may apply, what
  // to submit — and the sections themselves only knew `source_type`, so a
  // closed listing rendered its full application section under a banner
  // saying the application was closed.
  const recordKind = opportunityRecordKind(opp);
  const isCurrentListing = recordKind === 'listing' && actionable;
  // A profile, not a posting. It gets the profile-shaped variants the
  // sections already implement — a projected description, the faculty
  // at-a-glance, the outreach block — and none of the listing ones.
  const historicalAppointment = recordKind === 'faculty_contact' && targetPosture(opp) === 'historical'
    && opp.target_truth?.reason_code === 'inactive' ? opp.historical_faculty_appointment : undefined;
  const historicalSource = safeHttpUrl(historicalAppointment?.source_url);
  const isActionableFaculty = recordKind === 'faculty_contact' && actionable;
  const showsProfileOrOffer = isCurrentListing || isActionableFaculty;

  const sourceDescription = opp.description_raw || opp.description_clean || '';
  const reviewedSummary = opp.reviewed_program_summary;
  const programDescription = reviewedSummary && !sourceDescription.startsWith(reviewedSummary)
    ? [reviewedSummary, sourceDescription].filter(Boolean).join('\n\n')
    : sourceDescription;
  const facultyDescription = localizedFacultyDescription(opp, programDescription, t);
  const description = facultyDescription ?? programDescription;
  // M03: the server's per-field source / inference / unknown classification.
  // Null on an older backend or a cached payload — then the legacy sections
  // render with their own hedges, exactly as before.
  const detailFields = readDetailFields(opp);
  const showsFacts = showsProfileOrOffer && detailFields !== null;
  const isFaculty = recordKind === 'faculty_contact';
  const works = showsFacts ? recentWorks(opp, t) : null;
  const current = currentFacts(opp, { newestPaper: works?.newestYear ?? null, canWrite: emailAllowed, t });
  // A day, as the facts show it: the clock time is our run's, not the page's.
  const listedOn = readDate(opp.last_seen_listed_at);
  // Set only when that day's sighting came from a yearly course catalog.
  const listedIn = typeof opp.last_seen_listed_in === 'string' && /^20\d\d-20\d\d$/.test(opp.last_seen_listed_in)
    ? opp.last_seen_listed_in : null;
  const verifiedOn = readDate(opp.target_truth?.verified_at);

  const signedOut = useSignedOut();
  const hydrated = useSyncExternalStore(subscribeNever, () => true, () => false);
  const actions: NextStepActions = {
    // The stored profile is unreadable until its owner is known, which is not
    // the same as there being none.
    profileState: profile ? 'ready' : hydrated && ownerReady ? 'none' : 'checking',
    onOpenEmailModal: profile && emailAllowed ? () => setEmailModalOpen(true) : undefined,
    onOpenTailorModal: profile && actionable ? () => setTailorOpen(true) : undefined,
    tailorDisabled: !ownerReady,
    onOpenRenovationModal: RELEASE_SCOPE.resumeRenovate && profile && actionable
      ? () => setRenovationOpen(true) : undefined,
    onShare: handleShare,
    shareCopied,
  };
  const action = mainAction(opp, actions, t);
  const star = {
    isFavorited,
    disabled: !ownerReady || favoriteLoading || favoriteSaving || favoriteError,
    busy: favoriteLoading || favoriteSaving,
    onStar: () => { void handleStar(); },
  };
  const page = officialPage(opp);
  const contact = (
    <div className="space-y-4">
      {/* Revealing a contact is a direct action, not a display detail: it
          re-fetches the record to obtain the address, can raise the sign-in
          modal, and ends in a mailto. None of that belongs on a target the
          server would refuse to draft an email about. */}
      {emailAllowed && <ContactRevealSection opp={opp} t={t} />}
      <ContactInstructionsPanel target={opp} embedded />
      {isFaculty && page && (
        <a
          href={page.url}
          target="_blank"
          rel="noopener noreferrer"
          className="-mx-2 -mb-3 inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-[14px] font-medium text-indigo-700 hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
        >
          {t(OFFICIAL_PAGE_LABEL[page.kind])}
          <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
        </a>
      )}
    </div>
  );

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-6 sm:pt-8 lg:pb-10">
      <Suspense fallback={<span className="inline-flex mb-4 text-sm text-gray-600" aria-busy="true">{t('detail.backToMatches')}</span>}>
        <ResultsReturnLink label={t('detail.backToMatches')} />
      </Suspense>

      <StorageStatusBanner />
      <ProfileRefreshBanner locale={locale} refresh={profileRefresh} />

      <div className="flex flex-col lg:flex-row lg:gap-6 lg:items-start">
        {/* A div: the layout's <main id="main-content"> is the page's one main landmark. */}
        <div className="flex-1 min-w-0 lg:max-w-3xl">
          <div className="bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] overflow-hidden mb-4">
            <OpportunityHeader
              locale={locale}
              opp={opp}
              detailFields={detailFields}
              isFavorited={isFavorited}
              favoriteDisabled={star.disabled}
              favoriteBusy={star.busy}
              onStar={star.onStar}
              t={t}
            />
            {(favoriteError || favoriteSaveError) && (
              <div className="px-5 sm:px-7 pb-3 -mt-2" role="alert">
                <p className="flex items-center gap-2 text-xs text-red-700">
                  {favoriteError ? t('detail.favorite.loadError') : t('detail.favorite.saveError')}
                  <button
                    type="button"
                    onClick={favoriteError ? retryFavoriteHydration : () => { void handleStar(); }}
                    className="font-semibold text-indigo-600 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded"
                  >
                    {t('common.retry')}
                  </button>
                </p>
              </div>
            )}
            {RELEASE_SCOPE.professorSignals && (
              <ProfessorFollowToggle
                professorId={opp.professor_id}
                professorName={opp.pi_name}
                school={opp.school}
              />
            )}
          </div>

          {historicalSource && typeof historicalAppointment?.title === 'string' && historicalAppointment.title.trim() && (
            <section className="mb-6">
              <h2 className="font-semibold text-gray-900">{t('detail.historicalFacultyAppointment')}</h2>
              <p className="mt-1 text-gray-700">{historicalAppointment.title}</p>
              <a href={historicalSource} className="text-sm text-indigo-700 underline">
                {t('detail.universitySource')}
              </a>
            </section>
          )}
          {showsFacts && detailFields ? (
            <DetailFactsSection
              fields={detailFields}
              isFaculty={isFaculty}
              noSponsorship={isNoSponsorshipListing(opp)}
              opening={isCurrentListing ? pendingApplicationOpening(opp) : null}
              title={opp.title}
              broadFieldOnly={opp.research_text_is_generic === true}
              // The server's own sentences around a professor's research
              // areas repeat the rows below them.
              description={facultyDescription === null && description
                ? <FoldedDescription description={description} t={t} /> : undefined}
              publications={works && (
                <>
                  <h3 className="mb-3 text-[13px] font-semibold text-gray-900">{t('detail.sections.recentWorks')}</h3>
                  {works.content}
                </>
              )}
              current={current.facts}
              currentNote={current.note}
              deadlineNote={deadlineCountdown(opp, t) ?? undefined}
              contact={contact}
              t={t}
            />
          ) : (
            <>
              {showsProfileOrOffer && <DescriptionSection description={description} t={t} />}
              {/* Publications are the record's history and stay whatever its
                  posture is — the section already refuses anything without
                  verified attribution. */}
              <RecentWorksSection opp={opp} t={t} />
              {showsProfileOrOffer && <AtAGlanceSection opp={opp} t={t} />}
              {/* The faculty variant of this section is deliberately narrow — it
                  hides year, major and required skills, and shows only the
                  fail-closed international answer plus an explicit citizenship
                  restriction. Those are evidenced negatives and verify-this
                  prompts, not terms of an offer, so a live profile keeps them. */}
              {showsProfileOrOffer && <EligibilitySection opp={opp} t={t} />}
              {showsProfileOrOffer && <ApplicationSection opp={opp} t={t} />}
              {showsProfileOrOffer && <Section title={t('detail.sections.contact')}>{contact}</Section>}
            </>
          )}
          {/* Placed after the address, where the size of the job becomes
              concrete. Bound to this record, because the work being asked for
              is: read this lab, tailor to this lab, write to this person. */}
          {RELEASE_SCOPE.conciergeRequests && actionable && <ConciergeRequestSection opportunityId={opp.id} t={t} />}
          {/* The facts section already carries research areas, split into
              what the page says and what we derived. */}
          {!showsFacts && <KeywordsSection opp={opp} t={t} />}
          {similarContent ?? <SimilarOpportunities similar={similar} t={t} />}

          {/* With facts on the page, the question block about dates says this. */}
          {!showsFacts && (
            <div className="mt-8 pt-6 border-t border-gray-100 text-[11px] text-gray-600 space-y-1">
              {opp.source && <p>{t('detail.source', { source: sourceLabel(opp.source, t) })}</p>}
              {/* A faculty row's fields were read on verified_at, but a merged
                  duplicate can carry a later day the person was listed; the
                  server sends that day for faculty rows only. Otherwise from
                  the truth envelope, not metadata: the server stopped serving
                  metadata.last_verified once target_truth carried it, and one
                  timestamp cannot disagree with itself. */}
              {listedOn ? (
                <p>{listedIn
                  ? t('detail.lastSeenListedCatalog', { date: listedOn, edition: listedIn })
                  : t('detail.lastSeenListed', { date: listedOn })}</p>
              ) : verifiedOn && (
                <p>{t('detail.lastVerified', { date: verifiedOn })}</p>
              )}
            </div>
          )}
        </div>

        {/* With Ask AI on, the chat shares this column and the card scrolls with it. */}
        <aside className={`mt-4 lg:mt-0 lg:w-[360px] xl:w-[400px] lg:shrink-0 ${RELEASE_SCOPE.askAi ? '' : 'lg:sticky lg:top-[4.5rem] lg:self-start'}`}>
          <NextStepPanel opp={opp} action={action} actions={actions} signedOut={signedOut} locale={locale} t={t}>
            {interactionError && (
              <div className="border-t border-gray-100 px-5 py-3 sm:px-6" role="alert">
                <p className="flex items-center gap-2 text-xs text-red-700">
                  {t('detail.tracker.loadError')}
                  <button
                    type="button"
                    onClick={retryInteractionHydration}
                    className="inline-flex min-h-11 shrink-0 items-center font-semibold text-indigo-600 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded"
                  >
                    {t('common.retry')}
                  </button>
                </p>
              </div>
            )}
            {signedOut && <SignInToRecord t={t} />}
            <InteractionPills
              // The remove-confirmation dialog is this component's own state;
              // keyed like TrackerPanel so it cannot outlive the account.
              key={identityGeneration}
              interaction={interaction}
              statusSaving={statusSaving}
              statusError={statusError}
              interactionUnready={!ownerReady || interactionLoading || interactionError}
              onTrack={handleTrack}
              onRetryTrack={retryTrack}
              t={t}
            />
            <ApplicationRecordForm
              key={'application:' + identityGeneration + ':' + opp.id}
              opportunityId={opp.id}
              ownerReady={ownerReady}
              onConfirmed={noteApplicationConfirmed}
              // A visitor without an account is asked to sign in above; only
              // an account that failed to load is "not ready".
              explainNotReady={signedOut === false}
              insetClassName="px-5 sm:px-6"
            />
            <TrackerPanel
              // Relying on interactionDetail merely passing through null
              // between identities is not a robust guarantee that React
              // unmounts this panel across a U1->U2 switch (same
              // opportunity, same mounted OpportunityDetail instance) — the
              // generation-qualified key forces a fresh instance (and
              // therefore a fresh, empty local notes/reminder draft)
              // explicitly, by construction (same fix as tracker/page.tsx).
              key={`${identityGeneration}:${opp.id}`}
              detail={interactionDetail}
              contactHistoryRevision={contactHistoryRevision}
              applicationHistoryRevision={applicationHistoryRevision}
              onSave={saveDetails}
              opportunityId={opp.id as string}
              hasInteraction={!!interaction}
              // A still-loading/failed/not-yet-owned read, or a status
              // write in flight, means notes/reminder edits must not be
              // typeable at all — otherwise a slow read landing later (or
              // a status change resolving) could auto-save a draft the
              // user typed against untrustworthy state, or silently drop
              // it into a permanently-unretried limbo.
              writeReady={ownerReady && !interactionLoading && !interactionError && !!interaction && !statusSaving}
              // Separate from writeReady on purpose — see the prop's comment.
              // Notes and status stay editable for a closed listing; only
              // scheduling a reminder the cron would skip is withheld.
              reminderEligible={canDeliverReminder(opp, interaction)}
              t={t}
            />
          </NextStepPanel>
          {RELEASE_SCOPE.askAi && actionable && (
            <div className="mt-4 hidden lg:block bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] border border-gray-100 overflow-hidden h-[calc(100vh-6rem)] max-h-[760px]">
              {/* The transcript is answers computed from ONE account's profile;
                  a fresh instance per identity, like TrackerPanel and TailorModal. */}
              <OpportunityChatbot key={`${identityGeneration}:${opp.id}`} opportunity={opp} profile={profile} />
            </div>
          )}
        </aside>
      </div>

      {/* Sticky, not fixed: it ends with the page's own content, so it never
          covers the site footer below it. */}
      <div
        data-bottom-bar
        className="sticky bottom-0 z-30 -mx-4 mt-6 flex items-center gap-2 border-t border-gray-200 bg-white px-4 pt-2 pb-[calc(0.5rem+env(safe-area-inset-bottom))] sm:-mx-6 sm:px-6 lg:hidden"
      >
        {action && <MainActionButton action={action} className="min-w-0 flex-1" />}
        <StarButton {...star} className="ml-auto inline-flex" t={t} />
      </div>

      {RELEASE_SCOPE.askAi && actionable && (
        <ChatDrawer
          opp={opp}
          profile={profile}
          open={chatDrawerOpen}
          onOpen={() => setChatDrawerOpen(true)}
          onClose={() => setChatDrawerOpen(false)}
          t={t}
        />
      )}

      {/* Historical targets cannot start a writing session. An already-open
          editor may keep its buffer while targetReady stops derived actions. */}
      {emailProfile.profile && (
        <ColdEmailModal
          isOpen={emailModalOpen}
          onClose={() => setEmailModalOpen(false)}
          profile={emailProfile.profile}
          profileAvailable={profile !== null}
          targetReady={actionable}
          profileRefresh={profileRefresh}
          opportunityId={opp.id}
          opportunityTitle={opp.title}
          opportunitySchool={opp.school ?? null}
          target={opp}
          reminderTarget={opp}
          onContactConfirmed={noteContactConfirmed}
          onReminderSet={noteReminderSet}
        />
      )}

      {tailorProfile.profile && (
        <TailorModal
          // Generation-qualified key (same fix as TrackerPanel above): a
          // real identity transition forces a full remount, destroying
          // this modal's own local state (draft, in-flight request)
          // outright rather than relying solely on hydrate()'s
          // setTailorOpen(false) to close it — belt-and-suspenders, not
          // either/or.
          key={`${identityGeneration}:${opp.id}`}
          isOpen={tailorOpen}
          onClose={() => setTailorOpen(false)}
          target={opp}
          targetKey={JSON.stringify(opp)}
          profile={tailorProfile.profile}
          profileAvailable={profile !== null}
          profileRefresh={profileRefresh}
          targetReady={actionable}
          opportunityId={opp.id}
          opportunityTitle={opp.title}
          ownerReady={ownerReady}
          ownerScopeKey={ownerScopeKey}
        />
      )}

      {/* The retained profile can exist only after an actionable entry. */}
      {RELEASE_SCOPE.resumeRenovate && resumeProfile.profile && (
        <ResumeRenovationModal
          isOpen={renovationOpen}
          onClose={() => setRenovationOpen(false)}
          profile={resumeProfile.profile}
          profileAvailable={profile !== null}
          targetReady={actionable}
          opportunity={opp}
          profileRefresh={profileRefresh}
        />
      )}
    </div>
  );
}

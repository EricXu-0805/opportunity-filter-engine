'use client';

import { Suspense, useEffect, useMemo } from 'react';
import CourseList from '@/components/CourseList';
import FeaturedFellowships from '@/components/FeaturedFellowships';
import MajorTags from '@/components/MajorTags';
import SkillTags from '@/components/SkillTags';
import { trackOnce } from '@/lib/analytics';
import { courseRows } from '@/lib/course-status';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { resumeMasterFacts, validateResumeMaster } from '@/lib/resume-master';
import { useT } from '@/i18n/client';

import { AcademicProfileCard } from './AcademicProfileCard';
import { ExperienceLibraryCard, useActiveExperienceCount } from './ExperienceLibraryCard';
import { ResumeMasterCard } from './ResumeMasterCard';
import { DocumentsCard } from './DocumentsCard';
import { HeroSection } from './HeroSection';
import { LiveDatabaseCard } from './LiveDatabaseCard';
import { MergedGuestProfileNotice } from './MergedGuestProfileNotice';
import { OnlineProfilesCard } from './OnlineProfilesCard';
import { OptionalCard, OptionalGroup, OptionalRow } from './OptionalCard';
import { SaveCta } from './SaveCta';
import { SearchFocusCard } from './SearchFocusCard';
import { SharedBanner } from './SharedBanner';
import { SubmitRow } from './SubmitRow';
import { useProfileForm } from './use-profile-form';
import { useDatabaseStats } from './use-database-stats';
import { useSchoolCatalog } from './use-school-catalog';
import { translateKey } from './home-utils';

export default function HomePage() {
  // The fallback reserves a viewport of height on purpose. With a null
  // fallback the streamed shell is short enough that the sticky footer paints
  // INSIDE the viewport, and lands 1,600px lower once the form arrives — a
  // 0.13 CLS on any slow device. Invisible here: the page is three viewports
  // tall by the time it settles.
  return (
    <Suspense fallback={<div className="min-h-screen" aria-hidden="true" />}>
      <HomePageInner />
    </Suspense>
  );
}

function HomePageInner() {
  const { t } = useT();
  const databaseStats = useDatabaseStats();
  const {
    profile,
    searchWeight,
    setSearchWeight,
    ghLoading,
    ghStatus,
    sharedBanner,
    dismissSharedBanner,
    shareCopied,
    shareError,
    saveStatus,
    isSubmitting,
    retryCloudSave,
    retryProfileLoad,
    signedInElsewhere,
    profileRefreshStatus,
    retryProfileRefresh,
    canRetrySync,
    conflicts,
    keepMyChanges,
    useCloudVersion,
    hydrationState,
    isValid,
    missingSeekingTypes,
    identityGeneration,
    academicIdentityGeneration,
    viewSnapshot,
    update,
    handleSubmit,
    handleShare,
    handleResumeParsed,
    handleResumeRemoved,
    handleExperienceChange,
    handleResumeMasterChange,
    handleGitHubImport,
    guestRestoreBlocker,
    restoreArchivedProfile,
    confirmArchivedProfileRestored,
    guestRestoreHeld,
    isArchivedProfileStored,
  } = useProfileForm(t);

  useEffect(() => {
    trackOnce('landing_view');
  }, []);

  const ready = hydrationState === 'ready' && viewSnapshot !== null;
  const { catalog } = useSchoolCatalog(profile.home_school ?? 'uiuc');
  const majors = catalog?.[profile.college] ?? [];
  // Each course's status and résumé line are read from the stored résumé
  // text, so the rows follow it as well as the courses.
  const { courses: storedCourses, coursework, resume_text: resumeText } = profile;
  const courses = useMemo(
    () => courseRows({ courses: storedCourses, coursework, resume_text: resumeText }),
    [storedCourses, coursework, resumeText],
  );
  const confirmedExperiences = useActiveExperienceCount(profile);
  const added = (count: number) => count > 0 ? t('home.optional.state.added', { count }) : t('home.optional.state.none');
  const name = profile.name?.trim();
  const links = [profile.linkedin_url, profile.github_url, profile.scholar_url].filter((url) => url?.trim()).length;
  const hasResume = !!profile.resume_text?.trim();
  const master = validateResumeMaster(profile.resume_master);
  const masterStarted = master.ok && resumeMasterFacts(master.value).length > 0;
  const focus = profile.exploring ? 'exploring'
    : searchWeight < 40 ? 'interests' : searchWeight > 60 ? 'coursework' : 'balanced';

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-3 pb-10 sm:pt-10">
      {shareError && <p role="alert" className="mb-4 rounded-xl bg-amber-50 p-4 text-sm text-amber-900">{shareError}</p>}
      <SharedBanner message={sharedBanner} onDismiss={dismissSharedBanner} t={t} />
      <MergedGuestProfileNotice
        key={`merged-guest-${identityGeneration}`}
        ready={hydrationState === 'ready' && viewSnapshot !== null}
        owner={viewSnapshot?.token ?? null}
        blocker={guestRestoreBlocker}
        onRestore={restoreArchivedProfile}
        onCheck={confirmArchivedProfileRestored}
        onStored={isArchivedProfileStored}
        t={t}
      />

      <HeroSection t={t} />

      <div className="grid grid-cols-1 items-start lg:grid-cols-12 lg:grid-rows-[auto_1fr] gap-5 sm:gap-8">
        <div className="lg:col-span-7">
          {/* Initial identity establishment preserves controlled input focus
              where the hook already carries the virgin draft. Private card
              controls reset on every core generation; account switches also
              remount the entire card. */}
          <AcademicProfileCard
            key={academicIdentityGeneration}
            identityGeneration={identityGeneration}
            profile={profile}
            update={update}
            viewSnapshot={profileRefreshStatus === 'ready' && !guestRestoreHeld ? viewSnapshot : null}
            t={t}
          />
        </div>

        <div className="lg:col-span-5 lg:row-span-2 space-y-5 sm:space-y-8">
          {/* Everything with state of its own is keyed by identity: a half-typed
              skill, or the filename and the "resume on file" badge the uploader
              keeps, must not be shown to the next account as theirs. */}
          <OptionalCard ready={hydrationState === 'ready'} canShare={isValid} shareCopied={shareCopied} onShare={handleShare} t={t}>
            <OptionalGroup title={t('home.optional.groups.list')}>
              <OptionalRow id="majors" title={t('home.optional.majors.title')} effect={t('home.optional.majors.effect')}
                state={added(profile.additional_majors?.length ?? 0)} filled={!!profile.additional_majors?.length}>
                {profile.major ? (
                  <MajorTags
                    key={identityGeneration}
                    selected={profile.additional_majors ?? []}
                    options={majors.filter((m) => m !== profile.major)}
                    onChange={(v) => update('additional_majors', v)}
                    translate={(m) => translateKey(t, 'majors', m)}
                  />
                ) : <p className="text-sm text-gray-500">{t('home.optional.majors.needsMajor')}</p>}
              </OptionalRow>
              <OptionalRow id="focus" title={t('home.cards.searchFocusTitle')} effect={t('home.optional.focus.effect')}
                state={t(`home.optional.focus.${focus}`)} filled={focus !== 'balanced'}>
                <SearchFocusCard
                  searchWeight={searchWeight}
                  setSearchWeight={setSearchWeight}
                  exploring={profile.exploring ?? false}
                  setExploring={(v) => update('exploring', v)}
                  t={t}
                />
              </OptionalRow>
            </OptionalGroup>

            <OptionalGroup title={t('home.optional.groups.emails')}>
              <OptionalRow id="name" title={t('home.form.nameLabel')} effect={t('home.optional.name.effect')}
                state={name || t('home.optional.name.missing')} filled={!!name}>
                <input
                  key={academicIdentityGeneration}
                  id="student_name"
                  type="text"
                  aria-label={t('home.form.nameLabel')}
                  value={profile.name ?? ''}
                  onChange={(e) => update('name', e.target.value)}
                  placeholder={t('home.form.namePlaceholder')}
                  className="w-full scroll-mt-24 px-4 py-3 border border-gray-200 rounded-2xl text-sm text-gray-700 placeholder:text-gray-400 focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-300 outline-none transition-all duration-300"
                />
              </OptionalRow>
              <OptionalRow id="skills" title={t('home.form.skillsLabel')} effect={t('home.optional.skills.effect')}
                state={added(profile.skills.length)} filled={profile.skills.length > 0}>
                <SkillTags
                  key={identityGeneration}
                  selected={profile.skills}
                  onChange={(skills) => update('skills', skills)}
                />
              </OptionalRow>
              {RELEASE_SCOPE.courseStatus && (
                <OptionalRow id="courses" title={t('courses.label')} effect={t('home.optional.courses.effect')}
                  state={added(courses.length)} filled={courses.length > 0}>
                  <CourseList
                    key={identityGeneration}
                    courses={courses}
                    onChange={(next, how) => update('courses', next, how)}
                  />
                </OptionalRow>
              )}
              <OptionalRow id="resume" title={t('home.optional.resume.title')} effect={t('home.optional.resume.effect')}
                state={t(hasResume ? 'home.optional.state.onFile' : 'home.optional.state.notAdded')} filled={hasResume}>
                <DocumentsCard
                  key={identityGeneration}
                  profile={profile}
                  ready={ready}
                  onResumeParsed={handleResumeParsed}
                  onResumeRemoved={handleResumeRemoved}
                  t={t}
                />
              </OptionalRow>
              <OptionalRow id="experience" title={t('home.experience.title')} effect={t('home.optional.experience.effect')}
                state={t('home.optional.experience.state', { count: confirmedExperiences })} filled={confirmedExperiences > 0}>
                <ExperienceLibraryCard
                  key={identityGeneration}
                  profile={profile}
                  ready={ready}
                  onChange={handleExperienceChange}
                  t={t}
                />
              </OptionalRow>
              <OptionalRow id="links" title={t('home.optional.links.title')} effect={t('home.optional.links.effect')}
                state={added(links)} filled={links > 0}>
                <OnlineProfilesCard
                  profile={profile}
                  update={update}
                  ghLoading={ghLoading}
                  ghStatus={ghStatus}
                  onGitHubImport={handleGitHubImport}
                  t={t}
                />
              </OptionalRow>
            </OptionalGroup>

            <OptionalGroup title={t('home.optional.groups.resumes')}>
              <OptionalRow id="master" title={t('home.optional.master.title')} effect={t('home.optional.master.effect')}
                state={t(masterStarted ? 'home.optional.master.started' : 'home.optional.master.notStarted')} filled={masterStarted}>
                <ResumeMasterCard
                  key={identityGeneration}
                  profile={profile}
                  ready={ready}
                  onChange={handleResumeMasterChange}
                />
              </OptionalRow>
            </OptionalGroup>
          </OptionalCard>
          <LiveDatabaseCard {...databaseStats} t={t} />
        </div>

        {/* After both cards on a phone, under the first one on a desktop. */}
        <div className="space-y-5 lg:col-span-7">
          <SubmitRow
            isValid={isValid}
            missingSeekingTypes={missingSeekingTypes}
            saveStatus={saveStatus}
            hydrationState={hydrationState}
            isSubmitting={isSubmitting}
            hasConflict={conflicts.length > 0}
            conflictHeldForNewerBuild={conflicts.length > 0 && conflicts.every((c) => c.newerBuild === true)}
            canRetrySync={canRetrySync}
            onRetrySync={retryCloudSave}
            onRetryProfileLoad={retryProfileLoad}
            signedInElsewhere={signedInElsewhere}
            profileRefreshStatus={profileRefreshStatus}
            onRetryProfileRefresh={retryProfileRefresh}
            guestRestoreHeld={guestRestoreHeld}
            onKeepMyChanges={keepMyChanges}
            onUseCloudVersion={useCloudVersion}
            onSubmit={handleSubmit}
            t={t}
          />
          <SaveCta t={t} />
        </div>
      </div>

      {RELEASE_SCOPE.fellowships && <FeaturedFellowships />}
    </div>
  );
}

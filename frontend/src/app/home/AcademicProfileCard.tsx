'use client';

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { ChevronDown, Globe, GraduationCap } from 'lucide-react';
import Card from '@/components/Card';
import UniversitySwitcherModal from '@/components/UniversitySwitcherModal';
import { SchoolFreshnessDot, SchoolFreshnessNote } from '@/components/SchoolFreshnessNote';
import { useLocale } from '@/i18n/client';
import type { ProfileData } from '@/lib/types';
import { GRADES } from '@/lib/colleges';
import { onLocalOwnerStateChange } from '@/lib/identity-owner';
import { hasInterest, interestLabel, suggestInterests, toggleInterest } from '@/lib/interest-suggestions';
import type { ProfileViewSnapshot } from '@/lib/profile-sync';
import { isSchoolConfirmed, persistHomeSchool } from '@/lib/school-confirmation';
import { bySlug } from '@/lib/schools';
import { HOME_SCHOOL_EVENT } from '@/lib/storage-keys';
import { translateKey } from './home-utils';
import { hasSelectedSeekingType, selectedSeekingTypes, SEEKING_TYPES, type TFunc } from './types';
import { useSchoolCatalog } from './use-school-catalog';

const PILL = 'inline-flex min-h-11 items-center rounded-full px-2.5 text-[13px] font-medium transition-colors duration-200 sm:min-h-9 sm:px-3';
const PILL_ON = 'bg-indigo-600 text-white';
const PILL_OFF = 'bg-black/[0.04] text-gray-600 hover:bg-black/[0.08]';

export function AcademicProfileCard({
  profile,
  update,
  viewSnapshot,
  identityGeneration = 0,
  t,
}: {
  profile: ProfileData;
  update: <K extends keyof ProfileData>(key: K, value: ProfileData[K]) => void;
  /**
   * The hydration this card is displaying: the row, the revision it is, and
   * the identity it was accepted for, all from one moment. Owned by the
   * parent, replaced only when a NEW hydration is accepted — never re-read
   * here.
   *
   * Null means no view has been accepted yet, and there is nothing to change
   * a school against.
   */
  viewSnapshot: ProfileViewSnapshot | null;
  /** Resets private picker state without interrupting controlled typing. */
  identityGeneration?: number;
  t: TFunc;
}) {
  const locale = useLocale();
  const homeSchool = profile.home_school ?? 'uiuc';
  const school = bySlug(homeSchool);
  const schoolName = school ? (locale === 'zh' ? school.nameZh : school.name) : homeSchool;
  const { catalog, listed: showCatalog, loading: catalogLoading } = useSchoolCatalog(homeSchool);
  const colleges = catalog ? Object.keys(catalog) : [];
  // A college and major belong to one school's catalog. Switching campus left
  // the previous school's pair on the profile, where the student could no
  // longer see or edit it — both selects render empty, because the new
  // catalog has no such option — while isValid still counted them filled and
  // the matcher still scored them. A stale "Grainger College of Engineering"
  // earned college affinity on 219 JHU records, 517 Berkeley, 321 Stanford.
  //
  // Cleared here rather than at the switch itself: only this component knows
  // which colleges the new school actually offers, and the switch must keep
  // carrying what is on screen (see the useProfileForm mid-edit contract).
  // Waits for a real catalog — undefined is still loading, null is a school
  // without one, and neither can say a value is wrong.
  useEffect(() => {
    if (!catalog || !profile.college) return;
    if (Object.prototype.hasOwnProperty.call(catalog, profile.college)) return;
    update('college', '');
  }, [catalog, profile.college, update]);
  const majors = catalog && profile.college ? catalog[profile.college] ?? [] : [];
  const seeking = selectedSeekingTypes(profile);
  const hasSeekingType = hasSelectedSeekingType(profile);

  const suggested = useMemo(
    () => suggestInterests(profile.major, profile.college),
    [profile.major, profile.college],
  );

  return (
    <Card padding="p-5 sm:p-8">
      <div className="flex items-center gap-3 mb-3 sm:mb-6">
        <div className="w-10 h-10 shrink-0 rounded-xl bg-indigo-50 flex items-center justify-center">
          <GraduationCap className="w-5 h-5 text-indigo-600" />
        </div>
        <div>
          <h2 className="text-xl font-bold text-gray-900">{t('home.cards.startTitle')}</h2>
          <p className="text-sm text-gray-500">{t('home.cards.startSubtitle')}</p>
        </div>
      </div>

      <div className="space-y-3.5 sm:space-y-6">
        <AcademicSchoolPicker key={identityGeneration} homeSchool={homeSchool}
          schoolName={schoolName} viewSnapshot={viewSnapshot} t={t} locale={locale} />

        <div className="grid grid-cols-1 items-start gap-x-4 gap-y-3.5 sm:grid-cols-2">
          <div>
            <label htmlFor="college" className="block text-sm font-medium text-gray-700 mb-2">
              {t('home.form.collegeLabel')}
            </label>
            {showCatalog ? (
              <div className="relative">
                <select
                  id="college"
                  value={profile.college}
                  onChange={(e) => update('college', e.target.value)}
                  disabled={catalogLoading}
                  aria-busy={catalogLoading}
                  className="w-full appearance-none px-4 py-3 border border-gray-200 rounded-2xl text-sm text-gray-700 bg-white focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-300 outline-none transition-all duration-300 pr-10 disabled:bg-gray-50 disabled:text-gray-400 disabled:cursor-wait disabled:animate-pulse"
                >
                  <option value="">
                    {catalogLoading
                      ? t('home.form.catalogLoading')
                      : t('home.form.collegePlaceholder')}
                  </option>
                  {colleges.map((c) => (
                    <option key={c} value={c}>
                      {translateKey(t, 'colleges', c)}
                    </option>
                  ))}
                </select>
                <ChevronDown className="absolute right-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400 pointer-events-none" />
              </div>
            ) : (
              <>
                <input
                  id="college"
                  type="text"
                  value={profile.college}
                  onChange={(e) => update('college', e.target.value)}
                  placeholder={t('home.form.collegeFreeTextPlaceholder')}
                  className="w-full px-4 py-3 border border-gray-200 rounded-2xl text-sm text-gray-700 placeholder:text-gray-400 focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-300 outline-none transition-all duration-300"
                />
                <p className="text-xs text-gray-500 mt-1.5">{t('home.form.catalogPendingNote')}</p>
              </>
            )}
          </div>
          <div>
            <label htmlFor="major" className="block text-sm font-medium text-gray-700 mb-2">
              {t('home.form.majorLabel')}
            </label>
            {showCatalog ? (
              <div className="relative">
                <select
                  id="major"
                  value={profile.major}
                  onChange={(e) => update('major', e.target.value)}
                  disabled={catalogLoading || !profile.college}
                  aria-busy={catalogLoading}
                  className="w-full appearance-none px-4 py-3 border border-gray-200 rounded-2xl text-sm text-gray-700 bg-white focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-300 outline-none transition-all duration-300 pr-10 disabled:bg-gray-100 disabled:text-gray-400 disabled:cursor-not-allowed"
                >
                  <option value="">
                    {catalogLoading
                      ? t('home.form.catalogLoading')
                      : profile.college
                        ? t('home.form.majorPlaceholder')
                        : t('home.form.majorPlaceholderNoCollege')}
                  </option>
                  {majors.map((m) => (
                    <option key={m} value={m}>
                      {translateKey(t, 'majors', m)}
                    </option>
                  ))}
                </select>
                <ChevronDown className="absolute right-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400 pointer-events-none" />
              </div>
            ) : (
              <input
                id="major"
                type="text"
                value={profile.major}
                onChange={(e) => update('major', e.target.value)}
                placeholder={t('home.form.majorFreeTextPlaceholder')}
                className="w-full px-4 py-3 border border-gray-200 rounded-2xl text-sm text-gray-700 placeholder:text-gray-400 focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-300 outline-none transition-all duration-300"
              />
            )}
          </div>

        </div>

        <fieldset data-testid="year-pills" aria-describedby="grade-hint">
          <legend className="float-left mr-2 text-sm font-medium text-gray-700">{t('home.form.gradeLabel')}</legend>
          <p id="grade-hint" className="mb-2 text-xs leading-5 text-gray-500">{t('home.form.gradeHint')}</p>
          <div className="clear-both flex flex-wrap gap-1.5 sm:gap-2">
            {GRADES.map((g) => (
              <label
                key={g}
                className={`${PILL} cursor-pointer has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-indigo-500 has-[:focus-visible]:ring-offset-2 ${profile.grade === g ? PILL_ON : PILL_OFF}`}
              >
                <input
                  type="radio"
                  name="grade"
                  value={g}
                  checked={profile.grade === g}
                  onChange={() => update('grade', g)}
                  className="sr-only"
                />
                {translateKey(t, 'grades', g)}
              </label>
            ))}
          </div>
        </fieldset>

        <div className="flex items-center justify-between gap-3">
          <div className="flex items-start gap-3">
            <Globe className="mt-0.5 w-5 h-5 shrink-0 text-gray-400" />
            <div>
              <span id="international-label" className="text-sm font-medium text-gray-700">
                {t('home.form.internationalLabel')}
              </span>
              <p id="international-hint" className="text-xs text-gray-500">{t('home.form.internationalHint')}</p>
            </div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={profile.is_international}
            aria-labelledby="international-label"
            aria-describedby="international-hint"
            onClick={() => update('is_international', !profile.is_international)}
            className="group inline-flex min-h-11 shrink-0 cursor-pointer items-center focus:outline-none"
          >
            <span
              className={`pointer-events-none inline-flex h-7 w-12 rounded-full border-2 border-transparent transition-colors duration-200 ease-in-out group-focus-visible:ring-2 group-focus-visible:ring-indigo-500 group-focus-visible:ring-offset-2
                ${profile.is_international ? 'bg-indigo-600' : 'bg-gray-200'}`}
            >
              <span
                className={`inline-block h-6 w-6 transform rounded-full bg-white shadow-lg ring-0 transition duration-200 ease-in-out
                  ${profile.is_international ? 'translate-x-5' : 'translate-x-0'}`}
              />
            </span>
          </button>
        </div>

        <fieldset aria-describedby="seeking-types-help">
          <legend className="block text-sm font-medium text-gray-700 mb-2">
            {t('home.form.seekingLabel')}
          </legend>
          <div className="flex flex-wrap gap-2">
            {SEEKING_TYPES.map((type) => {
              const isSelected = seeking.includes(type);
              return (
                <button
                  key={type}
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => {
                    const next = isSelected ? seeking.filter((tp) => tp !== type) : [...seeking, type];
                    update('seeking_types', next);
                  }}
                  className={`${PILL} ${isSelected ? PILL_ON : PILL_OFF}`}
                >
                  {t(`home.form.lookingFor.${type}`)}
                </button>
              );
            })}
          </div>
          <p
            id="seeking-types-help"
            role="status"
            aria-live="polite"
            className={`mt-2 text-xs ${hasSeekingType ? 'text-gray-500' : 'text-amber-700'}`}
          >
            {t(hasSeekingType ? 'home.form.seekingHint' : 'home.validation.seekingRequired')}
          </p>
        </fieldset>

        <div>
          <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-3">
            <label htmlFor="research_interests" className="text-sm font-medium text-gray-700">
              {t('home.form.interestsLabel')}
            </label>
            <span id="interests-hint" className="text-xs text-gray-500">{t('home.form.interestsHint')}</span>
          </div>
          <div role="group" aria-label={t('home.form.interestSuggestLabel')} className="mb-3 flex flex-wrap gap-2">
            {suggested.map((term) => {
              const chosen = hasInterest(profile.research_interests, term);
              return (
                <button
                  key={term}
                  type="button"
                  aria-pressed={chosen}
                  onClick={() => update('research_interests', toggleInterest(profile.research_interests, term))}
                  className={`min-h-11 rounded-full border px-3 text-xs transition-colors sm:min-h-8 ${
                    chosen
                      ? 'border-indigo-600 bg-indigo-600 text-white hover:bg-indigo-700'
                      : 'border-indigo-100 bg-indigo-50 text-indigo-700 hover:bg-indigo-100'
                  }`}
                >
                  {interestLabel(term, locale)}
                </button>
              );
            })}
          </div>
          <textarea
            id="research_interests"
            value={profile.research_interests}
            onChange={(e) => update('research_interests', e.target.value)}
            rows={2}
            aria-describedby="interests-hint"
            placeholder={t('home.form.interestsPlaceholder')}
            className="w-full px-4 py-3 border border-gray-200 rounded-2xl text-sm text-gray-700 placeholder:text-gray-400 focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-300 outline-none transition-all duration-300 resize-y leading-relaxed"
          />
        </div>
      </div>
    </Card>
  );
}

function AcademicSchoolPicker({ homeSchool, schoolName, viewSnapshot, t, locale }: {
  homeSchool: string; schoolName: string; viewSnapshot: ProfileViewSnapshot | null; t: TFunc; locale: string;
}) {
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [switching, setSwitching] = useState(false);
  const [switchError, setSwitchError] = useState(false);
  // Read with the Change button, so someone tabbing through the form hears
  // which school it is about and, until it is confirmed, that we filled it in.
  const schoolNameId = useId();
  const prefilledId = useId();
  // What to say while nobody has confirmed this school: that we filled it in,
  // or, when a stored profile names it, only to check it. The receipt is kept
  // per browser, so an account's own school has none on a new device. Decided after mount because it reads
  // this browser's storage, and only for an accepted view: until then nobody
  // knows whose school this is.
  const [schoolNote, setSchoolNote] = useState<'schoolPrefilled' | 'schoolUnconfirmed' | null>(null);
  useEffect(() => {
    // A view withdrawn for a moment (a refresh check) changes nothing here; an
    // account switch remounts the picker.
    if (!viewSnapshot) return;
    const check = () => setSchoolNote(isSchoolConfirmed(homeSchool, viewSnapshot.token) ? null
      : viewSnapshot.baseProfile?.home_school ? 'schoolUnconfirmed' : 'schoolPrefilled');
    check();
    window.addEventListener(HOME_SCHOOL_EVENT, check);
    window.addEventListener('storage', check);
    const unsubscribe = onLocalOwnerStateChange(check);
    return () => {
      window.removeEventListener(HOME_SCHOOL_EVENT, check);
      window.removeEventListener('storage', check);
      unsubscribe();
    };
  }, [homeSchool, viewSnapshot]);
  // Synchronous double-click gate. `switching` is state: two clicks in the
  // same tick both read the old value and both start a confirm.
  const switchInFlightRef = useRef(false);

  const openSwitcher = useCallback(() => {
    setSwitchError(false);
    setSwitcherOpen(true);
  }, []);

  // The SAME ordered helper the confirm gate uses: persist the
  // campus through the profile coordinator (one-key CAS patch), then the
  // receipt, then the broadcast — and only then close. Writing the receipt
  // first and leaving the field to the home form's own autosave, as this did
  // before, means a save that conflicts or fails leaves a "confirmed" receipt
  // for a campus that never reached the row. The broadcast is what updates
  // the form on screen, so nothing is set locally here either.
  const confirmSwitch = useCallback(async (slug: string) => {
    if (switchInFlightRef.current) return;
    // The snapshot's own token, not a fresh capture: the picker is keyed by
    // identity, but until the switch commits its old instance is on screen.
    // Capturing at click time would give a view
    // that belongs to U1 a currently-valid U2 token, and every preflight below
    // would wave the resulting patch into U2's row. Acting as the identity the
    // displayed row was hydrated for means a superseded owner simply fails.
    //
    // No accepted view at all means no base to change a school against — say
    // so instead of inventing one.
    if (!viewSnapshot) { setSwitchError(true); return; }
    switchInFlightRef.current = true;
    setSwitching(true);
    try {
      const result = await persistHomeSchool(slug, viewSnapshot, { confirm: true });
      if (!result.ok) { setSwitchError(true); return; }
      setSwitchError(false);
      setSwitcherOpen(false);
    } finally {
      switchInFlightRef.current = false;
      setSwitching(false);
    }
  }, [viewSnapshot]);
  return (
    <div className="relative">
      <p className="mb-2 text-sm font-medium text-gray-700">{t('home.form.institutionLabel')}</p>
      <details data-testid="about-this-data" className="text-xs text-gray-600">
        {/* On the label's line, as a 44px target drawn over the gaps around it. */}
        <summary className="absolute -top-3 right-0 flex min-h-11 cursor-pointer items-center underline underline-offset-2 hover:text-gray-900">
          {t('home.form.aboutData')}
        </summary>
        <div className="pb-2">
          <p>{t('home.form.aboutDataBody')}</p>
          <SchoolFreshnessNote slug={homeSchool} t={t} locale={locale} />
        </div>
      </details>
      <div className="flex min-h-11 items-center gap-3 rounded-2xl border border-gray-200 bg-gray-50 pl-4">
        <SchoolFreshnessDot slug={homeSchool} />
        <span id={schoolNameId} className="py-2.5 text-sm font-medium text-gray-700">
          {schoolName}
        </span>
        <button
          type="button"
          onClick={openSwitcher}
          aria-describedby={`${schoolNameId} ${prefilledId}`}
          className="ml-auto min-h-11 shrink-0 rounded-2xl px-4 text-[13px] font-medium text-indigo-600 hover:text-indigo-700 transition-colors"
        >
          {t('home.form.changeSchool')}
        </button>
      </div>
      <p id={prefilledId} data-testid="school-prefilled" className={`text-xs text-gray-500 ${schoolNote ? 'mt-1.5' : ''}`}>
        {schoolNote && t(`home.form.${schoolNote}`)}
      </p>
      {switcherOpen && (
        <UniversitySwitcherModal
          initialSelectedSlug={homeSchool}
          onCancel={() => setSwitcherOpen(false)}
          busy={switching}
          errorMessage={switchError ? t('schoolConfirm.failed') : null}
          onConfirm={(slug) => { void confirmSwitch(slug); }}
        />
      )}
    </div>
  );
}

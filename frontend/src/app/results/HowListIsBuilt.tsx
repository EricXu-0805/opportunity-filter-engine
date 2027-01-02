'use client';

import type { Ref } from 'react';
import { ResultsSchoolFreshness } from '@/components/SchoolFreshnessNote';
import type { SchoolFreshnessState } from '@/lib/school-freshness';
import { bySlug } from '@/lib/schools';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import type { MatchesResponse, ProfileData } from '@/lib/types';
import { SEEKING_TYPES, selectedSeekingTypes } from '../home/types';
import type { TFunc } from './types';

/**
 * What the list leaves out and why, and what is true of most of its rows,
 * said once here instead of on every row.
 */
export function HowListIsBuilt({
  id, data, profile, homeSchool, shownSchools, schoolFreshness, citizensShown, onCitizensShownChange, citizensButtonRef,
  order, onAiChange, aiButtonRef, onEditProfile, t, locale,
}: {
  id: string;
  data: MatchesResponse;
  profile: ProfileData;
  homeSchool: string;
  shownSchools: readonly string[];
  schoolFreshness: SchoolFreshnessState;
  /** The list includes the programs listed for U.S. citizens and permanent residents only. */
  citizensShown: boolean;
  onCitizensShownChange: (next: boolean) => void;
  citizensButtonRef?: Ref<HTMLButtonElement>;
  /** What put the list on screen in order: the small model and the rules, the
   *  rules while the model reads, the rules while its order waits to be taken,
   *  the rules because it gave no answer, or the rules because it is off. */
  order: 'model' | 'reading' | 'waiting' | 'no-answer' | 'off';
  onAiChange: (next: boolean) => void;
  aiButtonRef?: Ref<HTMLButtonElement>;
  onEditProfile: () => void;
  t: TFunc;
  locale: string;
}) {
  const views = data.view_counts;
  const number = (value: number) => value.toLocaleString(locale);
  const citizensOnly = profile.is_international ? views?.citizens_only ?? 0 : 0;
  const selected = selectedSeekingTypes(profile);
  const notSelected = SEEKING_TYPES.filter((type) => !selected.includes(type));
  const school = bySlug(homeSchool);
  const stated = !!profile.research_interests?.trim();
  const topics = data.interest_topics ?? [];
  // Chinese sentences follow each other without a space.
  const gap = locale.startsWith('zh') ? '' : ' ';
  const linkClass = 'tap-area font-medium text-indigo-600 underline hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded';
  return (
    <div id={id} data-testid="results-list-notes" className="mt-2 rounded-xl bg-white p-4 shadow-[0_1px_4px_rgba(0,0,0,0.04)]">
      <ul className="list-disc space-y-1.5 pl-4 text-[13px] leading-relaxed text-gray-700 marker:text-gray-300">
        <li data-testid="results-order-basis">
          {stated ? t(`results.built.order.${order}`) : t('results.built.order.noInterests')}
          {order === 'model' && topics.length > 0 && `${gap}${t('results.built.order.topics', { topics: topics.join(', ') })}`}
          {`${gap}${t('results.built.order.meaning')}`}
          {RELEASE_SCOPE.matchAiRefine && stated && (
            <>
              {' '}
              <button ref={aiButtonRef} type="button" className={linkClass} onClick={() => onAiChange(order === 'off')}>
                {t(order === 'off' ? 'results.built.order.turnOn' : 'results.built.order.turnOff')}
              </button>
            </>
          )}
        </li>
        <li data-testid="results-tier-legend">{t('results.built.tiers')}</li>
        {selected.includes('research') && (
          <li>
            {t('results.built.professors')}
            {profile.is_international && `${gap}${t('results.built.professorsIntl')}`}
          </li>
        )}
        {selected.includes('summer_program') && <li>{t('results.built.programs')}</li>}
        {selected.includes('summer_program') && <li>{t('results.built.database')}</li>}
        {citizensOnly > 0 && (
          <li data-testid="citizens-only-programs">
            {t(`results.built.${citizensShown ? 'citizensShown' : 'citizensHidden'}${citizensOnly === 1 ? 'One' : ''}`, { count: number(citizensOnly) })}{' '}
            <button ref={citizensButtonRef} type="button" className={linkClass} onClick={() => onCitizensShownChange(!citizensShown)}>
              {t(citizensShown ? 'results.built.hideCitizens' : 'results.built.showCitizens')}
            </button>
          </li>
        )}
        {data.low_fit > 0 && <li>{t('results.built.lowFit', { count: number(data.low_fit) })}</li>}
        {data.thin_inventory && <li>{t('results.thinInventory')}</li>}
        {notSelected.length > 0 && (
          <li>
            {t('results.built.notSelected', { types: notSelected.map((type) => t(`results.kinds.${type}`)).join(', ') })}{' '}
            <button type="button" className={linkClass} onClick={onEditProfile}>{t('results.built.editProfile')}</button>
          </li>
        )}
        <li>
          {t(school?.coverage.campusOpportunities === 'pending' ? 'results.scopeIndicatorPending' : 'results.scopeIndicator',
            { school: school?.shortName ?? homeSchool })}
          {RELEASE_SCOPE.crossSchoolMatching
            && `${gap}${t(profile.include_cross_school ? 'results.built.otherSchoolsOn' : 'results.built.otherSchoolsOff')}`}
        </li>
      </ul>
      <div className="mt-2 space-y-1 pl-4 text-[12px] text-gray-600">
        <ResultsSchoolFreshness
          freshness={schoolFreshness}
          homeSchool={homeSchool}
          shownSchools={shownSchools}
          t={t}
          locale={locale}
        />
      </div>
    </div>
  );
}

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { translate } from '@/i18n/translate';
import type { MatchesResponse, ProfileData } from '@/lib/types';
import { HowListIsBuilt } from './HowListIsBuilt';

const PROFILE: ProfileData = {
  institution: 'UIUC', college: 'Grainger', major: 'CS', grade: 'Sophomore', is_international: true,
  research_interests: 'robotics', skills: [], seeking_types: ['research', 'summer_program'],
};

function show({ profile = {}, data = {}, citizensShown = false, locale = 'en' as 'en' | 'zh' } = {}) {
  const onCitizensShownChange = vi.fn();
  const onEditProfile = vi.fn();
  render(
    <HowListIsBuilt id="notes" homeSchool="uiuc" shownSchools={[]} schoolFreshness={{ status: 'failed' }} locale={locale}
      data={{ total: 3, low_fit: 1200, view_counts: { all: 3, citizens_only: 249 }, ...data } as unknown as MatchesResponse}
      profile={{ ...PROFILE, ...profile }} citizensShown={citizensShown}
      onCitizensShownChange={onCitizensShownChange} onEditProfile={onEditProfile}
      t={(key, vars) => translate(locale, key, vars)} />,
  );
  return { onCitizensShownChange, onEditProfile };
}

describe('How this list is built', () => {
  it('tells an international student how many listings are hidden, and shows them on request', () => {
    const { onCitizensShownChange } = show();
    expect(screen.getByTestId('citizens-only-programs')).toHaveTextContent('249 listings are hidden');
    fireEvent.click(screen.getByRole('button', { name: 'Show them' }));
    expect(onCitizensShownChange).toHaveBeenCalledWith(true);
  });

  it('says they are on the list once shown, and hides them again', () => {
    const { onCitizensShownChange } = show({ citizensShown: true });
    expect(screen.getByTestId('citizens-only-programs')).toHaveTextContent('never in High Priority');
    fireEvent.click(screen.getByRole('button', { name: 'Hide them' }));
    expect(onCitizensShownChange).toHaveBeenCalledWith(false);
  });

  it('has no such line for anyone else, or when none is hidden', () => {
    show({ profile: { is_international: false } });
    expect(screen.queryByTestId('citizens-only-programs')).toBeNull();
    expect(screen.queryByText(/whether they take international students/)).toBeNull();
    show({ data: { view_counts: { all: 3, citizens_only: 0 } } });
    expect(screen.queryByTestId('citizens-only-programs')).toBeNull();
  });

  it('names the kinds left out because the profile does not ask for them, and leads to the profile', () => {
    const { onEditProfile } = show();
    expect(screen.getByText(/did not select them on your profile: Internships\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Edit profile' }));
    expect(onEditProfile).toHaveBeenCalledOnce();
  });

  it('describes summer programs only to a student who asked for them', () => {
    show({ profile: { seeking_types: ['research'] } });
    expect(screen.queryByText(/UIUC database/)).toBeNull();
    expect(screen.getByText(/did not select them on your profile: Summer programs, Internships\./)).toBeInTheDocument();
  });

  it('says what the three tiers mean, and when the count of low scores is known, how many', () => {
    show();
    expect(screen.getByTestId('results-tier-legend')).toHaveTextContent('High Priority has at most 20 rows.');
    expect(screen.getByText('1,200 more scored too low to list.')).toBeInTheDocument();
  });
});

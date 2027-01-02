import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { translate } from '@/i18n/translate';
import type { MatchesResponse, ProfileData } from '@/lib/types';
import { HowListIsBuilt } from './HowListIsBuilt';

const PROFILE: ProfileData = {
  institution: 'UIUC', college: 'Grainger', major: 'CS', grade: 'Sophomore', is_international: true,
  research_interests: 'robotics', skills: [], seeking_types: ['research', 'summer_program'],
};

type Order = React.ComponentProps<typeof HowListIsBuilt>['order'];

function show({ profile = {}, data = {}, citizensShown = false, order = 'model' as Order, locale = 'en' as 'en' | 'zh' } = {}) {
  const onCitizensShownChange = vi.fn();
  const onEditProfile = vi.fn();
  const onAiChange = vi.fn();
  render(
    <HowListIsBuilt id="notes" homeSchool="uiuc" shownSchools={[]} schoolFreshness={{ status: 'failed' }} locale={locale}
      data={{ total: 3, low_fit: 1200, view_counts: { all: 3, citizens_only: 249 }, ...data } as unknown as MatchesResponse}
      profile={{ ...PROFILE, ...profile }} citizensShown={citizensShown}
      onCitizensShownChange={onCitizensShownChange} order={order} onAiChange={onAiChange} onEditProfile={onEditProfile}
      t={(key, vars) => translate(locale, key, vars)} />,
  );
  return { onCitizensShownChange, onEditProfile, onAiChange };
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

  it('says that a model read the interests and which words it added, and lets the student switch it off', () => {
    const { onAiChange } = show({ data: { interest_topics: ['robot manipulation', 'motion planning'] } });
    expect(screen.getByTestId('results-order-basis')).toHaveTextContent(
      'A small AI model read your research interests. Its reading and our rules, which compare your profile with each page, put this list in order. It also looked for: robot manipulation, motion planning. The order does not predict admission or a reply.');
    fireEvent.click(screen.getByRole('button', { name: 'Turn AI ordering off' }));
    expect(onAiChange).toHaveBeenCalledWith(false);
  });

  it.each([
    ['no-answer', 'AI did not help with this list.', 'Turn AI ordering off', false],
    ['reading', 'A small AI model is reading your research interests and may change it.', 'Turn AI ordering off', false],
    ['waiting', 'its order is ready.', 'Turn AI ordering off', false],
    ['off', 'AI ordering is off.', 'Turn AI ordering on', true],
  ] as const)('claims no model for a list in the rules\' own order (%s)', (order, text, button, next) => {
    // The added words are the model's, and it has no part in this list.
    const { onAiChange } = show({ order, data: { interest_topics: ['motion planning'] } });
    const line = screen.getByTestId('results-order-basis');
    expect(line).toHaveTextContent(text);
    expect(line).not.toHaveTextContent(/put this list in order|motion planning/);
    fireEvent.click(screen.getByRole('button', { name: button }));
    expect(onAiChange).toHaveBeenCalledWith(next);
  });

  it('says the order goes by the major when the student gave no interests', () => {
    show({ order: 'no-answer', profile: { research_interests: ' ' } });
    expect(screen.getByTestId('results-order-basis')).toHaveTextContent('You gave no research interests, so the order goes by your major.');
    expect(screen.queryByRole('button', { name: /AI ordering/ })).toBeNull();
  });

  it('puts no space between Chinese sentences', () => {
    show({ locale: 'zh', data: { interest_topics: ['motion planning'] } });
    expect(screen.getByTestId('results-order-basis').textContent).toContain('作比较。它还找了这些方向：motion planning。顺序不代表录取或收到回复的概率。');
  });

  it('says what the three tiers mean, and when the count of low scores is known, how many', () => {
    show();
    expect(screen.getByTestId('results-tier-legend')).toHaveTextContent('High Priority has at most 20 rows.');
    expect(screen.getByText('1,200 more scored too low to list.')).toBeInTheDocument();
  });
});

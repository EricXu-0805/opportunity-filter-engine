import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const confirmed = vi.hoisted(() => ({ slugs: [] as string[] }));
vi.mock('@/lib/school-confirmation', () => ({
  isSchoolConfirmed: (slug: string) => confirmed.slugs.includes(slug),
  persistHomeSchool: vi.fn(async () => ({ ok: true, synced: true, cacheCleared: true })),
}));

const language = vi.hoisted(() => ({ locale: 'en' }));
vi.mock('@/i18n/client', () => ({
  useLocale: () => language.locale,
  useT: () => ({
    locale: language.locale,
    t: (key: string, vars?: Record<string, string | number>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import { persistHomeSchool } from '@/lib/school-confirmation';
import { AcademicProfileCard } from './AcademicProfileCard';
import { DEFAULT_PROFILE } from './types';
import { GRADES } from '@/lib/colleges';
import { translate } from '@/i18n/translate';
import { advanceOwnerEpoch, captureOwnerToken, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { makeProfileViewSnapshot, type ProfileViewSnapshot } from '@/lib/profile-sync';
import { SCHOOL_FRESHNESS_SCHEMA, resetSchoolFreshnessForTests } from '@/lib/school-freshness';
import { HOME_SCHOOL_EVENT, STORAGE_KEYS } from '@/lib/storage-keys';
import type { ProfileData } from '@/lib/types';

const t = (key: string, vars?: Record<string, string | number>) =>
  vars ? `${key}:${Object.values(vars).join(',')}` : key;

/** The view the parent would have published from the hydration this card is
 *  showing. The card takes it as a prop — it never reads storage — so every
 *  test supplies one exactly as page.tsx does. */
function viewFor(overrides: Partial<ProfileData> = {}, revision = 1) {
  const owner = captureOwnerToken();
  const shown = { ...DEFAULT_PROFILE, ...overrides };
  return makeProfileViewSnapshot({
    baseProfile: shown,
    renderedProfile: shown,
    revision,
    token: owner,
    identityGeneration: owner.epoch,
    source: 'hydration',
  });
}

/** What a browser with no stored profile shows: our guess, and no row. */
function firstVisitView() {
  const owner = captureOwnerToken();
  return makeProfileViewSnapshot({
    baseProfile: null, renderedProfile: DEFAULT_PROFILE, revision: 0,
    token: owner, identityGeneration: owner.epoch, source: 'hydration',
  });
}

function renderCard(
  overrides: Partial<ProfileData> = {},
  viewSnapshot: ProfileViewSnapshot | null = viewFor(overrides),
) {
  const update = vi.fn();
  render(
    <AcademicProfileCard
      profile={{ ...DEFAULT_PROFILE, ...overrides }}
      update={update}
      viewSnapshot={viewSnapshot}
      t={t}
    />,
  );
  return { update };
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  confirmed.slugs = [];
  language.locale = 'en';
});

describe('AcademicProfileCard — school row + switcher entry', () => {
  it('keeps core opportunity types while hiding Fellowships', () => {
    renderCard();
    expect(screen.getByText('home.form.lookingFor.research')).toBeInTheDocument();
    expect(screen.getByText('home.form.lookingFor.internship')).toBeInTheDocument();
    expect(screen.queryByText('home.form.lookingFor.fellowship')).not.toBeInTheDocument();
  });

  it('shows the current school name and a Change button (default uiuc)', () => {
    renderCard();
    expect(screen.getByText('University of Illinois Urbana-Champaign')).toBeInTheDocument();
    expect(screen.getByText('home.form.changeSchool')).toBeInTheDocument();
  });

  it('treats a stored profile without home_school as UIUC (backward compat)', () => {
    renderCard({ home_school: undefined });
    expect(screen.getByText('University of Illinois Urbana-Champaign')).toBeInTheDocument();
    expect(document.querySelector('select#college')).toBeTruthy();
  });

  it('confirm persists the campus through the ordered helper, then closes', async () => {
    // The card no longer sets the field itself: persistHomeSchool writes the
    // one-key CAS patch, the confirmation receipt and the broadcast IN THAT
    // ORDER, and the broadcast is what updates the form. Calling update()
    // here would mark the field dirty for a save that may never land.
    const { update } = renderCard();
    fireEvent.click(screen.getByText('home.form.changeSchool'));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('university-card-ucb'));
    fireEvent.click(screen.getByText('universitySwitcher.confirm'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(persistHomeSchool).toHaveBeenCalledWith(
      'ucb',
      expect.objectContaining({ revision: 1, baseProfile: expect.anything() }),
      { confirm: true },
    );
    expect(update).not.toHaveBeenCalledWith('home_school', 'ucb');
  });

  it('a persist that does not land keeps the modal open and says so', async () => {
    vi.mocked(persistHomeSchool).mockResolvedValueOnce({ ok: false, reason: 'conflict' });
    renderCard();
    fireEvent.click(screen.getByText('home.form.changeSchool'));
    fireEvent.click(screen.getByTestId('university-card-ucb'));
    fireEvent.click(screen.getByText('universitySwitcher.confirm'));
    await waitFor(() => expect(screen.getByTestId('switcher-error')).toBeInTheDocument());
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('cancel closes the modal without updating the profile', () => {
    const { update } = renderCard();
    fireEvent.click(screen.getByText('home.form.changeSchool'));
    fireEvent.click(screen.getByText('common.cancel'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(update).not.toHaveBeenCalled();
  });
});

describe('AcademicProfileCard — a school nobody has confirmed yet', () => {
  const NOTE = 'home.form.schoolPrefilled';

  it('is the first field of the form, and says we filled it in', () => {
    renderCard({}, firstVisitView());
    expect(screen.getByText(NOTE)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'home.form.changeSchool' }))
      .toHaveAccessibleDescription(`University of Illinois Urbana-Champaign ${NOTE}`);
    const controls = document.querySelectorAll('input, select, textarea, button');
    expect(controls[0]).toBe(screen.getByRole('button', { name: 'home.form.changeSchool' }));
  });

  it('says nothing once it is confirmed, here or in another tab', () => {
    renderCard({}, firstVisitView());
    confirmed.slugs = ['uiuc'];
    act(() => { window.dispatchEvent(new CustomEvent(HOME_SCHOOL_EVENT, { detail: 'uiuc' })); });
    expect(screen.getByTestId('school-prefilled')).toBeEmptyDOMElement();
    cleanup();
    renderCard({}, firstVisitView());
    expect(screen.getByTestId('school-prefilled')).toBeEmptyDOMElement();
  });

  it('asks, and does not say we filled it in, when the school comes from a stored profile', () => {
    // A receipt is kept per browser, so a student who signs in on a new device
    // has none for the school their own account holds.
    renderCard({ home_school: 'mit' }, viewFor({ home_school: 'mit' }));
    expect(screen.getByText('home.form.schoolUnconfirmed')).toBeInTheDocument();
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  });

  it('still says we filled it in when the stored profile names no school', () => {
    renderCard({ home_school: undefined }, viewFor({ home_school: undefined }));
    expect(screen.getByText(NOTE)).toBeInTheDocument();
  });

  it('says nothing before this browser knows whose profile it is showing', () => {
    renderCard({}, null);
    expect(screen.getByTestId('school-prefilled')).toBeEmptyDOMElement();
  });
});

describe('AcademicProfileCard — when the selected school was last checked (checklist M10)', () => {
  const FRESHNESS = {
    schema: SCHOOL_FRESHNESS_SCHEMA,
    schools: {
      uiuc: { last_checked_at: '2026-10-12T12:00:00+00:00', status: 'partly_unchecked' },
      swarthmore: { last_checked_at: '2026-09-05T12:00:00+00:00', status: 'stale' },
    },
  };

  beforeEach(() => {
    resetSchoolFreshnessForTests();
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => FRESHNESS }) as unknown as Response));
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetSchoolFreshnessForTests();
  });

  it('keeps the date behind one closed "About this data", and says nothing of partly unread pages', async () => {
    renderCard();
    const note = screen.getByTestId('school-freshness');
    await waitFor(() => expect(note).toHaveTextContent('schoolFreshness.lastChecked:Oct 12, 2026'));
    const about = screen.getByTestId('about-this-data');
    expect(about).toContainElement(note);
    expect(about).not.toHaveAttribute('open');
    expect(screen.getByText('home.form.aboutData').tagName).toBe('SUMMARY');
    expect(document.body).not.toHaveTextContent('schoolFreshness.partlyUnchecked');
    expect(fetch).toHaveBeenCalledWith('/api/opportunities/freshness?schema=school-freshness-v2');
  });

  it('follows the selected school: Swarthmore keeps its real date with the stale hint', async () => {
    renderCard({ home_school: 'swarthmore' });
    const note = screen.getByTestId('school-freshness');
    await waitFor(() => expect(note).toHaveTextContent('schoolFreshness.lastChecked:Sep 5, 2026'));
    expect(note).toHaveTextContent('schoolFreshness.stale');
  });

  it.each([
    ['uiuc', 'bg-gray-400'],
    ['swarthmore', 'bg-amber-500'],
  ])('does not leave the dot beside %s green once the hint qualifies it', async (school, colour) => {
    renderCard({ home_school: school });
    const dot = screen.getByTestId('school-freshness-dot');
    await waitFor(() => expect(dot).toHaveClass(colour));
    expect(dot).not.toHaveClass('bg-emerald-500');
    const name = screen.getByText(school === 'uiuc'
      ? 'University of Illinois Urbana-Champaign' : 'Swarthmore College');
    expect(dot.nextElementSibling).toBe(name);
  });
});

describe('AcademicProfileCard — the baseline follows the snapshot on screen', () => {
  function lastView() {
    return vi.mocked(persistHomeSchool).mock.calls.at(-1)?.[1];
  }

  function switchTo(slug: string) {
    fireEvent.click(screen.getByText('home.form.changeSchool'));
    fireEvent.click(screen.getByTestId(`university-card-${slug}`));
    fireEvent.click(screen.getByText('universitySwitcher.confirm'));
  }

  it('the parent cleared the view (identity switched): the click writes NOTHING and says so', async () => {
    // useProfileForm drops its published view the instant an identity
    // transition is observed, before anything re-renders. This card is not
    // keyed by identity, so it stays on screen with nothing to act against —
    // and inventing a base at that point is exactly how one account's row
    // becomes another's.
    renderCard({ home_school: 'uiuc' }, null);
    await switchTo('ucb');
    expect(persistHomeSchool).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByTestId('switcher-error')).toBeInTheDocument());
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('U1 -> U2 without unmounting: the click carries U1\'s OWN view, never a fresh U2 token', async () => {
    advanceOwnerEpoch('card-baseline-u1');
    await syncLocalIdentityOwner('card-baseline-u1');
    const u1View = viewFor({ home_school: 'uiuc', major: 'CS' }, 7);
    renderCard({ home_school: 'uiuc', major: 'CS' }, u1View);

    // U2 takes over the browser while this card is still mounted and still
    // holding U1's view.
    advanceOwnerEpoch('card-baseline-u2');
    await syncLocalIdentityOwner('card-baseline-u2');

    await switchTo('ucb');

    // The card must hand over the view it was given, unaltered. Capturing a
    // token at click time instead would pair U1's row and revision with a
    // currently-valid U2 token — a combination every downstream preflight
    // waves through, because each half looks legitimate on its own.
    const sent = lastView();
    expect(sent?.viewId).toBe(u1View.viewId);
    expect(sent?.token.uid).toBe('card-baseline-u1');
    expect(sent?.token.epoch).toBe(u1View.token.epoch);
  });

  it('a background write this card never accepted does not become its baseline', async () => {
    advanceOwnerEpoch('card-baseline-bg');
    await syncLocalIdentityOwner('card-baseline-bg');
    const accepted = viewFor({ home_school: 'uiuc', major: 'CS' }, 7);
    renderCard({ home_school: 'uiuc', major: 'CS' }, accepted);

    // Same owner, another tab. Nothing on this screen changed, so the pair the
    // person is choosing against is still revision 7 — a card that re-read
    // storage here would send their old choice wearing revision 9.
    localStorage.setItem(
      STORAGE_KEYS.PROFILE_SYNC,
      JSON.stringify({
        v: 1,
        confirmed: { revision: 9, profile: { major: 'Physics', home_school: 'mit' } },
      }),
    );

    await switchTo('ucb');

    const sent = lastView();
    expect(sent?.revision).toBe(7);
    expect(sent?.baseProfile).toMatchObject({ major: 'CS', home_school: 'uiuc' });
  });

  it('the view it hands over is frozen — nothing can edit the baseline it is judged against', () => {
    const accepted = viewFor({ home_school: 'uiuc', major: 'CS' }, 7);
    expect(() => {
      (accepted.baseProfile as unknown as Record<string, unknown>).major = 'tampered';
    }).toThrow();
    expect(accepted.baseProfile?.major).toBe('CS');
  });
});

describe('AcademicProfileCard — catalog vs free-text fallback', () => {
  it('uiuc keeps the cascading college/major dropdowns', async () => {
    renderCard({ home_school: 'uiuc' });
    expect(document.querySelector('select#college')).toBeTruthy();
    expect(document.querySelector('select#major')).toBeTruthy();
    expect(screen.queryByText('home.form.catalogPendingNote')).toBeNull();
    await waitFor(() =>
      expect(screen.getByRole('option', { name: 'Grainger College of Engineering' })).toBeInTheDocument(),
    );
  });

  it('ucb renders cascading dropdowns from its catalog once loaded', async () => {
    renderCard({ home_school: 'ucb' });
    expect(document.querySelector('input#college')).toBeNull();
    expect(document.querySelector('select#college')).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByRole('option', { name: 'Haas School of Business' })).toBeInTheDocument(),
    );
    expect((document.querySelector('select#college') as HTMLSelectElement).disabled).toBe(false);
    // UIUC's catalog must not bleed into UCB's dropdown.
    expect(screen.queryByRole('option', { name: 'Grainger College of Engineering' })).toBeNull();
    expect(screen.queryByText('home.form.catalogPendingNote')).toBeNull();
  });

  it('a ucb college cascades to its own majors in the major dropdown', async () => {
    renderCard({ home_school: 'ucb', college: 'Haas School of Business' });
    await waitFor(() =>
      expect(screen.getByRole('option', { name: 'Spieker Undergraduate Business Program' })).toBeInTheDocument(),
    );
    expect((document.querySelector('select#major') as HTMLSelectElement).disabled).toBe(false);
  });

  it('zh: ucb college and major options render translated', async () => {
    const zhT = (key: string, vars?: Record<string, string | number>) => translate('zh', key, vars);
    render(
      <AcademicProfileCard
        profile={{ ...DEFAULT_PROFILE, home_school: 'ucb', college: 'College of Engineering' }}
        update={vi.fn()}
        viewSnapshot={null}
        t={zhT}
      />,
    );
    await waitFor(() =>
      expect(screen.getByRole('option', { name: '哈斯商学院' })).toBeInTheDocument(),
    );
    expect(screen.getByRole('option', { name: '电气工程与计算机科学' })).toBeInTheDocument();
  });

  it('a school without a catalog degrades college/major to free-text inputs with a note', () => {
    renderCard({ home_school: 'future-school' });
    const college = document.querySelector('input#college') as HTMLInputElement;
    const major = document.querySelector('input#major') as HTMLInputElement;
    expect(college).toBeTruthy();
    expect(major).toBeTruthy();
    expect(document.querySelector('select#college')).toBeNull();
    expect(document.querySelector('select#major')).toBeNull();
    expect(screen.getByText('home.form.catalogPendingNote')).toBeInTheDocument();
  });

  it('UNC keeps college and major editable until its reviewed catalog is available', () => {
    const { update } = renderCard({
      home_school: 'unc', college: 'College of Arts and Sciences', major: 'Biology',
    });
    expect(screen.getByText('University of North Carolina at Chapel Hill')).toBeInTheDocument();
    const college = screen.getByLabelText('home.form.collegeLabel');
    const major = screen.getByLabelText('home.form.majorLabel');
    expect(college).toHaveValue('College of Arts and Sciences');
    expect(major).toHaveValue('Biology');
    fireEvent.change(major, { target: { value: 'Chemistry' } });
    expect(update).toHaveBeenCalledWith('major', 'Chemistry');
    expect(screen.getByText('home.form.catalogPendingNote')).toBeInTheDocument();
  });

  it('free-text inputs carry the stored college/major values (no data loss)', () => {
    renderCard({ home_school: 'future-school', college: 'College of Engineering', major: 'EECS' });
    expect((document.querySelector('input#college') as HTMLInputElement).value)
      .toBe('College of Engineering');
    expect((document.querySelector('input#major') as HTMLInputElement).value).toBe('EECS');
  });

  it('typing in the free-text college field calls update without touching major', () => {
    const { update } = renderCard({ home_school: 'future-school' });
    fireEvent.change(document.querySelector('input#college')!, {
      target: { value: 'College of Chemistry' },
    });
    expect(update).toHaveBeenCalledWith('college', 'College of Chemistry');
  });
});


describe('AcademicProfileCard — opportunity-type multi-select', () => {
  const labels = {
    research: 'home.form.lookingFor.research',
    summer_program: 'home.form.lookingFor.summer_program',
    internship: 'home.form.lookingFor.internship',
  };
  const combinations = [
    ['research'], ['summer_program'], ['internship'],
    ['research', 'summer_program'], ['research', 'internship'],
    ['summer_program', 'internship'], ['research', 'summer_program', 'internship'],
  ];

  function EditableCard() {
    const [profile, setProfile] = useState<ProfileData>({ ...DEFAULT_PROFILE, seeking_types: [] });
    return <AcademicProfileCard profile={profile} viewSnapshot={null} t={t}
      update={(key, value) => setProfile((current) => ({ ...current, [key]: value }))} />;
  }

  it('visibly selects the same Research + Summer defaults as legacy requests', () => {
    renderCard({ seeking_types: undefined });
    expect(screen.getByRole('button', { name: labels.research })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: labels.summer_program })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: labels.internship })).toHaveAttribute('aria-pressed', 'false');
  });

  it.each(combinations.map((types) => ({ types })))('supports $types, all-off, and selecting again', ({ types }) => {
    render(<EditableCard />);
    expect(screen.getByText('home.validation.seekingRequired')).toBeInTheDocument();
    for (const type of types) fireEvent.click(screen.getByRole('button', { name: labels[type as keyof typeof labels] }));
    for (const [type, label] of Object.entries(labels)) {
      expect(screen.getByRole('button', { name: label })).toHaveAttribute('aria-pressed', String(types.includes(type)));
    }
    expect(screen.queryByText('home.validation.seekingRequired')).not.toBeInTheDocument();
    expect(screen.getByText('home.form.seekingHint')).toBeInTheDocument();
    for (const type of types) fireEvent.click(screen.getByRole('button', { name: labels[type as keyof typeof labels] }));
    expect(screen.getByText('home.validation.seekingRequired')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: labels.internship }));
    expect(screen.getByRole('button', { name: labels.internship })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText('home.validation.seekingRequired')).not.toBeInTheDocument();
  });
});


describe('AcademicProfileCard — private controls reset independently of text inputs', () => {
  it.each(['success', 'failure'] as const)('an old school selection %s cannot close or label the new picker', async outcome => {
    let finish!: (value: Awaited<ReturnType<typeof persistHomeSchool>>) => void;
    vi.mocked(persistHomeSchool).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const profile = { ...DEFAULT_PROFILE }; const accepted = viewFor(); const update = vi.fn();
    const view = render(<AcademicProfileCard profile={profile} update={update} viewSnapshot={accepted} identityGeneration={0} t={t} />);
    const text = view.container.querySelector('#research_interests');
    fireEvent.click(screen.getByText('home.form.changeSchool'));
    fireEvent.click(screen.getByTestId('university-card-ucb'));
    fireEvent.click(screen.getByText('universitySwitcher.confirm'));
    expect(persistHomeSchool).toHaveBeenCalledTimes(1);
    view.rerender(<AcademicProfileCard profile={profile} update={update} viewSnapshot={accepted} identityGeneration={1} t={t} />);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(view.container.querySelector('#research_interests')).toBe(text);
    fireEvent.click(screen.getByText('home.form.changeSchool'));
    await act(async () => finish(outcome === 'success' ? { ok: true, synced: true, cacheCleared: true } : { ok: false, reason: 'conflict' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.queryByTestId('switcher-error')).toBeNull();
    expect(screen.getByText('universitySwitcher.confirm')).not.toBeDisabled();
  });
});

describe('AcademicProfileCard — year', () => {
  it('offers every year as one of a named group, with what the year means', () => {
    const { update } = renderCard({ grade: 'Sophomore' });
    const group = screen.getByRole('group', { name: 'home.form.gradeLabel' });
    expect(group).toHaveAccessibleDescription('home.form.gradeHint');
    expect(screen.getAllByRole('radio').map((year) => (year as HTMLInputElement).value)).toEqual([
      ...GRADES,
    ]);
    expect(screen.getByRole('radio', { name: 'Sophomore' })).toBeChecked();
    fireEvent.click(screen.getByRole('radio', { name: 'Junior' }));
    expect(update).toHaveBeenCalledWith('grade', 'Junior');
  });
});

describe('AcademicProfileCard — research areas', () => {
  function Interests({ start = '', major = 'Computer Science' }: { start?: string; major?: string }) {
    const [profile, setProfile] = useState<ProfileData>({ ...DEFAULT_PROFILE, major, research_interests: start });
    return <AcademicProfileCard profile={profile} viewSnapshot={null} t={t}
      update={(key, value) => setProfile((current) => ({ ...current, [key]: value }))} />;
  }
  const box = () => document.querySelector('#research_interests') as HTMLTextAreaElement;
  const topic = (name: string) => screen.getByRole('button', { name });

  it('keeps a chosen topic in place, and takes only that topic out again', () => {
    render(<Interests start="robots that help nurses" />);
    const order = () => screen.getAllByRole('button').map((button) => button.textContent);
    const before = order();
    fireEvent.click(topic('Computer Vision'));
    expect(box()).toHaveValue('robots that help nurses, Computer Vision');
    expect(topic('Computer Vision')).toHaveAttribute('aria-pressed', 'true');
    expect(order()).toEqual(before);
    fireEvent.click(topic('Computer Vision'));
    expect(box()).toHaveValue('robots that help nurses');
    expect(topic('Computer Vision')).toHaveAttribute('aria-pressed', 'false');
  });

  it('shows a topic the student typed as chosen, after a full-width or ideographic comma too', () => {
    render(<Interests start="machine learning，computer vision、algorithms" />);
    for (const name of ['Machine Learning', 'Computer Vision', 'Algorithms']) {
      expect(topic(name)).toHaveAttribute('aria-pressed', 'true');
    }
    expect(topic('Artificial Intelligence')).toHaveAttribute('aria-pressed', 'false');
  });

  it('follows the major', () => {
    render(<Interests major="History" />);
    expect(topic('Medieval')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Computer Vision' })).not.toBeInTheDocument();
  });

  it('shows the Chinese name and still writes the English term the records use', () => {
    language.locale = 'zh';
    render(<Interests />);
    fireEvent.click(topic('计算机视觉'));
    expect(box()).toHaveValue('Computer Vision');
    expect(topic('计算机视觉')).toHaveAttribute('aria-pressed', 'true');
  });

  it('says next to the label that the areas decide the order of professors', () => {
    render(<Interests />);
    expect(box()).toHaveAccessibleName('home.form.interestsLabel');
    expect(box()).toHaveAccessibleDescription('home.form.interestsHint');
  });
});

describe('AcademicProfileCard — international status switch', () => {
  // A screen reader announced an unnamed switch: the visible label sat in a
  // separate span with nothing tying it to the control.
  it('is named by its label and describes its hint', () => {
    const { update } = renderCard({ is_international: false });
    const toggle = screen.getByRole('switch', { name: 'home.form.internationalLabel' });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(toggle).toHaveAccessibleDescription('home.form.internationalHint');
    fireEvent.click(toggle);
    expect(update).toHaveBeenCalledWith('is_international', true);
  });
});

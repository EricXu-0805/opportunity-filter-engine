import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { DETAIL_FIELDS_VERSION, readDetailFields } from '@/lib/detail-fields';
import type { Opportunity } from '@/lib/types';
import { translate } from '@/i18n/translate';

vi.mock('@/components/ResponsivenessBadge', () => ({
  default: () => <span>unaccepted-professor-signal</span>,
}));

import { mainAction, NextStepPanel, type NextStepActions } from './NextStepPanel';
import { OpportunityHeader } from './OpportunityHeader';

// Every action on this header gates on the server-stamped truth, so the
// default fixture carries the shape a live record has.
export const ACTIONABLE_TRUTH = {
  listing_state: 'open',
  reference_only: false,
  actionable: true,
  accepting_state: 'accepting',
  reason_code: null,
  verified_at: null,
  expires_at: null,
} as const;

const OPP = {
  id: 'opp-1',
  title: 'Research Opportunity',
  organization: 'Example Lab',
  opportunity_type: 'Research',
  // A confirmed listing: reviewed source type plus the wire kind the server
  // sends with it. Tests that need an unreviewed or faculty record override
  // these explicitly.
  source_type: 'campus_program',
  record_kind: 'listing',
  target_truth: { ...ACTIONABLE_TRUTH },
  metadata: { is_active: true, confidence_score: 0.9 },
} as unknown as Opportunity;

// A live faculty profile as the backend actually emits one: a directory page
// states no listing and no acceptance, so both are `unknown` — never the
// (open, accepting) pair a confirmed listing carries. Overriding only
// `source_type` on the listing fixture leaves an impossible record whose wire
// kind and truth both belong to something else.
const FACULTY_TRUTH = {
  listing_state: 'unknown',
  reference_only: false,
  actionable: true,
  accepting_state: 'unknown',
  reason_code: null,
  verified_at: null,
  expires_at: null,
} as const;

function facultyOpp(overrides: Record<string, unknown> = {}): Opportunity {
  const row: Record<string, unknown> = {
    ...OPP,
    source_type: 'faculty_research',
    record_kind: 'faculty_contact',
    target_truth: { ...FACULTY_TRUTH },
    ...overrides,
  };
  // As the API sends a professor whose link is their own page, unless the
  // test says what the server answered.
  if (!('faculty_page' in overrides)) row.faculty_page = { kind: 'profile', url: row.source_url || row.url };
  return row as unknown as Opportunity;
}

const noop = () => {};
const t = (key: string) => key;

/**
 * The header with the next step beside it, as the page lays them out. The
 * buttons sat in the header until 2027-01-01; the rules about when one may
 * show did not move with the markup, so they are checked over both.
 */
function renderHeader({ onOpenRenovationModal, t: say = t, ...overrides }:
Partial<React.ComponentProps<typeof OpportunityHeader>> & Pick<NextStepActions, 'onOpenRenovationModal'> = {}) {
  const opp = overrides.opp ?? OPP;
  const actions: NextStepActions = {
    profileState: 'ready', onOpenEmailModal: noop, onOpenTailorModal: noop, tailorDisabled: false,
    onOpenRenovationModal, onShare: noop, shareCopied: false,
  };
  return render(
    <>
      <div data-testid="header">
        <OpportunityHeader
          opp={opp}
          isFavorited={false}
          favoriteDisabled={false}
          favoriteBusy={false}
          onStar={noop}
          t={say}
          {...overrides}
        />
      </div>
      <NextStepPanel opp={opp} action={mainAction(opp, actions, say)} actions={actions} signedOut={false} locale="en" t={say}>
        {null}
      </NextStepPanel>
    </>,
  );
}

const header = () => within(screen.getByTestId('header'));
const step = () => within(screen.getByTestId('next-step'));
/** A professor's page is linked from both, and both must agree on it. */
function expectPageLinks(name: string, href: string) {
  const links = screen.getAllByRole('link', { name });
  expect(links.map((link) => link.getAttribute('href'))).toEqual(links.map(() => href));
}
const isMain = (element: HTMLElement) => element.classList.contains('bg-indigo-600');

describe('a program whose page states an opening still ahead', () => {
  const program = (at: string | null) => ({
    ...OPP,
    url: 'https://summerprogram.unl.edu/',
    application: { application_url: 'https://summerprogram.unl.edu/' },
    ...(at ? {
      application_opens: {
        on: '2026-11-15', at, text: 'November 15',
        quote: 'November 15: Online application opens.', source_url: 'https://summerprogram.unl.edu/',
      },
    } : {}),
  } as unknown as typeof OPP);

  it('says when applications open and offers no Apply until then', () => {
    renderHeader({ opp: program('2999-11-15T06:00:00+00:00') });
    expect(header().getByText('badges.applicationsOpenOn')).toBeInTheDocument();
    expect(step().getByText('badges.applicationsOpenOn')).toBeInTheDocument();
    expect(screen.queryByText('detail.apply')).toBeNull();
  });

  it.each([['en', 'Applications open November 15'], ['zh', '申请开放日：November 15']] as const)(
    'gives the opening date as the page writes it (%s)', (locale, badge) => {
      renderHeader({ opp: program('2999-11-15T06:00:00+00:00'), t: (key, vars) => translate(locale, key, vars) });
      expect(header().getByText(badge)).toBeInTheDocument();
      expect(screen.queryByText(/2026-11-15/)).toBeNull();
    },
  );

  it('offers Apply once it has passed, and on an older backend payload', () => {
    for (const at of ['2000-11-15T06:00:00+00:00', null]) {
      const { unmount } = renderHeader({ opp: program(at) });
      expect(screen.queryByText('badges.applicationsOpenOn')).toBeNull();
      expect(screen.getByText('detail.apply')).toBeInTheDocument();
      unmount();
    }
  });

  it('says nothing about an opening on a listing the server no longer calls actionable', () => {
    const closed = {
      ...program('2999-11-15T06:00:00+00:00'),
      target_truth: {
        ...ACTIONABLE_TRUTH, listing_state: 'closed', actionable: false,
        accepting_state: 'not_accepting', reason_code: 'listing_closed',
      },
    } as unknown as typeof OPP;
    renderHeader({ opp: closed });
    expect(screen.queryByText('badges.applicationsOpenOn')).toBeNull();
  });
});

describe('OpportunityHeader MVP release surface', () => {
  it('badges a remote posting using the values the pipeline writes', () => {
    // The badge tested `remote_option === 'yes'`. The corpus vocabulary is
    // {unknown, no, remote, hybrid, null} — 'yes' does not occur once — so it
    // was unreachable for 100% of traffic while 67 genuinely remote or hybrid
    // records showed nothing.
    renderHeader({ opp: { ...OPP, remote_option: 'remote' } as unknown as typeof OPP });
    expect(screen.getByText('badges.remoteOk')).toBeInTheDocument();
  });

  it('distinguishes hybrid from fully remote', () => {
    renderHeader({ opp: { ...OPP, remote_option: 'hybrid' } as unknown as typeof OPP });
    expect(screen.getByText('badges.hybrid')).toBeInTheDocument();
    expect(screen.queryByText('badges.remoteOk')).toBeNull();
  });

  it('badges nothing when the posting says on-site or says nothing', () => {
    for (const value of ['no', 'unknown']) {
      const { unmount } = renderHeader({
        opp: { ...OPP, remote_option: value } as unknown as typeof OPP,
      });
      expect(screen.queryByText('badges.remoteOk')).toBeNull();
      expect(screen.queryByText('badges.hybrid')).toBeNull();
      unmount();
    }
  });

  it('hedges the pay badge when the pay value was read off the page', () => {
    // "in many cases, funding or a stipend" set paid: yes on 220 records via a
    // substring scan. A green "Paid" is a student planning a summer around it.
    renderHeader({
      opp: { ...OPP, paid: 'yes', paid_attribution: 'inferred' } as unknown as typeof OPP,
    });
    expect(screen.getByText('badges.fundingMentioned')).toBeInTheDocument();
    expect(screen.queryByText('badges.paid')).toBeNull();
  });

  it('keeps the plain pay badge when the posting stated it', () => {
    renderHeader({ opp: { ...OPP, paid: 'yes' } as unknown as typeof OPP });
    expect(screen.getByText('badges.paid')).toBeInTheDocument();
    expect(screen.queryByText('badges.fundingMentioned')).toBeNull();
  });

  it('keeps Tailor while hiding Professor Signals', () => {
    renderHeader();

    expect(screen.getByText('card.tailorResume')).toBeInTheDocument();
    expect(screen.queryByText('unaccepted-professor-signal')).not.toBeInTheDocument();
  });

  it.each([
    [undefined, 'Faculty profile · openings not confirmed'],
    ['unavailable', 'Faculty profile · openings not confirmed'],
    ['sign_in_required', 'Faculty contact for inquiries · openings not confirmed'],
    ['revealed', 'Faculty contact for inquiries · openings not confirmed'],
  ] as const)('separates a readable faculty profile from an inquiry channel (%s)', (status, label) => {
    renderHeader({ opp: facultyOpp({ contact_email_status: status }), t: key => translate('en', key) });
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: translate('en', 'detail.apply') })).toBeNull();
  });

  it.each([
    [undefined, true],
    ['unavailable', true],
    ['sign_in_required', false],
    ['revealed', false],
  ] as const)('emphasizes the individual faculty page when contact is unavailable (%s)', (status, primary) => {
    const person = 'https://example.edu/profiles/example-professor';
    renderHeader({ opp: facultyOpp({ url: person, contact_email_status: status }) });
    expect(header().getByRole('link', { name: 'detail.viewFacultyProfile' })).toHaveAttribute('href', person);
    const link = step().getByRole('link', { name: primary ? 'detail.nextStep.openFacultyPage' : 'detail.viewFacultyProfile' });
    expect(link).toHaveAttribute('href', person);
    expect(isMain(link)).toBe(primary);
    // One main button, never two.
    expect(isMain(screen.getByRole('button', { name: 'detail.draftEmail' }))).toBe(!primary);
  });

  it.each([
    [undefined, 'https://chass.ncsu.edu/people/jrclayt2/'],
    ['https://chass.ncsu.edu/group/faculty/', undefined],
  ])('offers only the reviewed directory for an inactive contact whose profile belongs to someone else', (directory, oldUrl) => {
    renderHeader({ opp: facultyOpp({
      source: 'ncsu_faculty', url: oldUrl, source_url: oldUrl, archived_faculty_directory_url: directory,
      metadata: { deactivation_reason: 'profile_identity_mismatch' },
      target_truth: { ...FACULTY_TRUTH, actionable: false, reason_code: 'inactive' },
    }) });
    expect(screen.queryByRole('link', { name: 'detail.viewFacultyProfile' })).toBeNull();
    if (directory) {
      expectPageLinks('detail.viewSource', directory);
    } else {
      expect(screen.queryByRole('link', { name: 'detail.viewSource' })).toBeNull();
    }
  });

  // The API gives no answer for such a row, and the rules from before the
  // answer would call any link left on it the person's profile.
  it('keeps the reviewed directory as the source when the server gives no answer for an archived contact', () => {
    const directory = 'https://chass.ncsu.edu/group/faculty/';
    renderHeader({ opp: facultyOpp({
      source: 'ncsu_faculty', archived_faculty_directory_url: directory, faculty_page: undefined,
      metadata: { deactivation_reason: 'profile_identity_mismatch' },
      target_truth: { ...FACULTY_TRUTH, actionable: false, reason_code: 'inactive' },
    }) });
    expect(screen.queryByRole('link', { name: 'detail.viewFacultyProfile' })).toBeNull();
    expectPageLinks('detail.viewSource', directory);
  });

  // Whether the link is the person's own page or a roster is the server's
  // answer (`faculty_page`): it sees every row of the unit, this page one.
  const roster = 'https://chem.example.edu/people/faculty/';
  const personal = 'https://chem.example.edu/people/ada-example';

  it('opens the person’s own page as the faculty profile, apart from the roster that was read', () => {
    renderHeader({ opp: facultyOpp({
      source_url: roster, url: personal, faculty_page: { kind: 'profile', url: personal },
    }) });
    expect(header().getByRole('link', { name: 'detail.viewFacultyProfile' })).toHaveAttribute('href', personal);
    expect(step().getByRole('link', { name: 'detail.nextStep.openFacultyPage' })).toHaveAttribute('href', personal);
    expect(screen.queryByRole('link', { name: 'detail.apply' })).toBeNull();
  });

  it.each(['en', 'zh'] as const)('names a roster link as the department directory, never the profile (%s)', locale => {
    renderHeader({ opp: facultyOpp({ source_url: roster, url: roster, faculty_page: { kind: 'directory', url: roster } }),
      t: key => translate(locale, key) });
    expectPageLinks(locale === 'en' ? 'View department directory' : '查看院系教师名录', roster);
    expect(screen.queryByRole('link', { name: translate(locale, 'detail.viewFacultyProfile') })).toBeNull();
    expect(screen.queryByRole('link', { name: translate(locale, 'detail.viewSource') })).toBeNull();
  });

  it.each([
    [undefined, true], ['unavailable', true], ['sign_in_required', false], ['revealed', false],
  ] as const)('emphasizes the department directory, under that name, only when contact is unavailable (%s)', (status, primary) => {
    renderHeader({ opp: facultyOpp({
      source_url: roster, url: roster, faculty_page: { kind: 'directory', url: roster }, contact_email_status: status,
    }) });
    expectPageLinks('detail.viewDepartmentDirectory', roster);
    expect(isMain(step().getByRole('link', { name: 'detail.viewDepartmentDirectory' }))).toBe(primary);
    expect(isMain(screen.getByRole('button', { name: 'detail.draftEmail' }))).toBe(!primary);
    expect(screen.queryByRole('link', { name: 'detail.viewFacultyProfile' })).toBeNull();
  });

  it.each([
    { kind: 'profile', url: 'javascript:alert(1)' }, { kind: 'lab', url: personal },
  ])('labels a link with an unreadable answer from the server as a source (%j)', (answer) => {
    renderHeader({ opp: facultyOpp({ source_url: roster, url: personal, faculty_page: answer }) });
    expectPageLinks('detail.viewSource', roster);
    expect(screen.queryByRole('link', { name: 'detail.viewFacultyProfile' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'detail.viewDepartmentDirectory' })).toBeNull();
  });

  it.each([undefined, null])('keeps the link as before when the server gives no answer (%j)', (answer) => {
    // An API from before the field, while the site and the API deploy apart.
    renderHeader({ opp: facultyOpp({ source_url: personal, url: personal, faculty_page: answer }) });
    expectPageLinks('detail.viewFacultyProfile', personal);
    expect(screen.queryByRole('link', { name: 'detail.viewDepartmentDirectory' })).toBeNull();
  });

  it.each([undefined, null])('does not emphasize a link the server has not classified (%j)', (answer) => {
    // An older API: the old guess can call a roster the faculty profile.
    renderHeader({ opp: facultyOpp({ source_url: personal, url: personal, faculty_page: answer, contact_email_status: 'unavailable' }) });
    expect(isMain(step().getByRole('link', { name: 'detail.viewFacultyProfile' }))).toBe(false);
  });

  it('labels a faculty directory record as a contact, not a confirmed opening', () => {
    renderHeader({
      opp: facultyOpp({
        url: 'https://faculty.example.edu/real-profile',
        paid: 'yes',
        on_campus: true,
        remote_option: 'yes',
        deadline: '2020-01-01',
        deadline_is_estimate: false,
        eligibility: {
          international_friendly: 'yes',
          citizenship_required: false,
          preferred_year: [],
          majors: [],
          skills_required: [],
        },
        application: {
          application_effort: 'unknown',
          requires_resume: 'unknown',
          contact_method: 'email',
          application_url: 'https://fake.example.edu/apply',
        },
      }),
    });
    expect(screen.getByText('card.facultyContactUnconfirmed')).toBeInTheDocument();
    expect(header().getByRole('link', { name: 'detail.viewFacultyProfile' })).toHaveAttribute(
      'href',
      'https://faculty.example.edu/real-profile',
    );
    expect(screen.queryByRole('link', { name: 'detail.apply' })).not.toBeInTheDocument();
    expect(screen.queryByText('badges.paid')).not.toBeInTheDocument();
    expect(screen.queryByText('badges.onCampus')).not.toBeInTheDocument();
    expect(screen.queryByText('badges.remoteOk')).not.toBeInTheDocument();
    expect(screen.queryByText('badges.internationalFriendly')).not.toBeInTheDocument();
    expect(screen.queryByText('badges.pastDeadline')).not.toBeInTheDocument();
    expect(screen.queryByText('2020-01-01')).not.toBeInTheDocument();
  });

  it('renders an undergraduate stop state and hides Draft Email', () => {
    renderHeader({
      opp: facultyOpp({
        faculty_availability_status: 'not_accepting_undergraduates',
        // The truth the backend stamps alongside that status. An actionable
        // truth here would be a combination the current wire never produces,
        // and the badge would then be tested against an impossible record.
        target_truth: {
          listing_state: 'unknown',
          reference_only: false,
          actionable: false,
          accepting_state: 'not_accepting',
          reason_code: 'faculty_not_accepting',
          verified_at: null,
          expires_at: null,
        },
        url: 'https://faculty.example.edu/profile',
      }),
    });

    expect(screen.getByText('card.facultyNotAcceptingUndergraduates')).toBeInTheDocument();
    expect(screen.queryByText('card.facultyContactUnconfirmed')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'detail.draftEmail' })).not.toBeInTheDocument();
    expectPageLinks('detail.viewFacultyProfile', 'https://faculty.example.edu/profile');
  });

  it.each([
    ['open but not accepting-stated', { listing_state: 'open', accepting_state: 'unknown' }],
    ['unstamped yet claiming to accept', { listing_state: 'unknown', accepting_state: 'accepting' }],
  ])('suspends every CTA for a live truth that is %s', (_label, fields) => {
    // Both claim `actionable`. Neither is a shape the backend emits, so the
    // page cannot vouch for the record — and Apply, Draft Email and Tailor
    // all unlock off exactly that vouching.
    renderHeader({
      opp: {
        ...OPP,
        target_truth: { ...ACTIONABLE_TRUTH, ...fields },
        application: { application_url: 'https://example.edu/apply-here' },
        url: 'https://example.edu/source',
      } as Opportunity,
    });

    expect(screen.getByText('detail.unverifiedBanner')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'detail.apply' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'detail.draftEmail' })).not.toBeInTheDocument();
    expect(screen.queryByText('card.tailorResume')).not.toBeInTheDocument();
    expect(screen.queryByText('apply-here')).not.toBeInTheDocument();
  });

  it('gives the faculty stop its own banner, not the closed-listing one', () => {
    // The server-stamped truth, not just the legacy status field. Without
    // `target_truth` the posture is `unknown` and the vague banner renders,
    // which would let a wrong branch pass unnoticed.
    renderHeader({
      opp: facultyOpp({
        faculty_availability_status: 'not_accepting_undergraduates',
        // The canonical refusal shape for this reason, overriding the live
        // faculty truth the helper supplies.
        target_truth: {
          listing_state: 'unknown',
          reference_only: false,
          actionable: false,
          accepting_state: 'not_accepting',
          reason_code: 'faculty_not_accepting',
          verified_at: null,
          expires_at: null,
        },
        application: { application_url: 'https://example.edu/apply-here' },
        url: 'https://faculty.example.edu/profile',
      }),
    });

    expect(screen.getByText('detail.notAcceptingBanner')).toBeInTheDocument();
    // None of the other three explanations. A closed listing, a reference
    // record and a deactivated row are different facts about different things.
    expect(screen.queryByText('detail.closedBanner')).not.toBeInTheDocument();
    expect(screen.queryByText('detail.referenceBanner')).not.toBeInTheDocument();
    expect(screen.queryByText('detail.inactiveBanner')).not.toBeInTheDocument();
    expect(screen.queryByText('detail.unverifiedBanner')).not.toBeInTheDocument();

    // Every outbound action is gone, not merely disabled: a disabled control
    // still sits in the accessibility tree and still says the action exists.
    expect(screen.queryByRole('link', { name: 'detail.apply' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'detail.draftEmail' })).not.toBeInTheDocument();
    expect(screen.queryByText('card.tailorResume')).not.toBeInTheDocument();
    expect(screen.queryByText('card.renovateResume')).not.toBeInTheDocument();
    expect(screen.queryByText('apply-here')).not.toBeInTheDocument();
    // Reading the source stays available — that is what "kept for reference"
    // means.
    expectPageLinks('detail.viewFacultyProfile', 'https://faculty.example.edu/profile');
  });

  it('renders research inactivity as a warning without disabling an inquiry', () => {
    renderHeader({
      opp: facultyOpp({ faculty_availability_status: 'research_inactive' }),
    });
    expect(screen.getByText('card.facultyResearchInactive')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'detail.draftEmail' })).toBeInTheDocument();
  });

  it('shows Renovate only when the parent supplies its handler', () => {
    // This leaf does not read the release flag. OpportunityDetail owns the
    // public gate; this preserves dormant implementation coverage without
    // making the MVP surface reachable.
    const { unmount } = renderHeader();
    expect(screen.queryByText('card.renovateResume')).not.toBeInTheDocument();
    unmount();

    renderHeader({ onOpenRenovationModal: noop });
    expect(screen.getByText('card.renovateResume')).toBeInTheDocument();
  });
});

/** A local calendar date `days` ahead, so daysUntil's local parse is exact. */
function localDateIn(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return [
    d.getFullYear(),
    `${d.getMonth() + 1}`.padStart(2, '0'),
    `${d.getDate()}`.padStart(2, '0'),
  ].join('-');
}

// Everything a listing carries, all of it poisonous. The record IS a listing —
// a reviewed source type, the wire kind to match — so nothing here is in doubt
// except whether the offer is still on.
const OFFER_POISON = {
  opportunity_type: 'POISON_TYPE',
  paid: 'yes',
  on_campus: true,
  // The value the pipeline writes. This said 'yes', which the corpus
  // vocabulary {unknown, no, remote, hybrid, null} does not contain — so the
  // control below asserted a badge that production could never render, and
  // the dead badge went unnoticed.
  remote_option: 'remote',
  location: 'POISON Urbana, IL',
  // Tomorrow, computed at run time. A date in 2099 produces no urgency band
  // at all, so every "no countdown" assertion below would hold with the
  // deadline gate deleted — the single-point mutant would survive.
  deadline: localDateIn(1),
  deadline_is_estimate: false,
  eligibility: {
    international_friendly: 'yes',
    citizenship_required: false,
    preferred_year: [], majors: [], skills_required: [],
  },
  application: {
    application_effort: 'low',
    requires_resume: 'yes',
    contact_method: 'email',
    application_url: 'https://example.edu/apply-here',
  },
  url: 'https://example.edu/source',
};

// `POISON TYPE`, not `POISON_TYPE`: formatType turns the underscore into a
// space before rendering, so asserting the raw field value would be an
// assertion that can never match — vacuous in both directions.
const OFFER_BADGES = [
  'POISON TYPE', 'badges.paid', 'badges.onCampus', 'badges.remoteOk',
  'badges.internationalFriendly', 'POISON Urbana, IL',
];

// Every non-actionable shape, each with the ONE banner it is allowed to show.
// Four of these used to be three: `record_kind_unverified` fell off the end of
// the ternary chain onto `detail.closedBanner`, telling a student an
// application window had shut on a record nobody had reviewed.
const DEAD_STATES: Array<[string, Record<string, unknown>, unknown, string]> = [
  ['closed listing', { source_type: 'campus_program', record_kind: 'listing' }, {
    listing_state: 'closed', reference_only: false, actionable: false,
    accepting_state: 'not_accepting', reason_code: 'listing_closed',
    verified_at: null, expires_at: null,
  }, 'detail.closedBanner'],
  ['reference record', { source_type: 'campus_program', record_kind: 'listing' }, {
    listing_state: 'unknown', reference_only: true, actionable: false,
    accepting_state: 'unknown', reason_code: 'reference_only',
    verified_at: null, expires_at: null,
  }, 'detail.referenceBanner'],
  ['deactivated record', { source_type: 'campus_program', record_kind: 'listing' }, {
    listing_state: 'unknown', reference_only: false, actionable: false,
    accepting_state: 'unknown', reason_code: 'inactive',
    verified_at: null, expires_at: null,
  }, 'detail.inactiveBanner'],
  // The availability status travels with the truth, because that status is
  // where the reason comes from. Without it the record would be refused for a
  // reason nothing on it states.
  ['faculty who said no', {
    source_type: 'faculty_research',
    record_kind: 'faculty_contact',
    faculty_availability_status: 'not_accepting_undergraduates',
    faculty_page: { kind: 'profile', url: 'https://example.edu/source' },
  }, {
    listing_state: 'unknown', reference_only: false, actionable: false,
    accepting_state: 'not_accepting', reason_code: 'faculty_not_accepting',
    verified_at: null, expires_at: null,
  }, 'detail.notAcceptingBanner'],
  // Only an unreviewed kind may claim this reason — see readTruth. A source
  // type outside the listing allowlist WITH the matching wire kind, so the
  // derived/wire agreement check actually runs; deleting both fields would
  // skip it entirely.
  ['unreviewed kind', {
    source_type: 'departmental_newsletter', record_kind: 'unknown',
  }, {
    listing_state: 'unknown', reference_only: false, actionable: false,
    accepting_state: 'unknown', reason_code: 'record_kind_unverified',
    verified_at: null, expires_at: null,
  }, 'detail.kindUnverifiedBanner'],
  // Not a reason at all: a truth this build cannot parse.
  ['unreadable truth', { source_type: 'campus_program', record_kind: 'listing' },
    { listing_state: 'open' }, 'detail.unverifiedBanner'],
];

const ALL_BANNERS = DEAD_STATES.map(([, , , key]) => key);

describe('OpportunityHeader — a target we cannot vouch for states no terms', () => {
  function renderDead(kind: Record<string, unknown>, truth: unknown) {
    return renderHeader({
      opp: { ...OPP, ...OFFER_POISON, ...kind, target_truth: truth } as unknown as Opportunity,
    });
  }

  it.each(DEAD_STATES)('shows no offer term for a %s', (_label, kind, truth) => {
    renderDead(kind, truth);
    for (const text of OFFER_BADGES) {
      expect(screen.queryByText(text)).toBeNull();
    }
    // No deadline phrasing of any kind: not the date, not "past deadline",
    // and — since the fixture's deadline is tomorrow — not the urgency band
    // that a live listing genuinely renders for it.
    expect(screen.queryByText(OFFER_POISON.deadline)).toBeNull();
    expect(screen.queryByText('badges.pastDeadline')).toBeNull();
    expect(screen.queryByText(/^deadline\./)).toBeNull();
    // A refused target is never also announced as an unconfirmed contact:
    // for a listing there is no such badge, and for the faculty stop the red
    // one above already says it in the source's own words.
    expect(screen.queryByText('card.facultyContactUnconfirmed')).toBeNull();
  });

  it.each(DEAD_STATES)('gives a %s its own banner and no other', (_label, kind, truth, key) => {
    renderDead(kind, truth);
    expect(screen.getByText(key)).toBeInTheDocument();
    for (const other of ALL_BANNERS.filter((b) => b !== key)) {
      expect(screen.queryByText(other)).toBeNull();
    }
  });

  it.each(DEAD_STATES)('keeps identity, source and the star for a %s', (_label, kind, truth) => {
    renderDead(kind, truth);
    expect(screen.getByText('Research Opportunity')).toBeInTheDocument();
    expect(screen.getByText('Example Lab')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'detail.favoriteAdd' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'detail.share' })).toBeInTheDocument();
    // Readable at the source, and never under an Apply label.
    expect(screen.queryByRole('link', { name: 'detail.apply' })).toBeNull();
    expectPageLinks(kind.source_type === 'faculty_research'
      ? 'detail.viewFacultyProfile'
      : 'detail.viewSource', 'https://example.edu/source');
    // Nothing can be done about it, so nothing is drawn as the thing to do.
    expect(document.querySelector('.bg-indigo-600')).toBeNull();
  });

  it.each([1, 20])('counts no days to a deadline we estimated (%i days ahead)', (days) => {
    renderHeader({
      opp: {
        ...OPP, ...OFFER_POISON, deadline: localDateIn(days), deadline_is_estimate: true,
        target_truth: { ...ACTIONABLE_TRUTH },
      } as unknown as Opportunity,
    });
    expect(screen.queryByText(/^deadline\./)).toBeNull();
  });

  it('keeps every one of those terms while the listing IS current', () => {
    // The control. Hiding all of it unconditionally passes every case above.
    renderHeader({
      opp: { ...OPP, ...OFFER_POISON, target_truth: { ...ACTIONABLE_TRUTH } } as unknown as Opportunity,
    });
    for (const text of OFFER_BADGES) {
      expect(screen.getByText(text)).toBeInTheDocument();
    }
    // The countdown the dead cases must not have. Tomorrow is one day out, so
    // this is the singular phrasing rather than the {days} one.
    expect(screen.getByText('deadline.urgentSingle')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'detail.apply' })).toBeInTheDocument();
    for (const banner of ALL_BANNERS) {
      expect(screen.queryByText(banner)).toBeNull();
    }
  });

  it('a live faculty profile keeps its department, school and contact framing but states no terms', () => {
    // The other control, and the one that separates "hide everything for a
    // non-listing" from "hide the terms of an offer". A directory row is a
    // live thing to act on; it just has no offer.
    renderHeader({
      opp: facultyOpp({ ...OFFER_POISON, department: 'Department of Example Studies' }),
    });
    expect(screen.getByText('card.facultyContactUnconfirmed')).toBeInTheDocument();
    expect(screen.getByText('Department of Example Studies')).toBeInTheDocument();
    expect(screen.getByText('Example Lab')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'detail.draftEmail' })).toBeInTheDocument();
    for (const text of ['POISON TYPE', 'badges.paid', 'badges.onCampus',
      'badges.remoteOk', 'badges.internationalFriendly', OFFER_POISON.location, OFFER_POISON.deadline]) {
      expect(screen.queryByText(text)).toBeNull();
    }
    expect(screen.queryByText(/^deadline\./)).toBeNull();
    for (const banner of ALL_BANNERS) {
      expect(screen.queryByText(banner)).toBeNull();
    }
  });
});

describe('who the professor is', () => {
  const facts = (rank: object) => readDetailFields({ detail_fields: {
    version: DETAIL_FIELDS_VERSION, fields: { professor_or_lab: rank },
  } });
  const opp = facultyOpp({ department: 'Biology', url: 'https://example.edu/people/ada' });

  it('gives title, department, school and the official page in the header', () => {
    renderHeader({ opp, detailFields: facts({ explicit: { faculty_rank: 'Associate Professor' } }) });
    expect(screen.getByTestId('header')).toHaveTextContent('Associate Professor · Biology · Example Lab');
    expect(header().getByRole('link', { name: 'detail.viewFacultyProfile' })).toHaveAttribute('href', 'https://example.edu/people/ada');
  });

  it('marks a title we wrote ourselves, and leaves out one nobody states', () => {
    const { unmount } = renderHeader({ opp, detailFields: facts({ inferred: { faculty_rank: { value: 'Professor', basis: 'configured' } } }) });
    expect(header().getByText('detail.facts.state.inferred')).toBeInTheDocument();
    unmount();
    renderHeader({ opp, detailFields: facts({}) });
    expect(header().queryByText(/detail\.facts/)).toBeNull();
    expect(screen.getByTestId('header')).toHaveTextContent('Biology · Example Lab');
  });
});

describe('OpportunityHeader favorite control — disabled vs busy', () => {
  it('is enabled and not busy in the normal (idle) state', () => {
    renderHeader({ favoriteDisabled: false, favoriteBusy: false });
    const star = screen.getByRole('button', { name: 'detail.favoriteAdd' });
    expect(star).not.toBeDisabled();
    expect(star).toHaveAttribute('aria-busy', 'false');
  });

  it('is disabled and busy while hydration/save is actually in flight', () => {
    renderHeader({ favoriteDisabled: true, favoriteBusy: true });
    const star = screen.getByRole('button', { name: 'detail.favoriteAdd' });
    expect(star).toBeDisabled();
    expect(star).toHaveAttribute('aria-busy', 'true');
  });

  it('is disabled but NOT busy after a hydration failure — an error is not "busy", and Retry (elsewhere) is the only recovery path', () => {
    renderHeader({ favoriteDisabled: true, favoriteBusy: false });
    const star = screen.getByRole('button', { name: 'detail.favoriteAdd' });
    expect(star).toBeDisabled();
    expect(star).toHaveAttribute('aria-busy', 'false');
  });
});

describe('OpportunityHeader — M03 location and pay provenance', () => {
  it('shows no pin for a listing located only by its host school', () => {
    renderHeader({
      opp: { ...OPP, location: 'Durham, NC', location_attribution: 'institution' } as Opportunity,
    });
    expect(screen.queryByText('Durham, NC')).toBeNull();
  });

  it('shows a location the posting stated', () => {
    renderHeader({ opp: { ...OPP, location: 'Seattle, WA' } as Opportunity });
    expect(screen.getByText('Seattle, WA')).toBeInTheDocument();
  });

  it('marks a location we read off another record as inferred', () => {
    renderHeader({
      opp: { ...OPP, location: 'Springfield, IL', location_attribution: 'inferred' } as Opportunity,
    });
    expect(screen.getByText('detail.locationInferred')).toBeInTheDocument();
  });

  it('states no city for a professor: it is the school\'s, which the school name already says', () => {
    renderHeader({ opp: facultyOpp({ location: 'Ann Arbor, MI', location_attribution: 'institution' }) });
    expect(screen.queryByText(/Ann Arbor/)).toBeNull();
  });

  it('hedges a stipend we defaulted rather than read', () => {
    renderHeader({ opp: { ...OPP, paid: 'stipend', paid_attribution: 'inferred' } as Opportunity });
    expect(screen.getByText('badges.payUnconfirmed')).toBeInTheDocument();
    expect(screen.queryByText('badges.stipend')).toBeNull();
  });

  it('marks an "unpaid" we inferred, and keeps a stated one plain', () => {
    renderHeader({ opp: { ...OPP, paid: 'no', paid_attribution: 'inferred' } as Opportunity });
    expect(screen.getByText('badges.unpaidInferred')).toBeInTheDocument();
    expect(screen.queryByText('badges.unpaid')).toBeNull();
  });

  it('keeps a stated "unpaid" plain', () => {
    renderHeader({ opp: { ...OPP, paid: 'no' } as Opportunity });
    expect(screen.getByText('badges.unpaid')).toBeInTheDocument();
  });

  it('keeps a stated stipend', () => {
    renderHeader({ opp: { ...OPP, paid: 'stipend' } as Opportunity });
    expect(screen.getByText('badges.stipend')).toBeInTheDocument();
  });

  it('marks an international welcome we inferred, as the pay badge beside it is marked', () => {
    // purdue-af71941ba814 (a configured program's answer) read "International
    // friendly" here while the cards and the facts called it our inference.
    const inferred = {
      ...OPP,
      eligibility: { international_friendly: 'yes' },
      international_attribution: 'inferred',
    } as unknown as Opportunity;
    const { unmount } = renderHeader({ opp: inferred });
    expect(screen.getByText('badges.internationalFriendlyInferred')).toBeInTheDocument();
    expect(screen.queryByText('badges.internationalFriendly')).toBeNull();
    unmount();
    for (const [locale, label] of [['en', 'International friendly (inferred)'], ['zh', '国际友好（推断）']] as const) {
      const { unmount: done } = renderHeader({ opp: inferred, t: (key: string) => translate(locale, key) });
      expect(screen.getByText(label)).toBeInTheDocument();
      done();
    }
  });

  it('says no more than the facts below it: inferred there is inferred here', () => {
    const opp = { ...OPP, eligibility: { international_friendly: 'yes' } } as unknown as Opportunity;
    const facts = (truths: object) => readDetailFields({ detail_fields: {
      version: DETAIL_FIELDS_VERSION, fields: { eligibility: truths },
    } });
    const inferred = { international_students: { value: 'yes', basis: 'program_policy' } };
    const { unmount } = renderHeader({ opp, detailFields: facts({ inferred }) });
    expect(screen.getByText('badges.internationalFriendlyInferred')).toBeInTheDocument();
    unmount();
    renderHeader({ opp, detailFields: facts({ explicit: { international_students: 'yes' } }) });
    expect(screen.getByText('badges.internationalFriendly')).toBeInTheDocument();
  });

  it('keeps a stated international welcome plain', () => {
    renderHeader({
      opp: { ...OPP, eligibility: { international_friendly: 'yes' } } as unknown as Opportunity,
    });
    expect(screen.getByText('badges.internationalFriendly')).toBeInTheDocument();
    expect(screen.queryByText('badges.internationalFriendlyInferred')).toBeNull();
  });
});

it('links the archived detail to the current faculty record without changing its status', () => {
  const opp = facultyOpp({
    current_faculty_id: 'faculty-purdue-cs-bb6831d2',
    target_truth: { ...FACULTY_TRUTH, actionable: false, reason_code: 'inactive' },
  });
  renderHeader({ opp });
  expect(screen.getByText('detail.inactiveBanner')).toBeInTheDocument();
  expect(screen.queryByText('card.facultyContactUnconfirmed')).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'detail.currentFacultyRecord' }))
    .toHaveAttribute('href', '/opportunities/faculty-purdue-cs-bb6831d2');
  expect(screen.queryByRole('link', { name: 'detail.applyNow' })).not.toBeInTheDocument();
});

it.each([
  ['en', 'Department staff profile. The university lists the current role as Executive Assistant to the Chair and Communications Manager.'],
  ['zh', '院系工作人员资料。校方名录所列现职为系主任行政助理兼传播事务经理。'],
] as const)('identifies the reviewed department staff appointment for a saved record in %s', (locale, expected) => {
  const opp = facultyOpp({
    source_type: 'campus_department', record_kind: 'listing',
    verified_department_staff_role: { en: 'Executive Assistant to the Chair and Communications Manager', zh: '系主任行政助理兼传播事务经理' },
    target_truth: { ...FACULTY_TRUTH, actionable: false, reason_code: 'inactive' },
  });
  renderHeader({ opp, locale, t: (key, vars) => translate(locale, key, vars) });
  expect(screen.getByRole('status')).toHaveTextContent(expected);
  expect(screen.queryByText(translate(locale, 'detail.inactiveBanner'))).not.toBeInTheDocument();
});

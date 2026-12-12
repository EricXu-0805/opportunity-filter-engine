import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { en, zh } from '@/i18n/dictionaries';
import { OpportunityCard } from './OpportunityCard';
import type { Opp, TFunc } from './types';

const t = ((key: string) => key) as TFunc;
const noop = () => {};

describe('OpportunityCard faculty trust boundary', () => {
  it('labels a non-professor faculty contact neutrally when expanded', () => {
    render(
      <OpportunityCard
        opp={{
          id: 'faculty-lecturer',
          title: 'Senior Lecturer profile',
          source_type: 'faculty_research',
          pi_name: 'Ada Lovelace',
        }}
        selectionMode={false}
        isSelected={false}
        selectedSize={0}
        isExpanded
        hasProfile={false}
        onToggleExpand={noop}
        onToggleSelect={noop}
        onRemove={noop}
        onOpenEmailModal={noop}
        tailorDisabled={false}
        t={t}
      />,
    );
    expect(screen.getByText('card.facultyMember')).toBeInTheDocument();
    expect(screen.queryByText('PI:')).toBeNull();
  });

  it('does not publish poisoned opening requirements when expanded', () => {
    const faculty: Opp = {
      id: 'faculty-ada',
      title: 'Ada profile',
      source_type: 'faculty_research',
      eligibility: {
        international_friendly: 'yes',
        skills_required: ['FAKE_REQUIRED_SKILL'],
      },
    };

    render(
      <OpportunityCard
        opp={faculty}
        selectionMode={false}
        isSelected={false}
        selectedSize={0}
        isExpanded
        hasProfile={false}
        onToggleExpand={noop}
        onToggleSelect={noop}
        onRemove={noop}
        onOpenEmailModal={noop}
        tailorDisabled={false}
        t={t}
      />,
    );

    expect(screen.queryByText('FAKE_REQUIRED_SKILL')).toBeNull();
    expect(screen.queryByText('favorites.requiredSkills')).toBeNull();
  });

  it('shows the undergraduate stop precisely and removes Draft Email', () => {
    const openEmail = vi.fn();
    const faculty: Opp = {
      id: 'faculty-unavailable',
      title: 'Unavailable faculty profile',
      source_type: 'faculty_research',
      faculty_availability_status: 'not_accepting_undergraduates',
      url: 'https://faculty.example/profile',
      faculty_page: { kind: 'profile', url: 'https://faculty.example/profile' },
    };

    render(
      <OpportunityCard
        opp={faculty}
        selectionMode={false}
        isSelected={false}
        selectedSize={0}
        isExpanded={false}
        hasProfile
        onToggleExpand={noop}
        onToggleSelect={noop}
        onRemove={noop}
        onOpenEmailModal={openEmail}
        tailorDisabled={false}
        t={t}
      />,
    );

    expect(screen.getByText('card.facultyNotAcceptingUndergraduates')).toBeInTheDocument();
    expect(screen.queryByText('card.facultyContactUnconfirmed')).toBeNull();
    expect(screen.queryByText('card.draftEmail')).toBeNull();
    expect(openEmail).not.toHaveBeenCalled();
    expect(screen.getByText('card.viewFacultyPage')).toBeInTheDocument();
  });

  it('shows research inactivity but keeps a careful Draft Email path', () => {
    const openEmail = vi.fn();
    render(
      <OpportunityCard
        opp={{
          id: 'faculty-inactive',
          title: 'Faculty profile',
          source_type: 'faculty_research',
          faculty_availability_status: 'research_inactive',
          // Research-inactive is a precise, separate signal: the record itself
          // is still actionable, which is exactly what keeps the careful
          // Draft Email path available here.
          target_truth: {
            listing_state: 'unknown',
            reference_only: false,
            actionable: true,
            accepting_state: 'unknown',
            reason_code: null,
            verified_at: null,
            expires_at: null,
          },
        }}
        selectionMode={false}
        isSelected={false}
        selectedSize={0}
        isExpanded={false}
        hasProfile
        onToggleExpand={noop}
        onToggleSelect={noop}
        onRemove={noop}
        onOpenEmailModal={openEmail}
        tailorDisabled={false}
        t={t}
      />,
    );
    expect(screen.getByText('card.facultyResearchInactive')).toBeInTheDocument();
    expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
  });
});

describe('favorites card target-truth postures', () => {
  const HISTORICAL = {
    listing_state: 'closed',
    reference_only: true,
    actionable: false,
    accepting_state: 'not_accepting',
    reason_code: 'listing_closed',
    verified_at: null,
    expires_at: null,
  } as const;

  const POSTURES: [string, unknown][] = [
    ['historical', HISTORICAL],
    ['unknown (missing)', undefined],
    ['unknown (null)', null],
    ['unknown (malformed)', { listing_state: 'open' }],
    ['unknown (self-contradicting)', { ...HISTORICAL, actionable: true }],
  ];

  function renderSaved(truth: unknown, handlers: {
    openEmail?: () => void; openTailor?: () => void; toggleSelect?: () => void;
    selectionMode?: boolean;
  } = {}) {
    const opp: Record<string, unknown> = {
      id: 'saved-1',
      title: 'A listing saved last term',
      source_type: 'campus_program',
      url: 'https://example.edu/source',
    };
    if (truth !== undefined) opp.target_truth = truth;
    return render(
      <OpportunityCard
        opp={opp as never}
        selectionMode={handlers.selectionMode ?? false}
        isSelected={false}
        selectedSize={0}
        isExpanded
        hasProfile
        onToggleExpand={noop}
        onToggleSelect={handlers.toggleSelect ?? noop}
        onRemove={noop}
        onOpenEmailModal={handlers.openEmail ?? noop}
        onOpenTailorModal={handlers.openTailor ?? noop}
        tailorDisabled={false}
        t={t}
      />,
    );
  }

  it.each(POSTURES)('offers no action controls on a %s saved target', (_label, truth) => {
    renderSaved(truth);
    // The card stays — that is what a shortlist is for — but nothing on it
    // acts on the target.
    expect(screen.queryByText('card.draftEmail')).toBeNull();
    expect(screen.queryByText('card.tailorResume')).toBeNull();
  });

  it.each(POSTURES)('keeps the source link readable on a %s saved target', (_label, truth) => {
    const { container } = renderSaved(truth);
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(hrefs).toContain('https://example.edu/source');
  });

  it.each(POSTURES)('cannot be added to a comparison as a %s target', (_label, truth) => {
    // The overlay is a <button>, not an <input type="checkbox">. The query
    // that used to stand here returned null every time, so the click never
    // happened and the expectation never ran — the test passed on an empty
    // body. Grabbing the real control makes both halves real.
    const toggleSelect = vi.fn();
    renderSaved(truth, { toggleSelect, selectionMode: true });

    const overlay = screen.getByRole('button', { name: 'favorites.toggleSelectAria' });
    expect(overlay).toBeDisabled();
    fireEvent.click(overlay);
    expect(toggleSelect).not.toHaveBeenCalled();
  });

  it('CAN be added to a comparison as an actionable target', () => {
    // The control the matrix above needs: a card that refuses every target
    // would satisfy all five rows and break the compare feature outright.
    const toggleSelect = vi.fn();
    renderSaved({
      listing_state: 'open', reference_only: false, actionable: true,
      accepting_state: 'accepting', reason_code: null,
      verified_at: null, expires_at: null,
    }, { toggleSelect, selectionMode: true });

    const overlay = screen.getByRole('button', { name: 'favorites.toggleSelectAria' });
    expect(overlay).not.toBeDisabled();
    fireEvent.click(overlay);
    expect(toggleSelect).toHaveBeenCalledTimes(1);
  });

  it.each(POSTURES)('reads a source_url-only %s saved record', (_label, truth) => {
    // A historical row may carry only the page the collector read. Reading
    // `url` alone would keep the card and lose its only permitted link.
    const opp: Record<string, unknown> = {
      id: 'saved-src-only',
      title: 'Saved with only a source_url',
      source_type: 'campus_program',
      source_url: 'https://example.edu/scraped',
    };
    if (truth !== undefined) opp.target_truth = truth;
    const { container } = render(
      <OpportunityCard
        opp={opp as never}
        selectionMode={false}
        isSelected={false}
        selectedSize={0}
        isExpanded
        hasProfile
        onToggleExpand={noop}
        onToggleSelect={noop}
        onRemove={noop}
        onOpenEmailModal={noop}
        tailorDisabled={false}
        t={t}
      />,
    );
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(hrefs).toContain('https://example.edu/scraped');
  });

  it('prefers source_url over url when a saved record carries both', () => {
    const opp = {
      id: 'saved-both',
      title: 'Saved with both links',
      source_type: 'campus_program',
      url: 'https://example.edu/display',
      source_url: 'https://example.edu/scraped',
    };
    const { container } = render(
      <OpportunityCard
        opp={opp as never}
        selectionMode={false}
        isSelected={false}
        selectedSize={0}
        isExpanded
        hasProfile
        onToggleExpand={noop}
        onToggleSelect={noop}
        onRemove={noop}
        onOpenEmailModal={noop}
        tailorDisabled={false}
        t={t}
      />,
    );
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(hrefs).toContain('https://example.edu/scraped');
    expect(hrefs).not.toContain('https://example.edu/display');
  });

  it('never lets a custom import into a comparison', () => {
    const toggleSelect = vi.fn();
    render(
      <OpportunityCard
        opp={{ id: 'custom-1', title: 'Typed in by hand', _customId: 'c1' } as never}
        selectionMode
        isSelected={false}
        selectedSize={0}
        isExpanded={false}
        hasProfile
        onToggleExpand={noop}
        onToggleSelect={toggleSelect}
        onRemove={noop}
        onOpenEmailModal={noop}
        tailorDisabled={false}
        t={t}
      />,
    );
    // Same fix as above: the overlay is a button, and the old checkbox query
    // meant this test asserted nothing at all.
    const overlay = screen.getByRole('button', { name: 'favorites.toggleSelectAria' });
    expect(overlay).toBeDisabled();
    fireEvent.click(overlay);
    expect(toggleSelect).not.toHaveBeenCalled();
  });

  it('keeps every control for an actionable saved target', () => {
    renderSaved({
      listing_state: 'open',
      reference_only: false,
      actionable: true,
      accepting_state: 'accepting',
      reason_code: null,
      verified_at: null,
      expires_at: null,
    });
    expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
    expect(screen.getByText('card.tailorResume')).toBeInTheDocument();
  });

  // White on the old indigo-600→500 gradient fell to 4.47:1 at the light stop.
  it('draws Draft Email in solid indigo-600 with an indigo-700 hover, not a gradient', () => {
    renderSaved({
      listing_state: 'open',
      reference_only: false,
      actionable: true,
      accepting_state: 'accepting',
      reason_code: null,
      verified_at: null,
      expires_at: null,
    });
    const button = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(button).toHaveClass('text-white', 'bg-indigo-600', 'hover:bg-indigo-700');
    expect(button.className).not.toContain('gradient');
  });
});

// ---------------------------------------------------------------------------
// A shortlist is read weeks after it was built
// ---------------------------------------------------------------------------

const LIVE_TRUTH = {
  listing_state: 'open', reference_only: false, actionable: true,
  accepting_state: 'accepting', reason_code: null,
  verified_at: null, expires_at: null,
} as const;

const OFFER_POISON = {
  opportunity_type: 'internship',
  paid: 'yes',
  location: 'POISON Urbana, IL',
  deadline: '2099-12-31',
  deadline_is_estimate: false,
  description_clean: 'POISON stipend paid monthly, apply by Friday',
  eligibility: {
    international_friendly: 'yes',
    skills_required: ['POISON_REQUIRED_SKILL'],
  },
  keywords: ['machine learning'],
  pi_name: 'Ada Lovelace',
  lab_or_program: 'Vision Lab',
  department: 'ECE',
  source: 'campus_scrape',
  url: 'https://example.edu/source',
};

const OFFER_TEXT = [
  'home.form.seekingInternship', 'badges.paid', 'badges.intlOk',
  'POISON Urbana, IL', '2099-12-31',
  'POISON stipend paid monthly, apply by Friday',
  'POISON_REQUIRED_SKILL', 'favorites.requiredSkills',
];

// Each non-actionable shape with the ONE label it may carry. `compare.status.*`
// is the shared vocabulary MatchCard also borrows.
const LISTING_KIND = { source_type: 'campus_program', record_kind: 'listing' };

const SAVED_DEAD: Array<[string, Record<string, unknown>, unknown, string]> = [
  ['closed', LISTING_KIND, {
    listing_state: 'closed', reference_only: false, actionable: false,
    accepting_state: 'not_accepting', reason_code: 'listing_closed',
    verified_at: null, expires_at: null,
  }, 'compare.status.closed'],
  ['reference-only', LISTING_KIND, {
    listing_state: 'unknown', reference_only: true, actionable: false,
    accepting_state: 'unknown', reason_code: 'reference_only',
    verified_at: null, expires_at: null,
  }, 'compare.status.reference'],
  ['inactive', LISTING_KIND, {
    listing_state: 'unknown', reference_only: false, actionable: false,
    accepting_state: 'unknown', reason_code: 'inactive',
    verified_at: null, expires_at: null,
  }, 'compare.status.inactive'],
  // The availability status travels with the truth — it is where the reason
  // comes from — and the card's own red badge states it, so the shared
  // status label stands down for this one.
  ['faculty who said no', {
    source_type: 'faculty_research',
    record_kind: 'faculty_contact',
    faculty_availability_status: 'not_accepting_undergraduates',
    faculty_page: { kind: 'profile', url: 'https://example.edu/source' },
  }, {
    listing_state: 'unknown', reference_only: false, actionable: false,
    accepting_state: 'not_accepting', reason_code: 'faculty_not_accepting',
    verified_at: null, expires_at: null,
  }, 'card.facultyNotAcceptingUndergraduates'],
  // A source type outside the listing allowlist, with the matching wire kind
  // so the derived/wire agreement check actually runs.
  ['unreviewed kind', {
    source_type: 'departmental_newsletter', record_kind: 'unknown',
  }, {
    listing_state: 'unknown', reference_only: false, actionable: false,
    accepting_state: 'unknown', reason_code: 'record_kind_unverified',
    verified_at: null, expires_at: null,
  }, 'compare.status.kindUnverified'],
  ['unreadable truth', LISTING_KIND,
    { listing_state: 'open' }, 'compare.status.unverified'],
];

const ALL_STATUS = [
  ...SAVED_DEAD.map(([, , , key]) => key), 'compare.status.notAccepting',
];

function renderCard(extra: Record<string, unknown>) {
  return render(
    <OpportunityCard
      opp={{ id: 'saved-1', title: 'A listing saved last term', ...extra } as never}
      selectionMode={false}
      isSelected={false}
      selectedSize={0}
      isExpanded
      hasProfile
      onToggleExpand={noop}
      onToggleSelect={noop}
      onRemove={noop}
      onOpenEmailModal={noop}
      onOpenTailorModal={noop}
      tailorDisabled={false}
      t={t}
    />,
  );
}

describe('the saved faculty reading action', () => {
  const directory = 'https://english.georgetown.edu/people/full-time-faculty-2/';
  const person = 'https://gufaculty360.georgetown.edu/s/contact/example-id/example-professor';
  const row = { source: 'georgetown_faculty', source_type: 'faculty_research', source_url: directory, target_truth: LIVE_TRUTH };

  it('opens the individual page when a department roster and a person are both available', () => {
    renderCard({ ...row, url: person, faculty_page: { kind: 'profile', url: person } });
    expect(screen.getByRole('link', { name: 'card.viewFacultyPage' })).toHaveAttribute('href', person);
  });

  it('names a saved roster link as the department directory, never as the faculty page', () => {
    renderCard({ ...row, url: directory, faculty_page: { kind: 'directory', url: directory } });
    expect(screen.getByRole('link', { name: 'card.viewDepartmentDirectory' })).toHaveAttribute('href', directory);
    expect(screen.queryByRole('link', { name: 'card.viewFacultyPage' })).toBeNull();
  });

  it.each([
    ['unavailable', true], [undefined, true], ['sign_in_required', false], ['revealed', false],
  ] as const)('orders the individual faculty reading action using the confirmed inquiry channel (%s)', (status, first) => {
    renderCard({ ...row, url: person, faculty_page: { kind: 'profile', url: person }, contact_email_status: status });
    const personLink = screen.getByRole('link', { name: 'card.viewFacultyPage' });
    const draft = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(personLink.classList.contains('bg-indigo-600')).toBe(first);
    expect(draft.classList.contains('bg-indigo-600')).toBe(!first);
    expect(personLink.parentElement!.firstElementChild).toBe(first ? personLink : draft);
  });

  it.each([
    ['unavailable', true], [undefined, true], ['sign_in_required', false], ['revealed', false],
  ] as const)('leads with the department directory, under that name, only when there is no usable contact (%s)', (status, first) => {
    renderCard({ ...row, url: directory, faculty_page: { kind: 'directory', url: directory }, contact_email_status: status });
    const roster = screen.getByRole('link', { name: 'card.viewDepartmentDirectory' });
    const draft = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(roster).toHaveAttribute('href', directory);
    expect(roster.classList.contains('bg-indigo-600')).toBe(first);
    expect(draft.classList.contains('bg-indigo-600')).toBe(!first);
    expect(roster.parentElement!.firstElementChild).toBe(first ? roster : draft);
    expect(screen.queryByRole('link', { name: 'card.viewFacultyPage' })).toBeNull();
  });

  it.each(['unavailable', 'sign_in_required'] as const)('keeps Draft email primary when the saved professor has no link (%s)', (status) => {
    renderCard({ source: 'example_faculty', source_type: 'faculty_research', target_truth: LIVE_TRUTH, contact_email_status: status });
    const draft = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(draft.classList.contains('bg-indigo-600')).toBe(true);
    expect(draft.parentElement!.firstElementChild).toBe(draft);
    expect(screen.queryByRole('link', { name: /card\.view|favorites\.view/ })).toBeNull();
  });

  it('keeps Draft email primary when the server has not classified the saved link', () => {
    // An older API: the old guess can call a roster the faculty page.
    renderCard({ ...row, url: person, contact_email_status: 'unavailable' });
    const draft = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(draft.classList.contains('bg-indigo-600')).toBe(true);
    expect(draft.parentElement!.firstElementChild).toBe(draft);
    expect(screen.getByRole('link', { name: 'card.viewFacultyPage' }).classList.contains('bg-indigo-600')).toBe(false);
  });

  it('labels a saved directory-only link as a source when the server gives no answer', () => {
    // An API from before the field: the card reads as it did then.
    renderCard({ ...row, url: directory });
    expect(screen.getByRole('link', { name: 'favorites.viewSourceRecord' })).toHaveAttribute('href', directory);
    expect(screen.queryByRole('link', { name: 'card.viewFacultyPage' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'card.viewDepartmentDirectory' })).toBeNull();
  });
});

describe('OpportunityCard — a saved target we can no longer vouch for', () => {
  it.each(SAVED_DEAD)('shows no offer term for a %s target', (_label, kind, truth) => {
    renderCard({ ...OFFER_POISON, ...kind, target_truth: truth });
    for (const text of OFFER_TEXT) {
      expect(screen.queryByText(text), text).toBeNull();
    }
  });

  it.each(SAVED_DEAD)('gives a %s target its own status label and no other', (_label, kind, truth, key) => {
    renderCard({ ...OFFER_POISON, ...kind, target_truth: truth });
    expect(screen.getByText(key)).toBeInTheDocument();
    for (const other of ALL_STATUS.filter((s) => s !== key)) {
      expect(screen.queryByText(other), other).toBeNull();
    }
  });

  it.each(SAVED_DEAD)('keeps what the student saved on a %s target', (_label, kind, truth) => {
    renderCard({ ...OFFER_POISON, ...kind, target_truth: truth });
    expect(screen.getByText('A listing saved last term')).toBeInTheDocument();
    // Who and where the research is — identity, not terms.
    expect(screen.getByText('Ada Lovelace')).toBeInTheDocument();
    expect(screen.getByText('Vision Lab')).toBeInTheDocument();
    expect(screen.getByText('ECE')).toBeInTheDocument();
    expect(screen.getByText('machine learning')).toBeInTheDocument();
    // Where it came from, and the student's own control over their list.
    expect(screen.getByText('campus_scrape')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'favorites.removeAria' })).toBeInTheDocument();
    // The link goes to a source page and says so — not "View details",
    // which promises the current details of an opening. A faculty page is a
    // faculty page whatever the posture.
    const isFacultyRow = kind.source_type === 'faculty_research';
    const link = screen.getByRole('link', {
      name: isFacultyRow ? 'card.viewFacultyPage' : 'favorites.viewSourceRecord',
    });
    expect(link).toHaveAttribute('href', 'https://example.edu/source');
    expect(screen.queryByText('card.viewDetails')).toBeNull();
  });

  it('keeps every one of those terms while the listing IS current', () => {
    renderCard({ ...OFFER_POISON, source_type: 'campus_program', target_truth: { ...LIVE_TRUTH } });
    for (const text of OFFER_TEXT) {
      expect(screen.getByText(text), text).toBeInTheDocument();
    }
    expect(screen.getByRole('link', { name: 'card.viewDetails' })).toBeInTheDocument();
    for (const status of ALL_STATUS) {
      expect(screen.queryByText(status), status).toBeNull();
    }
  });

  it('a live faculty profile keeps its affiliation and profile text but states no terms', () => {
    renderCard({
      ...OFFER_POISON,
      source_type: 'faculty_research',
      record_kind: 'faculty_contact',
      location: 'Urbana, IL',
      // A profile's own text, not the listing pitch. Handing the offer
      // poison to the faculty control would make "the description survives"
      // and "the offer terms are gone" contradict each other.
      description_clean: 'Faculty research profile: computer vision and medical imaging.',
      target_truth: {
        listing_state: 'unknown', reference_only: false, actionable: true,
        accepting_state: 'unknown', reason_code: null,
        verified_at: null, expires_at: null,
      },
    });
    expect(screen.getByText('card.facultyContactUnconfirmed')).toBeInTheDocument();
    expect(screen.getByText('favorites.facultyAffiliationLocation')).toBeInTheDocument();
    // Profile text survives; every term of an offer does not.
    expect(
      screen.getByText('Faculty research profile: computer vision and medical imaging.'),
    ).toBeInTheDocument();
    for (const text of ['home.form.seekingInternship', 'badges.paid', 'badges.intlOk',
      '2099-12-31', 'POISON_REQUIRED_SKILL',
      'POISON stipend paid monthly, apply by Friday']) {
      expect(screen.queryByText(text), text).toBeNull();
    }
    for (const status of ALL_STATUS) {
      expect(screen.queryByText(status), status).toBeNull();
    }
  });

  it('a custom entry keeps exactly what its owner typed, and is never given a server status', () => {
    // Nobody ever collected this record, so we have no finding to report
    // about it. A "status unconfirmed" badge here would be us presenting our
    // own silence as a fact about the user's own note.
    renderCard({ ...OFFER_POISON, _customId: 'c1' });
    expect(screen.getByText('favorites.customBadge')).toBeInTheDocument();
    for (const text of OFFER_TEXT) {
      expect(screen.getByText(text), text).toBeInTheDocument();
    }
    // Including the eligibility the student typed. This used to read "not
    // disclosed": the entry has no reviewed source type, so the collector
    // rule failed it closed — an answer about a scrape, applied to a note
    // its owner had just written.
    expect(screen.getByText('badges.intlOk')).toBeInTheDocument();
    for (const status of ALL_STATUS) {
      expect(screen.queryByText(status), status).toBeNull();
    }
    expect(screen.getByRole('link', { name: 'favorites.openSource' })).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'favorites.removeCustomAria' }),
    ).toBeInTheDocument();
  });
});

describe('OpportunityCard — a saved profile kept inactive as a duplicate', () => {
  // Consolidation keeps a published id it would have dropped, inactive, and
  // names the live record it judged to be the same person. The person may
  // still be listed, so the card must not say the catalog dropped them.
  const FACULTY = { source_type: 'faculty_research', record_kind: 'faculty_contact', pi_name: 'Avery Sample' };
  const INACTIVE = SAVED_DEAD.find(([label]) => label === 'inactive')![2];

  it('states our inference instead of "no longer carried"', () => {
    renderCard({ ...FACULTY, target_truth: INACTIVE, metadata: { duplicate_of: 'faculty-x-aa-00000001' } });
    expect(screen.getByText('compare.status.inactiveDuplicate')).toBeInTheDocument();
    expect(screen.queryByText('compare.status.inactive')).toBeNull();
  });

  it.each([
    ['no pointer', INACTIVE, {}, 'compare.status.inactive'],
    ['a null pointer', INACTIVE, { duplicate_of: null }, 'compare.status.inactive'],
    ['an empty pointer', INACTIVE, { duplicate_of: '' }, 'compare.status.inactive'],
    ['a pointer on a closed listing', {
      listing_state: 'closed', reference_only: false, actionable: false,
      accepting_state: 'not_accepting', reason_code: 'listing_closed',
      verified_at: null, expires_at: null,
    }, { duplicate_of: 'faculty-x-aa-00000001' }, 'compare.status.closed'],
  ])('keeps its own label with %s', (_label, truth, metadata, key) => {
    renderCard({ ...FACULTY, target_truth: truth, metadata });
    expect(screen.getByText(key)).toBeInTheDocument();
    expect(screen.queryByText('compare.status.inactiveDuplicate')).toBeNull();
  });

  it('says so in both languages without claiming the record left the catalog', () => {
    expect(en.compare.status.inactiveDuplicate).toBe('Inactive — our system inferred this duplicates another record');
    expect(zh.compare.status.inactiveDuplicate).toBe('已失效，系统推断这条与另一条记录重复');
  });
});


describe('browser import account-save entry', () => {
  const base = { selectionMode: false, isSelected: false, selectedSize: 0, isExpanded: false, hasProfile: true,
    onToggleExpand: noop, onToggleSelect: noop, onRemove: noop, onOpenEmailModal: noop,
    onOpenTailorModal: noop, tailorDisabled: false, t };
  it('opens account review only on an explicit click and keeps writing gates', () => {
    const prepare = vi.fn(); const opp = { id: 'custom:one', title: 'Local project', _customId: 'one' };
    render(<OpportunityCard {...base} opp={opp} onSaveAccount={prepare} />);
    expect(prepare).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('privateImport.prepareSave'));
    expect(prepare).toHaveBeenCalledExactlyOnceWith(opp);
    expect(screen.queryByText('card.draftEmail')).toBeNull();
    expect(screen.queryByText('card.tailorResume')).toBeNull();
  });
  it('blocks another account review while one is pending', () => {
    const prepare = vi.fn();
    render(<OpportunityCard {...base} opp={{ id: 'custom:one', title: 'Local project', _customId: 'one' }} onSaveAccount={prepare} accountSaveDisabled />);
    const button = screen.getByText('privateImport.prepareSave'); expect(button).toBeDisabled();
    fireEvent.click(button); expect(prepare).not.toHaveBeenCalled();
  });
  it('does not offer account adoption for a canonical server record', () => {
    render(<OpportunityCard {...base} opp={{ id: 'server:one', title: 'Canonical project' }} onSaveAccount={vi.fn()} />);
    expect(screen.queryByText('privateImport.prepareSave')).toBeNull();
  });
});

describe('OpportunityCard — type badge', () => {
  // A saved text import showed a lowercase "research" badge — the raw enum —
  // where the result cards say "Research".
  it('names the opportunity type the way result cards do', () => {
    renderCard({ _customId: 'c1', opportunity_type: 'research' });
    expect(screen.getByText('home.form.seekingResearch')).toBeInTheDocument();
    expect(screen.queryByText('research')).toBeNull();
  });
});

describe('OpportunityCard — faculty profile description', () => {
  it('says the server-written profile sentences through t(), keeping the source research areas', () => {
    const tWithVars = ((key: string, vars?: Record<string, string | number>) =>
      vars ? `${key}:${Object.values(vars).join('|')}` : key) as TFunc;
    render(
      <OpportunityCard
        opp={{
          id: 'faculty-ada', title: 'Ada Lovelace', pi_name: 'Ada Lovelace', department: 'CS',
          source_type: 'faculty_research', record_kind: 'faculty_contact',
          description_clean: 'Faculty research profile for Ada Lovelace in CS. Research areas: Vision '
            + 'Contact this faculty member to ask whether undergraduate research opportunities are currently available.',
          target_truth: {
            listing_state: 'unknown', reference_only: false, actionable: true,
            accepting_state: 'unknown', reason_code: null, verified_at: null, expires_at: null,
          },
        } as never}
        selectionMode={false} isSelected={false} selectedSize={0} isExpanded hasProfile
        onToggleExpand={noop} onToggleSelect={noop} onRemove={noop} onOpenEmailModal={noop}
        tailorDisabled={false} t={tWithVars}
      />,
    );
    expect(screen.getByText('detail.facultyProfile.headDepartment:Ada Lovelace|CS| '
      + 'detail.facultyProfile.researchAreas:Vision detail.facultyProfile.askAvailability')).toBeInTheDocument();
    expect(screen.queryByText(/Faculty research profile for/)).toBeNull();
  });
});

describe('OpportunityCard — values we did not read off the page say so', () => {
  const OPEN = {
    ...LISTING_KIND,
    target_truth: {
      listing_state: 'open', reference_only: false, actionable: true,
      accepting_state: 'accepting', reason_code: null, verified_at: null, expires_at: null,
    },
  };

  it('names a Simplify "Does Not Offer Sponsorship" label, not "US Only" (M121)', () => {
    renderCard({ ...OPEN, eligibility: { international_friendly: 'no' }, international_basis: 'no_sponsorship' });
    expect(screen.getByText('badges.intlNoSponsorship')).toBeInTheDocument();
    expect(screen.queryByText('badges.intlUsOnly')).toBeNull();
  });

  it('keeps "US Only" for a stated citizenship rule', () => {
    renderCard({ ...OPEN, eligibility: { international_friendly: 'no' } });
    expect(screen.getByText('badges.intlUsOnly')).toBeInTheDocument();
  });

  it("leaves a listing's host-school city off, as the header does", () => {
    renderCard({ ...OPEN, location: 'Urbana, IL', location_attribution: 'institution' });
    expect(screen.queryByText('Urbana, IL')).toBeNull();
  });

  it('marks a location read off another record as inferred', () => {
    renderCard({ ...OPEN, location: 'Urbana, IL', location_attribution: 'inferred' });
    expect(screen.getByText('detail.locationInferred')).toBeInTheDocument();
    expect(screen.queryByText('Urbana, IL')).toBeNull();
  });

  it('keeps a stated location plain', () => {
    renderCard({ ...OPEN, location: 'Urbana, IL' });
    expect(screen.getByText('Urbana, IL')).toBeInTheDocument();
  });

  it('heads a skill list the tagger wrote "Skills mentioned", not "Required skills"', () => {
    renderCard({
      ...OPEN, skills_attribution: 'inferred',
      eligibility: { skills_required: ['Python'] },
    });
    expect(screen.getByText('favorites.skillsMentioned')).toBeInTheDocument();
    expect(screen.queryByText('favorites.requiredSkills')).toBeNull();
  });

  it("says a listing's inferred topics are our tags, not a publication record's", () => {
    // A keyword bank (cmu_uro_projects, uiuc_our_rss, nsf_reu) wrote these;
    // no publication record is involved.
    renderCard({ ...OPEN, keywords: ['optics'], keywords_attribution: 'inferred' });
    expect(screen.getByText('favorites.keywordsInferredListing')).toBeInTheDocument();
    expect(screen.queryByText('favorites.keywordsInferred')).toBeNull();
  });

  it("notes a faculty row's topics inferred by our system", () => {
    renderCard({
      ...OPEN, source_type: 'faculty_research', record_kind: 'faculty_contact',
      keywords: ['optics'], keywords_attribution: 'inferred',
    });
    expect(screen.getByText('favorites.keywordsInferred')).toBeInTheDocument();
    expect(screen.queryByText('favorites.keywordsInferredListing')).toBeNull();
  });

  it('adds no note to stated topics', () => {
    renderCard({ ...OPEN, keywords: ['optics'] });
    expect(screen.getByText('optics')).toBeInTheDocument();
    expect(screen.queryByText('favorites.keywordsInferred')).toBeNull();
    expect(screen.queryByText('favorites.keywordsInferredListing')).toBeNull();
  });
});

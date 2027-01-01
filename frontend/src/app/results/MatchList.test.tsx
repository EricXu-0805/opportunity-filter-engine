import { afterEach, describe, it, expect, vi } from 'vitest';
import { useRef } from 'react';
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react';
import axe from 'axe-core';

vi.mock('@/i18n/client', () => ({
  useT: () => ({
    t: (key: string) => key,
  }),
}));

vi.mock('@/lib/api', () => ({
  getGapAnalysis: vi.fn(),
  getResponsivenessSignals: vi.fn().mockResolvedValue({}),
}));

// A sentinel mock, NOT the real TailorModal — mirrors
// OpportunityDetail.test.tsx/favorites/page.test.tsx's own TailorModal
// sentinel. MatchCard (kept REAL below, unlike those two) owns `tailorOpen`
// as its OWN component-local state, so a real identity change must destroy
// the WHOLE MatchCard subtree via MatchList's Fragment key for the modal to
// ever disappear — a prop-only change could never do that. mountId is
// generated exactly once per genuine mount (useRef's initializer), so it
// can ONLY change via an actual unmount+remount.
vi.mock('@/components/CheckedTailorModal', () => ({
  default: function MockTailorModal(props: {
    isOpen: boolean;
    ownerReady: boolean;
    ownerScopeKey: string | null;
  }) {
    const mountIdRef = useRef(Math.random().toString(36).slice(2));
    if (!props.isOpen) return null;
    return (
      <div data-testid="mock-tailor-modal">
        <span data-testid="mount-id">{mountIdRef.current}</span>
        <span data-testid="owner-ready">{String(props.ownerReady)}</span>
        <span data-testid="owner-scope-key">{String(props.ownerScopeKey)}</span>
      </div>
    );
  },
}));

// A sentinel for the results card, so its presence is the list's decision
// alone and not the card's own dismissal state.
vi.mock('./ConciergeCta', () => ({
  ConciergeCta: () => <div data-testid="concierge-cta" />,
}));
const release = vi.hoisted(() => ({ conciergeRequests: false }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return { ...actual, RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get conciergeRequests() { return release.conciergeRequests; } } };
});

import { MatchList } from './MatchList';
import type { MatchResult, Opportunity, ProfileData } from '@/lib/types';

function makeProfile(): ProfileData {
  return {
    institution: 'UIUC',
    college: 'Grainger',
    major: 'CS',
    grade: 'Sophomore',
    is_international: false,
    research_interests: 'machine learning',
    skills: [],
  };
}

function makeOpp(id: string, title: string): Opportunity {
  return {
    id,
    title,
    organization: 'UIUC CS',
    opportunity_type: 'Research',
    // A reviewed source type. An unreviewed one is no longer actionable, so
    // without this the default fixture would be the 26-row exception and every
    // action assertion below would be measuring the degraded card.
    source_type: 'campus_program',
    // Cards gate every action on the server-stamped truth; a live record
    // always carries one.
    target_truth: {
      listing_state: 'open',
      reference_only: false,
      actionable: true,
      accepting_state: 'accepting',
      reason_code: null,
      verified_at: null,
      expires_at: null,
    },
    paid: 'yes',
    location: 'Urbana, IL',
    on_campus: true,
    description_clean: 'A great opportunity for testing.',
    keywords: ['ml'],
    eligibility: {
      international_friendly: 'yes',
      preferred_year: ['Sophomore'],
      majors: ['CS'],
      skills_required: ['Python'],
      citizenship_required: false,
    },
    application: {
      application_effort: 'medium',
      requires_resume: 'yes',
      contact_method: 'email',
    },
    metadata: { is_active: true, confidence_score: 0.9 },
  };
}

function makeMatch(id: string, title: string): MatchResult {
  const opportunity = makeOpp(id, title);
  return {
    opportunity_id: opportunity.id,
    eligibility_score: 0.9,
    readiness_score: 0.8,
    upside_score: 0.7,
    final_score: 85,
    bucket: 'high_priority',
    reasons_fit: [],
    reasons_gap: [],
    next_steps: [],
    opportunity,
  };
}

// Real, two-card render — proves the ACTUAL wiring from a per-id error Set
// down to the individual card that owns it, not just MatchCard in isolation.
describe('MatchList — per-card save failure/retry: each card owns its own error and retry, independent of any other card', () => {
  it('opp-a has a favSaveError, opp-b does not: only opp-a\'s card shows the error, and its Retry passes ONLY opp-a\'s id — opp-b\'s prior success never erases or leaks into opp-a\'s', () => {
    const onRetryFavSave = vi.fn();
    render(
      <MatchList
        matches={[makeMatch('opp-a', 'Opportunity A'), makeMatch('opp-b', 'Opportunity B')]}
        profile={null}
        highlightSet={new Set()}
        focusedIdx={-1}
        favs={new Set(['opp-b'])}
        interactions={new Map()}
        ownerReady
        identityGeneration={1}
        ownerScopeKey="owner-1"
        pendingFavIds={new Set()}
        pendingTrackIds={new Set()}
        favSaveErrors={new Set(['opp-a'])}
        trackSaveErrors={new Set()}
        interactionsUnready={false}
        feedback={new Map()}
        draftEmailReady
        onDraftEmail={() => {}}
        onToggleFavorite={() => {}}
        onTrackInteraction={() => {}}
        onRetryFavSave={onRetryFavSave}
        onRetryTrackSave={() => {}}
        onFeedback={() => {}}
        positionOffset={0}
        page={1}
        totalPages={1}
        paginationReady
        onPageChange={() => {}}
        t={((key: string) => key) as never}
      />,
    );

    const cardA = screen.getByText('Opportunity A').closest<HTMLElement>('div[id^="match-card-"]')!;
    const cardB = screen.getByText('Opportunity B').closest<HTMLElement>('div[id^="match-card-"]')!;
    expect(within(cardA).getByText('results.favSaveError')).toBeInTheDocument();
    expect(within(cardB).queryByText('results.favSaveError')).toBeNull();

    fireEvent.click(within(cardA).getByText('common.retry'));
    expect(onRetryFavSave).toHaveBeenCalledTimes(1);
    expect(onRetryFavSave).toHaveBeenCalledWith('opp-a');
  });

  it('A and B favorite failures coexist on their own cards simultaneously — retrying A does not touch B\'s rendered error', () => {
    render(
      <MatchList
        matches={[makeMatch('opp-a', 'Opportunity A'), makeMatch('opp-b', 'Opportunity B')]}
        profile={null}
        highlightSet={new Set()}
        focusedIdx={-1}
        favs={new Set()}
        interactions={new Map()}
        ownerReady
        identityGeneration={1}
        ownerScopeKey="owner-1"
        pendingFavIds={new Set()}
        pendingTrackIds={new Set()}
        favSaveErrors={new Set(['opp-a', 'opp-b'])}
        trackSaveErrors={new Set()}
        interactionsUnready={false}
        feedback={new Map()}
        draftEmailReady
        onDraftEmail={() => {}}
        onToggleFavorite={() => {}}
        onTrackInteraction={() => {}}
        onRetryFavSave={() => {}}
        onRetryTrackSave={() => {}}
        onFeedback={() => {}}
        positionOffset={0}
        page={1}
        totalPages={1}
        paginationReady
        onPageChange={() => {}}
        t={((key: string) => key) as never}
      />,
    );

    const cardA = screen.getByText('Opportunity A').closest<HTMLElement>('div[id^="match-card-"]')!;
    const cardB = screen.getByText('Opportunity B').closest<HTMLElement>('div[id^="match-card-"]')!;
    expect(within(cardA).getByText('results.favSaveError')).toBeInTheDocument();
    expect(within(cardB).getByText('results.favSaveError')).toBeInTheDocument();
  });

  it('a trackSaveError on opp-a alone renders only on opp-a\'s card and retries with opp-a\'s id', () => {
    const onRetryTrackSave = vi.fn();
    render(
      <MatchList
        matches={[makeMatch('opp-a', 'Opportunity A'), makeMatch('opp-b', 'Opportunity B')]}
        profile={null}
        highlightSet={new Set()}
        focusedIdx={-1}
        favs={new Set()}
        interactions={new Map()}
        ownerReady
        identityGeneration={1}
        ownerScopeKey="owner-1"
        pendingFavIds={new Set()}
        pendingTrackIds={new Set()}
        favSaveErrors={new Set()}
        trackSaveErrors={new Set(['opp-a'])}
        interactionsUnready={false}
        feedback={new Map()}
        draftEmailReady
        onDraftEmail={() => {}}
        onToggleFavorite={() => {}}
        onTrackInteraction={() => {}}
        onRetryFavSave={() => {}}
        onRetryTrackSave={onRetryTrackSave}
        onFeedback={() => {}}
        positionOffset={0}
        page={1}
        totalPages={1}
        paginationReady
        onPageChange={() => {}}
        t={((key: string) => key) as never}
      />,
    );

    const cardA = screen.getByText('Opportunity A').closest<HTMLElement>('div[id^="match-card-"]')!;
    const cardB = screen.getByText('Opportunity B').closest<HTMLElement>('div[id^="match-card-"]')!;
    expect(within(cardA).getByText('results.trackSaveError')).toBeInTheDocument();
    expect(within(cardB).queryByText('results.trackSaveError')).toBeNull();

    fireEvent.click(within(cardA).getByText('common.retry'));
    expect(onRetryTrackSave).toHaveBeenCalledWith('opp-a');
  });
});

function baseListProps(overrides: Partial<Parameters<typeof MatchList>[0]> = {}) {
  return {
    matches: [makeMatch('opp-a', 'Opportunity A')],
    profile: makeProfile(),
    highlightSet: new Set<string>(),
    focusedIdx: -1,
    favs: new Set<string>(),
    interactions: new Map(),
    ownerReady: true,
    identityGeneration: 1,
    ownerScopeKey: 'owner-1' as string | null,
    pendingFavIds: new Set<string>(),
    pendingTrackIds: new Set<string>(),
    favSaveErrors: new Set<string>(),
    trackSaveErrors: new Set<string>(),
    interactionsUnready: false,
    feedback: new Map(),
    draftEmailReady: true,
    onDraftEmail: () => {},
    onToggleFavorite: () => {},
    onTrackInteraction: () => {},
    onRetryFavSave: () => {},
    onRetryTrackSave: () => {},
    onFeedback: () => {},
    positionOffset: 0,
    page: 1,
    totalPages: 1,
    paginationReady: true,
    onPageChange: () => {},
    t: ((key: string) => key) as never,
    ...overrides,
  };
}

// Every prop except `matches` is created ONCE, at module scope, so the two
// renders below hand each card referentially identical callbacks, Sets, Maps
// and profile. That matters: on the real page a parent re-render often
// produces new callback identities, which forces a repaint by accident and
// would let a broken comparator look correct here. With this object the ONLY
// thing that differs between renders is the match, which is the thing under
// test.
const STABLE = {
  profile: makeProfile(),
  highlightSet: new Set<string>(),
  focusedIdx: -1,
  favs: new Set<string>(),
  interactions: new Map(),
  ownerReady: true,
  identityGeneration: 1,
  ownerScopeKey: 'owner-1' as string | null,
  pendingFavIds: new Set<string>(),
  pendingTrackIds: new Set<string>(),
  favSaveErrors: new Set<string>(),
  trackSaveErrors: new Set<string>(),
  interactionsUnready: false,
  feedback: new Map(),
  draftEmailReady: true,
  onDraftEmail: () => {},
  onToggleFavorite: () => {},
  onTrackInteraction: () => {},
  onRetryFavSave: () => {},
  onRetryTrackSave: () => {},
  onFeedback: () => {},
  positionOffset: 0,
  page: 1,
  totalPages: 1,
  paginationReady: true,
  onPageChange: () => {},
  t: ((key: string) => key) as never,
};

// Actionable with nothing stated either way — the second of the two live
// pairs the backend emits, and the ONLY one a faculty contact can carry: a
// directory profile has no posting, so it has no listing state and no
// accepting state. A listing whose source never published a status carries
// exactly the same envelope, which is what makes the kind swap below possible
// with a byte-identical truth. Reusing the open/accepting listing truth on a
// faculty row would have pinned a payload the backend cannot produce.
const NEUTRAL_ACTIONABLE = {
  listing_state: 'unknown',
  reference_only: false,
  actionable: true,
  accepting_state: 'unknown',
  reason_code: null,
  verified_at: null,
  expires_at: null,
} as const;

// Same id, same score, and a byte-identical truth — the three things the old
// field digest compared. Everything the student actually reads is different.
function listingVariant(overrides: Partial<Opportunity>): MatchResult {
  const base = makeMatch('opp-a', 'Vision Lab RA');
  return {
    ...base,
    opportunity: {
      ...base.opportunity,
      target_truth: { ...NEUTRAL_ACTIONABLE },
      opportunity_type: 'Research',
      paid: 'yes',
      deadline: '2099-12-31',
      url: 'https://example.edu/source',
      ...overrides,
    },
  };
}

it('highlights a saved alert even when the other posting channel is displayed', () => {
  const match = listingVariant({ alternate_listing_id: 'opp-b' });
  const props = baseListProps({ matches: [match], highlightSet: new Set(['opp-b']) });
  const { rerender } = render(<MatchList {...props} />);
  expect(screen.getByText('results.newMatchBadge')).toBeInTheDocument();
  rerender(<MatchList {...props} highlightSet={new Set(['unrelated'])} />);
  expect(screen.queryByText('results.newMatchBadge')).toBeNull();
});

describe('MatchList — a new match object is repainted, whatever its id and score say', () => {
  it('the same id/score/truth arriving as a DIFFERENT KIND repaints the card', () => {
    // The digest that used to guard this memo listed id, score and seven
    // truth fields. It did not list source_type — and the card decides every
    // offer term from source_type. A refreshed row that turns out to be a
    // faculty profile kept its listing badges, its pay badge and its deadline.
    const { rerender } = render(
      <MatchList {...STABLE} matches={[listingVariant({})]} />,
    );
    expect(screen.getByText('Research')).toBeInTheDocument();
    expect(screen.getByText('badges.paid')).toBeInTheDocument();
    expect(screen.getByText('2099-12-31')).toBeInTheDocument();

    rerender(
      <MatchList
        {...STABLE}
        matches={[listingVariant({
          source_type: 'faculty_research', faculty_page: { kind: 'profile', url: 'https://example.edu/source' },
        })]}
      />,
    );

    expect(screen.queryByText('Research')).toBeNull();
    expect(screen.queryByText('badges.paid')).toBeNull();
    expect(screen.queryByText('2099-12-31')).toBeNull();
    expect(screen.getByText('card.facultyContactUnconfirmed')).toBeInTheDocument();
    expect(screen.getByText('card.viewFacultyPage')).toBeInTheDocument();
  });

  it('the same id/score/truth/kind with CORRECTED FACTS repaints the card', () => {
    // Not only kind. A withdrawn stipend, a moved deadline and an edited
    // title are all invisible to any digest of id + score + truth, and all
    // three are things a student decides on.
    const { rerender } = render(
      <MatchList {...STABLE} matches={[listingVariant({})]} />,
    );
    expect(screen.getByText('Vision Lab RA')).toBeInTheDocument();
    expect(screen.getByText('badges.paid')).toBeInTheDocument();
    expect(screen.getByText('2099-12-31')).toBeInTheDocument();

    rerender(
      <MatchList
        {...STABLE}
        matches={[listingVariant({
          title: 'Vision Lab RA (unpaid)',
          paid: 'no',
          deadline: '2099-01-31',
        })]}
      />,
    );

    expect(screen.getByText('Vision Lab RA (unpaid)')).toBeInTheDocument();
    expect(screen.queryByText('Vision Lab RA')).toBeNull();
    expect(screen.getByText('badges.unpaid')).toBeInTheDocument();
    expect(screen.queryByText('badges.paid')).toBeNull();
    expect(screen.getByText('2099-01-31')).toBeInTheDocument();
    expect(screen.queryByText('2099-12-31')).toBeNull();
  });

  it('the SAME match object through an unrelated parent re-render keeps the card mounted and its local state', async () => {
    // The other half of the contract, and the only thing the memo was ever
    // for: `data.results` hands back the same objects between renders, so an
    // unrelated prop change must not tear down an open modal or its draft.
    const match = listingVariant({});
    const { rerender } = render(
      <MatchList {...STABLE} matches={[match]} focusedIdx={-1} />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'card.tailorResume' }));
    const mountId1 = (await screen.findByTestId('mount-id')).textContent;

    // Same match object, same everything else; only the keyboard focus moved.
    rerender(<MatchList {...STABLE} matches={[match]} focusedIdx={0} />);

    expect(screen.getByTestId('mount-id').textContent).toBe(mountId1);
    expect(screen.getByTestId('mock-tailor-modal')).toBeInTheDocument();
  });
});

// C1-R2B: MatchCard owns `tailorOpen` as its OWN component-local state —
// unlike favorites/page.tsx and OpportunityDetail (which own the open/close
// boolean at the PARENT level), a real identity change here can only ever
// destroy an open Tailor modal by tearing down the WHOLE MatchCard subtree.
// MatchList's Fragment key={`${identityGeneration}:${opp.id}`} is what does
// that. profile must be non-null for the CTA to render at all (MatchCard
// hides it entirely on a null profile — see the existing per-card tests
// above, all of which pass profile={null} and never reach this code path).
describe('MatchList — the Tailor modal subtree is keyed by identityGeneration (C1-R2B)', () => {
  it('an identityGeneration bump (a real account switch) force-remounts the WHOLE MatchCard subtree — the open Tailor modal is torn down (tailorOpen was component-local state, now genuinely gone), and re-opening it afterward yields a FRESH sentinel instance', async () => {
    const { rerender } = render(<MatchList {...baseListProps({ identityGeneration: 1 })} />);

    fireEvent.click(screen.getByRole('button', { name: 'card.tailorResume' }));
    const mountId1 = (await screen.findByTestId('mount-id')).textContent;

    // A real account switch — SAME opportunity, but a NEW identityGeneration.
    rerender(<MatchList {...baseListProps({ identityGeneration: 2, ownerScopeKey: 'owner-2' })} />);

    // The remount reset MatchCard's OWN tailorOpen state back to false — a
    // prop-only change could never do this, since tailorOpen isn't a prop.
    expect(screen.queryByTestId('mock-tailor-modal')).toBeNull();

    // Re-open it in the NEW generation — a genuinely fresh instance, not
    // some stale closed-but-cached one somehow resurfacing.
    fireEvent.click(screen.getByRole('button', { name: 'card.tailorResume' }));
    const mountId2 = (await screen.findByTestId('mount-id')).textContent;
    expect(mountId2).not.toBe(mountId1);
    expect(screen.getByTestId('owner-scope-key').textContent).toBe('owner-2');
  });

  it('a re-render with the SAME identityGeneration does NOT remount MatchCard — an open Tailor modal survives an unrelated parent re-render (e.g. a favorite elsewhere in the list saving)', async () => {
    const { rerender } = render(<MatchList {...baseListProps({ identityGeneration: 1 })} />);

    fireEvent.click(screen.getByRole('button', { name: 'card.tailorResume' }));
    const mountId1 = (await screen.findByTestId('mount-id')).textContent;

    // Same identityGeneration — some unrelated prop changed instead.
    rerender(<MatchList {...baseListProps({ identityGeneration: 1, pendingFavIds: new Set(['opp-a']) })} />);

    const mountId2 = screen.getByTestId('mount-id').textContent;
    expect(mountId2).toBe(mountId1); // NOT remounted — the open modal instance survived
  });

  it('ownerReady=false fail-closed gate: the Tailor CTA is disabled and a click never opens the modal', () => {
    render(<MatchList {...baseListProps({ ownerReady: false })} />);

    const cta = screen.getByRole('button', { name: 'card.tailorResume' });
    expect(cta).toBeDisabled();
    fireEvent.click(cta); // no-op — disabled buttons never dispatch click handlers
    expect(screen.queryByTestId('mock-tailor-modal')).toBeNull();
  });

  it('ownerReady=true: the CTA is enabled and opening it wires ownerScopeKey through to the modal', async () => {
    render(<MatchList {...baseListProps({ ownerReady: true, ownerScopeKey: 'owner-7' })} />);

    const cta = screen.getByRole('button', { name: 'card.tailorResume' });
    expect(cta).not.toBeDisabled();
    fireEvent.click(cta);

    await waitFor(() => expect(screen.getByTestId('owner-ready').textContent).toBe('true'));
    expect(screen.getByTestId('owner-scope-key').textContent).toBe('owner-7');
  });
});


describe('MatchList persistent résumé opener', () => {
  it('forwards the latest opener even when every other memoized card prop is identical', () => {
    const first = vi.fn(); const second = vi.fn();
    const match = listingVariant({});
    const { rerender } = render(<MatchList {...STABLE} matches={[match]} onOpenResume={first} />);
    fireEvent.click(screen.getByRole('button', { name: 'card.renovateResume' }));
    expect(first).toHaveBeenCalledWith(match.opportunity.id);
    rerender(<MatchList {...STABLE} matches={[match]} onOpenResume={second} />);
    fireEvent.click(screen.getByRole('button', { name: 'card.renovateResume' }));
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledWith(match.opportunity.id);
  });

  it('does not invoke the parent résumé opener before the owner is ready', () => {
    const open = vi.fn();
    render(<MatchList {...STABLE} matches={[listingVariant({})]} ownerReady={false} onOpenResume={open} />);
    expect(screen.getByRole('button', { name: 'card.renovateResume' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'card.renovateResume' }));
    expect(open).not.toHaveBeenCalled();
  });

  it('does not invoke it while the owner is ready but the page cannot open an editor yet, and repaints once it can', () => {
    const open = vi.fn();
    const match = listingVariant({});
    // Owner ready and every other prop STABLE: only the page's readiness flips.
    const { rerender } = render(<MatchList {...STABLE} matches={[match]} draftEmailReady={false} onOpenResume={open} />);
    const early = screen.getByRole('button', { name: 'card.renovateResume' });
    expect(early).toBeDisabled();
    fireEvent.click(early);
    expect(open).not.toHaveBeenCalled();

    rerender(<MatchList {...STABLE} matches={[match]} draftEmailReady onOpenResume={open} />);
    const ready = screen.getByRole('button', { name: 'card.renovateResume' });
    expect(ready).toBeEnabled();
    fireEvent.click(ready);
    expect(open).toHaveBeenCalledWith(match.opportunity.id);
  });
});

describe('MatchList Draft Email readiness', () => {
  it('repaints the memoized card when the page becomes able to open a draft, so the early click is never live', () => {
    const open = vi.fn();
    const match = listingVariant({});
    // Same match object and STABLE props throughout: only the readiness flips,
    // so a comparator that ignores it would keep the disabled card on screen.
    const { rerender } = render(
      <MatchList {...STABLE} matches={[match]} onDraftEmail={open} draftEmailReady={false} />,
    );
    const early = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(early).toBeDisabled();
    fireEvent.click(early);
    expect(open).not.toHaveBeenCalled();

    rerender(<MatchList {...STABLE} matches={[match]} onDraftEmail={open} draftEmailReady />);
    const ready = screen.getByRole('button', { name: 'card.draftEmail' });
    expect(ready).toBeEnabled();
    fireEvent.click(ready);
    expect(open).toHaveBeenCalledWith(match.opportunity.id);
  });
});

describe('MatchList — tier legend: shown only when the visible list mixes opportunity types', () => {
  function renderWithTypes(types: string[]) {
    const matches = types.map((type, i) => {
      const m = makeMatch(`opp-${i}`, `Opportunity ${i}`);
      m.opportunity.opportunity_type = type;
      return m;
    });
    render(
      <MatchList
        matches={matches}
        profile={null}
        highlightSet={new Set()}
        focusedIdx={-1}
        favs={new Set()}
        interactions={new Map()}
        ownerReady
        identityGeneration={1}
        ownerScopeKey="owner-1"
        pendingFavIds={new Set()}
        pendingTrackIds={new Set()}
        favSaveErrors={new Set()}
        trackSaveErrors={new Set()}
        interactionsUnready={false}
        feedback={new Map()}
        draftEmailReady
        onDraftEmail={() => {}}
        onToggleFavorite={() => {}}
        onTrackInteraction={() => {}}
        onRetryFavSave={() => {}}
        onRetryTrackSave={() => {}}
        onFeedback={() => {}}
        positionOffset={0}
        page={1}
        totalPages={1}
        paginationReady
        onPageChange={() => {}}
        t={((key: string) => key) as never}
      />,
    );
  }

  it('renders the legend once when research and internship rows are listed together', () => {
    renderWithTypes(['Research', 'Internship']);
    expect(screen.getAllByTestId('results-tier-legend')).toHaveLength(1);
    expect(screen.getByTestId('results-tier-legend')).toHaveTextContent('results.tierLegend');
  });

  it('renders it on summer programs alone, whose labels depend on the topic too', () => {
    renderWithTypes(['summer_program', 'summer_program']);
    expect(screen.getAllByTestId('results-tier-legend')).toHaveLength(1);
  });

  it('omits the legend when every row is research', () => {
    renderWithTypes(['Research', 'research', 'Research']);
    expect(screen.queryByTestId('results-tier-legend')).toBeNull();
  });
});

// M59: on /results the card titles (h3) came straight after the page's h1,
// a skipped level to axe's heading-order rule and to anyone moving through
// the page by heading.
describe('MatchList — heading outline under the results page h1', () => {
  it('heads the list with an h2, so the h3 card titles and their h4 sections skip no level', async () => {
    const fits = makeMatch('opp-a', 'Opportunity A');
    fits.reasons_fit = ['Matches your interest in machine learning'];
    const { container } = render(
      <>
        <h1>results.title</h1>
        <MatchList {...baseListProps({ matches: [fits, makeMatch('opp-b', 'Opportunity B')] })} />
      </>,
    );
    fireEvent.click(within(document.getElementById('match-card-opp-a')!).getByText('card.showDetails'));
    expect(screen.getByRole('heading', { level: 4, name: 'card.whyItFits' })).toBeInTheDocument();

    const { violations } = await axe.run(container, { runOnly: { type: 'rule', values: ['heading-order'] } });
    expect(violations.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`)).toEqual([]);
    expect(screen.getByRole('heading', { level: 2, name: 'results.listHeading' })).toHaveClass('sr-only');
    expect(screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)).toEqual(['Opportunity A', 'Opportunity B']);
  });
});

// Checklist M54: the card invites a request nobody is notified of, so it
// ships off.
describe('MatchList — the request card release switch, RELEASE_SCOPE.conciergeRequests', () => {
  const matches = ['a', 'b', 'c', 'd', 'e'].map((id) => makeMatch(`opp-${id}`, `Opportunity ${id.toUpperCase()}`));
  afterEach(() => { release.conciergeRequests = false; });

  it('off: page 1 lists every match and no request card', () => {
    release.conciergeRequests = false;
    const { container } = render(<MatchList {...baseListProps({ matches })} />);
    expect(container.querySelectorAll('[id^="match-card-"]')).toHaveLength(5);
    expect(screen.queryByTestId('concierge-cta')).toBeNull();
  });

  it('on: page 1 carries one card after the fourth match, and page 2 none', () => {
    release.conciergeRequests = true;
    const { container, unmount } = render(<MatchList {...baseListProps({ matches })} />);
    const card = screen.getByTestId('concierge-cta');
    expect(screen.getAllByTestId('concierge-cta')).toHaveLength(1);
    const order = Array.from(container.querySelectorAll('[id^="match-card-"], [data-testid="concierge-cta"]'));
    expect(order.indexOf(card)).toBe(4);
    unmount();

    render(<MatchList {...baseListProps({ matches, page: 2, totalPages: 2 })} />);
    expect(screen.queryByTestId('concierge-cta')).toBeNull();
  });
});

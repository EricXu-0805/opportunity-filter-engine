/* @vitest-environment jsdom */
// Narrow integration test: proves the CALLER (OpportunityDetail) actually
// remounts TrackerPanel across an identityGeneration change, via a real
// key={`${identityGeneration}:${opp.id}`} — not just that the hook exposes
// the right number (see use-opportunity-detail.test.tsx for that). Every
// OTHER child is stubbed so this stays a narrow, fast test of the wiring,
// with the REAL TrackerPanel doing the actual mount/unmount work.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { Opportunity, ProfileData } from '@/lib/types';
import type { ProfileHydration } from '@/lib/profile-sync';
import type { ProfileRefreshState } from '@/lib/use-profile-refresh';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';

// Echoing only the key made every interpolated value invisible: "Source:
// jhu_faculty" and "Source: Johns Hopkins Faculty" both rendered as
// `detail.source`, so no assertion in this file could tell them apart.
// A test that names a locale gets that dictionary's copy instead.
const i18nLocale = vi.hoisted(() => ({ current: null as 'en' | 'zh' | null }));
vi.mock('@/i18n/client', async () => {
  const { translate } = await import('@/i18n/translate');
  return {
    useT: () => ({
      locale: i18nLocale.current ?? 'en',
      t: (key: string, params?: Record<string, string | number>) => {
        if (i18nLocale.current) return translate(i18nLocale.current, key, params);
        return params ? `${key}:${Object.values(params).join('|')}` : key;
      },
    }),
  };
});

vi.mock('next/navigation', () => ({ useSearchParams: () => new URLSearchParams(window.location.search) }));

vi.mock('@/components/StorageStatusBanner', () => ({ default: () => null }));
// Rendered as a sentinel rather than null: "the contact reveal is absent" is
// a real assertion only if a mounted one would have been visible. It records
// every mount and renders BOTH of the real component's outcomes — an unlocked
// address (a live mailto) and the signed-out prompt (which raises the auth
// modal and re-fetches the record on success). Deleting the parent's gate must
// make these tests red, not merely change which branch renders.
const contactRevealMounts = vi.hoisted(() => [] as string[]);
const refreshHook = vi.hoisted(() => ({
  current: { status: 'ready', refresh: vi.fn().mockResolvedValue(true) } as ProfileRefreshState,
  enabled: undefined as boolean | undefined,
  onAccepted: undefined as ((loaded: ProfileHydration) => void) | undefined,
}));
vi.mock('@/lib/use-profile-refresh', () => ({
  useProfileRefresh: (enabled: boolean, onAccepted?: (loaded: ProfileHydration) => void) => { refreshHook.enabled = enabled; refreshHook.onAccepted = onAccepted; return refreshHook.current; },
}));
beforeEach(() => {
  refreshHook.current = { status: 'ready', refresh: vi.fn().mockResolvedValue(true) };
  refreshHook.enabled = undefined; refreshHook.onAccepted = undefined;
});
vi.mock('./ContactRevealSection', () => ({
  ContactRevealSection: (props: { opp: { id: string } }) => {
    const mountedTarget = useRef(props.opp.id);
    useEffect(() => { contactRevealMounts.push(mountedTarget.current); }, []);
    return (
      <div data-testid="contact-reveal">
        <a data-testid="contact-reveal-revealed" href="mailto:pi@example.edu">email</a>
        <button data-testid="contact-reveal-sign-in" type="button">sign in to reveal</button>
      </div>
    );
  },
}));
// A sentinel here too: the real section renders nothing until its own read
// of the student's requests answers, so "absent" was true of a mounted one.
vi.mock('./ConciergeRequestSection', () => ({
  ConciergeRequestSection: (props: { opportunityId: string }) => (
    <div data-testid="concierge-request-section">{props.opportunityId}</div>
  ),
}));
// Visible sentinels, not nulls. Every one of these rendered `null`, so
// "the eligibility section is absent" was true of a mounted one as well —
// the parent could mount all six for a closed listing and nothing here
// would have noticed. Each sentinel is the section's real name, so a gate
// that stops gating shows up as an element that should not be on the page.
vi.mock('./DetailSections', () => ({
  // The contact block's own card, where no facts section carries it.
  Section: (props: { title: string; children: ReactNode }) => <div data-testid="section-contact">{props.children}</div>,
  FoldedDescription: (props: { description: string }) => <div data-testid="folded-description">{props.description}</div>,
  recentWorks: () => null,
  DescriptionSection: (props: { description: string }) => (
    <div data-testid="section-description" data-description={props.description} />
  ),
  RecentWorksSection: () => <div data-testid="section-recent-works" />,
  AtAGlanceSection: () => <div data-testid="section-at-a-glance" />,
  EligibilitySection: () => <div data-testid="section-eligibility" />,
  ApplicationSection: () => <div data-testid="section-application" />,
  KeywordsSection: () => <div data-testid="section-keywords" />,
}));
vi.mock('./DetailFactsSection', () => ({
  DetailFactsSection: (props: {
    isFaculty: boolean; noSponsorship?: boolean; opening?: { quote: string } | null;
    broadFieldOnly?: boolean; description?: ReactNode; contact: ReactNode;
    current: { value: ReactNode }[];
  }) => (
    <div
      data-testid="section-facts"
      data-faculty={String(props.isFaculty)}
      data-no-sponsorship={String(Boolean(props.noSponsorship))}
      data-opening={props.opening?.quote ?? ''}
      data-broad-field={String(Boolean(props.broadFieldOnly))}
    >
      {props.description}
      {props.current.map(({ value }, index) => <p key={index}>{value}</p>)}
      {props.contact}
    </div>
  ),
}));
vi.mock('./OpportunityHeader', () => ({
  OpportunityHeader: () => <div data-testid="header" />,
  StarButton: () => <button type="button" data-testid="bar-star">star</button>,
}));
// The openers moved from the header to the next-step panel. mainAction and its
// button stay real: what the phone bar offers is decided by this page.
vi.mock('./NextStepPanel', async (importOriginal) => ({
  ...await importOriginal<typeof import('./NextStepPanel')>(),
  NextStepPanel: (props: { actions: NextStepActions; signedOut: boolean | null; children: ReactNode }) => (
    <div data-signed-out={String(props.signedOut)} data-testid="next-step">
      {/* Withholding the opener is how the control leaves the tree entirely.
          Tailor and Renovate were reported here; Cold Email was not, so
          nothing checked that the parent stops handing it over. */}
      <span data-testid="email-handler">{String(Boolean(props.actions.onOpenEmailModal))}</span>
      <span data-testid="tailor-handler">{String(Boolean(props.actions.onOpenTailorModal))}</span>
      <span data-testid="renovate-handler">{String(Boolean(props.actions.onOpenRenovationModal))}</span>
      {props.children}
    </div>
  ),
  SignInToRecord: () => <button type="button" data-testid="record-sign-in">sign in</button>,
}));
const signedOut = vi.hoisted(() => ({ current: false as boolean | null }));
vi.mock('@/lib/use-signed-out', () => ({ useSignedOut: () => signedOut.current }));
beforeEach(() => { signedOut.current = false; });
vi.mock('./SimilarOpportunities', () => ({ SimilarOpportunities: () => null }));
// A sentinel, not null: the student's own status pills must survive every
// posture, and "they are present" is only an assertion if a missing one
// would have been visible.
// Mount-id sentinels (see the TailorModal mock below for why): a fresh id can
// ONLY come from a real unmount+remount, which is what the parent's key must
// cause on an identity change and must NOT cause on an unrelated re-render.
vi.mock('./InteractionPills', () => ({
  InteractionPills: function MockInteractionPills() {
    const mountIdRef = useRef(Math.random().toString(36).slice(2));
    return <div data-testid="interaction-pills" data-mount-id={mountIdRef.current} />;
  },
}));
// The Cold Email modal was never stubbed here, so nothing checked that a
// dead target stops mounting it — the real one is dynamically imported and
// simply never appeared in these tests.
const writingProps = vi.hoisted(() => ({
  tailor: null as { profile?: ProfileData; profileRefresh?: ProfileRefreshState; profileAvailable?: boolean; targetReady?: boolean } | null,
  email: null as { profile?: ProfileData; profileRefresh?: ProfileRefreshState; profileAvailable?: boolean; targetReady?: boolean } | null,
  resume: null as { profile?: ProfileData; profileRefresh?: ProfileRefreshState; profileAvailable?: boolean; targetReady?: boolean } | null,
}));
vi.mock('@/components/CheckedColdEmailModal', () => ({
  default: function MockColdEmail(props: { profile?: ProfileData; profileRefresh?: ProfileRefreshState; profileAvailable?: boolean; targetReady?: boolean }) {
    writingProps.email = props;
    const mount = useRef(Math.random().toString(36).slice(2));
    const [text, setText] = useState('Original email');
    return <div data-testid="cold-email-modal" data-mount-id={mount.current} data-refresh-status={props.profileRefresh?.status ?? 'missing'}><textarea aria-label="Email buffer" value={text} onChange={(event) => setText(event.target.value)} /></div>;
  },
}));
vi.mock('./ChatDrawer', () => ({ ChatDrawer: () => <div data-testid="chat-drawer" /> }));
vi.mock('./ProfessorFollowToggle', () => ({
  ProfessorFollowToggle: () => <div data-testid="professor-follow" />,
}));
vi.mock('@/components/ResumeWorkspaceModal', () => ({
  default: function MockResumeWorkspace(props: { profile?: ProfileData; profileRefresh?: ProfileRefreshState; profileAvailable?: boolean; targetReady?: boolean }) {
    writingProps.resume = props;
    const mount = useRef(Math.random().toString(36).slice(2));
    const [text, setText] = useState('Original résumé');
    return <div data-testid="renovation-modal" data-mount-id={mount.current} data-refresh-status={props.profileRefresh?.status ?? 'missing'}><textarea aria-label="Résumé buffer" value={text} onChange={(event) => setText(event.target.value)} /></div>;
  },
}));
vi.mock('@/components/OpportunityChatbot', () => ({
  default: function MockOpportunityChatbot() {
    const mountIdRef = useRef(Math.random().toString(36).slice(2));
    return <div data-testid="opportunity-chatbot" data-mount-id={mountIdRef.current} />;
  },
}));
// A sentinel mock, NOT the real TailorModal: the real component has its OWN
// ownerScopeKey-driven reset effect, which would clear its draft on a prop
// change alone — a test built on the real component would stay green even
// with the parent's key REMOVED, proving nothing about the key itself. This
// sentinel's mountId is generated exactly once per genuine mount (useRef's
// initializer), so it can ONLY change via an actual unmount+remount — the
// one thing a missing key would fail to cause. The real ownerReady/
// ownerScopeKey props are rendered too, so the wiring of those (separately
// from the key) stays covered.
vi.mock('@/components/CheckedTailorModal', () => ({
  default: function MockTailorModal(props: { isOpen: boolean; ownerReady: boolean; ownerScopeKey: string | null; profile?: ProfileData; profileRefresh?: ProfileRefreshState; profileAvailable?: boolean; targetReady?: boolean }) {
    writingProps.tailor = props;
    const [text, setText] = useState("Original tailor");
    const mountIdRef = useRef(Math.random().toString(36).slice(2));
    if (!props.isOpen) return null;
    return (
      <div data-testid="mock-tailor-modal">
        <textarea aria-label="Tailor buffer" value={text} onChange={event => setText(event.target.value)} />
        <span data-testid="mount-id">{mountIdRef.current}</span>
        <span data-testid="owner-ready">{String(props.ownerReady)}</span>
        <span data-testid="owner-scope-key">{String(props.ownerScopeKey)}</span>
      </div>
    );
  },
}));

// A mutable copy of the release switches, defaulting to their real values.
// askAi is false in production, so `flag && actionable && <X/>` is false
// whatever `actionable` says — every "the chatbot is absent" assertion below
// would hold with the posture gate deleted. One describe turns it on so the
// gate is the only thing left deciding.
const releaseFlags = vi.hoisted(() => ({}) as Record<string, unknown>);
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  Object.assign(releaseFlags, actual.RELEASE_SCOPE);
  return { ...actual, RELEASE_SCOPE: releaseFlags };
});

const mockHookState = vi.hoisted(() => ({ current: null as unknown }));
vi.mock('./use-opportunity-detail', () => ({
  useOpportunityDetail: () => mockHookState.current,
}));

import OpportunityDetail from './OpportunityDetail';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { advanceOwnerEpoch, captureOwnerToken, enterLocalOnlyMode } from '@/lib/identity-owner';
import { DETAIL_FIELDS_VERSION } from '@/lib/detail-fields';
import type { NextStepActions } from './NextStepPanel';

// Hook state below says ownerReady=true; establish its matching readable local
// realm before mounting, rather than depending on an attachment child's effect.
beforeEach(() => { advanceOwnerEpoch(null); expect(enterLocalOnlyMode()).toBe(true); });

function baseHookResult(overrides: Record<string, unknown> = {}) {
  return {
    identityGeneration: 1,
    ownerScopeKey: 'owner-1',
    isFavorited: false,
    favoriteLoading: false,
    favoriteError: false,
    retryFavoriteHydration: () => {},
    favoriteSaving: false,
    favoriteSaveError: false,
    ownerReady: true,
    interactionDetail: { type: 'applied', notes: 'U1 notes' },
    interaction: 'applied',
    interactionLoading: false,
    interactionError: false,
    retryInteractionHydration: () => {},
    statusSaving: false,
    statusError: false,
    retryTrack: () => {},
    emailModalOpen: false,
    setEmailModalOpen: () => {},
    shareCopied: false,
    chatDrawerOpen: false,
    setChatDrawerOpen: () => {},
    tailorOpen: false,
    setTailorOpen: () => {},
    renovationOpen: false,
    setRenovationOpen: () => {},
    handleStar: async () => {},
    handleTrack: async () => {},
    saveDetails: async () => ({ status: 'committed' as const }),
    handleShare: async () => {},
    ...overrides,
  };
}

const ACTIONABLE_TRUTH = {
  listing_state: 'open',
  reference_only: false,
  actionable: true,
  accepting_state: 'accepting',
  reason_code: null,
  verified_at: null,
  expires_at: null,
} as const;

// Action surfaces mount only for an actionable target, so the default fixture
// carries the truth a live record has.
const opp = {
  id: 'opp-1',
  title: 'Test Opportunity',
  // A confirmed listing, with the wire kind the server sends beside it. An
  // unreviewed source type is no longer actionable, so without this the
  // default fixture would be the 26-row exception and none of the action
  // surfaces below would mount for the reason under test.
  source_type: 'campus_program',
  record_kind: 'listing',
  target_truth: { ...ACTIONABLE_TRUTH },
} as never;

describe('OpportunityDetail — MVP capability surface', () => {
  it('keeps Tailor and Renovate while not mounting Ask AI or Professor Signals', async () => {
    window.localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({
      institution: 'UIUC', major: 'CS', grade: 'Sophomore', is_international: false,
      research_interests: 'ml', skills: [],
    }));
    mockHookState.current = baseHookResult({ tailorOpen: true, renovationOpen: true });

    render(<OpportunityDetail opp={opp} />);

    expect(screen.getByTestId('tailor-handler')).toHaveTextContent('true');
    expect(screen.getByTestId('renovate-handler')).toHaveTextContent('true');
    expect(await screen.findByTestId('mock-tailor-modal')).toBeInTheDocument();
    expect(await screen.findByTestId('renovation-modal')).toBeInTheDocument();
    expect(screen.queryByTestId('opportunity-chatbot')).not.toBeInTheDocument();
    expect(screen.queryByTestId('chat-drawer')).not.toBeInTheDocument();
    expect(screen.queryByTestId('professor-follow')).not.toBeInTheDocument();
  });
});

// Checklist M54: the section invites a request nobody is notified of, so it
// ships off.
describe('OpportunityDetail — the request section release switch, RELEASE_SCOPE.conciergeRequests', () => {
  let shipped: unknown;
  beforeEach(() => { shipped = releaseFlags.conciergeRequests; mockHookState.current = baseHookResult(); });
  afterEach(() => { releaseFlags.conciergeRequests = shipped; });

  it('off: an actionable target keeps its contact section and shows no request section', () => {
    releaseFlags.conciergeRequests = false;
    render(<OpportunityDetail opp={opp} />);
    expect(screen.getByTestId('contact-reveal')).toBeInTheDocument();
    expect(screen.queryByTestId('concierge-request-section')).toBeNull();
  });

  it('on: an actionable target shows the section for that target, and a target with no truth does not', () => {
    releaseFlags.conciergeRequests = true;
    const { unmount } = render(<OpportunityDetail opp={opp} />);
    expect(screen.getByTestId('concierge-request-section')).toHaveTextContent('opp-1');
    unmount();

    render(<OpportunityDetail opp={{ ...(opp as Record<string, unknown>), target_truth: null } as never} />);
    expect(screen.queryByTestId('concierge-request-section')).toBeNull();
  });
});

// M59: the root layout already wraps every page in <main id="main-content">,
// the skip link's target. A second <main> here was, to axe's 390 px scan, a
// main nested in a landmark, a duplicate main, and two mains with no name to
// tell them apart.
describe('OpportunityDetail — landmarks under the layout\'s main', () => {
  it('adds no main landmark of its own', async () => {
    mockHookState.current = baseHookResult();
    render(<main id="main-content"><OpportunityDetail opp={opp} /></main>);
    const { violations } = await axe.run(document, { runOnly: { type: 'rule', values: [
      'landmark-main-is-top-level', 'landmark-no-duplicate-main', 'landmark-unique',
    ] } });
    expect(violations.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`)).toEqual([]);
    expect(screen.getAllByRole('main').map(main => main.id)).toEqual(['main-content']);
  });
});

describe('OpportunityDetail — TrackerPanel is keyed by identityGeneration', () => {
  it('an identityGeneration bump (a real account switch) force-remounts TrackerPanel — an uncommitted local draft from the OLD identity never leaks into the NEW one, even when both share the same opportunity id', () => {
    mockHookState.current = baseHookResult({
      identityGeneration: 1,
      interactionDetail: { type: 'applied', notes: 'U1 notes' },
    });
    const { rerender } = render(<OpportunityDetail opp={opp} />);

    // detail.notes is truthy, so the panel starts already expanded.
    const textarea = screen.getByPlaceholderText('detail.tracker.notesPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value).toBe('U1 notes');
    fireEvent.change(textarea, { target: { value: 'U1 unsaved draft, never blurred' } });
    expect(textarea.value).toBe('U1 unsaved draft, never blurred');

    // A real account switch — SAME opportunity id, but a NEW
    // identityGeneration and a different (U2's own) interactionDetail.
    mockHookState.current = baseHookResult({
      identityGeneration: 2,
      interactionDetail: { type: 'applied', notes: 'U2 notes' },
    });
    rerender(<OpportunityDetail opp={opp} />);

    const remounted = screen.getByPlaceholderText('detail.tracker.notesPlaceholder') as HTMLTextAreaElement;
    expect(remounted.value).toBe('U2 notes'); // fresh instance — U1's draft never leaked through
  });

  it('a re-render with the SAME identityGeneration does NOT remount TrackerPanel — an uncommitted draft survives an unrelated parent re-render', () => {
    mockHookState.current = baseHookResult({ identityGeneration: 1 });
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    const textarea = screen.getByPlaceholderText('detail.tracker.notesPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'still typing' } });

    // Same identityGeneration — some other, unrelated state changed (e.g. shareCopied).
    mockHookState.current = baseHookResult({ identityGeneration: 1, shareCopied: true });
    rerender(<OpportunityDetail opp={opp} />);

    const stillThere = screen.getByPlaceholderText('detail.tracker.notesPlaceholder') as HTMLTextAreaElement;
    expect(stillThere.value).toBe('still typing'); // NOT remounted — draft preserved
  });
});

describe('OpportunityDetail — TailorModal is keyed by identityGeneration (C1-R2B)', () => {
  it('retires the old Tailor lifetime on an identity change and only acquires the new owner after closing', async () => {
    window.localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({
      institution: 'UIUC', major: 'CS', grade: 'Sophomore', is_international: false,
      research_interests: 'ml', skills: [],
    }));

    mockHookState.current = baseHookResult({
      identityGeneration: 1,
      ownerScopeKey: 'owner-1',
      tailorOpen: true,
    });
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    // next/dynamic({ssr:false}) resolves the (mocked) module asynchronously
    // even in this test environment — findByTestId waits for it instead of
    // assuming a synchronous first paint.
    const mountId1 = (await screen.findByTestId('mount-id')).textContent;
    expect(screen.getByTestId('owner-ready').textContent).toBe('true');
    expect(screen.getByTestId('owner-scope-key').textContent).toBe('owner-1');

    // A real account switch — identityGeneration bumps, ownerScopeKey
    // changes, tailorOpen STAYS true (the mock doesn't flip it, unlike the
    // real hook's hydrate()) — isolating the key's own contribution.
    mockHookState.current = baseHookResult({
      identityGeneration: 2,
      ownerScopeKey: 'owner-2',
      tailorOpen: true,
    });
    rerender(<OpportunityDetail opp={opp} />);

    expect(screen.queryByTestId('mount-id')).toBeNull();
    mockHookState.current = baseHookResult({ identityGeneration: 2, ownerScopeKey: 'owner-2', tailorOpen: false });
    rerender(<OpportunityDetail opp={opp} />);
    mockHookState.current = baseHookResult({ identityGeneration: 2, ownerScopeKey: 'owner-2', tailorOpen: true });
    rerender(<OpportunityDetail opp={opp} />);
    const mountId2 = (await screen.findByTestId('mount-id')).textContent;
    expect(mountId2).not.toBe(mountId1); // a fresh open lifetime, never the old draft
    expect(screen.getByTestId('owner-scope-key').textContent).toBe('owner-2'); // real props still flow through
  });

  it('a re-render with the SAME identityGeneration does NOT remount TailorModal — the sentinel\'s mount-id survives an unrelated parent re-render', async () => {
    window.localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({
      institution: 'UIUC', major: 'CS', grade: 'Sophomore', is_international: false,
      research_interests: 'ml', skills: [],
    }));

    mockHookState.current = baseHookResult({ identityGeneration: 1, ownerScopeKey: 'owner-1', tailorOpen: true });
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    const mountId1 = (await screen.findByTestId('mount-id')).textContent;

    mockHookState.current = baseHookResult({
      identityGeneration: 1, ownerScopeKey: 'owner-1', tailorOpen: true, shareCopied: true,
    });
    rerender(<OpportunityDetail opp={opp} />);

    const mountId2 = screen.getByTestId('mount-id').textContent;
    expect(mountId2).toBe(mountId1); // NOT remounted — same instance throughout
  });
});

describe('OpportunityDetail target-truth postures', () => {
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

  function targetWith(truth: unknown) {
    // A confirmed listing in every case, so the only thing varying across the
    // matrix is the truth. Leaving the kind out would make every row here
    // fail for the same second reason and the matrix would prove nothing
    // about the postures it is named for.
    const record: Record<string, unknown> = {
      id: 'opp-1', title: 'Test Opportunity',
      source_type: 'campus_program', record_kind: 'listing',
      // Where it came from is rendered conditionally on this field. Without
      // it the "the source line survives" assertion below would fail for a
      // missing fixture rather than a missing gate. A real slug whose school
      // the label map never covered, so the assertion also pins the naming.
      source: 'jhu_faculty',
    };
    if (truth !== undefined) record.target_truth = truth;
    return record as never;
  }

  beforeEach(() => {
    window.localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({
      institution: 'UIUC', major: 'CS', grade: 'Sophomore', is_international: false,
      research_interests: 'ml', skills: [],
    }));
    contactRevealMounts.length = 0;
    mockHookState.current = baseHookResult({
      tailorOpen: true, emailModalOpen: true, renovationOpen: true, chatDrawerOpen: true,
    });
  });

  it.each(POSTURES)('mounts no action modal for a %s target', (_label, truth) => {
    render(<OpportunityDetail opp={targetWith(truth)} />);
    // Not mounted, not merely closed: a mounted modal ships its effects and
    // sits one state change away from opening.
    expect(screen.queryByTestId('mock-tailor-modal')).toBeNull();
    expect(screen.queryByTestId('renovation-modal')).toBeNull();
    expect(screen.queryByTestId('opportunity-chatbot')).toBeNull();
    expect(screen.queryByTestId('chat-drawer')).toBeNull();
  });

  it.each(POSTURES)('passes no modal openers to the next step for a %s target', (_label, truth) => {
    render(<OpportunityDetail opp={targetWith(truth)} />);
    // Undefined openers, not disabled buttons: the panel renders each control
    // only when it has one, so an absent opener is what removes the action
    // from the accessibility tree and the tab order.
    expect(screen.getByTestId('tailor-handler').textContent).toBe('false');
    expect(screen.getByTestId('renovate-handler').textContent).toBe('false');
  });

  it.each(POSTURES)('does not mount the contact reveal for a %s target', (_label, truth) => {
    // Revealing a contact re-fetches the record, can raise the sign-in modal,
    // and ends in a mailto — all direct actions on the target. Both of the
    // component's own states are covered by the sentinel below.
    const { container } = render(<OpportunityDetail opp={targetWith(truth)} />);
    expect(screen.queryByTestId('contact-reveal')).toBeNull();
    expect(screen.queryByTestId('contact-reveal-revealed')).toBeNull();
    expect(screen.queryByTestId('contact-reveal-sign-in')).toBeNull();
    expect(container.querySelector('a[href^="mailto:"]')).toBeNull();
    expect(contactRevealMounts).toHaveLength(0);
  });

  it('keeps the action surfaces for an actionable target', () => {
    render(<OpportunityDetail opp={targetWith({
      listing_state: 'open',
      reference_only: false,
      actionable: true,
      accepting_state: 'accepting',
      reason_code: null,
      verified_at: null,
      expires_at: null,
    })} />);
    expect(screen.getByTestId('mock-tailor-modal')).toBeInTheDocument();
    expect(screen.getByTestId('tailor-handler').textContent).toBe('true');
    // Both contact-reveal branches are reachable again, and the component
    // actually mounted — so the absence assertions above mean something.
    expect(contactRevealMounts).toEqual(['opp-1']);
    expect(screen.getByTestId('contact-reveal-revealed')).toBeInTheDocument();
    expect(screen.getByTestId('contact-reveal-sign-in')).toBeInTheDocument();
  });

  // M45: a past application is the student's own record, so a closed listing
  // still offers it, while the email window (and its back-record entry) does
  // not open. The actionable render shows the email sentinel can turn true.
  it('keeps the application record entry on a closed listing while offering no email entry', () => {
    const { rerender } = render(<OpportunityDetail opp={targetWith(HISTORICAL)} />);
    expect(screen.getByRole('button', { name: 'applicationRecord.open' })).toBeInTheDocument();
    expect(screen.getByTestId('email-handler').textContent).toBe('false');
    expect(screen.queryByTestId('cold-email-modal')).toBeNull();

    rerender(<OpportunityDetail opp={targetWith({
      listing_state: 'open', reference_only: false, actionable: true,
      accepting_state: 'accepting', reason_code: null, verified_at: null, expires_at: null,
    })} />);
    expect(screen.getByRole('button', { name: 'applicationRecord.open' })).toBeInTheDocument();
    expect(screen.getByTestId('email-handler').textContent).toBe('true');
  });

  // -------------------------------------------------------------------
  // Which body sections exist at all
  // -------------------------------------------------------------------
  // Four blocks of offer terms — what it pays, when it closes, who may
  // apply, what to submit. The sections themselves only ever read
  // `source_type`, so a closed listing rendered its complete application
  // section directly under a banner saying the application was closed.

  const OFFER_SECTIONS = [
    'section-description', 'section-at-a-glance',
    'section-eligibility', 'section-application',
  ];
  // Never gated: the record's own history, its topics, where it came from.
  const ALWAYS = ['section-recent-works', 'section-keywords'];

  it.each(POSTURES)('mounts no offer section for a %s listing', (_label, truth) => {
    render(<OpportunityDetail opp={targetWith(truth)} />);
    for (const id of OFFER_SECTIONS) {
      expect(screen.queryByTestId(id), id).toBeNull();
    }
    for (const id of ALWAYS) {
      expect(screen.getByTestId(id), id).toBeInTheDocument();
    }
  });

  it('an identityGeneration bump also remounts InteractionPills (its remove-confirmation dialog) and the desktop chatbot (one account\'s transcript)', async () => {
    releaseFlags.askAi = true;
    try {
      const target = targetWith(ACTIONABLE_TRUTH);
      mockHookState.current = baseHookResult({ identityGeneration: 1 });
      const { rerender } = render(<OpportunityDetail opp={target} />);
      const pillsBefore = screen.getByTestId('interaction-pills').getAttribute('data-mount-id');
      // The chatbot arrives through next/dynamic.
      const chatBefore = (await screen.findByTestId('opportunity-chatbot')).getAttribute('data-mount-id');

      mockHookState.current = baseHookResult({ identityGeneration: 1 });
      rerender(<OpportunityDetail opp={target} />);
      expect(screen.getByTestId('interaction-pills').getAttribute('data-mount-id')).toBe(pillsBefore);
      expect(screen.getByTestId('opportunity-chatbot').getAttribute('data-mount-id')).toBe(chatBefore);

      mockHookState.current = baseHookResult({ identityGeneration: 2 });
      rerender(<OpportunityDetail opp={target} />);
      expect(screen.getByTestId('interaction-pills').getAttribute('data-mount-id')).not.toBe(pillsBefore);
      await waitFor(() => expect(screen.getByTestId('opportunity-chatbot').getAttribute('data-mount-id')).not.toBe(chatBefore));
    } finally {
      releaseFlags.askAi = false;
    }
  });

  describe('with every gated capability switched on', () => {
    // Isolated to this block, and never written to the production object.
    beforeEach(() => {
      releaseFlags.askAi = true;
      releaseFlags.resumeRenovate = true;
    });
    afterEach(() => {
      releaseFlags.askAi = false;
      releaseFlags.resumeRenovate = false;
    });

    const DYNAMIC = [
      'cold-email-modal', 'mock-tailor-modal',
      'renovation-modal', 'opportunity-chatbot',
    ];

    it.each(POSTURES)('pauses retained editors and removes other action surfaces when a target becomes %s', async (_label, truth) => {
      // A transition, not a fresh render. Four of these arrive through
      // next/dynamic, so querying a freshly-rendered dead target proves
      // nothing: the sentinel would be absent for a tick either way. Mount
      // them for real first, then let the same instance turn dead.
      const { rerender } = render(<OpportunityDetail opp={targetWith(ACTIONABLE_TRUTH)} />);
      for (const id of DYNAMIC) {
        expect(await screen.findByTestId(id), id).toBeInTheDocument();
      }
      expect(screen.getByTestId('chat-drawer')).toBeInTheDocument();

      rerender(<OpportunityDetail opp={targetWith(truth)} />);

      for (const id of ['cold-email-modal', 'mock-tailor-modal', 'renovation-modal']) {
        expect(screen.getByTestId(id), id).toBeInTheDocument();
      }
      for (const props of [writingProps.email, writingProps.tailor, writingProps.resume]) {
        expect(props?.targetReady).toBe(false);
      }
      for (const id of ['opportunity-chatbot', 'chat-drawer']) expect(screen.queryByTestId(id), id).toBeNull();
      // And the openers the next step would have rendered controls for.
      expect(screen.getByTestId('email-handler')).toHaveTextContent('false');
      expect(screen.getByTestId('tailor-handler')).toHaveTextContent('false');
      expect(screen.getByTestId('renovate-handler')).toHaveTextContent('false');
    });

    it('mounts all of them for a current listing', async () => {
      render(<OpportunityDetail opp={targetWith(ACTIONABLE_TRUTH)} />);
      expect(screen.getByTestId('email-handler')).toHaveTextContent('true');
      expect(screen.getByTestId('tailor-handler')).toHaveTextContent('true');
      expect(screen.getByTestId('renovate-handler')).toHaveTextContent('true');
      // These four arrive through next/dynamic, so they resolve a tick late.
      for (const id of DYNAMIC) {
        expect(await screen.findByTestId(id), id).toBeInTheDocument();
      }
      expect(screen.getByTestId('chat-drawer')).toBeInTheDocument();
    });
  });

  it.each(POSTURES)('keeps the student\'s own record of a %s target', (_label, truth) => {
    // The tracker is the student's notes about their own process. It outlives
    // the target, and none of it is a claim we are making about the target.
    render(<OpportunityDetail opp={targetWith(truth)} />);
    expect(screen.getByTestId('interaction-pills')).toBeInTheDocument();
    // By placeholder: the textarea's accessible name comes from an sr-only
    // span carrying `detail.sections.description`, which reads as the
    // opportunity's description rather than the student's notes.
    expect(
      screen.getByPlaceholderText('detail.tracker.notesPlaceholder'),
    ).toBeInTheDocument();
    // Where it came from stays readable too, and it is named the way the
    // match card names it rather than printed as the collector's slug.
    expect(screen.getByText('detail.source:Johns Hopkins results.filters.kindFaculty')).toBeInTheDocument();
    expect(screen.queryByText(/jhu_faculty/)).toBeNull();
  });

  it('mounts all four for a current listing', () => {
    // The control. A parent that mounted nothing would satisfy every case
    // above and ship a detail page with no detail on it.
    render(<OpportunityDetail opp={targetWith(ACTIONABLE_TRUTH)} />);
    for (const id of [...OFFER_SECTIONS, ...ALWAYS]) {
      expect(screen.getByTestId(id), id).toBeInTheDocument();
    }
  });

  it('a live faculty profile gets every profile-shaped section', () => {
    // A directory row is a live thing to act on, and the sections already
    // implement profile-shaped variants — a projected description, the
    // faculty at-a-glance, an outreach block, and an eligibility block that
    // hides year/major/skills and keeps only the fail-closed international
    // answer and an explicit citizenship restriction.
    const faculty: Record<string, unknown> = {
      id: 'opp-1', title: 'Prof. Rivera',
      source_type: 'faculty_research', record_kind: 'faculty_contact',
      target_truth: {
        listing_state: 'unknown', reference_only: false, actionable: true,
        accepting_state: 'unknown', reason_code: null,
        verified_at: null, expires_at: null,
      },
    };
    render(<OpportunityDetail opp={faculty as never} />);

    expect(screen.getByTestId('section-description')).toBeInTheDocument();
    expect(screen.getByTestId('section-at-a-glance')).toBeInTheDocument();
    expect(screen.getByTestId('section-application')).toBeInTheDocument();
    expect(screen.getByTestId('section-eligibility')).toBeInTheDocument();
    for (const id of ALWAYS) {
      expect(screen.getByTestId(id), id).toBeInTheDocument();
    }
  });
});


describe('reviewed program descriptions', () => {
  const summary = 'UW–Madison students may apply. Funding is limited.';
  const raw = 'Original directory text with the project and mentor list.';
  it.each([
    ['sro-595e912d', summary, raw, summary + '\n\n' + raw],
    ['sro-3c378261', summary, raw, summary + '\n\n' + raw],
    ['wisc-86cba49b83d7', summary, undefined, summary],
    ['unreviewed', undefined, raw, raw],
  ])('keeps the current terms and original text for %s', (id, reviewed, original, expected) => {
    const listing = { id, title: 'Program', record_kind: 'listing', source_type: 'summer_program',
      target_truth: ACTIONABLE_TRUTH, description_raw: original, description_clean: summary,
      reviewed_program_summary: reviewed };
    render(<OpportunityDetail opp={listing as never} />);
    expect(screen.getByTestId('section-description')).toHaveAttribute('data-description', expected);
  });
});

describe('OpportunityDetail — a faculty profile described in the UI language', () => {
  // Under a Chinese 描述 heading the page printed the server's English
  // "Faculty research profile for ... Contact this faculty member ..." prose.
  it('passes the description re-said through t(), keeping the source research areas', () => {
    const faculty: Record<string, unknown> = {
      id: 'faculty-bioe-1', title: 'Ada Lovelace', pi_name: 'Ada Lovelace',
      department: 'Bioengineering', organization: 'Example University',
      source_type: 'faculty_research', record_kind: 'faculty_contact',
      description_raw: 'Faculty research profile for Ada Lovelace in Bioengineering at Example University. '
        + 'Research areas: Computational imaging Contact this faculty member to ask whether undergraduate '
        + 'research opportunities are currently available.',
      target_truth: {
        listing_state: 'unknown', reference_only: false, actionable: true,
        accepting_state: 'unknown', reason_code: null,
        verified_at: null, expires_at: null,
      },
    };
    render(<OpportunityDetail opp={faculty as never} />);
    expect(screen.getByTestId('section-description')).toHaveAttribute('data-description',
      'detail.facultyProfile.headFull:Ada Lovelace|Bioengineering|Example University '
      + 'detail.facultyProfile.researchAreas:Computational imaging detail.facultyProfile.askAvailability');
  });

  it('says the server\'s structured fields even when its English sentence changed', () => {
    const faculty: Record<string, unknown> = {
      id: 'faculty-bioe-2', title: 'Ada Lovelace', pi_name: 'Ada Lovelace',
      department: 'Bioengineering', organization: null,
      source_type: 'faculty_research', record_kind: 'faculty_contact',
      description_raw: 'Ada Lovelace works in Bioengineering on computational imaging. Ask about openings.',
      faculty_profile_summary: {
        version: 1, name: 'Ada Lovelace', department: 'Bioengineering', organization: null,
        research_areas: 'Computational imaging', availability: 'not_accepting_undergraduates',
      },
      target_truth: {
        listing_state: 'unknown', reference_only: false, actionable: true,
        accepting_state: 'unknown', reason_code: null,
        verified_at: null, expires_at: null,
      },
    };
    render(<OpportunityDetail opp={faculty as never} />);
    expect(screen.getByTestId('section-description')).toHaveAttribute('data-description',
      'detail.facultyProfile.headDepartment:Ada Lovelace|Bioengineering| '
      + 'detail.facultyProfile.researchAreas:Computational imaging detail.facultyProfile.notAccepting');
  });
});

describe('detail return link before private hydration', () => {
  afterEach(() => window.history.replaceState({}, '', '/'));
  it.each(['loading', 'failed'])('keeps filters and the opaque ticket immediately when favorites are %s', (phase) => {
    window.history.replaceState({}, '', '/opportunities/opp-1?returnSession=0123456789abcdef&returnTo=%2Fresults%3Ftab%3Dall%26q%3Drobotics');
    mockHookState.current = baseHookResult({ ownerReady: false, favoriteLoading: phase === 'loading', favoriteError: phase === 'failed' });
    render(<OpportunityDetail opp={opp} />);
    expect(screen.getByTestId('return-to-results')).toHaveAttribute('href', '/results?tab=all&q=robotics&returnSession=0123456789abcdef');
  });
  it('rejects external return routes and invalid tickets without opening a redirect', () => {
    window.history.replaceState({}, '', '/opportunities/opp-1?returnSession=bad&returnTo=https%3A%2F%2Fevil.example%2Fresults');
    mockHookState.current = baseHookResult({ ownerReady: false });
    render(<OpportunityDetail opp={opp} />);
    expect(screen.getByTestId('return-to-results')).toHaveAttribute('href', '/results');
  });
});


describe('OpportunityDetail shared profile refresh wiring', () => {
  let originalResumeFlag: unknown;
  beforeEach(() => {
    originalResumeFlag = releaseFlags.resumeRenovate;
    releaseFlags.resumeRenovate = true;
    contactRevealMounts.length = 0;
    writingProps.email = null; writingProps.resume = null;
    window.localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({
      institution: 'UIUC', major: 'CS', grade: 'Sophomore', is_international: false,
      research_interests: 'ml', skills: [],
    }));
    mockHookState.current = baseHookResult({ emailModalOpen: true, renovationOpen: true });
  });
  afterEach(() => { releaseFlags.resumeRenovate = originalResumeFlag; });

  it('forwards the same refresh state and retry to both persistent writing windows without remounting them', async () => {
    const refresh = vi.fn().mockResolvedValue(true);
    refreshHook.current = { status: 'ready', refresh };
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    const email = await screen.findByTestId('cold-email-modal');
    const resume = await screen.findByTestId('renovation-modal');
    const emailMount = email.dataset.mountId;
    const resumeMount = resume.dataset.mountId;
    expect(refreshHook.enabled).toBe(true);
    for (const status of ['checking', 'failed', 'conflict', 'local-only', 'ready', 'offline'] as const) {
      refreshHook.current = { status, refresh };
      rerender(<OpportunityDetail opp={opp} />);
      expect(writingProps.email?.profileRefresh).toBe(refreshHook.current);
      expect(writingProps.resume?.profileRefresh).toBe(refreshHook.current);
      expect(screen.getByTestId('cold-email-modal')).toHaveAttribute('data-refresh-status', status);
      expect(screen.getByTestId('renovation-modal')).toHaveAttribute('data-refresh-status', status);
      expect(screen.getByTestId('cold-email-modal')).toHaveAttribute('data-mount-id', emailMount);
      expect(screen.getByTestId('renovation-modal')).toHaveAttribute('data-mount-id', resumeMount);
      if (status === 'failed') fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    }
    expect(refresh).toHaveBeenCalledTimes(1);
    // Refresh re-renders are not contact reveals and must not inflate mount evidence.
    expect(contactRevealMounts).toEqual(['opp-1']);
  });

  it('does not enable the shared refresher before the detail owner is ready', async () => {
    mockHookState.current = baseHookResult({ ownerReady: false, emailModalOpen: true, renovationOpen: true });
    refreshHook.current = { status: 'checking', refresh: vi.fn().mockResolvedValue(false) };
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    await screen.findByTestId('renovation-modal');
    expect(refreshHook.enabled).toBe(false);
    expect(writingProps.email?.profileRefresh).toBe(refreshHook.current);
    expect(writingProps.resume?.profileRefresh).toBe(refreshHook.current);
    mockHookState.current = baseHookResult({ ownerReady: true, emailModalOpen: true, renovationOpen: true });
    refreshHook.current = { status: 'ready', refresh: vi.fn().mockResolvedValue(true) };
    rerender(<OpportunityDetail opp={opp} />);
    expect(refreshHook.enabled).toBe(true);
    expect(writingProps.email?.profileRefresh).toBe(refreshHook.current);
    expect(writingProps.resume?.profileRefresh).toBe(refreshHook.current);
  });
});


describe('OpportunityDetail whole-profile deletion while writing', () => {
  let originalResumeFlag: unknown;
  beforeEach(() => { originalResumeFlag = releaseFlags.resumeRenovate; releaseFlags.resumeRenovate = true; });
  afterEach(() => { releaseFlags.resumeRenovate = originalResumeFlag; });
  it('renders the exact accepted candidate, then retires it when the source reverts after the mirror catches up', async () => {
    const old = { institution: 'UIUC', college: 'Engineering', major: 'CS', grade: 'Junior',
      skills: [], is_international: false, research_interests: 'robots' } as ProfileData;
    const fresh = { ...old, major: 'New with local journal edit' };
    localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify(old));
    mockHookState.current = baseHookResult({ emailModalOpen: true, renovationOpen: true });
    render(<OpportunityDetail opp={opp} />);
    const editor = await screen.findByRole('textbox', { name: 'Email buffer' });
    fireEvent.change(editor, { target: { value: 'Keep my manual draft' } });
    act(() => refreshHook.onAccepted!({ profile: fresh, baseProfile: { ...old, grade: 'Senior' }, revision: 2,
      token: captureOwnerToken(), source: 'cloud', hasPending: true, conflictKeys: [], conflicts: [], quarantineFailed: false }));
    expect(writingProps.email?.profile).toEqual(fresh);
    expect(writingProps.resume?.profile).toEqual(fresh);
    expect(screen.getByRole('textbox', { name: 'Email buffer' })).toBe(editor);
    act(() => { localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify(fresh)); window.dispatchEvent(new Event('storage')); });
    expect(writingProps.email?.profile).toEqual(fresh);
    act(() => { localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify(old)); window.dispatchEvent(new Event('storage')); });
    expect(writingProps.email?.profile).toEqual(old);
    expect(editor).toHaveValue('Keep my manual draft');
  });
  it('accepts an absent hydration immediately without using the old raw mirror as current evidence', async () => {
    localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({ institution: 'UIUC', major: 'CS', skills: [] }));
    mockHookState.current = baseHookResult({ emailModalOpen: true }); render(<OpportunityDetail opp={opp} />);
    const editor = await screen.findByRole('textbox', { name: 'Email buffer' });
    act(() => refreshHook.onAccepted!({ profile: null, baseProfile: null, revision: 0, token: captureOwnerToken(),
      source: 'cloud-absent', hasPending: false, conflictKeys: [], conflicts: [], quarantineFailed: false }));
    expect(screen.getByRole('textbox', { name: 'Email buffer' })).toBe(editor);
    expect(writingProps.email?.profileAvailable).toBe(false);
    expect(screen.getByTestId('email-handler')).toHaveTextContent('false');
  });
  it('keeps already-open drafts when the target closes, without opening a new historical-target editor', async () => {
    localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({ institution: 'UIUC', major: 'CS', skills: [] }));
    mockHookState.current = baseHookResult({ emailModalOpen: true, renovationOpen: true, tailorOpen: true });
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    const labels = ['Email buffer', 'Résumé buffer', 'Tailor buffer'];
    for (const label of labels) fireEvent.change(await screen.findByRole('textbox', { name: label }), { target: { value: `Keep ${label}` } });
    const closed: Opportunity = { ...(opp as Opportunity), target_truth: { listing_state: 'closed' as const, reference_only: true, actionable: false,
      accepting_state: 'not_accepting' as const, reason_code: 'listing_closed', verified_at: null, expires_at: null } };
    rerender(<OpportunityDetail opp={closed} />);
    for (const label of labels) expect(screen.getByRole('textbox', { name: label })).toHaveValue(`Keep ${label}`);
    for (const props of [writingProps.email, writingProps.resume, writingProps.tailor]) {
      expect(props?.targetReady).toBe(false); expect(props?.profileAvailable).toBe(true);
    }
    mockHookState.current = baseHookResult(); rerender(<OpportunityDetail opp={closed} />);
    expect(screen.queryByTestId('cold-email-modal')).toBeNull();
    expect(screen.queryByTestId('renovation-modal')).toBeNull();
    expect(screen.queryByTestId('mock-tailor-modal')).toBeNull();
  });
  it('keeps all three manually edited buffers mounted and withdraws current source authority on deletion', async () => {
    localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({ institution: 'UIUC', major: 'CS', grade: 'Junior', skills: [] }));
    mockHookState.current = baseHookResult({ emailModalOpen: true, renovationOpen: true, tailorOpen: true });
    const { rerender } = render(<OpportunityDetail opp={opp} />);
    const email = await screen.findByRole('textbox', { name: 'Email buffer' });
    const resume = await screen.findByRole('textbox', { name: 'Résumé buffer' });
    const tailor = await screen.findByRole('textbox', { name: 'Tailor buffer' });
    fireEvent.change(tailor, { target: { value: 'Keep unsaved tailor' } });
    fireEvent.change(email, { target: { value: 'Keep unsaved email' } });
    fireEvent.change(resume, { target: { value: 'Keep unsaved résumé' } });
    act(() => { localStorage.removeItem(STORAGE_KEYS.PROFILE); window.dispatchEvent(new Event('storage')); });
    rerender(<OpportunityDetail opp={opp} />);
    expect(screen.getByRole('textbox', { name: 'Email buffer' })).toBe(email);
    expect(screen.getByRole('textbox', { name: 'Résumé buffer' })).toBe(resume);
    expect(screen.getByRole('textbox', { name: 'Tailor buffer' })).toBe(tailor);
    expect(tailor).toHaveValue('Keep unsaved tailor');
    expect(writingProps.tailor?.profileAvailable).toBe(false);
    expect(writingProps.tailor?.profileRefresh).toBe(refreshHook.current);
    expect(email).toHaveValue('Keep unsaved email'); expect(resume).toHaveValue('Keep unsaved résumé');
    expect(writingProps.email?.profileAvailable).toBe(false); expect(writingProps.resume?.profileAvailable).toBe(false);
    expect(writingProps.email?.targetReady).toBe(true); expect(writingProps.resume?.targetReady).toBe(true);
    expect(screen.getByTestId('email-handler')).toHaveTextContent('false');
    expect(screen.getByTestId('renovate-handler')).toHaveTextContent('false');
    expect(localStorage.getItem(STORAGE_KEYS.PROFILE)).toBeNull();
    mockHookState.current = baseHookResult(); rerender(<OpportunityDetail opp={opp} />);
    expect(screen.queryByTestId('cold-email-modal')).not.toBeInTheDocument();
    expect(screen.queryByTestId('renovation-modal')).not.toBeInTheDocument();
  });
});

describe('OpportunityDetail — M03 detail facts', () => {
  const withFacts = {
    ...(opp as unknown as Record<string, unknown>),
    detail_fields: { version: DETAIL_FIELDS_VERSION, fields: {} },
  };

  it('renders the facts section in place of the legacy term sections', () => {
    render(<OpportunityDetail opp={withFacts as never} />);
    expect(screen.getByTestId('section-facts')).toBeInTheDocument();
    for (const id of ['section-at-a-glance', 'section-eligibility', 'section-application', 'section-keywords']) {
      expect(screen.queryByTestId(id), id).not.toBeInTheDocument();
    }
  });

  it('falls back to the legacy sections when the payload carries no facts', () => {
    render(<OpportunityDetail opp={opp} />);
    expect(screen.queryByTestId('section-facts')).not.toBeInTheDocument();
    expect(screen.getByTestId('section-at-a-glance')).toBeInTheDocument();
  });

  it('tells the facts a Simplify listing\'s "Does Not Offer Sponsorship" label where the server marks it', () => {
    const simplify = {
      ...withFacts,
      source_type: 'internship',
      eligibility: { international_friendly: 'no', citizenship_required: null },
    };
    const { unmount } = render(<OpportunityDetail opp={{ ...simplify, international_basis: 'no_sponsorship' } as never} />);
    expect(screen.getByTestId('section-facts')).toHaveAttribute('data-no-sponsorship', 'true');
    unmount();
    render(<OpportunityDetail opp={simplify as never} />);
    expect(screen.getByTestId('section-facts')).toHaveAttribute('data-no-sponsorship', 'false');
  });

  it('falls back on an unrecognised version rather than guessing at it', () => {
    const future = { ...withFacts, detail_fields: { version: 'm03-v9', fields: {} } };
    render(<OpportunityDetail opp={future as never} />);
    expect(screen.queryByTestId('section-facts')).not.toBeInTheDocument();
  });

  it('hands the facts the opening the program\'s page states, while it is ahead', () => {
    const opening = (at: string) => ({
      on: '2026-11-15', at, text: 'November 15',
      quote: 'November 15: Online application opens.', source_url: 'https://summerprogram.unl.edu/',
    });
    const { unmount } = render(
      <OpportunityDetail opp={{ ...withFacts, application_opens: opening('2999-11-15T06:00:00+00:00') } as never} />,
    );
    expect(screen.getByTestId('section-facts')).toHaveAttribute('data-opening', 'November 15: Online application opens.');
    unmount();
    render(<OpportunityDetail opp={{ ...withFacts, application_opens: opening('2000-11-15T06:00:00+00:00') } as never} />);
    expect(screen.getByTestId('section-facts')).toHaveAttribute('data-opening', '');
  });

  it('shows no facts on a historical record — its terms are not on offer', () => {
    const closed = {
      ...withFacts,
      target_truth: { ...ACTIONABLE_TRUTH, listing_state: 'closed', actionable: false, accepting_state: 'closed', reason_code: 'listing_closed' },
    };
    render(<OpportunityDetail opp={closed as never} />);
    expect(screen.queryByTestId('section-facts')).not.toBeInTheDocument();
  });
});

describe('archived faculty appointments', () => {
  const appointment = { title: 'Retired Associate Clinical Professor', source_url: 'https://school.edu/retirements' };
  const faculty = {
    id: 'saved-role', title: 'Faculty One', source_type: 'faculty_research', record_kind: 'faculty_contact',
    target_truth: { ...ACTIONABLE_TRUTH, actionable: false, listing_state: 'unknown', accepting_state: 'unknown', reason_code: 'inactive' },
    historical_faculty_appointment: appointment,
  };
  beforeEach(() => { mockHookState.current = baseHookResult(); });
  afterEach(() => { i18nLocale.current = null; });

  it.each([
    ['en', 'Historical faculty appointment', 'University source'],
    ['zh', '历史教师职务', '校方依据'],
  ] as const)('shows the cited role in %s while keeping outreach closed', (locale, heading, linkLabel) => {
    i18nLocale.current = locale;
    const { rerender } = render(<OpportunityDetail opp={faculty as never} />);
    expect(screen.getByRole('heading', { name: heading })).toBeVisible();
    expect(screen.getByText(appointment.title)).toBeVisible();
    expect(screen.getByRole('link', { name: linkLabel })).toHaveAttribute('href', appointment.source_url);
    expect(screen.queryByTestId('section-facts')).not.toBeInTheDocument();
    expect(screen.queryByTestId('contact-reveal')).not.toBeInTheDocument();
    rerender(<OpportunityDetail opp={{ ...faculty, target_truth: ACTIONABLE_TRUTH } as never} />);
    expect(screen.queryByRole('heading', { name: heading })).not.toBeInTheDocument();
    rerender(<OpportunityDetail opp={{ ...faculty, historical_faculty_appointment: { ...appointment, source_url: '' } } as never} />);
    expect(screen.queryByText(appointment.title)).not.toBeInTheDocument();
  });
});

describe('OpportunityDetail — footer date (M177)', () => {
  // The kept row of a merged duplicate: its fields were read on 07-22, and
  // the person was listed again on 11-04.
  const faculty = {
    id: 'faculty-m177-1', title: 'Faculty One', pi_name: 'Faculty One', organization: 'Example University',
    source: 'dartmouth_faculty', source_type: 'faculty_research', record_kind: 'faculty_contact',
    target_truth: {
      listing_state: 'unknown', reference_only: false, actionable: true,
      accepting_state: 'unknown', reason_code: null,
      verified_at: '2026-07-22T07:01:58.564068', expires_at: null,
    },
    last_seen_listed_at: '2026-11-04',
  };
  const program = {
    ...(opp as unknown as Record<string, unknown>),
    source: 'duke_research_programs',
    target_truth: { ...ACTIONABLE_TRUTH, verified_at: '2026-09-01T07:16:39.492557' },
    last_seen_listed_at: null,
  };
  const COPY = {
    en: { listed: 'Last seen listed: 2026-11-04', verified: 'Last verified: 2026-09-01', old: /Last verified/ },
    zh: { listed: '最后看到在列：2026-11-04', verified: '上次校验：2026-09-01', old: /上次校验/ },
  } as const;

  beforeEach(() => { mockHookState.current = baseHookResult(); });
  afterEach(() => { i18nLocale.current = null; });

  it.each(['en', 'zh'] as const)('dates a faculty page by when the person was last seen listed (%s)', (locale) => {
    i18nLocale.current = locale;
    render(<OpportunityDetail opp={faculty as never} />);
    expect(screen.getByText(COPY[locale].listed)).toBeInTheDocument();
    expect(screen.queryByText(COPY[locale].old)).toBeNull();
  });

  it.each(['en', 'zh'] as const)('keeps the last-verified footer on any other row (%s)', (locale) => {
    i18nLocale.current = locale;
    render(<OpportunityDetail opp={program as never} />);
    expect(screen.getByText(COPY[locale].verified)).toBeInTheDocument();
  });

  it('keeps the last-verified footer when an older backend sends no listed day', () => {
    const { last_seen_listed_at: _omitted, ...legacy } = faculty;
    render(<OpportunityDetail opp={legacy as never} />);
    expect(screen.getByText('detail.lastVerified:2026-07-22')).toBeInTheDocument();
    expect(screen.queryByText(/detail\.lastSeenListed/)).toBeNull();
  });

  it.each(['en', 'zh'] as const)('shows the day alone, never the time (%s)', (locale) => {
    i18nLocale.current = locale;
    const { unmount } = render(
      <OpportunityDetail opp={{ ...faculty, last_seen_listed_at: '2026-11-04T15:41:29.960406' } as never} />,
    );
    expect(screen.getByText(COPY[locale].listed)).toBeInTheDocument();
    unmount();
    render(<OpportunityDetail opp={program as never} />);
    expect(screen.getByText(COPY[locale].verified)).toBeInTheDocument();
  });

  // A course catalog is drawn up once a year: a day it gave says which one.
  it.each([
    ['en', 'Last seen listed: 2026-11-04, in the 2026-2027 course catalog'],
    ['zh', '最后看到在列：2026-11-04（2026-2027 学年课程目录）'],
  ] as const)('names the catalog edition behind a day a course catalog gave (%s)', (locale, text) => {
    i18nLocale.current = locale;
    render(<OpportunityDetail opp={{ ...faculty, last_seen_listed_in: '2026-2027' } as never} />);
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByText(COPY[locale].listed)).toBeNull();
  });

  it.each([null, '', 'the current one', 2026, '2026-2027 <b>'])('shows the day alone when the edition is %s', (edition) => {
    i18nLocale.current = 'en';
    render(<OpportunityDetail opp={{ ...faculty, last_seen_listed_in: edition } as never} />);
    expect(screen.getByText(COPY.en.listed)).toBeInTheDocument();
  });

  it('names no edition without a day to go with it', () => {
    render(<OpportunityDetail opp={{ ...faculty, last_seen_listed_at: null, last_seen_listed_in: '2026-2027' } as never} />);
    expect(screen.getByText('detail.lastVerified:2026-07-22')).toBeInTheDocument();
    expect(screen.queryByText(/detail\.lastSeenListed/)).toBeNull();
  });

  it('treats a value that does not start with a day as absent', () => {
    const { unmount } = render(<OpportunityDetail opp={{ ...faculty, last_seen_listed_at: 'last week' } as never} />);
    expect(screen.getByText('detail.lastVerified:2026-07-22')).toBeInTheDocument();
    expect(screen.queryByText(/detail\.lastSeenListed/)).toBeNull();
    unmount();
    const unreadable = { ...program, target_truth: { ...ACTIONABLE_TRUTH, verified_at: 'recently' } };
    render(<OpportunityDetail opp={unreadable as never} />);
    expect(screen.queryByText(/detail\.lastVerified/)).toBeNull();
  });
});

// Owner's decision, 2027-01-01: a visitor without an account was told "your
// account is not ready", which reads as a fault of theirs.
describe('OpportunityDetail — record controls without an account', () => {
  const NOT_READY = 'applicationRecord.ownerUnavailable';
  const open = () => {
    render(<OpportunityDetail opp={opp} />);
    fireEvent.click(screen.getByRole('button', { name: 'applicationRecord.open' }));
  };
  beforeEach(() => { mockHookState.current = baseHookResult({ ownerReady: false }); });

  it('asks a signed-out visitor to sign in and never says their account is not ready', () => {
    signedOut.current = true;
    open();
    expect(screen.getByTestId('record-sign-in')).toBeInTheDocument();
    expect(screen.queryByText(NOT_READY)).toBeNull();
  });

  it('keeps the not-ready message for a signed-in account that did not load', () => {
    open();
    expect(screen.queryByTestId('record-sign-in')).toBeNull();
    expect(screen.getByText(NOT_READY)).toBeInTheDocument();
  });

  it('says neither while the session is still being read', () => {
    signedOut.current = null;
    open();
    expect(screen.queryByTestId('record-sign-in')).toBeNull();
    expect(screen.queryByText(NOT_READY)).toBeNull();
  });
});

describe('OpportunityDetail — the phone bar', () => {
  const faculty = {
    id: 'faculty-1', title: 'Ada Rivera', source_type: 'faculty_research', record_kind: 'faculty_contact',
    faculty_availability_status: 'unknown', contact_email_status: 'sign_in_required',
    url: 'https://example.edu/rivera', faculty_page: { kind: 'profile', url: 'https://example.edu/rivera' },
    target_truth: { ...ACTIONABLE_TRUTH, listing_state: 'unknown', accepting_state: 'unknown' },
  };
  const bar = () => document.querySelector('[data-bottom-bar]') as HTMLElement;
  beforeEach(() => {
    window.localStorage.setItem(STORAGE_KEYS.PROFILE, JSON.stringify({ institution: 'UIUC', major: 'CS', skills: [] }));
  });

  it('opens the email window from its one main button, beside the star', () => {
    const setEmailModalOpen = vi.fn();
    mockHookState.current = baseHookResult({ setEmailModalOpen });
    render(<OpportunityDetail opp={faculty as never} />);
    fireEvent.click(within(bar()).getByRole('button', { name: 'detail.draftEmail' }));
    expect(setEmailModalOpen).toHaveBeenCalledWith(true);
    expect(within(bar()).getByTestId('bar-star')).toBeInTheDocument();
    expect(within(bar()).getAllByRole('button')).toHaveLength(2);
  });

  it('sends a professor with no address on file to their page', () => {
    mockHookState.current = baseHookResult();
    render(<OpportunityDetail opp={{ ...faculty, contact_email_status: 'unavailable' } as never} />);
    expect(within(bar()).getByRole('link', { name: 'detail.nextStep.openFacultyPage' }))
      .toHaveAttribute('href', 'https://example.edu/rivera');
    expect(within(bar()).queryByRole('button', { name: 'detail.draftEmail' })).toBeNull();
  });
});

describe('OpportunityDetail — what the facts section is given', () => {
  const withFacts = { ...(opp as unknown as Record<string, unknown>), detail_fields: { version: DETAIL_FIELDS_VERSION, fields: {} } };
  beforeEach(() => { mockHookState.current = baseHookResult(); });

  it('says a page names only a broad field exactly when the server says so', () => {
    const { rerender } = render(<OpportunityDetail opp={{ ...withFacts, research_text_is_generic: true } as never} />);
    expect(screen.getByTestId('section-facts')).toHaveAttribute('data-broad-field', 'true');
    for (const value of [false, undefined, null, 'yes']) {
      rerender(<OpportunityDetail opp={{ ...withFacts, research_text_is_generic: value } as never} />);
      expect(screen.getByTestId('section-facts')).toHaveAttribute('data-broad-field', 'false');
    }
  });

  it('puts the contact block inside it, once', () => {
    render(<OpportunityDetail opp={withFacts as never} />);
    expect(within(screen.getByTestId('section-facts')).getByTestId('contact-reveal')).toBeInTheDocument();
    expect(screen.getAllByTestId('contact-reveal')).toHaveLength(1);
    expect(screen.queryByTestId('section-contact')).toBeNull();
  });
});

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';

const i18n = vi.hoisted(() => ({ locale: 'en' as 'en' | 'zh' }));

vi.mock('@/i18n/client', () => ({
  useT: () => ({
    t: (key: string, vars?: Record<string, string | number>) => {
      if (vars && 'count' in vars) return `${key}:${vars.count}`;
      if (vars && 'host' in vars) return `${key}:${vars.host}`;
      if (vars && 'date' in vars) return `${key}:${vars.date}`;
      return key;
    },
    locale: i18n.locale,
  }),
}));

vi.mock('@/lib/api', () => ({
  getGapAnalysis: vi.fn(),
  getResponsivenessSignals: vi.fn().mockResolvedValue({}),
  // TailorModal (rendered for real when the Tailor CTA opens it — see the
  // "Tailor CTA" describe block below) probes these on open.
  getTailorStatus: vi.fn().mockResolvedValue({ ai_available: true }),
  tailorResume: vi.fn(),
  extractResumeBullets: vi.fn(),
}));

import MatchCard from './MatchCard';
import type { MatchResult, Opportunity, MatchBucket, ProfileData } from '@/lib/types';

// Cards gate every action on the server-stamped target truth, so the default
// fixture carries the shape a live record has. Tests for a closed, reference
// or unverified record override it explicitly.
export const ACTIONABLE_TRUTH = {
  listing_state: 'open',
  reference_only: false,
  actionable: true,
  accepting_state: 'accepting',
  reason_code: null,
  verified_at: null,
  expires_at: null,
} as const;

function makeOpp(overrides: Partial<Opportunity> = {}): Opportunity {
  return {
    id: 'opp-1',
    title: 'Test Opportunity',
    organization: 'UIUC CS',
    target_truth: { ...ACTIONABLE_TRUTH },
    source_type: 'campus_program',
    opportunity_type: 'Research',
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
    ...overrides,
  };
}

function makeMatch(
  oppOverrides: Partial<Opportunity> = {},
  matchOverrides: Partial<MatchResult> = {},
): MatchResult {
  const opportunity = makeOpp(oppOverrides);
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
    ...matchOverrides,
  };
}

const PROFILE: ProfileData = {
  institution: 'UIUC',
  home_school: 'uiuc',
  college: 'Grainger College of Engineering',
  major: 'Computer Science',
  grade: 'Sophomore',
  is_international: false,
  research_interests: 'machine learning',
  skills: [{ name: 'Python', level: 'experienced' }],
};

beforeEach(() => {
  vi.clearAllMocks();
  i18n.locale = 'en';
});

describe('MatchCard', () => {
  describe('bucket label', () => {
    const cases: Array<[MatchBucket, string]> = [
      ['high_priority', 'results.tabs.highPriority'],
      ['good_match', 'results.tabs.goodMatch'],
      ['reach', 'results.tabs.reach'],
      ['low_fit', 'results.tabs.lowFit'],
    ];
    it.each(cases)('renders %s as %s', (bucket, key) => {
      render(<MatchCard match={makeMatch({}, { bucket })} onDraftEmail={() => {}} />);
      expect(screen.getByText(key)).toBeInTheDocument();
    });
  });

  describe('AI reason + recent work on the card face', () => {
    it('renders the ai_reason lead line when present', () => {
      render(
        <MatchCard
          match={makeMatch({}, { ai_reason: 'Their sparse-attention work matches your LLM interest.' })}
          onDraftEmail={() => {}}
        />,
      );
      expect(
        screen.getByText('Their sparse-attention work matches your LLM interest.'),
      ).toBeInTheDocument();
    });

    it('renders nothing extra when ai_reason is absent', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} />);
      expect(screen.queryByText(/card.recentWork/)).toBeNull();
    });

    it('renders the first recent-work title with year when attribution is verified', () => {
      render(
        <MatchCard
          match={makeMatch({
            recent_works: [
              { title: 'Segmenting Tumors with Vision Transformers', year: 2025 },
              { title: 'Second Paper', year: 2024 },
            ],
            publication_attribution_status: 'verified_author_id',
          })}
          onDraftEmail={() => {}}
        />,
      );
      expect(
        screen.getByText(/Segmenting Tumors with Vision Transformers \(2025\)/),
      ).toBeInTheDocument();
      expect(screen.queryByText(/Second Paper/)).toBeNull();
    });

    it('hides works entirely unless attribution is explicitly verified (fail closed)', () => {
      const works = [{ title: 'A Borderline Paper', year: 2025 }];
      // name_match, absent (legacy), and junk statuses must all fail closed:
      // no paper line, no label — the work simply does not render.
      for (const status of ['name_match', undefined, 'trust_me'] as const) {
        const { unmount } = render(
          <MatchCard
            match={makeMatch({
              recent_works: works,
              publication_attribution_status: status as never,
            })}
            onDraftEmail={() => {}}
          />,
        );
        expect(screen.queryByText(/A Borderline Paper/)).toBeNull();
        expect(screen.queryByText(/card.recentWork/)).toBeNull();
        unmount();
      }
      render(
        <MatchCard
          match={makeMatch({
            recent_works: works,
            publication_attribution_status: 'verified_author_id',
          })}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText(/A Borderline Paper \(2025\)/)).toBeInTheDocument();
    });
  });

  it('labels a faculty city as affiliation rather than an opening location', () => {
    render(
      <MatchCard
        match={makeMatch({ source_type: 'faculty_research', location: 'Urbana, IL' })}
        onDraftEmail={() => {}}
      />,
    );
    expect(screen.getByText('card.facultyAffiliationLocation')).toBeInTheDocument();
    expect(screen.queryByText('Urbana, IL')).toBeNull();
  });

  describe('international-friendly badge', () => {
    it('renders badges.intlOk key (green) for yes', () => {
      const match = makeMatch({ eligibility: { ...makeOpp().eligibility, international_friendly: 'yes' } });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.intlOk')).toBeInTheDocument();
    });

    it('renders badges.intlUsOnly key (red) for no', () => {
      const match = makeMatch({ eligibility: { ...makeOpp().eligibility, international_friendly: 'no' } });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.intlUsOnly')).toBeInTheDocument();
    });

    it('names a Simplify "Does Not Offer Sponsorship" label, not "US Only", for every student (M121)', () => {
      const match = makeMatch({
        eligibility: { ...makeOpp().eligibility, international_friendly: 'no' },
        international_basis: 'no_sponsorship',
      });
      for (const isInternational of [true, false]) {
        const { unmount } = render(
          <MatchCard match={match} profile={{ ...PROFILE, is_international: isInternational }} onDraftEmail={() => {}} />,
        );
        expect(screen.getByText('badges.intlNoSponsorship')).toBeInTheDocument();
        expect(screen.queryByText('badges.intlUsOnly')).toBeNull();
        unmount();
      }
    });

    it('renders badges.intlVerify key (orange) when status is anything else', () => {
      const match = makeMatch({ eligibility: { ...makeOpp().eligibility, international_friendly: 'unknown' } });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.intlVerify')).toBeInTheDocument();
    });
  });

  describe('paid badge', () => {
    it('renders badges.paid key (green) for yes', () => {
      render(<MatchCard match={makeMatch({ paid: 'yes' })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.paid')).toBeInTheDocument();
    });

    it('renders badges.stipend key (blue) for stipend', () => {
      render(<MatchCard match={makeMatch({ paid: 'stipend' })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.stipend')).toBeInTheDocument();
    });

    it('renders badges.unpaid key (gray) for no', () => {
      render(<MatchCard match={makeMatch({ paid: 'no' })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.unpaid')).toBeInTheDocument();
    });

    // R70-D: previously 'unknown' fell through to the misleading "Unpaid"
    // label. Now it routes to badges.notDisclosed so uiuc_faculty records
    // (which are simply missing compensation info, not explicitly unpaid)
    // render with accurate copy.
    it('renders badges.notDisclosed key (gray) for unknown', () => {
      render(<MatchCard match={makeMatch({ paid: 'unknown' })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.notDisclosed')).toBeInTheDocument();
    });
  });

  describe('deadline badge', () => {
    it('renders deadlinePassed key when deadline is in the past', () => {
      render(<MatchCard match={makeMatch({ deadline: '2020-01-01' })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.deadlinePassed')).toBeInTheDocument();
    });

    it('renders dueInDays:<n> for an urgent deadline (<= 14d)', () => {
      const soon = new Date(Date.now() + 5 * 86400000).toISOString().slice(0, 10);
      render(<MatchCard match={makeMatch({ deadline: soon })} onDraftEmail={() => {}} />);
      const node = screen.getAllByText(/^badges\.dueInDays:\d+$/);
      expect(node.length).toBeGreaterThan(0);
    });

    it('renders the raw deadline string when > 14 days out', () => {
      const far = new Date(Date.now() + 60 * 86400000).toISOString().slice(0, 10);
      render(<MatchCard match={makeMatch({ deadline: far })} onDraftEmail={() => {}} />);
      expect(screen.getByText(far)).toBeInTheDocument();
    });

    it('estimated past deadline renders the est marker, never "Deadline passed"', () => {
      // NSF projected dates: a confident red "passed" assertion on an
      // estimated date would be an overclaim.
      render(
        <MatchCard
          match={makeMatch({ deadline: '2020-01-01', deadline_is_estimate: true })}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText('2020-01-01 · badges.estimated')).toBeInTheDocument();
      expect(screen.queryByText('badges.deadlinePassed')).toBeNull();
    });

    it('a summer program with no stated deadline says the date is to be checked', () => {
      const card = (opportunity: Parameters<typeof makeMatch>[0]) => (
        <MatchCard match={makeMatch(opportunity)} onDraftEmail={() => {}} />
      );
      const { rerender } = render(card({ opportunity_type: 'summer_program', deadline: undefined }));
      expect(screen.getByText('badges.deadlineToCheck')).toBeInTheDocument();
      rerender(card({ opportunity_type: 'summer_program', deadline: '2099-02-01', deadline_is_estimate: true }));
      expect(screen.getByText('2099-02-01 · badges.estimated · badges.deadlineToCheck')).toBeInTheDocument();
      rerender(card({ opportunity_type: 'summer_program', deadline: '2099-02-01', deadline_is_estimate: false }));
      expect(screen.queryByText(/deadlineToCheck/)).not.toBeInTheDocument();
      rerender(card({ opportunity_type: 'internship', deadline: undefined }));
      expect(screen.queryByText(/deadlineToCheck/)).not.toBeInTheDocument();
      rerender(card({ opportunity_type: 'summer_program', deadline: undefined, deadline_note_rolling: true }));
      expect(screen.getByText('badges.rolling')).toBeInTheDocument();
      expect(screen.queryByText(/deadlineToCheck/)).not.toBeInTheDocument();
      rerender(card({
        opportunity_type: 'summer_program', deadline: undefined,
        target_truth: { ...ACTIONABLE_TRUTH, listing_state: 'closed', actionable: false, reason_code: 'inactive' },
      }));
      expect(screen.queryByText(/deadlineToCheck|badges\.rolling/)).not.toBeInTheDocument();
    });

    it('estimated near deadline renders the est marker, never a countdown', () => {
      const soon = new Date(Date.now() + 5 * 86400000).toISOString().slice(0, 10);
      render(
        <MatchCard
          match={makeMatch({ deadline: soon, deadline_is_estimate: true })}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText(`${soon} · badges.estimated`)).toBeInTheDocument();
      expect(screen.queryByText(/^badges\.dueInDays:\d+$/)).toBeNull();
    });
  });

  describe('isNew prop (R19/R20 highlight ring + pill)', () => {
    it('renders the "New match" pill when isNew=true', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} isNew />);
      expect(screen.getByText('results.newMatchBadge')).toBeInTheDocument();
    });

    it('omits the pill when isNew is false / undefined', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} />);
      expect(screen.queryByText('results.newMatchBadge')).toBeNull();
    });
  });

  describe('isNewPosting (posted_date < 14d) — independent of isNew', () => {
    it('renders the badges.new pill when posted_date is recent', () => {
      const recent = new Date(Date.now() - 3 * 86400000).toISOString();
      render(<MatchCard match={makeMatch({ posted_date: recent })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.new')).toBeInTheDocument();
    });

    it('does not render badges.new when posted_date is older than 14d', () => {
      const old = new Date(Date.now() - 30 * 86400000).toISOString();
      render(<MatchCard match={makeMatch({ posted_date: old })} onDraftEmail={() => {}} />);
      expect(screen.queryByText('badges.new')).toBeNull();
    });

    it('coexists with isNew (both pills can render at once)', () => {
      const recent = new Date(Date.now() - 3 * 86400000).toISOString();
      render(<MatchCard match={makeMatch({ posted_date: recent })} onDraftEmail={() => {}} isNew />);
      expect(screen.getByText('results.newMatchBadge')).toBeInTheDocument();
      expect(screen.getByText('badges.new')).toBeInTheDocument();
    });
  });

  describe('favorite toggle', () => {
    it('renders the star button only when onToggleFavorite is provided', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} />);
      expect(screen.queryByLabelText(/favorite/i)).toBeNull();
    });

    // Through t(): the literal English label stayed English in the Chinese UI.
    it('shows the translated "add to favorites" label when isFavorited is false', () => {
      render(
        <MatchCard
          match={makeMatch()}
          onDraftEmail={() => {}}
          onToggleFavorite={() => {}}
          isFavorited={false}
        />,
      );
      expect(screen.getByLabelText('detail.favoriteAdd')).toBeInTheDocument();
    });

    it('shows the translated "remove from favorites" label when isFavorited is true', () => {
      render(
        <MatchCard
          match={makeMatch()}
          onDraftEmail={() => {}}
          onToggleFavorite={() => {}}
          isFavorited
        />,
      );
      expect(screen.getByLabelText('detail.favoriteRemove')).toBeInTheDocument();
    });

    it('calls onToggleFavorite with the opportunity id on click', () => {
      const handler = vi.fn();
      render(
        <MatchCard match={makeMatch({ id: 'opp-xyz' })} onDraftEmail={() => {}} onToggleFavorite={handler} />,
      );
      fireEvent.click(screen.getByLabelText('detail.favoriteAdd'));
      expect(handler).toHaveBeenCalledWith('opp-xyz');
    });
  });

  describe('per-card save failure/retry (favSaveError / trackSaveError)', () => {
    it('renders no error UI when favSaveError/trackSaveError are unset', () => {
      render(
        <MatchCard
          match={makeMatch()}
          onDraftEmail={() => {}}
          onToggleFavorite={() => {}}
          onTrackInteraction={() => {}}
        />,
      );
      expect(screen.queryByRole('alert')).toBeNull();
    });

    it('renders a visible favSaveError with a Retry that calls onRetryFavSave with THIS card\'s opportunity id', () => {
      const onRetryFavSave = vi.fn();
      render(
        <MatchCard
          match={makeMatch({ id: 'opp-xyz' })}
          onDraftEmail={() => {}}
          onToggleFavorite={() => {}}
          favSaveError
          onRetryFavSave={onRetryFavSave}
        />,
      );
      expect(screen.getByText('results.favSaveError')).toBeInTheDocument();
      fireEvent.click(screen.getByText('common.retry'));
      expect(onRetryFavSave).toHaveBeenCalledWith('opp-xyz');
    });

    it('renders a visible trackSaveError with a Retry that calls onRetryTrackSave with THIS card\'s opportunity id', () => {
      const onRetryTrackSave = vi.fn();
      render(
        <MatchCard
          match={makeMatch({ id: 'opp-xyz' })}
          onDraftEmail={() => {}}
          onTrackInteraction={() => {}}
          trackSaveError
          onRetryTrackSave={onRetryTrackSave}
        />,
      );
      expect(screen.getByText('results.trackSaveError')).toBeInTheDocument();
      fireEvent.click(screen.getByText('common.retry'));
      expect(onRetryTrackSave).toHaveBeenCalledWith('opp-xyz');
    });

    it('favSaveError and trackSaveError render independently — one does not imply or hide the other', () => {
      render(
        <MatchCard
          match={makeMatch()}
          onDraftEmail={() => {}}
          onToggleFavorite={() => {}}
          onTrackInteraction={() => {}}
          favSaveError
          trackSaveError
        />,
      );
      expect(screen.getByText('results.favSaveError')).toBeInTheDocument();
      expect(screen.getByText('results.trackSaveError')).toBeInTheDocument();
    });
  });

  describe('Tailor CTA — fail-closed on ownerReady (C1-R2B)', () => {
    it('ownerReady=false (including the unspecified default) disables the Tailor CTA and never opens the modal', () => {
      const { rerender } = render(
        <MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={() => {}} />,
      );
      let tailorBtn = screen.getByText('card.tailorResume').closest('button')!;
      expect(tailorBtn).toBeDisabled();
      fireEvent.click(tailorBtn);
      expect(screen.queryByText('tailor.title')).toBeNull(); // never opened

      rerender(
        <MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={() => {}} ownerReady={false} />,
      );
      tailorBtn = screen.getByText('card.tailorResume').closest('button')!;
      expect(tailorBtn).toBeDisabled();
      fireEvent.click(tailorBtn);
      expect(screen.queryByText('tailor.title')).toBeNull();
    });

    it('ownerReady=true enables the Tailor CTA, and a real click actually opens the modal', async () => {
      render(
        <MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={() => {}} ownerReady />,
      );
      const tailorBtn = screen.getByText('card.tailorResume').closest('button')!;
      expect(tailorBtn).not.toBeDisabled();
      fireEvent.click(tailorBtn);
      // TailorModal is loaded via next/dynamic({ssr:false}) — its content
      // resolves asynchronously even in this test environment, so a real
      // click's effect is only observable through an async query. A
      // synchronous getByText/queryByText here would pass even against an
      // onClick that does nothing at all (or opens a different modal) —
      // findByText is what actually proves the click opened THIS modal.
      expect(await screen.findByText('tailor.title')).toBeInTheDocument();
    });
  });

  describe('match feedback thumbs (Phase 9.6)', () => {
    it('renders no feedback UI when onFeedback is not provided', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} />);
      expect(screen.queryByLabelText('card.feedback.up')).toBeNull();
      expect(screen.queryByLabelText('card.feedback.down')).toBeNull();
    });

    it('the thumbs are the same fail-closed write control as favorite / track / Tailor: disabled until ownerReady', () => {
      // Before: a click in the window between cards painting and the identity
      // resolving captured the null-uid sentinel. The writer then refused it,
      // and the page could not tell that refusal from an account switch — so
      // the thumb stayed lit over a row that was never written.
      const handler = vi.fn();
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} onFeedback={handler} ownerReady={false} />);
      expect(screen.getByLabelText('card.feedback.up')).toBeDisabled();
      expect(screen.getByLabelText('card.feedback.down')).toBeDisabled();
      fireEvent.click(screen.getByLabelText('card.feedback.up'));
      expect(handler).not.toHaveBeenCalled();
    });

    it('renders both thumbs with the prompt when onFeedback is provided', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} onFeedback={() => {}} />);
      expect(screen.getByText('card.feedback.prompt')).toBeInTheDocument();
      expect(screen.getByLabelText('card.feedback.up')).toBeInTheDocument();
      expect(screen.getByLabelText('card.feedback.down')).toBeInTheDocument();
    });

    it('calls onFeedback with (id, "up", {bucket, finalScore}) on thumbs-up', () => {
      const handler = vi.fn();
      render(
        <MatchCard
          match={makeMatch({ id: 'opp-fb' }, { bucket: 'good_match', final_score: 72 })}
          onDraftEmail={() => {}}
          onFeedback={handler} ownerReady
        />,
      );
      fireEvent.click(screen.getByLabelText('card.feedback.up'));
      expect(handler).toHaveBeenCalledWith('opp-fb', 'up', { bucket: 'good_match', finalScore: 72 });
    });

    it('calls onFeedback with (id, "down", ...) on thumbs-down', () => {
      const handler = vi.fn();
      render(
        <MatchCard match={makeMatch({ id: 'opp-fb' })} onDraftEmail={() => {}} onFeedback={handler} ownerReady />,
      );
      fireEvent.click(screen.getByLabelText('card.feedback.down'));
      expect(handler).toHaveBeenCalledWith('opp-fb', 'down', { bucket: 'high_priority', finalScore: 85 });
    });

    it('tapping the active thumb again clears the verdict (passes null)', () => {
      const handler = vi.fn();
      render(
        <MatchCard
          match={makeMatch({ id: 'opp-fb' })}
          onDraftEmail={() => {}}
          onFeedback={handler} ownerReady
          feedbackVerdict="up"
        />,
      );
      fireEvent.click(screen.getByLabelText('card.feedback.up'));
      expect(handler).toHaveBeenCalledWith('opp-fb', null, { bucket: 'high_priority', finalScore: 85 });
    });

    it('switching thumbs replaces the verdict instead of clearing it', () => {
      const handler = vi.fn();
      render(
        <MatchCard
          match={makeMatch({ id: 'opp-fb' })}
          onDraftEmail={() => {}}
          onFeedback={handler} ownerReady
          feedbackVerdict="up"
        />,
      );
      fireEvent.click(screen.getByLabelText('card.feedback.down'));
      expect(handler).toHaveBeenCalledWith('opp-fb', 'down', { bucket: 'high_priority', finalScore: 85 });
    });

    it('reflects the current verdict via aria-pressed', () => {
      render(
        <MatchCard
          match={makeMatch()}
          onDraftEmail={() => {}}
          onFeedback={() => {}}
          feedbackVerdict="down"
        />,
      );
      expect(screen.getByLabelText('card.feedback.up')).toHaveAttribute('aria-pressed', 'false');
      expect(screen.getByLabelText('card.feedback.down')).toHaveAttribute('aria-pressed', 'true');
    });
  });

  describe('draft email action', () => {
    it('calls onDraftEmail with the opportunity id when clicked', () => {
      const handler = vi.fn();
      render(<MatchCard match={makeMatch({ id: 'opp-abc' })} onDraftEmail={handler} draftEmailReady />);
      fireEvent.click(screen.getByText('card.draftEmail'));
      expect(handler).toHaveBeenCalledWith('opp-abc');
    });

    // Results drops a Draft Email click until the page can open a draft (its
    // owner read answered, the result view validated). The button used to stay
    // live through that window, so an early click did nothing at all; Tailor
    // and Renovate on the same card were already disabled for it.
    it('is disabled and busy until a draft can open (including the unspecified default), with its label unchanged', () => {
      const handler = vi.fn();
      const { rerender } = render(
        <MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={handler} ownerReady />,
      );
      let button = screen.getByRole('button', { name: 'card.draftEmail' });
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute('aria-busy', 'true');
      fireEvent.click(button);

      rerender(
        <MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={handler} ownerReady draftEmailReady={false} />,
      );
      button = screen.getByRole('button', { name: 'card.draftEmail' });
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute('aria-busy', 'true');
      fireEvent.click(button);
      expect(handler).not.toHaveBeenCalled();
    });

    it('is enabled once a draft can open, and the click reaches the page', () => {
      const handler = vi.fn();
      const onView = vi.fn();
      render(
        <MatchCard match={makeMatch({ id: 'opp-ready' })} profile={PROFILE} onDraftEmail={handler}
          onViewOpportunity={onView} ownerReady draftEmailReady />,
      );
      const button = screen.getByRole('button', { name: 'card.draftEmail' });
      expect(button).toBeEnabled();
      expect(button).toHaveAttribute('aria-busy', 'false');
      fireEvent.click(button);
      expect(handler).toHaveBeenCalledWith('opp-ready');
      expect(onView).toHaveBeenCalledWith('opp-ready');
    });
  });

  // Results opens its résumé editor on the same check as a draft, but Renovate
  // Resume used to wait only for the owner: it went live when the favorites
  // read answered, and a click before the rest was ready opened nothing.
  describe('Renovate Resume when the page opens the editor', () => {
    it('is disabled and busy until the page can open it, with the same disabled look as Draft Email', () => {
      const open = vi.fn();
      render(
        <MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={() => {}} onOpenResume={open}
          ownerReady draftEmailReady={false} />,
      );
      const button = screen.getByRole('button', { name: 'card.renovateResume' });
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute('aria-busy', 'true');
      fireEvent.click(button);
      expect(open).not.toHaveBeenCalled();
      // A disabled button that still looks live is the same lost click to the student.
      const disabledLook = (el: HTMLElement) => el.className.split(/\s+/).filter((c) => c.startsWith('disabled:'));
      expect(disabledLook(button)).toEqual(disabledLook(screen.getByRole('button', { name: 'card.draftEmail' })));
    });

    it('is enabled once the page can open it, and the click reaches the page', () => {
      const open = vi.fn();
      const onView = vi.fn();
      render(
        <MatchCard match={makeMatch({ id: 'opp-ready' })} profile={PROFILE} onDraftEmail={() => {}} onOpenResume={open}
          onViewOpportunity={onView} ownerReady draftEmailReady />,
      );
      const button = screen.getByRole('button', { name: 'card.renovateResume' });
      expect(button).toBeEnabled();
      expect(button).toHaveAttribute('aria-busy', 'false');
      fireEvent.click(button);
      expect(open).toHaveBeenCalledWith('opp-ready');
      expect(onView).toHaveBeenCalledWith('opp-ready');
    });
  });

  describe('the explanation panel speaks the reader language', () => {
    it('localizes a keyed next step and preserves a free-text instruction in the same card', () => {
      i18n.locale = 'zh';
      const match = makeMatch();
      match.next_steps = ['Open the faculty profile and verify a contact channel', 'Check room 24 in the source'];
      match.next_step_keys = [{ key: 'step_verify_contact' }, null];
      render(<MatchCard match={match} profile={PROFILE} onDraftEmail={() => {}} />);
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.getByText('打开教师个人主页，核实联系方式')).toBeVisible();
      expect(screen.getByText('Check room 24 in the source')).toBeVisible();
    });

    it('names every heading through the dictionary, not in hardcoded English', () => {
      // The expanded panel is the card's primary explanation surface. Its six
      // headings were literal English in the JSX, so a Chinese session read
      // "Why it fits" / "Potential concerns" above translated body copy.
      const match = makeMatch();
      match.reasons_fit = ['a fit reason'];
      match.unknowns = ['opportunity.deadline', 'profile.gpa', 'opportunity.resume_required', 'opportunity.deadline', 'future.field'];
      match.reasons_gap = ['a gap reason'];
      match.next_steps = ['a next step'];
      render(<MatchCard match={match} profile={PROFILE} onDraftEmail={() => {}} />);
      fireEvent.click(screen.getByText('card.showDetails'));

      expect(screen.getByText('card.whyItFits')).toBeInTheDocument();
      expect(screen.getByText('card.potentialConcerns')).toBeInTheDocument();
      expect(screen.getByText('card.nextSteps')).toBeInTheDocument();
      expect(screen.getByText('card.verifyConditions')).toBeInTheDocument();
      expect(screen.getAllByText('card.unknownFields.opportunity_deadline')).toHaveLength(1);
      expect(screen.getByText('card.unknownFields.opportunity_resume_required')).toBeInTheDocument();
      expect(screen.getByText('card.unknownFields.profile_gpa')).toBeInTheDocument();
      expect(screen.getByText('card.unknownFields.other')).toBeInTheDocument();
      for (const english of ['Why it fits', 'Potential concerns', 'Next steps']) {
        expect(screen.queryByText(english)).toBeNull();
      }
    });
  });

  describe('match reasons follow the reader language (M107)', () => {
    const keyed = (): MatchResult => makeMatch({}, {
      reasons_fit: ['Your major (Biology) may fit this program', 'A line a newer backend wrote'],
      reasons_gap: [
        'Listing says: "Does Not Offer Sponsorship" (our note: CPT/OPT may still apply for internships; check with the employer)',
        'Focuses on GPU systems, not medical imaging',
      ],
      reasons_fit_keys: [
        { key: 'major_may_fit', params: { major: 'Biology' } },
        { key: 'not_in_this_client', params: {} },
      ],
      reasons_gap_keys: [{ key: 'intl_listing_no_sponsorship', params: { label: 'Does Not Offer Sponsorship' } }, null],
    });

    it('renders keyed lines in Chinese and keeps the rest as served', () => {
      i18n.locale = 'zh';
      render(<MatchCard match={keyed()} profile={PROFILE} onDraftEmail={() => {}} />);
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.getByText('你的专业「Biology」可能适合这个项目')).toBeInTheDocument();
      expect(screen.getByText('A line a newer backend wrote')).toBeInTheDocument();
      expect(screen.getByText(
        '列表标注：「Does Not Offer Sponsorship」（我们的说明：实习可能仍适用 CPT/OPT，请向雇主确认）',
      )).toBeInTheDocument();
      expect(screen.getByText('Focuses on GPU systems, not medical imaging')).toBeInTheDocument();
      expect(screen.queryByText('Your major (Biology) may fit this program')).toBeNull();
    });

    it('shows the English lines unchanged in English', () => {
      render(<MatchCard match={keyed()} profile={PROFILE} onDraftEmail={() => {}} />);
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.getByText('Your major (Biology) may fit this program')).toBeInTheDocument();
      expect(screen.queryByText('你的专业「Biology」可能适合这个项目')).toBeNull();
    });

    it('shows the English lines in Chinese when an older backend sends no keys', () => {
      i18n.locale = 'zh';
      const match = keyed();
      delete match.reasons_fit_keys;
      delete match.reasons_gap_keys;
      render(<MatchCard match={match} profile={PROFILE} onDraftEmail={() => {}} />);
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.getByText('Your major (Biology) may fit this program')).toBeInTheDocument();
    });
  });

  describe('MVP release surface', () => {
    it('keeps Tailor and Renovate while hiding the Roadmap preparation plan', () => {
      render(<MatchCard match={makeMatch()} profile={PROFILE} onDraftEmail={() => {}} />);
      expect(screen.getByText('card.tailorResume')).toBeInTheDocument();
      expect(screen.getByText('card.renovateResume')).toBeInTheDocument();

      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.queryByText('Show preparation plan')).not.toBeInTheDocument();
    });
  });

  describe('a program whose page states an opening still ahead', () => {
    const opening = (at: string) => ({
      on: '2026-11-15', at, text: 'November 15',
      quote: 'November 15: Online application opens.', source_url: 'https://summerprogram.unl.edu/',
    });
    const program = (extra: Partial<Opportunity> = {}) => makeMatch({
      url: 'https://summerprogram.unl.edu/',
      application: {
        application_effort: 'medium', requires_resume: 'unknown', contact_method: 'website',
        application_url: 'https://summerprogram.unl.edu/',
      },
      ...extra,
    });

    it('says when applications open, in the page\'s words, and offers the page instead of Apply', () => {
      render(<MatchCard match={program({ application_opens: opening('2999-11-15T06:00:00+00:00') })} onDraftEmail={() => {}} />);
      expect(screen.getByText('badges.applicationsOpenOn:November 15')).toBeInTheDocument();
      expect(screen.queryByText(/2026-11-15/)).toBeNull();
      expect(screen.queryByText('card.applyNow')).toBeNull();
      expect(screen.getByText('card.viewDetails').closest('a')!.getAttribute('href')).toBe('https://summerprogram.unl.edu/');
    });

    it('drops the label and offers Apply once the opening has passed', () => {
      render(<MatchCard match={program({ application_opens: opening('2000-11-15T06:00:00+00:00') })} onDraftEmail={() => {}} />);
      expect(screen.queryByText(/badges\.applicationsOpenOn/)).toBeNull();
      expect(screen.getByText('card.applyNow')).toBeInTheDocument();
    });

    it('renders an older backend payload, which states no opening, as before', () => {
      render(<MatchCard match={program()} onDraftEmail={() => {}} />);
      expect(screen.queryByText(/badges\.applicationsOpenOn/)).toBeNull();
      expect(screen.getByText('card.applyNow')).toBeInTheDocument();
    });

    it('says nothing about an opening on a listing the server no longer calls actionable', () => {
      const closed = program({
        application_opens: opening('2999-11-15T06:00:00+00:00'),
        target_truth: {
          listing_state: 'closed', reference_only: false, actionable: false,
          accepting_state: 'not_accepting', reason_code: 'listing_closed', verified_at: null, expires_at: null,
        },
      });
      render(<MatchCard match={closed} onDraftEmail={() => {}} />);
      expect(screen.queryByText(/badges\.applicationsOpenOn/)).toBeNull();
    });
  });

  describe('apply / view links', () => {
    it('shows Apply Now link with application_url when present', () => {
      const match = makeMatch({}, undefined);
      match.opportunity.application = { ...match.opportunity.application, application_url: 'https://apply.example' };
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      const link = screen.getByText('card.applyNow').closest('a');
      expect(link).not.toBeNull();
      expect(link!.getAttribute('href')).toBe('https://apply.example');
      expect(link!.getAttribute('target')).toBe('_blank');
    });

    // White text on the old emerald-600→500 gradient was 3.77:1 at the dark
    // stop and 2.54:1 at the light one; axe only reports a gradient as
    // "incomplete", so no scan caught it. Solid emerald-700 is 5.48:1.
    it('Apply Now is solid emerald-700 with an emerald-800 hover, not a gradient', () => {
      const match = makeMatch({}, undefined);
      match.opportunity.application = { ...match.opportunity.application, application_url: 'https://apply.example' };
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      const link = screen.getByRole('link', { name: 'card.applyNow' });
      expect(link).toHaveClass('text-white', 'bg-emerald-700', 'hover:bg-emerald-800');
      expect(link.className).not.toContain('gradient');
    });

    // The light stop of the old indigo-600→500 gradient was 4.47:1 under white.
    it('the primary Draft Email is solid indigo-600 with an indigo-700 hover and keeps its disabled dimming', () => {
      const match = makeMatch({ source_type: 'faculty_research', faculty_title: 'Professor' });
      render(<MatchCard match={match} onDraftEmail={() => {}} draftEmailReady />);
      const button = screen.getByRole('button', { name: 'card.draftEmail' });
      expect(button).toHaveClass('text-white', 'bg-indigo-600', 'hover:bg-indigo-700', 'disabled:opacity-50');
      expect(button.className).not.toContain('gradient');
    });

    it('falls back to View Details (opp.url) when no application_url', () => {
      const match = makeMatch({ url: 'https://opp.example' });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      // R70-F: link CTA → card.viewDetails key; expand toggle → card.showDetails key.
      const link = screen.getByText('card.viewDetails').closest('a');
      expect(link).not.toBeNull();
      expect(link!.getAttribute('href')).toBe('https://opp.example');
    });

    it('faculty record shows "Draft Email" + "Faculty Page", never "Apply Now"', () => {
      // application_url on a faculty record is the prof's directory page, not
      // an apply form — surfacing it as "Apply Now" dead-ends, so we don't.
      const match = makeMatch({
        source_type: 'faculty_research',
        url: 'https://faculty.example/real-profile',
        faculty_page: { kind: 'profile', url: 'https://faculty.example/real-profile' },
        faculty_title: 'Professor',
        application: {
          application_effort: 'medium',
          requires_resume: 'no',
          contact_method: 'email',
          application_url: 'https://fake.example/apply',
        },
      });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      expect(screen.queryByText('card.applyNow')).toBeNull();
      expect(screen.getByText('card.facultyContactUnconfirmed')).toBeInTheDocument();
      expect(screen.queryByText('badges.paid')).toBeNull();
      expect(screen.queryByText('card.emailProfessor')).toBeNull();
      expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
      const facultyLink = screen.getByText('card.viewFacultyPage').closest('a');
      expect(facultyLink!.getAttribute('href')).toBe('https://faculty.example/real-profile');
      expect(screen.queryByRole('link', { name: 'card.applyNow' })).toBeNull();
    });

    it('opens the person’s own page as "Faculty page" and names a roster as the department directory', () => {
      const roster = 'https://chem.example.edu/people/faculty/';
      const person = 'https://chem.example.edu/people/ada-example';
      const listing = { source: 'example_faculty', source_type: 'faculty_research', source_url: roster };
      const own = { ...listing, url: person, faculty_page: { kind: 'profile' as const, url: person } };
      const { rerender } = render(<MatchCard match={makeMatch(own)} onDraftEmail={() => {}} />);
      expect(screen.getByRole('link', { name: 'card.viewFacultyPage' })).toHaveAttribute('href', person);
      expect(screen.queryByRole('link', { name: 'card.viewDepartmentDirectory' })).toBeNull();

      const listed = { ...listing, url: roster, faculty_page: { kind: 'directory' as const, url: roster } };
      rerender(<MatchCard match={makeMatch(listed)} onDraftEmail={() => {}} />);
      expect(screen.getByRole('link', { name: 'card.viewDepartmentDirectory' })).toHaveAttribute('href', roster);
      expect(screen.queryByRole('link', { name: 'card.viewFacultyPage' })).toBeNull();

      // No answer from the server (an API from before the field): the card's link as before.
      const unanswered = { source: 'example_faculty', source_type: 'faculty_research', url: person };
      rerender(<MatchCard match={makeMatch(unanswered)} onDraftEmail={() => {}} />);
      expect(screen.getByRole('link', { name: 'card.viewFacultyPage' })).toHaveAttribute('href', person);
      expect(screen.queryByRole('link', { name: 'card.viewDepartmentDirectory' })).toBeNull();
    });

    // Owner's decision M04: with no usable contact on record, the page to read
    // leads and drafting follows. The link is named for what the server says it is.
    describe('a professor with and without a usable contact', () => {
      const roster = 'https://chem.example.edu/people/faculty/';
      const person = 'https://chem.example.edu/people/ada-example';
      const base = { source: 'example_faculty', source_type: 'faculty_research', source_url: roster };
      const own = { ...base, url: person, faculty_page: { kind: 'profile' as const, url: person } };
      const listed = { ...base, url: roster, faculty_page: { kind: 'directory' as const, url: roster } };
      const actions = (extra: Partial<Opportunity>) => {
        render(<MatchCard match={makeMatch(extra)} onDraftEmail={() => {}} draftEmailReady />);
        const draft = screen.getByRole('button', { name: 'card.draftEmail' });
        return { draft, row: Array.from(draft.parentElement!.children) };
      };

      it.each([
        ['unavailable', own, 'card.viewFacultyPage', person],
        [undefined, own, 'card.viewFacultyPage', person],
        ['unavailable', listed, 'card.viewDepartmentDirectory', roster],
        [undefined, listed, 'card.viewDepartmentDirectory', roster],
      ] as const)('leads with the page to read when the contact is %s', (status, links, label, href) => {
        const { draft, row } = actions({ ...links, contact_email_status: status });
        const link = screen.getByRole('link', { name: label });
        expect(link).toHaveAttribute('href', href);
        expect(link).toHaveClass('text-white', 'bg-indigo-600');
        expect(row[0]).toBe(link);
        expect(row[1]).toBe(draft);
        expect(draft).not.toHaveClass('bg-indigo-600');
        expect(draft).toBeEnabled();
        // One link, under the name of what it is.
        expect(screen.queryAllByRole('link', { name: /card\.view(FacultyPage|DepartmentDirectory)/ })).toHaveLength(1);
      });

      it.each([
        ['sign_in_required', own, 'card.viewFacultyPage'],
        ['revealed', own, 'card.viewFacultyPage'],
        ['sign_in_required', listed, 'card.viewDepartmentDirectory'],
        ['revealed', listed, 'card.viewDepartmentDirectory'],
      ] as const)('keeps Draft email first and primary when the contact is %s', (status, links, label) => {
        const { draft, row } = actions({ ...links, contact_email_status: status });
        const link = screen.getByRole('link', { name: label });
        expect(row[0]).toBe(draft);
        expect(draft).toHaveClass('text-white', 'bg-indigo-600');
        expect(link).not.toHaveClass('bg-indigo-600');
        expect(row.indexOf(link)).toBeGreaterThan(row.indexOf(draft));
      });

      it('keeps Draft email primary when the server has not classified the link', () => {
        // An older API or a cached match page: the old guess can call a roster the faculty page.
        const { draft, row } = actions({ ...base, url: roster, contact_email_status: 'unavailable' });
        expect(row[0]).toBe(draft);
        expect(draft).toHaveClass('text-white', 'bg-indigo-600');
        for (const link of screen.queryAllByRole('link', { name: /card\.view(FacultyPage|DepartmentDirectory)/ })) {
          expect(link).not.toHaveClass('bg-indigo-600');
        }
      });

      it.each(['unavailable', undefined] as const)('keeps Draft email primary when the row has no link at all (%s)', (status) => {
        const { draft, row } = actions({ source: 'example_faculty', source_type: 'faculty_research', contact_email_status: status });
        expect(row[0]).toBe(draft);
        expect(draft).toHaveClass('text-white', 'bg-indigo-600');
        expect(screen.queryByRole('link', { name: /card\.view(FacultyPage|DepartmentDirectory)/ })).toBeNull();
      });
    });

    it('faculty "Draft Email" button triggers onDraftEmail', () => {
      const handler = vi.fn();
      const match = makeMatch({
        id: 'fac-1',
        source_type: 'faculty_research',
        faculty_title: 'Professor',
        application: {
          application_effort: 'low',
          requires_resume: 'no',
          contact_method: 'email',
          application_url: 'https://faculty.example/prof',
        },
      });
      render(<MatchCard match={match} onDraftEmail={handler} draftEmailReady />);
      fireEvent.click(screen.getByText('card.draftEmail'));
      expect(handler).toHaveBeenCalledWith('fac-1');
    });

    it('shows an explicit undergraduate stop and removes the outreach draft action', () => {
      const handler = vi.fn();
      const match = makeMatch({
        source_type: 'faculty_research',
        faculty_availability_status: 'not_accepting_undergraduates',
        url: 'https://faculty.example/source',
        faculty_page: { kind: 'profile', url: 'https://faculty.example/source' },
      });
      render(<MatchCard match={match} onDraftEmail={handler} />);

      expect(screen.getByText('card.facultyNotAcceptingUndergraduates')).toBeInTheDocument();
      expect(screen.queryByText('card.facultyContactUnconfirmed')).toBeNull();
      expect(screen.queryByText('card.draftEmail')).toBeNull();
      expect(handler).not.toHaveBeenCalled();
      expect(screen.getByText('card.viewFacultyPage')).toBeInTheDocument();
    });

    it('shows research inactivity precisely without inferring that outreach is forbidden', () => {
      const handler = vi.fn();
      const match = makeMatch({
        source_type: 'faculty_research',
        faculty_availability_status: 'research_inactive',
      });
      render(<MatchCard match={match} onDraftEmail={handler} draftEmailReady />);

      expect(screen.getByText('card.facultyResearchInactive')).toBeInTheDocument();
      fireEvent.click(screen.getByText('card.draftEmail'));
      expect(handler).toHaveBeenCalledWith('opp-1');
    });

    it('faculty record with a non-professor rank gets "Draft Email", not "Email Professor"', () => {
      // faculty_title is the scraped rank — "Senior Lecturer" must not be
      // framed as a professor on the CTA.
      const match = makeMatch({
        source_type: 'faculty_research',
        faculty_title: 'Senior Lecturer',
      });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      expect(screen.queryByText('card.emailProfessor')).toBeNull();
      expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
    });

    it('faculty record with a professor-like rank still gets "Draft Email"', () => {
      const match = makeMatch({
        source_type: 'faculty_research',
        faculty_title: 'Assistant Professor',
      });
      render(<MatchCard match={match} onDraftEmail={() => {}} />);
      expect(screen.queryByText('card.emailProfessor')).toBeNull();
      expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
    });

    it('fails closed for a poisoned faculty profile with no verified email or opening facts', () => {
      const today = new Date().toISOString().slice(0, 10);
      const match = makeMatch({
        source_type: 'faculty_research',
        faculty_title: 'Professor',
        deadline: '2099-12-31',
        posted_date: today,
        paid: 'yes',
        eligibility: {
          ...makeOpp().eligibility,
          international_friendly: 'yes',
          citizenship_required: false,
          skills_required: ['FAKE_REQUIRED_SKILL'],
        },
        application: {
          application_effort: 'unknown',
          requires_resume: 'unknown',
          contact_method: '',
        },
      });
      render(<MatchCard match={match} isNew onDraftEmail={() => {}} />);

      expect(screen.queryByText('card.emailProfessor')).toBeNull();
      expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
      expect(screen.queryByText('results.newMatchBadge')).toBeNull();
      expect(screen.queryByText('badges.new')).toBeNull();
      expect(screen.queryByText('2099-12-31')).toBeNull();
      expect(screen.queryByText('badges.intlOk')).toBeNull();
      // No eligibility badge at all now, not even the degraded "verify" one.
      // Who may apply is a term of an application, and a directory row is not
      // one — "verify your international eligibility" on a faculty contact
      // still implies there is something to be eligible for.
      expect(screen.queryByText('badges.intlVerify')).toBeNull();
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.queryByText('FAKE_REQUIRED_SKILL')).toBeNull();
    });
  });

  describe('interaction tracker (R69-C menu)', () => {
    it('renders no status UI when onTrackInteraction is not provided', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} />);
      // No trigger pill, no menu items.
      expect(screen.queryByText('results.statusMenu.trigger')).toBeNull();
      expect(screen.queryByText('detail.tracker.statusLabels.applied')).toBeNull();
    });

    it('renders the status menu trigger (collapsed by default) when onTrackInteraction is provided', () => {
      render(
        <MatchCard match={makeMatch()} onDraftEmail={() => {}} onTrackInteraction={() => {}} />,
      );
      expect(screen.getByText('results.statusMenu.trigger')).toBeInTheDocument();
      // Menu items are not rendered until the trigger is opened.
      expect(screen.queryByText('detail.tracker.statusLabels.applied')).toBeNull();
      expect(screen.queryByText('detail.tracker.statusLabels.dismissed')).toBeNull();
    });

    it('clicking the trigger reveals all 5 status options as menuitems', () => {
      render(
        <MatchCard match={makeMatch()} onDraftEmail={() => {}} onTrackInteraction={() => {}} />,
      );
      fireEvent.click(screen.getByText('results.statusMenu.trigger'));
      expect(screen.getByText('detail.tracker.statusLabels.applied')).toBeInTheDocument();
      expect(screen.getByText('detail.tracker.statusLabels.replied')).toBeInTheDocument();
      expect(screen.getByText('detail.tracker.statusLabels.interviewing')).toBeInTheDocument();
      expect(screen.getByText('detail.tracker.statusLabels.rejected')).toBeInTheDocument();
      expect(screen.getByText('detail.tracker.statusLabels.dismissed')).toBeInTheDocument();
    });

    it('trigger label reflects the current status when set, instead of the neutral "Mark status" copy', () => {
      render(
        <MatchCard
          match={makeMatch()}
          onDraftEmail={() => {}}
          onTrackInteraction={() => {}}
          interaction="applied"
        />,
      );
      // The trigger shows the active status label; the neutral
      // "Mark status" string is not present anywhere when interaction is set.
      expect(screen.queryByText('results.statusMenu.trigger')).toBeNull();
      expect(screen.getByText('detail.tracker.statusLabels.applied')).toBeInTheDocument();
    });

    it('calls onTrackInteraction with (oppId, type) when a menuitem is selected', () => {
      const handler = vi.fn();
      render(
        <MatchCard
          match={makeMatch({ id: 'opp-track' })}
          onDraftEmail={() => {}}
          onTrackInteraction={handler}
        />,
      );
      // Open the menu first; menuitems only render while open.
      fireEvent.click(screen.getByText('results.statusMenu.trigger'));
      fireEvent.click(screen.getByText('detail.tracker.statusLabels.interviewing'));
      expect(handler).toHaveBeenCalledWith('opp-track', 'interviewing');
    });
  });

  // PR #187 Phase 1: host+audience chip. Home-campus records (the majority)
  // must stay chipless; only open / unknown / foreign-campus records get one.
  describe('discovery-scope chip', () => {
    const SCOPE_KEYS = /^card\.scope\./;

    function makeProfile(homeSchool?: string): ProfileData {
      return {
        institution: 'UIUC',
        home_school: homeSchool,
        college: 'Grainger College of Engineering',
        major: 'Computer Science',
        grade: 'Freshman',
        is_international: false,
        research_interests: 'ml',
        skills: [],
      };
    }

    it('renders NO chip for a home-campus record', () => {
      render(
        <MatchCard
          match={makeMatch({ school: 'uiuc', audience: 'campus' })}
          profile={makeProfile('uiuc')}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.queryByText(SCOPE_KEYS)).toBeNull();
    });

    it('renders NO chip when the record has no scope metadata (pre-#189 cache)', () => {
      render(<MatchCard match={makeMatch()} onDraftEmail={() => {}} />);
      expect(screen.queryByText(SCOPE_KEYS)).toBeNull();
    });

    it('renders the hostless open chip for a national open record', () => {
      render(
        <MatchCard
          match={makeMatch({ school: null, audience: 'open' })}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText('card.scope.open')).toBeInTheDocument();
    });

    it('renders host · open for a foreign open record', () => {
      render(
        <MatchCard
          match={makeMatch({ school: 'ucb', audience: 'open' })}
          profile={makeProfile('uiuc')}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText('card.scope.openWithHost:UC Berkeley')).toBeInTheDocument();
    });

    it('renders host · unconfirmed for an unknown-audience record', () => {
      render(
        <MatchCard
          match={makeMatch({ school: 'ucb', audience: 'unknown' })}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText('card.scope.unknownWithHost:UC Berkeley')).toBeInTheDocument();
    });

    it('renders students-only for a foreign campus-only record after a school switch', () => {
      render(
        <MatchCard
          match={makeMatch({ school: 'uiuc', audience: 'campus' })}
          profile={makeProfile('ucb')}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.getByText('card.scope.campusOnly:UIUC')).toBeInTheDocument();
    });

    it('defaults the home school to uiuc when the profile predates the switcher', () => {
      render(
        <MatchCard
          match={makeMatch({ school: 'uiuc', audience: 'campus' })}
          profile={makeProfile(undefined)}
          onDraftEmail={() => {}}
        />,
      );
      expect(screen.queryByText(SCOPE_KEYS)).toBeNull();
    });
  });
});

describe('MatchCard target-truth postures', () => {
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
    // The live side of the canonical table. Both of these claim `actionable`
    // and pass every "obviously contradictory" check, which is exactly why
    // they used to unlock the full CTA set: Apply, Draft Email, Tailor.
    ['unknown (open but not accepting-stated)', {
      ...ACTIONABLE_TRUTH, listing_state: 'open', accepting_state: 'unknown',
    }],
    ['unknown (unstamped yet claiming to accept)', {
      ...ACTIONABLE_TRUTH, listing_state: 'unknown', accepting_state: 'accepting',
    }],
  ];

  function renderWith(truth: unknown, onDraftEmail = () => {}) {
    const overrides: Record<string, unknown> = {
      source_type: 'campus_program',
      url: 'https://example.edu/source',
      application: {
        application_effort: 'low',
        requires_resume: 'yes',
        contact_method: 'email',
        application_url: 'https://example.edu/apply',
      },
    };
    if (truth === undefined) overrides.target_truth = undefined;
    else overrides.target_truth = truth;
    const opp = makeOpp(overrides as never);
    if (truth === undefined) delete (opp as unknown as Record<string, unknown>).target_truth;
    return render(
      <MatchCard
        match={{ ...makeMatch(), opportunity: opp }}
        profile={PROFILE}
        onDraftEmail={onDraftEmail}
        ownerReady
      />,
    );
  }

  it.each(POSTURES)('offers no action controls for a %s target', (_label, truth) => {
    renderWith(truth);
    // Absent from the accessibility tree, not merely styled away: a disabled
    // or visually-hidden control is still announced and still focusable.
    for (const label of ['card.applyNow', 'card.draftEmail', 'card.tailorResume']) {
      expect(screen.queryByText(label)).toBeNull();
      expect(screen.queryByRole('button', { name: label })).toBeNull();
      expect(screen.queryByRole('link', { name: label })).toBeNull();
    }
  });

  it.each(POSTURES)('never links the apply URL for a %s target', (_label, truth) => {
    const { container } = renderWith(truth);
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(hrefs.some((href) => href?.includes('/apply'))).toBe(false);
  });

  it.each(POSTURES)('still lets the user read the source of a %s target', (_label, truth) => {
    const { container } = renderWith(truth);
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(hrefs).toContain('https://example.edu/source');
  });

  describe('being actionable is not the same as being a confirmed listing', () => {
    // Every offer term populated and poisonous. The record is live — the
    // server vouches for it — but we have never confirmed it IS a listing, so
    // there is no application whose terms these could be.
    const OFFER_POISON = {
      paid: 'yes',
      compensation_details: 'POISON $32/hr',
      duration: 'POISON 12 weeks',
      opportunity_type: 'Poisontype',
      deadline: '2099-12-31',
      deadline_is_estimate: false,
      posted_date: '2099-01-01',
      eligibility: {
        international_friendly: 'yes',
        preferred_year: [], majors: [],
        skills_required: ['POISON_REQUIRED_SKILL'],
        citizenship_required: null,
      },
      application: {
        application_effort: 'low',
        requires_resume: 'yes',
        requires_recommendation: 'yes',
        contact_method: 'email',
      },
      url: 'https://example.edu/source',
    };

    function renderKind(sourceType: string | undefined) {
      const overrides: Record<string, unknown> = {
        ...OFFER_POISON,
        source_type: sourceType,
        target_truth: { ...ACTIONABLE_TRUTH },
      };
      const opp = makeOpp(overrides as never);
      if (sourceType === undefined) {
        delete (opp as unknown as Record<string, unknown>).source_type;
      }
      return render(
        <MatchCard
          match={{ ...makeMatch(), opportunity: opp }}
          profile={PROFILE}
          onDraftEmail={() => {}}
          ownerReady
        />,
      );
    }

    const OFFER_TEXT = [
      'POISON $32/hr', 'POISON 12 weeks', 'Poisontype', '2099-12-31',
      'badges.dueInDays', 'badges.new', 'results.newMatchBadge',
      'badges.intlOk', 'badges.paid',
    ];

    it('shows no offer terms for a live record of unreviewed kind', () => {
      renderKind(undefined);

      for (const text of OFFER_TEXT) {
        expect(screen.queryByText(text)).toBeNull();
      }
      // It says what it does not know, instead of borrowing the record's own
      // unreviewed type claim.
      expect(screen.getByText('card.recordTypeUnconfirmed')).toBeInTheDocument();
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.queryByText('POISON_REQUIRED_SKILL')).toBeNull();
    });

    it('shows no listing terms for a live faculty profile', () => {
      renderKind('faculty_research');

      for (const text of OFFER_TEXT) {
        expect(screen.queryByText(text)).toBeNull();
      }
      expect(screen.getByText('card.facultyContactUnconfirmed')).toBeInTheDocument();
      expect(screen.queryByText('card.recordTypeUnconfirmed')).toBeNull();
    });

    it('keeps every listing term for a confirmed listing', () => {
      // The control. Without it, hiding everything unconditionally would pass
      // both tests above.
      renderKind('campus_program');

      expect(screen.getByText('Poisontype')).toBeInTheDocument();
      expect(screen.getByText('POISON $32/hr')).toBeInTheDocument();
      expect(screen.getByText('POISON 12 weeks')).toBeInTheDocument();
      expect(screen.getByText('badges.intlOk')).toBeInTheDocument();
      expect(screen.queryByText('card.recordTypeUnconfirmed')).toBeNull();
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.getByText('POISON_REQUIRED_SKILL')).toBeInTheDocument();
    });
  });

  describe('a listing whose kind is known but which is no longer current', () => {
    // Every offer term populated and poisonous. Unlike the unreviewed-kind
    // block above, there is no doubt about what this record IS: it is a
    // campus_program, a listing, and the poison below is a faithful copy of
    // what a listing carries. The only thing that changed is that the server
    // stopped calling it actionable — which is the whole of the claim these
    // terms make.
    const OFFER_POISON = {
      source_type: 'campus_program',
      school: 'ucb',
      audience: 'open',
      paid: 'yes',
      compensation_details: 'POISON $32/hr',
      duration: 'POISON 12 weeks',
      opportunity_type: 'Poisontype',
      deadline: '2099-12-31',
      deadline_is_estimate: false,
      // Yesterday, not a date in 2099. A future posted_date does satisfy
      // isNewPosting today — `Date.now() - future` is negative, which is
      // trivially under the fourteen-day window — but only by accident of
      // sign, and nothing pinned it. Any future hardening against posted
      // dates in the future would flip it to false and quietly retire the
      // "New" half of these assertions without failing anything.
      posted_date: new Date(Date.now() - 86400000).toISOString().slice(0, 10),
      description_clean: 'POISON apply by Friday, stipend paid monthly',
      eligibility: {
        international_friendly: 'yes',
        preferred_year: [], majors: [],
        skills_required: ['POISON_REQUIRED_SKILL'],
        citizenship_required: null,
      },
      application: {
        application_effort: 'low',
        requires_resume: 'yes',
        requires_recommendation: 'yes',
        contact_method: 'email',
        application_url: 'https://example.edu/apply',
      },
      url: 'https://example.edu/source',
    };

    // The full set, named one by one rather than sampled: "New" and the
    // posted-date "new" badge, the type, who may apply, whether it pays, the
    // date and both of its urgency phrasings, the money, the duration, both
    // application requirements, the audience chip, and the description the
    // card has never republished (pinned so it stays that way).
    const OFFER_TEXT = [
      'Poisontype', 'POISON $32/hr', 'POISON 12 weeks',
      '2099-12-31', 'badges.dueInDays', 'badges.deadlinePassed',
      'badges.estimated',
      'badges.new', 'results.newMatchBadge',
      'badges.intlOk', 'badges.paid',
      'card.resumeRequired', 'card.recLetterNeeded',
      'card.scope.openWithHost:UC Berkeley',
      'POISON apply by Friday, stipend paid monthly',
    ];

    // Every non-actionable shape a KNOWN listing can arrive in, paired with
    // the one sentence it is allowed to say. Four rows, four sentences: a
    // closed posting, a reference record, a deactivated row and a truth we
    // could not read are four different facts about a student's options.
    const DEAD: Array<[string, unknown, string]> = [
      ['closed', {
        listing_state: 'closed', reference_only: false, actionable: false,
        accepting_state: 'not_accepting', reason_code: 'listing_closed',
        verified_at: null, expires_at: null,
      }, 'compare.status.closed'],
      ['reference-only', {
        listing_state: 'unknown', reference_only: true, actionable: false,
        accepting_state: 'unknown', reason_code: 'reference_only',
        verified_at: null, expires_at: null,
      }, 'compare.status.reference'],
      ['inactive', {
        listing_state: 'unknown', reference_only: false, actionable: false,
        accepting_state: 'unknown', reason_code: 'inactive',
        verified_at: null, expires_at: null,
      }, 'compare.status.inactive'],
      // Not a reason the backend emits — a truth this build cannot parse.
      // "we could not confirm this" is not "the source says it ended".
      ['unreadable truth', { listing_state: 'open' }, 'compare.status.unverified'],
    ];

    function renderDead(truth: unknown) {
      return render(
        <MatchCard
          match={{
            ...makeMatch(),
            opportunity: makeOpp({ ...OFFER_POISON, target_truth: truth } as never),
          }}
          profile={PROFILE}
          onDraftEmail={() => {}}
          onTrackInteraction={() => {}}
          isNew
          ownerReady
        />,
      );
    }

    it.each(DEAD)('shows no offer term for a %s listing', (_label, truth) => {
      renderDead(truth);
      for (const text of OFFER_TEXT) {
        expect(screen.queryByText(text)).toBeNull();
      }
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.queryByText('POISON_REQUIRED_SKILL')).toBeNull();
    });

    it.each(DEAD)('offers no action on a %s listing', (_label, truth) => {
      renderDead(truth);
      for (const label of ['card.applyNow', 'card.draftEmail', 'card.tailorResume']) {
        expect(screen.queryByText(label)).toBeNull();
        expect(screen.queryByRole('button', { name: label })).toBeNull();
        expect(screen.queryByRole('link', { name: label })).toBeNull();
      }
    });

    it.each(DEAD)('says exactly why for a %s listing', (_label, truth, key) => {
      renderDead(truth);
      expect(screen.getByText(key)).toBeInTheDocument();
      // Only its own sentence. Before this the card said nothing at all here,
      // and the temptation is to reach for "closed" for all four.
      const others = DEAD.map(([, , k]) => k).filter((k) => k !== key);
      for (const other of others) {
        expect(screen.queryByText(other)).toBeNull();
      }
    });

    it.each(DEAD)('keeps identity, score and the source link for a %s listing', (_label, truth) => {
      const { container } = renderDead(truth);
      expect(screen.getByText('Test Opportunity')).toBeInTheDocument();
      expect(screen.getByText('UIUC CS')).toBeInTheDocument();
      // The match score is a statement about fit, not about availability.
      expect(screen.getByText('results.tabs.highPriority')).toBeInTheDocument();
      // The user's own tracking survives — it is their record of their own
      // process, and it outlives the target.
      expect(screen.getByText('results.statusMenu.trigger')).toBeInTheDocument();
      const hrefs = Array.from(container.querySelectorAll('a'))
        .map((a) => a.getAttribute('href'));
      expect(hrefs).toContain('https://example.edu/source');
      expect(hrefs.some((href) => href?.includes('/apply'))).toBe(false);
    });

    it('keeps every one of those terms while the same listing IS current', () => {
      // The control. Hiding all of it unconditionally would pass all four
      // cases above, and would also be a product that shows nothing.
      render(
        <MatchCard
          match={{
            ...makeMatch(),
            opportunity: makeOpp({
              ...OFFER_POISON, target_truth: { ...ACTIONABLE_TRUTH },
            } as never),
          }}
          profile={PROFILE}
          onDraftEmail={() => {}}
          onTrackInteraction={() => {}}
          isNew
          ownerReady
        />,
      );
      expect(screen.getByText('Poisontype')).toBeInTheDocument();
      expect(screen.getByText('POISON $32/hr')).toBeInTheDocument();
      expect(screen.getByText('POISON 12 weeks')).toBeInTheDocument();
      expect(screen.getByText('badges.intlOk')).toBeInTheDocument();
      expect(screen.getByText('results.newMatchBadge')).toBeInTheDocument();
      // The OTHER "new": `results.newMatchBadge` comes from the isNew prop,
      // this one from posted_date. They sit behind two separate gates in the
      // card, so pinning one proves nothing about the other.
      expect(screen.getByText('badges.new')).toBeInTheDocument();
      expect(screen.getByText('card.resumeRequired')).toBeInTheDocument();
      expect(screen.getByText('card.recLetterNeeded')).toBeInTheDocument();
      expect(screen.getByText('card.scope.openWithHost:UC Berkeley')).toBeInTheDocument();
      expect(screen.getByText('card.applyNow')).toBeInTheDocument();
      // And no reason badge, because there is nothing to explain.
      for (const [, , key] of DEAD) {
        expect(screen.queryByText(key)).toBeNull();
      }
      fireEvent.click(screen.getByText('card.showDetails'));
      expect(screen.getByText('POISON_REQUIRED_SKILL')).toBeInTheDocument();
    });

    // The urgency band is a coloured stripe, not text, so none of the
    // queryByText assertions above can see it. It is also the loudest claim on
    // the card: a red rail reads as "act now" from across a page of results.
    const BANDS: Array<[string, string, string]> = [
      ['urgent', new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10), 'before:bg-red-400'],
      ['soon', new Date(Date.now() + 20 * 86400000).toISOString().slice(0, 10), 'before:bg-amber-400'],
      ['passed', '2000-01-01', 'before:bg-gray-300'],
    ];

    function renderBand(deadline: string, truth: unknown) {
      const { container } = render(
        <MatchCard
          match={{
            ...makeMatch(),
            opportunity: makeOpp({
              ...OFFER_POISON, deadline, target_truth: truth,
            } as never),
          }}
          profile={PROFILE}
          onDraftEmail={() => {}}
          ownerReady
        />,
      );
      return container.querySelector('div.relative')!;
    }

    it.each(BANDS)('draws the %s urgency band while the listing is current', (_label, deadline, cls) => {
      expect(renderBand(deadline, { ...ACTIONABLE_TRUTH }).className).toContain(cls);
    });

    it.each(BANDS)('drops the %s urgency band once the listing is closed', (_label, deadline, cls) => {
      const card = renderBand(deadline, DEAD[0][1]);
      expect(card.className).not.toContain(cls);
      // And not some other band instead — no band at all.
      for (const [, , other] of BANDS) {
        expect(card.className).not.toContain(other);
      }
    });
  });

  it('keeps every control for an actionable target', () => {
    renderWith({
      listing_state: 'open',
      reference_only: false,
      actionable: true,
      accepting_state: 'accepting',
      reason_code: null,
      verified_at: null,
      expires_at: null,
    });
    expect(screen.getByText('card.applyNow')).toBeInTheDocument();
    expect(screen.getByText('card.draftEmail')).toBeInTheDocument();
    expect(screen.getByText('card.tailorResume')).toBeInTheDocument();
  });
});

describe('the type and source badges say what they are', () => {
  // A tester walking production read, on every card in both languages:
  // "High Priority | summer_program | US Only | Paid | ucb_external_research".
  // The detail page rendered the same record as "Summer Program", and the
  // source dropdown rendered the same slug as "UC Berkeley Research (External
  // / REU)" — the labels existed; the card was the surface that skipped them.
  it('renders the form\'s own label for the type and the filter\'s label for the source', () => {
    render(<MatchCard match={makeMatch({ opportunity_type: 'summer_program', source: 'uiuc_sro' })} onDraftEmail={() => {}} />);
    expect(screen.getByText('home.form.seekingSummer')).toBeInTheDocument();
    expect(screen.getByText('results.filters.sourceUiucSro')).toBeInTheDocument();
    expect(screen.queryByText('summer_program')).toBeNull();
    expect(screen.queryByText('uiuc_sro')).toBeNull();
  });

  it('humanizes a type or source the dictionary does not know instead of showing the slug', () => {
    render(<MatchCard match={makeMatch({ opportunity_type: 'field_study', source: 'new_school_labs' })} onDraftEmail={() => {}} />);
    expect(screen.getByText('Field Study')).toBeInTheDocument();
    expect(screen.getByText('New School Labs')).toBeInTheDocument();
  });
});

describe('the skills heading says whether the program asked for them', () => {
  it('reads "skills mentioned" for a tagger-written list and "required skills" for a stated one', () => {
    render(<MatchCard match={makeMatch({ skills_attribution: 'inferred' })} onDraftEmail={() => {}} />);
    fireEvent.click(screen.getByText('card.showDetails'));
    expect(screen.getByText('favorites.skillsMentioned')).toBeInTheDocument();
    expect(screen.queryByText('favorites.requiredSkills')).toBeNull();
  });
});

describe('compensation prose from our listing says so', () => {
  it('marks a program spec\'s compensation the page does not state, and leaves stated prose plain', () => {
    const { unmount } = render(<MatchCard
      match={makeMatch({ compensation_details: '$500 stipend', compensation_attribution: 'inferred' })}
      onDraftEmail={() => {}} />);
    expect(screen.getByText('card.compensationInferred')).toBeInTheDocument();
    expect(screen.queryByText('$500 stipend')).toBeNull();
    unmount();
    render(<MatchCard match={makeMatch({ compensation_details: '$500 stipend' })} onDraftEmail={() => {}} />);
    expect(screen.getByText('$500 stipend')).toBeInTheDocument();
  });
});

/**
 * TailorModal (R71 PR-2) — frontend tests.
 *
 * Mirrors ColdEmailModal.test.tsx: stable t-mock so the modal's
 * effects don't loop, single mocked `tailorResume` whose resolved
 * value drives the rendered output.
 *
 * Assertions intentionally check t-key strings (e.g. 'tailor.generate')
 * rather than English copy — `useT` in the test env returns keys
 * verbatim, so this keeps i18n changes from breaking the regex
 * matchers (R70-F lesson).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';

vi.mock('@/i18n/client', () => {
  const stableT = (key: string, vars?: Record<string, string | number>) => {
    if (!vars) return key;
    const parts = Object.entries(vars).map(([, v]) => String(v));
    return parts.length > 0 ? `${key}:${parts.join('|')}` : key;
  };
  const stableSetLocale = () => {};
  return {
    useT: () => ({ t: stableT, locale: 'en' as const, setLocale: stableSetLocale }),
  };
});

const mockTailorResume = vi.fn();
const mockGetTailorStatus = vi.fn();
const mockExtractResumeBullets = vi.fn();
const mockGetAiUsage = vi.fn();
vi.mock('@/lib/api', () => ({
  tailorResume: async (...args: unknown[]) => {
    const result = await mockTailorResume(...args);
    // Normal old fixtures get the actual wire receipt. Explicit malformed
    // target/version fields stay malformed so isolation tests remain meaningful.
    // A fixture bullet written before w14 stands for a reviewed rewrite, or, echoing
    // 'original', for a line kept as written: the modal shows only status "rewritten"
    // (TailorModal.unreviewed.test.tsx covers a bullet without one).
    const statused = result && typeof result === 'object' && Array.isArray((result as { tailored_bullets?: unknown }).tailored_bullets)
      ? { ...result, tailored_bullets: (result as { tailored_bullets: Record<string, unknown>[] }).tailored_bullets.map((b) => b && typeof b === 'object' && b.status === undefined
        ? { ...b, status: b.source_evidence === 'original' ? 'kept' : 'rewritten' } : b) }
      : result;
    return statused && typeof statused === 'object'
      ? { opportunity_id: args[1], target_version: (args[3] as { expectedTargetVersion?: string } | undefined)?.expectedTargetVersion, pipeline_version: 'w14.1', generated_at: '2026-09-25T12:00:00+00:00', ...statused }
      : statused;
  },
  getAiUsage: async () => mockGetAiUsage(),
  getTailorStatus: (...args: unknown[]) => mockGetTailorStatus(...args),
  extractResumeBullets: async (...args: unknown[]) => {
    const result = await mockExtractResumeBullets(...args);
    return result && typeof result === 'object'
      ? { pipeline_version: 'w14.1', generated_at: '2026-09-25T12:00:00+00:00', ...result }
      : result;
  },
}));

vi.mock('@/lib/supabase', async (load) => ({ ...await load<typeof import('@/lib/supabase')>(), onAuthChange: () => () => {} }));
import TailorModal from './TailorModal';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { createBinding, createDraft, encodeDraft } from '@/lib/tailor-draft';
import { advanceOwnerEpoch, readUserScopedEntry, syncLocalIdentityOwner } from '@/lib/identity-owner';
import type { Opportunity, ProfileData, TailorResponse } from '@/lib/types';

// R71-G word-diff splits bullet text into per-word <span>/<ins>/<del>
// nodes, so getByText(/whole sentence/) no longer matches — testing-library
// only reads an element's *direct* text nodes. Match on assembled
// textContent instead; the diff preserves the full string there.
const fullText = (s: string) => (_content: string, el: Element | null): boolean =>
  el?.textContent === s;

function makeProfile(overrides: Partial<ProfileData> = {}): ProfileData {
  return {
    institution: 'UIUC',
    college: 'Grainger',
    major: 'CS',
    grade: 'Sophomore',
    is_international: false,
    research_interests: 'machine learning',
    skills: [{ name: 'Python', level: 'experienced' }],
    coursework: ['CS 225'],
    resume_text: '',
    ...overrides,
  };
}

function publicTarget(id = 'opp-123'): Opportunity {
  return { id, title: 'Some research opportunity', organization: 'UIUC', source_type: 'manual', record_kind: 'listing',
    writing_target_version: `wt1:${'a'.repeat(64)}`, opportunity_type: 'research', paid: 'unknown', location: 'Urbana', on_campus: true,
    description_clean: 'Student research', keywords: ['research'],
    eligibility: { preferred_year: [], majors: [], skills_required: [], international_friendly: 'unknown', citizenship_required: null },
    application: { application_effort: 'unknown', requires_resume: 'yes', contact_method: 'email' },
    metadata: { is_active: true, confidence_score: 1 },
    target_truth: { listing_state: 'open', accepting_state: 'accepting', actionable: true, reference_only: false,
      reason_code: null, verified_at: null, expires_at: null } };
}

const OWNER = 'owner-1';
const OWNER2 = 'owner-2';

const baseProps = {
  isOpen: true,
  onClose: vi.fn(),
  opportunityId: 'opp-123',
  opportunityTitle: 'Some research opportunity',
  target: publicTarget(),
  ownerReady: true,
  ownerScopeKey: OWNER,
};

// Owner-scoped draft key (C1-R2B) — replaces the pre-scoping
// 'ofe_tailor_draft_opp-123' format used throughout this file's existing
// persistence assertions.
const DRAFT_KEY = `ofe_tailor_draft_${OWNER}:opp-123`;
const DRAFT_KEY_OWNER2 = `ofe_tailor_draft_${OWNER2}:opp-123`;
const LEGACY_DRAFT_KEY = 'ofe_tailor_draft_opp-123';

/** Read the live generation namespace first. Direct UID keys are only old
 * compatibility fixtures; never consult the ownerless opportunity key. */
function storedValueText(raw: string | null): string | null {
  if (raw === null) return null;
  try {
    const parsed = JSON.parse(raw) as { version?: unknown; text?: unknown; t?: unknown };
    if ((parsed?.version === 2 || parsed?.version === 3) && typeof parsed.text === 'string') return parsed.text;
    if (parsed && typeof parsed.t === 'string') return parsed.t;
  } catch { /* legacy */ }
  return raw;
}
function storedDraftText(key: string): string | null {
  const entry = readUserScopedEntry(key);
  return storedValueText(entry.status === 'present' ? entry.value : window.localStorage.getItem(key));
}


beforeEach(async () => {
    vi.resetAllMocks();
    // R71-F: every test starts with a clean localStorage so a leftover
    // draft from a previous test can't leak into the next one's
    // "initial state" assertions.
    window.localStorage.clear();
    advanceOwnerEpoch(null); advanceOwnerEpoch(OWNER); await syncLocalIdentityOwner(OWNER);
    // R71-G: default the status probe to "AI available" so the
    // unavailable banner stays hidden and pre-existing assertions are
    // untouched. Tests that exercise the banner override this.
    mockGetTailorStatus.mockResolvedValue({ ai_available: true, pipeline_version: 'w14.1' });
    mockGetAiUsage.mockResolvedValue('off');
  });

describe('TailorModal', () => {
  it('does not render when closed', () => {
    render(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
    expect(screen.queryByText('tailor.title')).toBeNull();
  });

  it('renders the header + empty state on open', () => {
    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    expect(screen.getByText('tailor.title')).toBeTruthy();
    expect(screen.getByText('tailor.noBulletsYet')).toBeTruthy();
    // Generate button is the primary CTA and starts disabled when empty
    // because parseBullets() returns [].
    const generate = screen.getByRole('button', { name: /tailor\.generate/ });
    expect(generate.hasAttribute('disabled')).toBe(true);
  });

  // White on the old indigo-600→fuchsia-500 gradient fell to 3.46:1 at the fuchsia stop.
  it('draws Generate in solid indigo-600 with an indigo-700 hover and keeps its disabled dimming', () => {
    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const generate = screen.getByRole('button', { name: /tailor\.generate/ });
    expect(generate).toHaveClass('text-white', 'bg-indigo-600', 'hover:bg-indigo-700', 'disabled:opacity-50');
    expect(generate.className).not.toContain('gradient');
  });

  it('pre-fills bullets from profile.resume_text when bullet-shaped lines exist', () => {
    const profile = makeProfile({
      resume_text:
        'EDUCATION\n• Built a thermal sensor in Java for ME 270 capstone\n- Wrote 12-page final lab report\nthis is not bullet-shaped',
    });
    render(<TailorModal {...baseProps} profile={profile} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value).toContain('Built a thermal sensor in Java for ME 270 capstone');
    expect(textarea.value).toContain('Wrote 12-page final lab report');
    expect(textarea.value).not.toContain('EDUCATION');
    expect(textarea.value).not.toContain('this is not bullet-shaped');
  });

  it.each([
    // Stored by the old PDF reader for the target-résumé walk: a bullet
    // wrapped before a capitalized word, another before a lowercase one.
    // With the page gone, nothing but the page's geometry showed that "AUC"
    // wrapped, so that row stays apart and, having no glyph, out of the
    // prefill.
    ['a capitalized', 'Built a PyTorch pipeline that preprocesses 12,000 chest X-ray images and trains a ResNet-18 baseline, reaching 0.87', [
      'JORDAN AVERY LEE | jordan.lee.test@example.com | Urbana, IL',
      'EDUCATION',
      'University of Illinois Urbana-Champaign - B.S. Computer Science, expected May 2028. GPA 3.7/4.0.',
      'Relevant coursework: Data Structures (CS 225), Computer Architecture (CS 233), Linear Algebra (MATH 257), Probability',
      '& Statistics (STAT 400).',
      'EXPERIENCE',
      'Undergraduate Research Assistant, Health Imaging Lab (UIUC) - Jan 2026 - Present',
      '- Built a PyTorch pipeline that preprocesses 12,000 chest X-ray images and trains a ResNet-18 baseline, reaching 0.87',
      'AUC on a held-out split.',
      '- Worked with a PhD mentor as part of a four-person team to compare Grad-CAM and integrated-gradients saliency',
      'maps; I wrote the evaluation scripts.',
      'Software Engineering Intern, Prairie Analytics (Champaign, IL) - Jun 2026 - Aug 2026',
      "- Wrote SQL and Python ETL jobs that cut a nightly report's runtime from 40 minutes to 9 minutes.",
      '- Added unit tests (pytest) for 14 data-validation functions.',
      'PROJECTS',
      'Swahili-English Sentiment Classifier (course project, CS 446) - fine-tuned a multilingual BERT on 3,000 labeled tweets;',
      '78% accuracy vs 71% baseline.',
    ]],
    // The renovate walk, 1in margins: a wrap after a comma and one at a hyphen.
    ['a hyphen', 'Built a PyTorch pipeline that preprocesses 12,000 chest X-ray images and trains a ResNet-18 baseline, reaching 0.87 AUC on a held-out split.', [
      'JORDAN AVERY LEE | jordan.lee.test@example.com | Urbana, IL',
      'EXPERIENCE',
      'Undergraduate Research Assistant, Health Imaging Lab (UIUC) - Jan 2026 - Present',
      '- Built a PyTorch pipeline that preprocesses 12,000 chest X-ray images and trains a ResNet-18',
      'baseline, reaching 0.87 AUC on a held-out split.',
      '- Worked with a PhD mentor as part of a four-person team to compare Grad-CAM and integrated-',
      'gradients saliency maps; I wrote the evaluation scripts.',
      'Software Engineering Intern, Prairie Analytics (Champaign, IL) - Jun 2026 - Aug 2026',
      "- Wrote SQL and Python ETL jobs that cut a nightly report's runtime from 40 minutes to 9 minutes.",
      '- Added unit tests (pytest) for 14 data-validation functions.',
      'Swahili-English Sentiment Classi fi er (course project, CS 446) - fi ne-tuned a multilingual BERT on',
      '3,000 labeled tweets; 78% accuracy vs 71% baseline.',
    ]],
  ])('pre-fills whole bullets from résumé text stored with %s wrap', (_, first, rows) => {
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: rows.join('\n') })} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value.split('\n')).toEqual([
      first,
      'Worked with a PhD mentor as part of a four-person team to compare Grad-CAM and integrated-gradients saliency maps; I wrote the evaluation scripts.',
      "Wrote SQL and Python ETL jobs that cut a nightly report's runtime from 40 minutes to 9 minutes.",
      'Added unit tests (pytest) for 14 data-validation functions.',
    ]);
  });

  it.each([
    // The PDF reflow kept each organization line apart from the full bullet above it.
    ['reflowed-org-lines', [
      'Profiled the image preprocessing step of a crop disease classifier and cut its runtime in half by caching resized tiles on disk',
      'Calibrated pressure sensors for a wind tunnel experiment and wrote a MATLAB script that flags drifting channels before each test run',
      'Built a Flask service that matches tutoring requests to volunteer tutors by course and availability and emails both sides a confirmation',
      'Assembled a low-cost air quality monitor with an ESP32 and a particulate sensor and logged readings from six dorm rooms for a month',
      'Interviewed fourteen local restaurant owners about delivery fees and wrote a summary that the student government shared with the city council',
      'Automated the weekly inventory report for the chemistry stockroom so staff no longer copy numbers between three spreadsheets by hand',
      'Mapped bike lane gaps around campus with QGIS and presented the map to the facilities office as part of a sustainability proposal',
      'Organized a hackathon for 150 students with sponsors from four local companies and handled the judging schedule and prize logistics',
    ]],
    // Stored by the old PDF reader: a list item and a "rely on" item before
    // role rows, and bullets wrapped before "government" and "month".
    ['stored-particle-then-role', [
      "Migrated the lab's analysis scripts from MATLAB to Python and added unit tests for each function",
      'Interviewed fourteen local restaurant owners about delivery fees and summarized the fi ndings for student government',
      'Tech stack: PyTorch, NumPy, pandas, scikit-learn, OpenCV, CUDA, Slurm, Linux, Git',
      'Assembled a low-cost air quality monitor with an ESP32 and logged readings from six dorm rooms for a month',
      'Built a Flask service that matches tutoring requests to volunteer tutors by course and availability',
      'Cleaned and merged three years of county health records and built a dashboard in Tableau',
      'Maintained the equipment checkout system that the photography club and two other groups rely on',
      'Analyzed 2 million taxi trips with Spark and presented fare patterns to the transportation group',
      'Organized a hackathon for 150 students with sponsors from four local companies',
      'Tools: Python, SQL, Air fl ow, dbt, Docker, Terraform, Redshift, Looker, Git',
      'Ran gel electrophoresis and PCR for a plant genetics lab and kept the sample database consistent',
      'Designed a printed circuit board for a soil moisture logger and wrote its low-power fi rmware',
    ]],
  ])('pre-fills only the bullets of %s, not the rows under them', (key, bullets) => {
    const texts = JSON.parse(readFileSync(join(__dirname, '../lib/__fixtures__/resume-pdf/resume-texts.json'), 'utf8')) as Record<string, string>;
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: texts[key] })} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value.split('\n')).toEqual(bullets);
  });

  it('keeps the next bullet, role row or project row out of a stored bullet that ends without a full stop', () => {
    const rows = [
      'EXPERIENCE',
      'Research Intern, Microfluidics Lab - Jun 2024 - Aug 2024',
      '- Rebuilt the volunteer scheduling tool so coordinators can swap shifts from their phones and see open slots',
      'Teaching Assistant, Statistics Department - Aug 2024 - May 2025',
      '- Trained a small convolutional network to sort recycling photos taken at the two dining hall bins every week',
      'Campus Bus Tracker - React and Flask web app used by about 200 students.',
      '- Designed a printed circuit board for a soil moisture logger and wrote firmware that wakes up once an hour',
      'iOS app that reminds students of office hours',
    ];
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: rows.join('\n') })} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value.split('\n')).toEqual([
      'Rebuilt the volunteer scheduling tool so coordinators can swap shifts from their phones and see open slots',
      'Trained a small convolutional network to sort recycling photos taken at the two dining hall bins every week',
      'Designed a printed circuit board for a soil moisture logger and wrote firmware that wakes up once an hour',
    ]);
  });

  it('calls tailorResume with parsed bullets and renders AI variant on success', async () => {
    const resp: TailorResponse = {
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        {
          text: 'Implemented Python ML experiments in CS 225 coursework',
          source_evidence: 'Python; CS 225',
          source_index: 0,
        },
      ],
    };
    mockTailorResume.mockResolvedValueOnce(resp);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder');
    fireEvent.change(textarea, { target: { value: 'Worked on Python projects in CS 225' } });

    const generate = screen.getByRole('button', { name: /tailor\.generate/ });
    fireEvent.click(generate);

    // Argument checks stay outside waitFor so a changed call shape fails with
    // the argument diff instead of a polling timeout.
    await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
    // R71-D: locale flows from useT().locale ('en' in the test env)
    // through tailorResume's options arg.
    expect(mockTailorResume).toHaveBeenCalledWith(
      expect.objectContaining({ major: 'CS' }),
      'opp-123',
      ['Worked on Python projects in CS 225'],
      expect.objectContaining({ locale: 'en', expectedPipelineVersion: 'w14.1', expectedTargetVersion: `wt1:${'a'.repeat(64)}` }),
    );

    await waitFor(() => {
      // R71-G: tailored text is word-diff-split, so match on textContent.
      expect(
        screen.getAllByText(fullText('Implemented Python ML experiments in CS 225 coursework')).length,
      ).toBeGreaterThanOrEqual(1);
    });
    // Method chip reflects success path.
    expect(screen.getByText('tailor.methodAi')).toBeTruthy();
    // R71-E: side-by-side renders both labels + the matching original
    // (looked up via source_index=0 against the submitted snapshot).
    expect(screen.getByText('tailor.originalRowLabel')).toBeTruthy();
    expect(screen.getByText('tailor.tailoredRowLabel')).toBeTruthy();
    // R71-G: the original-side diff line preserves the full original
    // string in its textContent even though it's split into word spans.
    expect(
      screen.getAllByText(fullText('Worked on Python projects in CS 225')).length,
    ).toBeGreaterThanOrEqual(1);
  });

  it('R71-E: pairs each tailored bullet with its original via source_index', async () => {
    /* The model returns bullets in submitted order but the second one
       has a different source_index (1) — we should pair the LEFT side
       of card-2 with the user's bullet at index 1, not index 0.
       Defensive against future backend reordering. */
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        {
          text: 'Used Python at CS 225 to model thermal flow',
          source_evidence: 'Python; CS 225',
          source_index: 0,
        },
        {
          text: 'Implemented Python sims for fluid dynamics coursework',
          source_evidence: 'Python coursework',
          source_index: 1,
        },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'thermal flow project\nfluid dynamics project' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      // Both original lines render in their card's original-side diff row;
      // R71-G word-diff splits them into spans, so match on textContent.
      expect(screen.getAllByText(fullText('thermal flow project')).length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText(fullText('fluid dynamics project')).length).toBeGreaterThanOrEqual(1);
      // Two pairs of section labels.
      expect(screen.getAllByText('tailor.originalRowLabel').length).toBe(2);
      expect(screen.getAllByText('tailor.tailoredRowLabel').length).toBe(2);
    });
  });

  it('R71-F: restores saved draft from localStorage on open + clears flag on edit', async () => {
    /* Pre-populate the storage slot for this opp so opening the modal
       should hydrate from it rather than the (empty) heuristic
       prefill. The "Restored" chip is the visible affordance. */
    window.localStorage.setItem(
      DRAFT_KEY,
      'previously saved bullet 1\npreviously saved bullet 2',
    );

    render(<TailorModal {...baseProps} profile={makeProfile()} />);

    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value).toBe('previously saved bullet 1\npreviously saved bullet 2');
    expect(screen.getByText('tailor.draftRestored')).toBeTruthy();

    // Editing clears the "restored" badge so the chip doesn't linger
    // forever once the user has acknowledged it and started typing.
    fireEvent.change(textarea, { target: { value: 'now editing this' } });
    expect(screen.queryByText('tailor.draftRestored')).toBeNull();
  });

  it('R71-F: persists draft to localStorage on textarea change', async () => {
    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder');
    fireEvent.change(textarea, { target: { value: 'newly typed bullet' } });

    await waitFor(() => {
      expect(storedDraftText(DRAFT_KEY)).toBe('newly typed bullet');
    });
  });

  it('R71-F: clear-draft persists an empty draft so reopening does not restore the prefill', async () => {
    window.localStorage.setItem(DRAFT_KEY, 'kept across reload');
    const profile = makeProfile({ resume_text: '• An old source bullet must stay cleared' });
    const view = render(<TailorModal {...baseProps} profile={profile} />);

    fireEvent.click(screen.getByRole('button', { name: /tailor\.clearDraftAria/ }));

    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    expect(textarea.value).toBe('');
    expect(storedDraftText(DRAFT_KEY)).toBe('');
    // Chip disappears once cleared.
    expect(screen.queryByText('tailor.draftRestored')).toBeNull();
    view.rerender(<TailorModal {...baseProps} isOpen={false} profile={profile} />);
    view.rerender(<TailorModal {...baseProps} profile={profile} />);
    expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('');
    expect(storedDraftText(DRAFT_KEY)).toBe('');
  });

  it('R71-F: per-bullet copy button writes that bullet to the clipboard', async () => {
    /* jsdom doesn't ship a clipboard implementation; we install a
       writable spy and verify the button calls it with just the one
       bullet's text (not all bullets — that's what Copy All does). */
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'tailored bullet A', source_evidence: 'Python', source_index: 0 },
        { text: 'tailored bullet B', source_evidence: 'CS 225', source_index: 1 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'orig A\norig B' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      // Two per-bullet copy buttons rendered (one per accepted bullet).
      expect(screen.getAllByRole('button', { name: /tailor\.copyBulletAria/ }).length).toBe(2);
    });

    // Click the second one — should grab "tailored bullet B" only.
    const copyButtons = screen.getAllByRole('button', { name: /tailor\.copyBulletAria/ });
    fireEvent.click(copyButtons[1]);

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('tailored bullet B');
    });
  });

  it('a "Copied" flash does not survive an owner switch', async () => {
    // The flashes were the one delayed UI in this modal not scoped to the
    // session. Click copy as owner-1, switch accounts before the write
    // resolves, and owner-1's late setCopiedBulletIdx(0) landed on owner-2's
    // freshly reset modal: the first card owner-2 generated read "Copied"
    // for a copy owner-2 never made.
    let resolveWrite: () => void = () => {};
    const writeText = vi.fn(() => new Promise<void>((r) => { resolveWrite = r; }));
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    const oneBullet = () => ({
      method: 'ai' as const,
      warnings: [],
      tailored_bullets: [{ text: 'tailored bullet', source_evidence: 'Python', source_index: 0 }],
    } satisfies TailorResponse);
    const copyButtons = () => screen.queryAllByRole('button', { name: /tailor\.copyBulletAria/ });

    mockTailorResume.mockResolvedValueOnce(oneBullet());
    const view = render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'orig A' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
    await waitFor(() => expect(copyButtons().length).toBe(1));
    fireEvent.click(copyButtons()[0]);
    expect(writeText).toHaveBeenCalledTimes(1);

    // A real auth transition retires the old owner instance. The host remounts
    // for the newly accepted owner; changing only the prop never grants U2 access.
    await act(async () => { advanceOwnerEpoch(OWNER2); await syncLocalIdentityOwner(OWNER2); });
    view.rerender(<TailorModal key={OWNER2} {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);
    await waitFor(() => expect(copyButtons().length).toBe(0));
    mockTailorResume.mockResolvedValueOnce(oneBullet());
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'orig B' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
    await waitFor(() => expect(copyButtons().length).toBe(1));
    expect(screen.queryByText('tailor.copyBulletCopied')).toBeNull();

    // Now owner-1's write completes. Its confirmation must not land here.
    await act(async () => { resolveWrite(); await Promise.resolve(); });
    expect(screen.queryByText('tailor.copyBulletCopied')).toBeNull();
  });

  it('Copy All that the clipboard refuses reports nothing and does not throw', async () => {
    // writeText rejects on denied permission, an unfocused document or an
    // insecure context. The per-bullet handler already swallowed that; Copy
    // All let it surface as an unhandled rejection and could never say
    // "Copied" for a copy that did not happen.
    const writeText = vi.fn().mockRejectedValue(new Error('NotAllowedError'));
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'tailored bullet A', source_evidence: 'Python', source_index: 0 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'orig A' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /tailor\.copyAll/ })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /tailor\.copyAll/ }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());

    expect(screen.queryByText('tailor.copied')).toBeNull();
  });

  it('R71-E: hides the original row when fallback echoes the same text', async () => {
    /* method === "fallback" → backend returns the user's own bullets
       verbatim with source_evidence === 'original'. Showing the same
       text twice (original + tailored) adds noise without value, so
       the modal collapses to a single section. */
    mockTailorResume.mockResolvedValueOnce({
      method: 'fallback',
      warnings: ['llm_not_configured'],
      tailored_bullets: [
        {
          text: 'unchanged bullet text',
          source_evidence: 'original',
          source_index: 0,
        },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'unchanged bullet text' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      // Bullet still renders (in the tailored slot) but the row
      // labels are suppressed because original === tailored.
      expect(screen.getByText(/unchanged bullet text/)).toBeTruthy();
      expect(screen.queryByText('tailor.originalRowLabel')).toBeNull();
      expect(screen.queryByText('tailor.tailoredRowLabel')).toBeNull();
    });
  });

  it('surfaces a fabrication warning when backend rejects every bullet', async () => {
    const resp: TailorResponse = {
      method: 'fallback',
      warnings: [
        'bullet_0_rejected_fabrication: pytorch,kubernetes',
        'all_bullets_rejected',
      ],
      tailored_bullets: [
        { text: 'Designed a thermal sensor in Java', source_evidence: 'original', source_index: 0 },
      ],
    };
    mockTailorResume.mockResolvedValueOnce(resp);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder');
    fireEvent.change(textarea, { target: { value: 'Designed a thermal sensor in Java' } });

    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      // The fabrication-caught key wins over the catch-all because
      // pickWarningMessage scans for it first.
      expect(screen.getByText('tailor.warnings.fabricationCaught')).toBeTruthy();
      expect(screen.getByText('tailor.methodFallback')).toBeTruthy();
      // User still sees their original bullet — but the text appears
      // BOTH in the textarea (value attribute survives getAllByText)
      // and in the rendered bullets list. getAllByText keeps the
      // assertion honest about the duplication.
      const matches = screen.getAllByText(/Designed a thermal sensor in Java/);
      expect(matches.length).toBeGreaterThanOrEqual(1);
      // Source label renders the "original" sentinel.
      expect(screen.getByText('tailor.sourceOriginal')).toBeTruthy();
    });
  });

  it('renders the llmUnavailable warning when backend has no provider', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'fallback',
      warnings: ['llm_not_configured'],
      tailored_bullets: [
        { text: 'original bullet 1', source_evidence: 'original', source_index: 0 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'original bullet 1' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      expect(screen.getByText('tailor.warnings.llmUnavailable')).toBeTruthy();
    });
  });

  it('shows an inline error and try-again when tailorResume throws', async () => {
    mockTailorResume.mockRejectedValueOnce(new Error('API 500: boom'));

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'sample bullet' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      expect(screen.getByText(/API 500: boom/)).toBeTruthy();
      expect(screen.getByRole('button', { name: /tailor\.tryAgain/ })).toBeTruthy();
    });
  });

  it('toggles button label to "regenerate" once a result is rendered', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'Tailored bullet 1', source_evidence: 'Python', source_index: 0 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'original' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      // After success, button flips from generate -> regenerate.
      expect(screen.getByRole('button', { name: /tailor\.regenerate/ })).toBeTruthy();
      expect(screen.queryByRole('button', { name: /tailor\.generate$/ })).toBeNull();
    });
  });

  it('R71-G: shows the AI-unavailable banner when status probe returns false', async () => {
    mockGetTailorStatus.mockResolvedValue({ ai_available: false, pipeline_version: 'w14.1' });

    render(<TailorModal {...baseProps} profile={makeProfile()} />);

    await waitFor(() => {
      expect(screen.getByText('tailor.aiUnavailableBanner')).toBeTruthy();
    });
  });

  it('R71-G: hides the AI-unavailable banner when AI is configured', async () => {
    mockGetTailorStatus.mockResolvedValue({ ai_available: true, pipeline_version: 'w14.1' });

    render(<TailorModal {...baseProps} profile={makeProfile()} />);

    // Let the probe resolve, then assert the banner never appears.
    await waitFor(() => expect(mockGetTailorStatus).toHaveBeenCalled());
    expect(screen.queryByText('tailor.aiUnavailableBanner')).toBeNull();
  });

  it('R71-G: counts rewrites and kept bullets, and says why a bullet was kept', async () => {
    // w14.0: every submitted bullet comes back; the refused one is kept as written.
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: ['bullet_1_rejected_fabrication: pytorch'],
      tailored_bullets: [
        { text: 'Grounded rewrite kept', source_evidence: 'kept bullet', source_index: 0, status: 'rewritten', reason_code: null,
          ops: ['verb_first'], links: [], alternative: null },
        { text: 'dropped bullet', source_evidence: 'dropped bullet', source_index: 1, status: 'kept', reason_code: 'rewrite_rejected',
          ops: [], links: [], alternative: null },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'kept bullet\ndropped bullet' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => {
      // t-mock renders vars as "key:n|kept" → 1 rewrite, 1 kept.
      expect(screen.getByText('tailor.coverage:1|1')).toBeTruthy();
    });
    expect(screen.getByTestId('tailor-kept-reason')).toHaveTextContent('tailor.keptYourWording tailor.keep.rewrite_rejected');
    expect(screen.getByText('tailor.ops.verb_first')).toBeTruthy();
  });

  it('R71-G: every reviewed result carries the coverage line, rewrites and kept lines counted', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'Rewrite A', source_evidence: 'Python', source_index: 0 },
        { text: 'Rewrite B', source_evidence: 'CS 225', source_index: 1 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'bullet A\nbullet B' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => expect(screen.getByText('tailor.methodAi')).toBeTruthy());
    expect(screen.getByText(/^tailor\.coverage/)).toBeTruthy();
  });

  it('R71-G: smart-extract button is hidden when the profile has no resume text', () => {
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: '' })} />);
    expect(screen.queryByRole('button', { name: /tailor\.extractFromResume/ })).toBeNull();
  });

  it('R71-G: smart-extract loads LLM-extracted bullets into the draft', async () => {
    mockExtractResumeBullets.mockResolvedValueOnce({
      method: 'ai',
      bullets: ['Dark bullet one with no glyph', 'Dark bullet two with no glyph'],
    });

    const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
    render(<TailorModal {...baseProps} profile={profile} />);

    const extractBtn = screen.getByRole('button', { name: /tailor\.extractFromResume/ });
    fireEvent.click(extractBtn);

    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    await waitFor(() => {
      expect(textarea.value).toBe('Dark bullet one with no glyph\nDark bullet two with no glyph');
    });
    // Promoted draft is persisted so it survives a close/reopen.
    expect(storedDraftText(DRAFT_KEY)).toBe(
      'Dark bullet one with no glyph\nDark bullet two with no glyph',
    );
  });

  it('R71-G: smart-extract leaves the draft untouched when nothing is found', async () => {
    mockExtractResumeBullets.mockResolvedValueOnce({ method: 'heuristic', bullets: [] });

    const profile = makeProfile({ resume_text: 'just a header, no bullets here' });
    render(<TailorModal {...baseProps} profile={profile} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'my own typing' } });

    fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));

    await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalled());
    // Empty result is a no-op — the user's typing stays put.
    expect(textarea.value).toBe('my own typing');
  });

  it('R71-G: "use as new originals" promotes the AI rewrite into the draft', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'Rewritten bullet one', source_evidence: 'Python', source_index: 0 },
        { text: 'Rewritten bullet two', source_evidence: 'CS 225', source_index: 1 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'orig one\norig two' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() =>
      expect(screen.getByRole('button', { name: /tailor\.useAsOriginals/ })).toBeTruthy(),
    );

    fireEvent.click(screen.getByRole('button', { name: /tailor\.useAsOriginals/ }));

    // Draft now holds the tailored text, one bullet per line.
    expect(textarea.value).toBe('Rewritten bullet one\nRewritten bullet two');
    // Storage persisted the promoted draft too.
    expect(storedDraftText(DRAFT_KEY)).toBe(
      'Rewritten bullet one\nRewritten bullet two',
    );
    // Result panel resets — CTA flips back to generate, promote button gone.
    expect(screen.getByRole('button', { name: /tailor\.generate/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /tailor\.useAsOriginals/ })).toBeNull();
  });

  describe('evidence-mapped results (w14.0)', () => {
    const link = (entailed: boolean) => ({ id: 'L1', relation: 'same' as const, entailed, written_as: null,
      target_evidence: { field: 'requirement', start: 0, end: 3, quote: 'PCR' }, source_evidence: { start: 0, end: 14, quote: 'PCR genotyping' } });
    const rewritten = (overrides: Partial<TailorResponse['tailored_bullets'][number]> = {}) => ({
      text: 'Ran PCR genotyping on 40 mouse lines.', source_evidence: 'PCR genotyping on 40 mouse lines, run weekly.', source_index: 0,
      status: 'rewritten' as const, reason_code: null, ops: ['lead_with' as const], links: [link(true)], alternative: null, ...overrides });
    const generate = async (bullets: string, bulletsOut: TailorResponse['tailored_bullets']) => {
      mockTailorResume.mockResolvedValueOnce({ method: 'ai', warnings: [], tailored_bullets: bulletsOut } satisfies TailorResponse);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: bullets } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.(generate|regenerate)/ }));
      await waitFor(() => expect(screen.getByRole('button', { name: /tailor\.useAsOriginals/ })).toBeTruthy());
    };

    it('reads a link as a match only when the review confirmed it, else quotes the opportunity', async () => {
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      await generate('PCR genotyping on 40 mouse lines, run weekly.\nSecond line.', [
        rewritten(),
        rewritten({ text: 'Second line, reordered.', source_evidence: 'Second line.', source_index: 1, links: [link(false)], ops: ['verb_first'] }),
      ]);
      expect(screen.getByText('tailor.whyMatch:PCR|PCR genotyping')).toBeTruthy();
      expect(screen.getByText('tailor.whyQuote:PCR')).toBeTruthy();
      expect(screen.getByText('tailor.ops.lead_with')).toBeTruthy(); expect(screen.getByText('tailor.ops.verb_first')).toBeTruthy();
    });

    it('offers the rewrite without the posting terms and uses that choice everywhere', async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      await generate('PCR genotyping on 40 mouse lines, run weekly.', [
        rewritten({ text: 'Ran PCR genotyping assays on 40 mouse lines.', ops: ['relabel', 'lead_with'], alternative: 'Ran PCR genotyping on 40 mouse lines.' }),
      ]);
      expect(screen.getByText('tailor.ops.relabel')).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: 'tailor.useWithoutTerms' }));
      expect(screen.getByText(fullText('Ran PCR genotyping on 40 mouse lines.'))).toBeTruthy();
      // Without the term the line no longer uses the opportunity's term.
      expect(screen.queryByText('tailor.ops.relabel')).toBeNull(); expect(screen.getByText('tailor.ops.lead_with')).toBeTruthy();
      fireEvent.click(screen.getByRole('button', { name: /tailor\.copyAll/ }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith('• Ran PCR genotyping on 40 mouse lines.'));
      fireEvent.click(screen.getByRole('button', { name: 'tailor.useWithTerms' }));
      expect(screen.getByText(fullText('Ran PCR genotyping assays on 40 mouse lines.'))).toBeTruthy();
      expect(screen.getByText('tailor.ops.relabel')).toBeTruthy();
    });

    it('keeps each promoted line tied to its evidence across a reload and sends it as source_bullets', async () => {
      const view = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      await generate('PCR genotyping on 40 mouse lines, run weekly.\nMy own second line.', [
        rewritten(),
        { text: 'My own second line.', source_evidence: 'My own second line.', source_index: 1, status: 'kept', reason_code: 'no_link', ops: [], links: [], alternative: null },
      ]);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.useAsOriginals/ }));
      expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('Ran PCR genotyping on 40 mouse lines.\nMy own second line.');
      // Reopen: the saved draft still knows where the promoted line came from.
      view.rerender(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
      view.rerender(<TailorModal {...baseProps} profile={makeProfile()} />);
      await waitFor(() => expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('Ran PCR genotyping on 40 mouse lines.\nMy own second line.'));
      mockTailorResume.mockResolvedValueOnce({ method: 'ai', warnings: [], tailored_bullets: [] } satisfies TailorResponse);
      await waitFor(() => expect(screen.getByRole('button', { name: /tailor\.generate/ })).toBeEnabled());
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(2));
      const [, , bullets, options] = mockTailorResume.mock.calls[1] as [unknown, unknown, string[], { sourceBullets?: string[] }];
      expect(bullets).toEqual(['Ran PCR genotyping on 40 mouse lines.', 'My own second line.']);
      expect(options.sourceBullets).toEqual(['PCR genotyping on 40 mouse lines, run weekly.', 'My own second line.']);
    });

    it('sends no source_bullets for lines the student typed', async () => {
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      await generate('Typed line one.', [rewritten({ source_evidence: 'Typed line one.' })]);
      const [, , , options] = mockTailorResume.mock.calls[0] as [unknown, unknown, string[], { sourceBullets?: string[] }];
      expect(options).not.toHaveProperty('sourceBullets');
    });
  });

  it('R71-G: "use as new originals" is absent for fallback results', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'fallback',
      warnings: ['llm_not_configured'],
      tailored_bullets: [
        { text: 'original bullet', source_evidence: 'original', source_index: 0 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'original bullet' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => expect(screen.getByText('tailor.methodFallback')).toBeTruthy());
    // Fallback's tailored === original, so promotion would be a no-op — hidden.
    expect(screen.queryByRole('button', { name: /tailor\.useAsOriginals/ })).toBeNull();
  });

  it('R71-G: keeps the banner hidden when the status probe rejects', async () => {
    mockGetTailorStatus.mockRejectedValue(new Error('network down'));

    render(<TailorModal {...baseProps} profile={makeProfile()} />);

    await waitFor(() => expect(mockGetTailorStatus).toHaveBeenCalled());
    expect(screen.queryByText('tailor.aiUnavailableBanner')).toBeNull();
  });

  it('parses bullet-prefixed lines from the textarea before sending', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: '• first bullet\n- second bullet\n  3) third bullet' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
    expect(mockTailorResume).toHaveBeenCalledWith(
      expect.any(Object),
      'opp-123',
      ['first bullet', 'second bullet', 'third bullet'],
      expect.objectContaining({ locale: 'en', expectedPipelineVersion: 'w14.1', expectedTargetVersion: `wt1:${'a'.repeat(64)}` }),
    );
  });

  it('R73: rejecting a bullet excludes it from "use as originals"', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'Kept rewrite', source_evidence: 'Python', source_index: 0 },
        { text: 'Rejected rewrite', source_evidence: 'CS 225', source_index: 1 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'orig one\norig two' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() =>
      expect(screen.getAllByRole('button', { name: /tailor\.rejectBulletAria/ }).length).toBe(2),
    );
    // Reject the second bullet, then promote — only the kept one carries over.
    fireEvent.click(screen.getAllByRole('button', { name: /tailor\.rejectBulletAria/ })[1]);
    fireEvent.click(screen.getByRole('button', { name: /tailor\.useAsOriginals/ }));
    expect(textarea.value).toBe('Kept rewrite');
  });

  it('R73: editing a bullet overrides its text on promote', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'Original rewrite', source_evidence: 'Python', source_index: 0 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'orig one' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() =>
      expect(screen.getByRole('button', { name: /tailor\.editBulletAria/ })).toBeTruthy(),
    );
    fireEvent.click(screen.getByRole('button', { name: /tailor\.editBulletAria/ }));
    // In edit mode the edit button is replaced by a labeled textarea.
    const editArea = screen.getByLabelText('tailor.editBulletAria') as HTMLTextAreaElement;
    fireEvent.change(editArea, { target: { value: 'My hand-edited bullet' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.save/ }));

    fireEvent.click(screen.getByRole('button', { name: /tailor\.useAsOriginals/ }));
    expect(textarea.value).toBe('My hand-edited bullet');
  });

  it('R73: restoring a rejected bullet re-includes it', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      tailored_bullets: [
        { text: 'Bullet one', source_evidence: 'Python', source_index: 0 },
        { text: 'Bullet two', source_evidence: 'CS 225', source_index: 1 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'a\nb' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() =>
      expect(screen.getAllByRole('button', { name: /tailor\.rejectBulletAria/ }).length).toBe(2),
    );
    fireEvent.click(screen.getAllByRole('button', { name: /tailor\.rejectBulletAria/ })[0]);
    const restore = await screen.findByRole('button', { name: /tailor\.restoreBulletAria/ });
    fireEvent.click(restore);

    fireEvent.click(screen.getByRole('button', { name: /tailor\.useAsOriginals/ }));
    expect(textarea.value).toBe('Bullet one\nBullet two');
  });

  it('R73: review controls are absent on fallback results', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'fallback',
      warnings: ['llm_not_configured'],
      tailored_bullets: [
        { text: 'original bullet', source_evidence: 'original', source_index: 0 },
      ],
    } satisfies TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
      target: { value: 'original bullet' },
    });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => expect(screen.getByText('tailor.methodFallback')).toBeTruthy());
    expect(screen.queryByRole('button', { name: /tailor\.editBulletAria/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /tailor\.rejectBulletAria/ })).toBeNull();
  });

  // /api/tailor refuses 13+ bullets or a bullet over 500 characters. The
  // modal must say which limit and which bullet before sending anything,
  // not surface the server's generic "profile too long" refusal afterwards.
  describe('bullet limits', () => {
    it('names the 12-bullet limit and sends nothing for a 13-line draft', async () => {
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      const lines = Array.from({ length: 13 }, (_, i) => `Bullet number ${i + 1}`).join('\n');
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: lines } });

      expect(screen.getByTestId('tailor-limit-issue').textContent).toBe('tailor.limits.tooMany:13|12');
      const generate = screen.getByRole('button', { name: /tailor\.generate/ }) as HTMLButtonElement;
      expect(generate.disabled).toBe(true);
      fireEvent.click(generate);
      await act(async () => { await Promise.resolve(); });
      expect(mockTailorResume).not.toHaveBeenCalled();
    });

    it('names which bullet is over 500 characters, counting code points like the server', async () => {
      mockTailorResume.mockResolvedValueOnce({ method: 'ai', warnings: [], tailored_bullets: [] } satisfies TailorResponse);
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder');
      fireEvent.change(textarea, { target: { value: `A short bullet\n${'x'.repeat(501)}\nAnother short bullet\n${'y'.repeat(700)}` } });
      expect(screen.getByTestId('tailor-limit-issue').textContent).toBe('tailor.limits.tooLongMany:2, 4|500');

      fireEvent.change(textarea, { target: { value: `A short bullet\n${'x'.repeat(501)}` } });
      expect(screen.getByTestId('tailor-limit-issue').textContent).toBe('tailor.limits.tooLongOne:2|501|500');
      expect((screen.getByRole('button', { name: /tailor\.generate/ }) as HTMLButtonElement).disabled).toBe(true);

      // 500 emoji are 1,000 UTF-16 units but 500 characters to the server.
      const emoji = '🧪'.repeat(500);
      fireEvent.change(textarea, { target: { value: `A short bullet\n${emoji}` } });
      expect(screen.queryByTestId('tailor-limit-issue')).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
      expect(mockTailorResume.mock.calls[0][2]).toEqual(['A short bullet', emoji]);
    });

    it('shows the limit for an over-long bullet that smart-extract kept whole', async () => {
      const long = `Ran the lab protocol ${'step '.repeat(120)}`.trim();
      mockExtractResumeBullets.mockResolvedValueOnce({ method: 'ai', bullets: ['A short bullet', long], warnings: ['bullet_exceeds_tailor_limit'] });
      render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' })} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));

      await waitFor(() => expect(screen.getByTestId('tailor-limit-issue').textContent)
        .toBe(`tailor.limits.tooLongOne:2|${[...long].length}|500`));
    });

    it('a server bullet-limit refusal names the server limits, not the combined profile', async () => {
      mockTailorResume.mockRejectedValueOnce(Object.assign(new Error('Tailor at most 1 bullets'), {
        code: 'TAILOR_INPUT_TOO_LARGE', detail: { code: 'TAILOR_INPUT_TOO_LARGE', max_bullets: 1, max_characters_per_bullet: 500 },
      }));
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'first bullet\nsecond bullet' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

      await waitFor(() => expect(screen.getByText('tailor.limits.tooMany:2|1')).toBeTruthy());
      expect(screen.queryByText('profileInput.tailorTooLarge')).toBeNull();
    });

    it('the combined-prompt refusal, which names no bullet limits, keeps its own message', async () => {
      mockTailorResume.mockRejectedValueOnce(Object.assign(new Error('The combined resume input is too long.'), {
        code: 'TAILOR_INPUT_TOO_LARGE', detail: { code: 'TAILOR_INPUT_TOO_LARGE', message: 'The combined resume input is too long.' },
      }));
      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'first bullet' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

      await waitFor(() => expect(screen.getByText('profileInput.tailorTooLarge')).toBeTruthy());
    });
  });

  // Nested (not sibling) describe blocks below — they must share the outer
  // beforeEach (vi.resetAllMocks + localStorage.clear + the getTailorStatus
  // default) or every mocked call inside them silently returns undefined.
  describe('C1-R2B: session lifecycle epoch (close invalidates in-flight work even with no reopen follow-up)', () => {
    it('N1 (Generate) pending, then close and reopen WITHOUT ever issuing N2: N1 resolving late must not apply — loading is false in the reopened modal, and no stale result ever appears', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      // Close.
      rerender(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
      // Reopen — deliberately no second Generate.
      rerender(<TailorModal {...baseProps} isOpen profile={makeProfile()} />);
      expect(screen.queryByText('tailor.generating')).toBeNull(); // fresh open, not loading

      // N1 finally resolves, late.
      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE N1 result', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText('tailor.generating')).toBeNull(); // still not loading — N1's finally didn't re-flip it
      expect(screen.queryByText(fullText('STALE N1 result'))).toBeNull(); // N1's result never appeared
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
    });

    it('N1 (Generate) pending, close, reopen, THEN N2 is issued and resolves first: N1 resolving even later must not overwrite N2\'s result or its loading state', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      let resolveN2: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      rerender(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
      rerender(<TailorModal {...baseProps} isOpen profile={makeProfile()} />);

      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN2 = r; }));
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet two' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(2));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      // N2 resolves first — the modal's actual current result.
      await act(async () => {
        resolveN2?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'N2 real result', source_evidence: 'x', source_index: 0 }],
        });
      });
      await waitFor(() => expect(screen.getAllByText(fullText('N2 real result')).length).toBeGreaterThanOrEqual(1));
      expect(screen.queryByText('tailor.generating')).toBeNull();

      // N1 (superseded twice over — by the close AND by N2) finally resolves, even later.
      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE N1 result', source_evidence: 'x', source_index: 0 }],
        });
      });

      // N2's result is still the only thing showing — untouched by N1.
      expect(screen.getAllByText(fullText('N2 real result')).length).toBeGreaterThanOrEqual(1);
      expect(screen.queryByText(fullText('STALE N1 result'))).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull(); // N1's finally didn't re-flip loading
    });

    it('Extract analog: N1 pending, close, reopen WITHOUT a replacement extract: N1 resolving late must not write stale bullets into the reopened draft or into storage', async () => {
      let resolveN1: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      const { rerender } = render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.extracting')).toBeTruthy();

      rerender(<TailorModal {...baseProps} isOpen={false} profile={profile} />);
      rerender(<TailorModal {...baseProps} isOpen profile={profile} />);
      expect(screen.queryByText('tailor.extracting')).toBeNull(); // fresh open, not extracting

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      const freshValue = textarea.value; // whatever the reopened modal legitimately shows

      await act(async () => {
        resolveN1?.({ method: 'ai', bullets: ['STALE extracted bullet'] });
      });

      expect(textarea.value).toBe(freshValue); // untouched by N1's late result
      expect(storedDraftText(DRAFT_KEY)).not.toBe('STALE extracted bullet');
    });

    // C1-R2B red-team correction: an earlier version of these tests clicked
    // close and THEN manually re-rendered with isOpen=false/true BEFORE
    // resolving N1 — since isOpen genuinely changing on ITS OWN already
    // invalidates via the useLayoutEffect, that shape passes even with
    // invalidateAndClose deleted (reverted to a bare onClick={onClose}),
    // proving nothing about invalidateAndClose specifically. Each test
    // below resolves N1 IMMEDIATELY after the close action — with isOpen
    // still `true` in the component's own props the whole time (no
    // rerender at all) — so ONLY a synchronous ref bump inside the close
    // handler itself (not a later prop round-trip) can save it. Verified
    // against a reverted (bare `onClose`) implementation: all three fail.
    it('the X button: click, then resolve N1 IMMEDIATELY (isOpen never actually changes) — invalidateAndClose\'s own synchronous bump is what drops it', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      fireEvent.click(screen.getByRole('button', { name: /tailor\.closeAria/ }));
      expect(baseProps.onClose).toHaveBeenCalled();

      // No rerender — isOpen is still `true` in this instance's own props.
      await act(async () => {
        resolveN1?.({
          method: 'ai', warnings: [],
          tailored_bullets: [{ text: 'STALE N1 via X button', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE N1 via X button'))).toBeNull();
    });

    it('the backdrop click: same immediate-resolve proof', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { container } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      const backdrop = container.querySelector('.backdrop-blur-sm')!;
      fireEvent.click(backdrop);
      expect(baseProps.onClose).toHaveBeenCalled();

      await act(async () => {
        resolveN1?.({
          method: 'ai', warnings: [],
          tailored_bullets: [{ text: 'STALE N1 via backdrop', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE N1 via backdrop'))).toBeNull();
    });

    it('Escape: same immediate-resolve proof', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      fireEvent.keyDown(document, { key: 'Escape' });
      expect(baseProps.onClose).toHaveBeenCalled();

      await act(async () => {
        resolveN1?.({
          method: 'ai', warnings: [],
          tailored_bullets: [{ text: 'STALE N1 via Escape', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE N1 via Escape'))).toBeNull();
    });

    it('a REAL close via the X button, followed by a genuine reopen: N1 resolving late is STILL dropped (both the immediate synchronous bump AND the eventual prop round-trip protect it)', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      fireEvent.click(screen.getByRole('button', { name: /tailor\.closeAria/ }));
      expect(baseProps.onClose).toHaveBeenCalled();

      // Parent reflects the close, then a reopen — mirrors what onClose
      // actually causes in the real MatchCard/OpportunityDetail wiring.
      rerender(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
      rerender(<TailorModal {...baseProps} isOpen profile={makeProfile()} />);
      expect(screen.queryByText('tailor.generating')).toBeNull();

      await act(async () => {
        resolveN1?.({
          method: 'ai', warnings: [],
          tailored_bullets: [{ text: 'STALE N1 via real close+reopen', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE N1 via real close+reopen'))).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull();
    });

    // Tail1-3: the three tests above prove invalidateAndClose's synchronous
    // bump for a pending GENERATE (mockTailorResume). Extract
    // (mockExtractResumeBullets) shares the same close handler, but nothing
    // exercised the "close, then resolve immediately with isOpen never
    // actually changing" shape for it specifically — the "Extract analog"
    // test above (~line 786) only covers close-THEN-reopen via rerender,
    // which (per the correction comment above these Generate tests) proves
    // nothing about invalidateAndClose's OWN synchronous bump, since a real
    // isOpen flip alone already invalidates via the layout effect.
    // Assertion style mirrors the three Generate tests above exactly: only
    // "the stale result never leaks" is checked, not that `extracting`
    // itself clears — with isOpen genuinely never changing (onClose here is
    // a bare spy, matching production's real modal-stays-mounted-renders-
    // null architecture: `if (!isOpen) return null;`), nothing else would
    // ever re-render this instance to observe a cleared spinner, and
    // nothing user-visible depends on it while the modal renders null
    // anyway. What actually matters — and what invalidateAndClose actually
    // protects — is that the stale extract never overwrites the draft.
    it('Extract via the X button: click, then resolve IMMEDIATELY (isOpen never actually changes) — invalidateAndClose\'s own synchronous bump is what drops it', async () => {
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      fireEvent.click(screen.getByRole('button', { name: /tailor\.closeAria/ }));
      expect(baseProps.onClose).toHaveBeenCalled();

      // No rerender — isOpen is still `true` in this instance's own props.
      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['STALE extract via X button'] });
      });

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).not.toBe('STALE extract via X button');
      expect(storedDraftText(DRAFT_KEY)).not.toBe('STALE extract via X button');
    });

    it('Extract via the backdrop click: same immediate-resolve proof', async () => {
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      const { container } = render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      const backdrop = container.querySelector('.backdrop-blur-sm')!;
      fireEvent.click(backdrop);
      expect(baseProps.onClose).toHaveBeenCalled();

      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['STALE extract via backdrop'] });
      });

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).not.toBe('STALE extract via backdrop');
      expect(storedDraftText(DRAFT_KEY)).not.toBe('STALE extract via backdrop');
    });

    it('Extract via Escape: same immediate-resolve proof', async () => {
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      fireEvent.keyDown(document, { key: 'Escape' });
      expect(baseProps.onClose).toHaveBeenCalled();

      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['STALE extract via Escape'] });
      });

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).not.toBe('STALE extract via Escape');
      expect(storedDraftText(DRAFT_KEY)).not.toBe('STALE extract via Escape');
    });
  });

  describe('C1-R2B: genuine same-session double-request races (N1 and N2 genuinely overlap in flight — resolving N1 FIRST, while N2 is still pending, must not disturb N2)', () => {
    // These reuse the two mechanisms the component itself already relies
    // on to legitimately re-enable a CTA while an older promise is still
    // unsettled underneath: (Generate) a real close+reopen, whose
    // open-effect clears `loading`; (Extract) a manual draft edit, which
    // invalidates the pending extract in place. Both leave the OLDER
    // promise genuinely unresolved. The key difference from the lifecycle
    // tests above is ORDER: those resolve N2 first (so `loading` is
    // already false by the time N1's stale settle arrives — a broken
    // finally guard wouldn't be observable there, since it would just set
    // an already-false flag to false again). Here N1 settles FIRST, while
    // N2 is still genuinely pending, so a broken guard is directly visible
    // as N2's spinner disappearing or N1's stale content leaking through.
    it('Generate: N1 pending, close+reopen re-enables the button, N2 starts, and N1 settles WHILE N2 is still pending — N2\'s spinner must survive untouched, and N1 must never leak into resp-gated UI (including parts not hidden behind the loading spinner)', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      let resolveN2: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      rerender(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
      rerender(<TailorModal {...baseProps} isOpen profile={makeProfile()} />);
      expect(screen.queryByText('tailor.generating')).toBeNull(); // N1's promise is STILL unsettled underneath

      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN2 = r; }));
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet two' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(2));
      expect(screen.getByText('tailor.generating')).toBeTruthy(); // N2 now pending, N1 STILL unsettled

      // N1 settles FIRST — the opposite order from the lifecycle tests
      // above — so `loading` is still legitimately true right now.
      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE N1 while N2 pending', source_evidence: 'x', source_index: 0 }],
        });
      });
      // N2's spinner must be untouched by N1's stale settle...
      expect(screen.getByText('tailor.generating')).toBeTruthy();
      // ...and N1 must not leak into the footer buttons, which are NOT
      // gated behind `loading` (unlike the bullet list) — a weaker
      // assertion here would pass even with the guard deleted, since N2's
      // own later resolve unconditionally overwrites `resp` and would mask
      // a transient leak by the time the test could otherwise observe it.
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
      expect(screen.queryByRole('button', { name: /tailor\.useAsOriginals/ })).toBeNull();

      await act(async () => {
        resolveN2?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'N2 genuine result', source_evidence: 'x', source_index: 0 }],
        });
      });
      await waitFor(() => expect(screen.getAllByText(fullText('N2 genuine result')).length).toBeGreaterThanOrEqual(1));
      expect(screen.queryByText('tailor.generating')).toBeNull();
      expect(screen.queryByText(fullText('STALE N1 while N2 pending'))).toBeNull();
    });

    it('Generate: same close+reopen race but N1 REJECTS while N2 is still pending — must not paint an error or clear N2\'s spinner, and must not block N2\'s eventual result from rendering', async () => {
      let rejectN1: ((e: Error) => void) | undefined;
      let resolveN2: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((_, rej) => { rejectN1 = rej; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      rerender(<TailorModal {...baseProps} isOpen={false} profile={makeProfile()} />);
      rerender(<TailorModal {...baseProps} isOpen profile={makeProfile()} />);
      expect(screen.queryByText('tailor.generating')).toBeNull();

      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN2 = r; }));
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet two' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(2));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      await act(async () => {
        rejectN1?.(new Error('STALE N1 failure'));
      });
      expect(screen.getByText('tailor.generating')).toBeTruthy(); // N2 spinner untouched by N1's stale rejection

      // N2 resolves normally — if N1's catch block had painted `error`
      // (guard removed), that error state would survive N2's own success
      // path (which only ever calls setResp, never clears error) and
      // permanently block the result view, since the render tree treats
      // `!loading && error` as taking priority over the bullet list.
      await act(async () => {
        resolveN2?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'N2 genuine result after stale reject', source_evidence: 'x', source_index: 0 }],
        });
      });
      await waitFor(() =>
        expect(screen.getAllByText(fullText('N2 genuine result after stale reject')).length).toBeGreaterThanOrEqual(1),
      );
      expect(screen.queryByText('tailor.generating')).toBeNull();
      expect(screen.queryByText(/STALE N1 failure/)).toBeNull();
      expect(screen.queryByRole('button', { name: /tailor\.tryAgain/ })).toBeNull();
    });

    it('Extract: N1 pending, a manual edit invalidates it (re-enabling the button) and N2 starts while N1 is still genuinely unsettled — N1 settling late must not touch N2\'s extracting state or the textarea, and N2\'s own result must still land correctly', async () => {
      let resolveN1: ((v: { method: string; bullets: string[] }) => void) | undefined;
      let resolveN2: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.extracting')).toBeTruthy();

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      fireEvent.change(textarea, { target: { value: 'manual edit invalidates N1' } });
      expect(screen.queryByText('tailor.extracting')).toBeNull(); // N1 invalidated in place, button live again — N1's promise is STILL unsettled

      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveN2 = r; }));
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(2));
      expect(screen.getByText('tailor.extracting')).toBeTruthy(); // N2 now pending

      // N1 — genuinely still in flight this whole time — resolves now, late.
      await act(async () => {
        resolveN1?.({ method: 'ai', bullets: ['STALE N1 bullet while N2 pending'] });
      });
      // The textarea is always rendered (never gated behind `extracting`),
      // so this is a direct, ungated proof N1's stale write never landed.
      expect(textarea.value).toBe('manual edit invalidates N1');
      expect(screen.getByText('tailor.extracting')).toBeTruthy(); // N2's spinner untouched by N1's stale settle

      await act(async () => {
        resolveN2?.({ method: 'ai', bullets: ['N2 genuine extracted bullet'] });
      });
      await waitFor(() => expect(textarea.value).toBe('N2 genuine extracted bullet'));
      expect(screen.queryByText('tailor.extracting')).toBeNull();
      expect(storedDraftText(DRAFT_KEY)).toBe('N2 genuine extracted bullet');
    });
  });

  describe('C1-R2B: profile CONTENT changing mid-flight is itself a staleness bug — `profile` is a direct input to both tailorResume() and the extract heuristic, so a result computed against the OLD profile must never land after the modal has moved on to a NEW one, even with no second request ever issued', () => {
    // Root-cause note: the reset-on-open effect keyed off `heuristicPrefill`
    // (derived from profile.resume_text alone) already happened to reset
    // `loading`/`extracting` whenever resume_text specifically changed — but
    // sessionEpochRef never tracked profile at all, and OTHER profile
    // fields (major, college, skills, ...) are equally part of what
    // tailorResume() sends to the backend. A change to any of those fields
    // left both the reset effect AND stillCurrent() blind, so a Generate/
    // Extract already in flight could still land its OLD-profile result
    // into a modal now showing different profile context. Each pair below
    // varies a field OTHER than resume_text (so heuristicPrefill itself
    // does NOT move) to isolate exactly that gap.
    it('Generate: profile content changes (major CS -> ECE, resume_text unchanged) while N1 is pending and NO N2 is ever issued — the stale Generate must be invalidated: loading recovers immediately, and N1\'s late settle must not land a result computed against the old profile', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const profileA = makeProfile({ major: 'CS' });
      const { rerender } = render(<TailorModal {...baseProps} profile={profileA} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      const profileB = makeProfile({ major: 'ECE' }); // resume_text ('') is identical to profileA's
      rerender(<TailorModal {...baseProps} profile={profileB} />);
      expect(screen.queryByText('tailor.generating')).toBeNull(); // the stale Generate is invalidated the moment the profile context moves

      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE result computed against the OLD profile', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE result computed against the OLD profile'))).toBeNull();
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
      expect(screen.queryByRole('button', { name: /tailor\.useAsOriginals/ })).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull(); // no re-flip from N1's guarded finally
    });

    it('Generate: same profile-content-change race but N1 REJECTS late — must not paint a stale error either', async () => {
      let rejectN1: ((e: Error) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((_, rej) => { rejectN1 = rej; }));

      const profileA = makeProfile({ major: 'CS' });
      const { rerender } = render(<TailorModal {...baseProps} profile={profileA} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      const profileB = makeProfile({ major: 'ECE' });
      rerender(<TailorModal {...baseProps} profile={profileB} />);
      expect(screen.queryByText('tailor.generating')).toBeNull();

      await act(async () => {
        rejectN1?.(new Error('STALE rejection computed against the OLD profile'));
      });

      expect(screen.queryByText(/STALE rejection computed against the OLD profile/)).toBeNull();
      expect(screen.queryByRole('button', { name: /tailor\.tryAgain/ })).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull();
    });

    it('Extract: profile content changes (major CS -> ECE, resume_text unchanged) while N1 is pending and NO N2 is ever issued — the stale Extract must be invalidated: extracting recovers immediately, and N1\'s late settle must not write a bullet computed against the old profile into the draft or storage', async () => {
      let resolveN1: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const sharedResumeText = 'Research Assistant\nDid a bunch of things';
      const profileA = makeProfile({ major: 'CS', resume_text: sharedResumeText });
      const { rerender } = render(<TailorModal {...baseProps} profile={profileA} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.extracting')).toBeTruthy();

      const profileB = makeProfile({ major: 'ECE', resume_text: sharedResumeText }); // heuristicPrefill is IDENTICAL — only `major` moved
      rerender(<TailorModal {...baseProps} profile={profileB} />);
      expect(screen.queryByText('tailor.extracting')).toBeNull(); // the stale Extract is invalidated even though heuristicPrefill never changed

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      const freshValue = textarea.value;

      await act(async () => {
        resolveN1?.({ method: 'ai', bullets: ['STALE bullet computed against the OLD profile'] });
      });

      expect(textarea.value).toBe(freshValue); // untouched by N1's late, profile-stale result
      expect(storedDraftText(DRAFT_KEY)).not.toBe('STALE bullet computed against the OLD profile');
    });

    it('a same-content profile re-render (a brand NEW object, identical field values — e.g. a parent re-fetch that resolves to the same data) must NOT invalidate an in-flight Generate: this is not a real context change', async () => {
      let resolveN: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      // A fresh object, but every field matches makeProfile()'s defaults —
      // fingerprinting must compare CONTENT, not object identity.
      rerender(<TailorModal {...baseProps} profile={makeProfile()} />);
      expect(screen.getByText('tailor.generating')).toBeTruthy(); // still pending, untouched by the no-op re-render

      await act(async () => {
        resolveN?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'still valid despite same-content rerender', source_evidence: 'x', source_index: 0 }],
        });
      });

      await waitFor(() =>
        expect(screen.getAllByText(fullText('still valid despite same-content rerender')).length).toBeGreaterThanOrEqual(1),
      );
      expect(screen.getByText('tailor.methodAi')).toBeTruthy();
    });

    it('a same-content profile re-render with a DIFFERENT property insertion order (same fields, reversed) must NOT invalidate an in-flight Generate — the fingerprint must be canonical (key-order-independent), not a naive JSON.stringify', async () => {
      let resolveN: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN = r; }));

      const profile = makeProfile();
      const { rerender } = render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      // Exact same key/value pairs as `profile`, but with property
      // insertion order reversed — e.g. what a backend re-fetch or a merge
      // step could plausibly produce for semantically-identical data. A
      // naive `JSON.stringify(profile)` fingerprint is order-sensitive and
      // would treat this as a genuine content change.
      const reordered = Object.fromEntries(Object.entries(profile).reverse()) as ProfileData;
      rerender(<TailorModal {...baseProps} profile={reordered} />);
      expect(screen.getByText('tailor.generating')).toBeTruthy(); // still pending, untouched by the reorder

      await act(async () => {
        resolveN?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'valid despite reordered-content rerender', source_evidence: 'x', source_index: 0 }],
        });
      });

      await waitFor(() =>
        expect(screen.getAllByText(fullText('valid despite reordered-content rerender')).length).toBeGreaterThanOrEqual(1),
      );
      expect(screen.getByText('tailor.methodAi')).toBeTruthy();
    });

    // Tail3: the existing tests in this describe only ever vary `major` or
    // `resume_text` — the two fields tailorResume()/the extract heuristic
    // directly consume. canonicalFingerprint is supposed to hash the WHOLE
    // profile (see its call site: `canonicalFingerprint(profile)`, not some
    // hand-picked subset), so a regression that narrowed it to just
    // `{major, resume_text}` would pass every test above and still silently
    // let a stale Generate/Extract survive a skills/research_interests
    // change. `skills` is additionally a NESTED array-of-objects — proving
    // this invalidates also exercises canonicalFingerprint's recursion into
    // array elements, not just its top-level key handling.
    it('Generate: skills/research_interests change (major & resume_text held constant) while N1 is pending — the fingerprint must react to every field, including nested ones, not just major/resume_text', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const profileA = makeProfile({
        major: 'CS',
        resume_text: '',
        research_interests: 'machine learning',
        skills: [{ name: 'Python', level: 'experienced' }],
      });
      const { rerender } = render(<TailorModal {...baseProps} profile={profileA} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      const profileB = makeProfile({
        major: 'CS', // unchanged
        resume_text: '', // unchanged
        research_interests: 'computer vision', // changed
        skills: [{ name: 'Rust', level: 'beginner' }], // changed, and nested inside an array
      });
      rerender(<TailorModal {...baseProps} profile={profileB} />);
      expect(screen.queryByText('tailor.generating')).toBeNull(); // invalidated even though major/resume_text never moved

      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE result computed against the OLD skills/interests', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE result computed against the OLD skills/interests'))).toBeNull();
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull();
    });
  });

  describe('C1-R2B: ownerScopeKey switching mid-flight (no unmount) invalidates a pending Generate/Extract the same way a profile-content change does', () => {
    it('Generate: ownerScopeKey switches from U1 to U2 while N1 is pending, isOpen never flips false — loading recovers immediately, and N1\'s late result must never render into U2\'s session', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);
      expect(screen.queryByText('tailor.generating')).toBeNull(); // the stale Generate is invalidated the moment the owner scope moves

      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE result computed under the OLD owner', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE result computed under the OLD owner'))).toBeNull();
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull(); // no re-flip from N1's guarded finally
    });

    it('Extract: ownerScopeKey switches from U1 to U2 while N1 is pending, isOpen never flips false — extracting recovers immediately, and N1\'s late bullets must never be written under EITHER owner\'s key', async () => {
      let resolveN1: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      const { rerender } = render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.extracting')).toBeTruthy();

      const setItemSpy = vi.spyOn(window.localStorage, 'setItem');
      rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={profile} />);
      expect(screen.queryByText('tailor.extracting')).toBeNull(); // invalidated the moment the owner scope moves

      await act(async () => {
        resolveN1?.({ method: 'ai', bullets: ['STALE bullet computed under the OLD owner'] });
      });

      const badCalls = setItemSpy.mock.calls.filter(([, value]) => storedValueText(value) === 'STALE bullet computed under the OLD owner');
      expect(badCalls).toEqual([]);
      expect(storedDraftText(DRAFT_KEY)).not.toBe('STALE bullet computed under the OLD owner');
      expect(storedDraftText(DRAFT_KEY_OWNER2)).not.toBe('STALE bullet computed under the OLD owner');
    });
  });

  describe('C1-R2B: ownerReady dropping mid-flight (no owner switch, no close) invalidates a pending Generate the same way — a background load hiccup, not just an identity switch, must supersede in-flight work', () => {
    it('Generate: ownerReady flips true->false while N1 is pending, ownerScopeKey/opportunityId/isOpen all UNCHANGED — loading recovers immediately, and N1\'s late result must never render', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet one' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));
      expect(screen.getByText('tailor.generating')).toBeTruthy();

      rerender(<TailorModal {...baseProps} ownerReady={false} profile={makeProfile()} />);
      expect(screen.queryByText('tailor.generating')).toBeNull(); // invalidated the moment readiness drops, with no other prop changing

      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE result computed while owner briefly went not-ready', source_evidence: 'x', source_index: 0 }],
        });
      });

      expect(screen.queryByText(fullText('STALE result computed while owner briefly went not-ready'))).toBeNull();
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
      expect(screen.queryByText('tailor.generating')).toBeNull();
    });
  });

  describe('C1-R2B: combined identity-switch privacy proof (a REAL unmount, mirroring MatchList\'s remount-on-identity-change) and same-uid preservation', () => {
    it('deferred Extract crossing a real U1->U2 unmount: U1 starts an extract, the instance unmounts (a real identity switch), U1\'s extract resolves LATE — a fresh U2 instance for the SAME opportunity stays completely clean', async () => {
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER);
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      const { unmount } = render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      // The real identity switch: MatchList's identityGeneration-keyed
      // Fragment tears this whole subtree down.
      unmount();
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER2);

      // U1's extract finally resolves, AFTER the unmount.
      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['STALE U1 extracted bullet'] });
      });

      // A fresh U2 instance opens the SAME opportunity.
      render(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={profile} />);
      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).toBe(''); // no trace of U1's stale extract — clean
      expect(storedDraftText(DRAFT_KEY_OWNER2)).toBeNull();
    });

    it('deferred Extract crossing a real U1->U2 unmount, WITH an explicit post-unmount identity sweep of U1\'s key (mirrors identity-owner.ts\'s real USER_SCOPED_PREFIXES cleanup): U1\'s stale extract resolving AFTER the sweep must not resurrect the just-cleaned key', async () => {
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER);
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      const { unmount } = render(<TailorModal {...baseProps} profile={profile} />);
      // U1 has a real draft of their own, saved under their scoped key,
      // BEFORE ever touching Extract — this is what the real sweep has
      // something to clean up.
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
        target: { value: 'U1 own draft before extracting' },
      });
      await waitFor(() => expect(storedDraftText(DRAFT_KEY)).toBe('U1 own draft before extracting'));

      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      // The real identity switch: MatchList's identityGeneration-keyed
      // Fragment tears this whole subtree down...
      unmount();
      // ...and identity-owner.ts's own USER_SCOPED_PREFIXES sweep runs on a
      // real owner switch, explicitly removing every key under U1's scope
      // (this component's own doc comments call this out as the mechanism
      // that eventually cleans up an owner-scoped key — it is simulated
      // here directly rather than by importing that module, since this is
      // TailorModal's own storage-write contract under test, not the
      // sweep's matching logic).
      window.localStorage.removeItem(DRAFT_KEY);
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER2);

      // U1's extract finally resolves, AFTER both the unmount AND the sweep.
      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['STALE bullet that must not resurrect the swept key'] });
      });

      // The swept key must stay swept — a mount-awareness regression would
      // have this stale `saveDraft` call recreate it with stale content,
      // silently undoing the sweep's own cleanup.
      expect(storedDraftText(DRAFT_KEY)).toBeNull();
      // And it must never have landed under U2's key either — the closure
      // captured ctx.ownerScopeKey as OWNER at call time, not whatever
      // ownerScopeKey happens to be live when the promise settles.
      expect(storedDraftText(DRAFT_KEY_OWNER2)).toBeNull();
    });

    it('deferred Generate crossing a real U1->U2 unmount: U1\'s stale AI result must never appear for a fresh U2 instance on the SAME opportunity', async () => {
      let resolveN1: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN1 = r; }));

      const { unmount } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'U1 bullet' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      unmount(); // real identity switch — the whole subtree is torn down

      await act(async () => {
        resolveN1?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'STALE U1 generate result', source_evidence: 'x', source_index: 0 }],
        });
      });

      // A fresh U2 instance, same opportunity.
      render(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);
      expect(screen.queryByText(fullText('STALE U1 generate result'))).toBeNull();
      expect(screen.queryByText('tailor.methodAi')).toBeNull();
      expect(screen.getByText('tailor.noBulletsYet')).toBeTruthy(); // U2's genuinely fresh, empty state
    });

    it('a same-uid re-observation (isOpen/opportunityId/ownerScopeKey/ownerReady all UNCHANGED — e.g. TOKEN_REFRESHED bubbling down) must NOT invalidate an in-flight Generate: it resolves and applies normally', async () => {
      let resolveN: ((v: TailorResponse) => void) | undefined;
      mockTailorResume.mockReturnValueOnce(new Promise((r) => { resolveN = r; }));

      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'bullet' } });
      fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
      await waitFor(() => expect(mockTailorResume).toHaveBeenCalledTimes(1));

      // A benign re-render with every identity-relevant prop value IDENTICAL
      // — mirrors a same-uid auth re-observation propagating down as a
      // same-value prop update, not a real transition.
      rerender(<TailorModal {...baseProps} profile={makeProfile()} />);
      expect(screen.getByText('tailor.generating')).toBeTruthy(); // still pending, untouched

      await act(async () => {
        resolveN?.({
          method: 'ai',
          warnings: [],
          tailored_bullets: [{ text: 'still valid result', source_evidence: 'x', source_index: 0 }],
        });
      });

      await waitFor(() => expect(screen.getAllByText(fullText('still valid result')).length).toBeGreaterThanOrEqual(1));
      expect(screen.getByText('tailor.methodAi')).toBeTruthy();
    });
  });

  describe('C1-R2B: a manual draft edit invalidates a pending Extract (latest user intent wins)', () => {
    it('Extract pending, user types a manual edit, THEN Extract resolves: the manual text wins in both the textarea and storage', async () => {
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(screen.getByText('tailor.extracting')).toBeTruthy(); // spinner showing
      fireEvent.change(textarea, { target: { value: 'my own fresher typing' } });

      // The spinner/button recovers IMMEDIATELY on the manual edit itself —
      // not only once the (now-invalidated) extract eventually resolves.
      // Without the synchronous setExtracting(false) at the edit site, the
      // invalidated extract's own guarded finally correctly skips clearing
      // it (stillCurrent() is false), which would otherwise leave this
      // stuck true forever.
      expect(screen.queryByText('tailor.extracting')).toBeNull();
      expect(screen.getByRole('button', { name: /tailor\.extractFromResume/ })).not.toBeDisabled();

      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['stale extracted bullet'] });
      });

      expect(textarea.value).toBe('my own fresher typing'); // manual intent wins
      expect(screen.queryByText('tailor.extracting')).toBeNull(); // still recovered after the late resolve
      await waitFor(() => expect(storedDraftText(DRAFT_KEY)).toBe('my own fresher typing'));
    });

    it('Extract pending, user clicks "Clear draft", THEN Extract resolves: the cleared (empty) draft is not resurrected', async () => {
      window.localStorage.setItem(DRAFT_KEY, 'a previously saved draft');
      let resolveExtract: ((v: { method: string; bullets: string[] }) => void) | undefined;
      mockExtractResumeBullets.mockReturnValueOnce(new Promise((r) => { resolveExtract = r; }));

      const profile = makeProfile({ resume_text: 'Research Assistant\nDid a bunch of things' });
      render(<TailorModal {...baseProps} profile={profile} />);
      fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
      await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));

      fireEvent.click(screen.getByRole('button', { name: /tailor\.clearDraftAria/ }));
      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).toBe('');

      await act(async () => {
        resolveExtract?.({ method: 'ai', bullets: ['stale extracted bullet'] });
      });

      expect(textarea.value).toBe(''); // still cleared — extract's stale result did not resurrect it
      expect(storedDraftText(DRAFT_KEY)).toBe('');
    });
  });

  describe('C1-R2B: legacy (pre-owner-scoping) drafts are NEVER read, shown, or migrated — not even with a matching LOCAL_IDENTITY_OWNER marker', () => {
    it('a legacy opp-only draft is never surfaced, even when the marker matches ownerScopeKey exactly — matching a marker is not unforgeable proof of ownership (multi-tab/delayed-write residual risk), so it is never trusted', async () => {
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER);
      window.localStorage.setItem(LEGACY_DRAFT_KEY, 'legacy content — must never surface');

      render(<TailorModal {...baseProps} profile={makeProfile()} />);

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).toBe(''); // heuristic prefill is empty — legacy content never read
      expect(window.localStorage.getItem(LEGACY_DRAFT_KEY)).toBe('legacy content — must never surface'); // untouched — never migrated, never deleted
      expect(storedDraftText(DRAFT_KEY)).toBe(''); // fresh empty v2, never the ownerless text
    });

    it('a DELAYED legacy write — a stale U1 tab writing the old opp-only key AFTER the LOCAL_IDENTITY_OWNER marker has already moved to U2 — is never shown or migrated to U2', async () => {
      // The marker already reflects U2 (the current, confirmed owner)...
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER2);
      // ...but a stale U1 browser tab, unaware of the switch, only now gets
      // around to writing the pre-scoping legacy key. A marker-match check
      // alone cannot distinguish this from a genuinely-U2 write — which is
      // exactly why this component never attempts that check at all.
      window.localStorage.setItem(LEGACY_DRAFT_KEY, 'U1 content written AFTER U2 took over');

      render(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);

      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea.value).toBe(''); // U1's delayed write never surfaces for U2
      expect(window.localStorage.getItem(LEGACY_DRAFT_KEY)).toBe('U1 content written AFTER U2 took over'); // left exactly as-is
      expect(storedDraftText(DRAFT_KEY_OWNER2)).toBeNull(); // never claimed into U2's scoped key
    });

    it('a null ownerScopeKey never persists anything — the draft is ephemeral (in-memory only)', async () => {
      render(<TailorModal {...baseProps} ownerScopeKey={null} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
        target: { value: 'typed while unresolved' },
      });

      await waitFor(() => {
        // No key under the tailor-draft prefix was ever created.
        for (let i = 0; i < window.localStorage.length; i += 1) {
          const key = window.localStorage.key(i);
          expect(key?.includes('ofe_tailor_draft_')).toBe(false); // also generation-prefixed keys
        }
      });
    });

    it('U1 and U2 opening the SAME opportunity never see each other\'s draft', async () => {
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER);
      const { unmount } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
      fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), {
        target: { value: 'owner-1 private bullets' },
      });
      await waitFor(() => expect(storedDraftText(DRAFT_KEY)).toBe('owner-1 private bullets'));
      unmount();

      // U2 — a different owner, same opportunity, a genuinely fresh instance
      // (mirrors the real remount-on-identity-change wiring in MatchList).
      window.localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, OWNER2);
      render(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);
      const textarea2 = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      expect(textarea2.value).toBe(''); // U1's draft never surfaces for U2
      expect(storedDraftText(DRAFT_KEY_OWNER2)).toBeNull();
      // U1's own draft is still exactly where U1 left it.
      expect(storedDraftText(DRAFT_KEY)).toBe('owner-1 private bullets');
    });
  });

  describe('C1-R2B: ownerScopeKey changing on an ALREADY-OPEN modal (isOpen never flips false) must never leak a draft cross-owner', () => {
    it('U1 text never crosses a scope-only U2 change; U2 draft is readable only after real owner confirmation and reopening', async () => {
      const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />); // U1, isOpen=true throughout
      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      fireEvent.change(textarea, { target: { value: 'U1 PRIVATE draft' } });
      await waitFor(() => expect(storedDraftText(DRAFT_KEY)).toBe('U1 PRIVATE draft'));
      // Initial SHA binding is an independent, legitimate U1 save. Observe
      // scope switching only after that persisted state is complete; text
      // persistence alone can precede the binding's passive effect.
      await waitFor(() => {
        const entry = readUserScopedEntry(DRAFT_KEY);
        expect(entry.status).toBe('present');
        if (entry.status === 'present') expect(JSON.parse(entry.value).origin.binding).not.toBeNull();
      });

      // U2's own draft already exists in storage — proves the UI ends up
      // showing U2's real content, not merely "not U1's".
      window.localStorage.setItem(DRAFT_KEY_OWNER2, 'U2 own draft');

      // Spy on the FULL call history of setItem/removeItem — a final-state
      // check alone is not enough here: React's act()-wrapped rerender
      // flushes the reset effect's cascading setDraft() synchronously
      // BEFORE returning control to this test, so a transient wrong write
      // from the FIRST effect-flush pass would already be silently
      // overwritten by a correct one from the SECOND pass by the time any
      // post-rerender assertion runs — self-healing in a way that would
      // mask exactly the race this test exists to catch. Recording every
      // call is the only way to prove the wrong write never happened at
      // all, not merely that it didn't survive.
      const setItemSpy = vi.spyOn(window.localStorage, 'setItem');

      // The owner switches — isOpen is NEVER flipped false here, unlike
      // MatchList's remount-by-key wiring. This is the exact race the
      // lastPersistedContextRef guard exists for: the reset effect and the
      // persist effect both fire in this SAME commit, and the persist
      // effect's `draft` closure is still "U1 PRIVATE draft" at the moment
      // it runs.
      rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);

      // The definitive assertion: across EVERY setItem call made during
      // this whole rerender (including any cascading follow-up renders),
      // U2's key was never once paired with U1's text.
      const badCalls = setItemSpy.mock.calls.filter(
        ([key, value]) => key.endsWith(DRAFT_KEY_OWNER2) && storedValueText(value) === 'U1 PRIVATE draft',
      );
      expect(badCalls).toEqual([]);
      // U1's own key was also never touched by U2's arrival, at any point.
      const u1KeyTouched = setItemSpy.mock.calls.some(([key]) => key.endsWith(DRAFT_KEY));
      expect(u1KeyTouched).toBe(false);

      // A prop is not authentication: no foreign draft is readable yet and
      // no component write touched either owner's stored text.
      expect(storedDraftText(DRAFT_KEY)).toBe('U1 PRIVATE draft');
      expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('');
      expect(storedDraftText(DRAFT_KEY_OWNER2)).toBe('U2 own draft');
      await act(async () => { advanceOwnerEpoch(OWNER2); await syncLocalIdentityOwner(OWNER2); });
      // Seed U2's own legacy slot after the real generation sweep, then reopen
      // as hosts do. The old U1 instance cannot authorize this read by itself.
      window.localStorage.setItem(DRAFT_KEY_OWNER2, 'U2 own draft');
      rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} isOpen={false} profile={makeProfile()} />);
      rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);
      await waitFor(() => expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('U2 own draft'));
      expect(setItemSpy.mock.calls.filter(([key, value]) =>
        key.endsWith(DRAFT_KEY_OWNER2) && storedValueText(value) === 'U1 PRIVATE draft')).toEqual([]);
    });

    it.each(['before', 'after'] as const)('initial SHA completing %s the U2 prop commit never authorizes a cross-owner write', async completion => {
      const nativeDigest = crypto.subtle.digest.bind(crypto.subtle);
      const pending: Array<{ release: () => void; result: Promise<ArrayBuffer> }> = [];
      const digest = vi.spyOn(crypto.subtle, 'digest').mockImplementation((algorithm, data) => {
        let release!: () => void;
        const gate = new Promise<void>(resolve => { release = resolve; });
        const result = gate.then(() => nativeDigest(algorithm, data));
        pending.push({ release, result });
        return result;
      });
      try {
        const { rerender } = render(<TailorModal {...baseProps} profile={makeProfile()} />);
        fireEvent.change(screen.getByPlaceholderText('tailor.bulletsPlaceholder'), { target: { value: 'U1 PRIVATE draft' } });
        await waitFor(() => expect(storedDraftText(DRAFT_KEY)).toBe('U1 PRIVATE draft'));
        await waitFor(() => expect(digest).toHaveBeenCalledTimes(3));
        const initial = pending.splice(0, 3);
        const finishInitialBinding = async () => {
          await act(async () => {
            initial.forEach(item => item.release());
            await Promise.all(initial.map(item => item.result));
          });
        };
        if (completion === 'before') {
          await finishInitialBinding();
          await waitFor(() => {
            const entry = readUserScopedEntry(DRAFT_KEY);
            expect(entry.status).toBe('present');
            if (entry.status === 'present') expect(JSON.parse(entry.value).origin.binding).not.toBeNull();
          });
        }
        window.localStorage.setItem(DRAFT_KEY_OWNER2, 'U2 own draft');
        const setItemSpy = vi.spyOn(window.localStorage, 'setItem');
        rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={makeProfile()} />);
        // The U2 prop commit has happened, but props alone still do not
        // establish authenticated U2 authority or license reading its draft.
        expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('');
        if (completion === 'after') await finishInitialBinding();
        expect(setItemSpy.mock.calls.filter(([key]) => key.endsWith(DRAFT_KEY))).toEqual([]);
        expect(setItemSpy.mock.calls.filter(([key, value]) =>
          key.endsWith(DRAFT_KEY_OWNER2) && storedValueText(value) === 'U1 PRIVATE draft')).toEqual([]);
        expect(storedDraftText(DRAFT_KEY)).toBe('U1 PRIVATE draft');
        expect(storedDraftText(DRAFT_KEY_OWNER2)).toBe('U2 own draft');
        expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue('');
      } finally { digest.mockRestore(); }
    });

    it('same scenario but U2 has NO existing draft — U2 sees the heuristic prefill (or empty), and setItem is NEVER called with U2\'s key paired with U1\'s text at any point', async () => {
      const profile = makeProfile();
      const { rerender } = render(<TailorModal {...baseProps} profile={profile} />);
      const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
      fireEvent.change(textarea, { target: { value: 'another U1 secret' } });
      await waitFor(() => expect(storedDraftText(DRAFT_KEY)).toBe('another U1 secret'));

      const setItemSpy = vi.spyOn(window.localStorage, 'setItem');
      rerender(<TailorModal {...baseProps} ownerScopeKey={OWNER2} profile={profile} />);

      const badCalls = setItemSpy.mock.calls.filter(
        ([key, value]) => key.endsWith(DRAFT_KEY_OWNER2) && storedValueText(value) === 'another U1 secret',
      );
      expect(badCalls).toEqual([]);

      await waitFor(() => expect(screen.getByPlaceholderText('tailor.bulletsPlaceholder')).toHaveValue(''));
      expect(storedDraftText(DRAFT_KEY_OWNER2)).toBeNull();
      expect(storedDraftText(DRAFT_KEY)).toBe('another U1 secret'); // U1's own draft untouched
    });
  });
});

describe('W13 target isolation + draft staleness', () => {
  it('drops a tailor response stamped for a different target', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      opportunity_id: 'opp-SOMEONE-ELSE',
      tailored_bullets: [
        { text: 'Leaked bullet', source_evidence: 'Python', source_index: 0 },
      ],
    } as TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder');
    fireEvent.change(textarea, { target: { value: 'orig one' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() => expect(mockTailorResume).toHaveBeenCalled());
    // The mismatched response must never render as this target's result.
    expect(screen.queryByText(fullText('Leaked bullet'))).toBeNull();
  });

  it('accepts a tailor response echoing the current target', async () => {
    mockTailorResume.mockResolvedValueOnce({
      method: 'ai',
      warnings: [],
      opportunity_id: 'opp-123',
      tailored_bullets: [
        { text: 'Correct-target bullet', source_evidence: 'Python', source_index: 0 },
      ],
    } as TailorResponse);

    render(<TailorModal {...baseProps} profile={makeProfile()} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder');
    fireEvent.change(textarea, { target: { value: 'orig one' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));

    await waitFor(() =>
      expect(screen.getByText(fullText('Correct-target bullet'))).toBeTruthy(),
    );
  });

  it('flags a restored draft whose resume sig no longer matches', async () => {
    // Owner-scoped key: the branch's privacy contract never reads the
    // legacy unscoped slot (see the C1-R2B suite above), so W13's staleness
    // flag applies to drafts in the CURRENT owner's namespace.
    window.localStorage.setItem(
      DRAFT_KEY,
      encodeDraft(createDraft(OWNER, 'opp-123', 'old bullet draft', 'manual',
        await createBinding(makeProfile({ resume_text: 'old resume source' }), publicTarget(), 'w14.1'))),
    );
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: 'a brand new resume text' })} />);
    expect(await screen.findByTestId('tailor-stale-draft')).toBeTruthy();
  });

  it('makes no staleness claim for legacy plain-string drafts', async () => {
    window.localStorage.setItem(DRAFT_KEY, 'legacy draft line');
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: 'whatever text' })} />);
    expect(screen.getByText('tailor.draftRestored')).toBeTruthy();
    expect(screen.queryByTestId('tailor-stale-draft')).toBeNull();
    expect(await screen.findByText('tailor.draftUnknown')).toBeTruthy();
  });
});


describe('resume processing disclosure', () => {
  it('shows long-input bounds before extraction and mixed coverage afterward', async () => {
    const profile = makeProfile({ resume_text: 'x'.repeat(8_100) });
    mockExtractResumeBullets.mockResolvedValue({
      method: 'mixed', bullets: ['Final source experience'], warnings: ['bullet_selection_limited'],
      processing: {
        input_characters: 8_100, ai_chunks: 1, heuristic_chunks: 1,
        chunks: [{ start: 0, end: 8_000, method: 'ai' }, { start: 8_000, end: 8_100, method: 'heuristic' }],
      },
    });
    render(<TailorModal {...baseProps} profile={profile} />);
    expect(screen.getByText('resume.processingLong')).toBeInTheDocument();
    expect(mockExtractResumeBullets).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /tailor.extractFromResume/ }));
    await waitFor(() => expect(screen.getByText('resume.processingCoverage:1|2|1')).toBeInTheDocument());
    expect(screen.getByText('resume.processingSelectionLimited')).toBeInTheDocument();
    expect(mockExtractResumeBullets).toHaveBeenCalledWith(profile.resume_text, { expectedPipelineVersion: 'w14.1' });
  });

  it('keeps the current draft and shows failure when a long extraction is rejected', async () => {
    mockExtractResumeBullets.mockRejectedValue(new Error('input rejected'));
    render(<TailorModal {...baseProps} profile={makeProfile({ resume_text: 'x'.repeat(8_100) })} />);
    const textarea = screen.getByPlaceholderText('tailor.bulletsPlaceholder') as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: 'My current draft' } });
    fireEvent.click(screen.getByRole('button', { name: /tailor.extractFromResume/ }));
    await waitFor(() => expect(screen.getByText('resume.extractionFailed')).toBeInTheDocument());
    expect(textarea.value).toBe('My current draft');
  });
});

describe('TailorModal and the usage ledger', () => {
  const on = (resume: number) => ({ gift: { email: 3, resume, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
    balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [] });
  const receipt = (options: { usage: { actionId: string; onReceipt: (value: unknown) => void } }, outcome: string) =>
    options.usage.onReceipt({ actionId: options.usage.actionId, outcome, source: 'gift', cents: 0 });
  const line = () => screen.getByTestId('tailor-ai-usage');
  const open = async (opportunityId: string) => {
    render(<TailorModal {...baseProps} opportunityId={opportunityId} target={publicTarget(opportunityId)} profile={makeProfile({ resume_text: '- Built a parser in Python' })} />);
    await waitFor(() => expect(screen.getByRole('button', { name: /tailor\.generate/ })).toBeEnabled());
  };
  it('reading the résumé and rewriting it share one action; only a rewritten line is counted', async () => {
    mockGetAiUsage.mockResolvedValue(on(1));
    mockExtractResumeBullets.mockImplementation(async (_text, options) => { receipt(options, 'released'); return { bullets: ['Built a parser in Python'], method: 'ai' }; });
    const answer = (status: 'kept' | 'rewritten') => async (_p: unknown, _id: unknown, _b: unknown, options: Parameters<typeof receipt>[0]) => {
      if (status === 'rewritten') mockGetAiUsage.mockResolvedValue(on(0));
      receipt(options, status === 'kept' ? 'released' : 'charged');
      return { method: 'ai', warnings: [], tailored_bullets: [{ text: 'Built a Python parser', source_index: 0, source_evidence: 'Built a parser in Python', status }] };
    };
    mockTailorResume.mockImplementationOnce(answer('kept')).mockImplementationOnce(answer('rewritten'));
    await open('opp-ledger-1');
    await waitFor(() => expect(line()).toHaveTextContent('Uses your last free résumé this month.'));
    fireEvent.click(screen.getByRole('button', { name: /tailor\.extractFromResume/ }));
    await waitFor(() => expect(mockExtractResumeBullets).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: /tailor\.generate/ })).toBeEnabled());
    expect(line()).toHaveTextContent('Uses your last free résumé this month.');
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
    await waitFor(() => expect(line()).toHaveTextContent('No line was rewritten, so nothing was used.'));
    fireEvent.click(screen.getByRole('button', { name: /tailor\.regenerate/ }));
    await waitFor(() => expect(line()).toHaveTextContent('Used your last free résumé this month.'));
    const ids = [mockExtractResumeBullets.mock.calls[0][1], ...mockTailorResume.mock.calls.map((call) => call[3])].map(({ usage }) => usage.actionId);
    expect(new Set(ids).size).toBe(1);
  });
  it('a refusal is said by the button and never as a failed rewrite', async () => {
    mockGetAiUsage.mockResolvedValue(on(1));
    mockTailorResume.mockRejectedValueOnce(Object.assign(new Error('server text'), { code: 'AI_LEDGER_UNAVAILABLE', status: 503 }));
    await open('opp-ledger-2');
    await waitFor(() => expect(line()).toHaveTextContent('free résumé'));
    fireEvent.click(screen.getByRole('button', { name: /tailor\.generate/ }));
    await waitFor(() => expect(line()).toHaveTextContent('Your AI allowance could not be checked, so AI writing cannot run right now. Try again shortly.'));
    expect(screen.queryByText('server text')).toBeNull();
    expect(screen.queryByText('tailor.tryAgain')).toBeNull();
  });
});

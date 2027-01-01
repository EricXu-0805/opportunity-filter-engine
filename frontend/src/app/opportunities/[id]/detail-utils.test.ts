import { afterEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/i18n/translate';
import type { Opportunity } from '@/lib/types';
import {
  allowsProfessorFraming,
  cleanCompensation,
  currentFacts,
  deadlineCountdown,
  friendlyLabel,
  noDeadlineKind,
  splitDescription,
} from './detail-utils';
import type { TFunc } from './types';

const t: TFunc = (key) => key;

describe('friendlyLabel', () => {
  it('returns the common.yes key for "yes"', () => {
    expect(friendlyLabel('yes', t)).toBe('common.yes');
  });

  it('returns the common.no key for "no"', () => {
    expect(friendlyLabel('no', t)).toBe('common.no');
  });

  it('returns the common.notSpecified key for "unknown"', () => {
    expect(friendlyLabel('unknown', t)).toBe('common.notSpecified');
  });

  it('returns the raw string for any other value', () => {
    expect(friendlyLabel('weekly', t)).toBe('weekly');
    expect(friendlyLabel('Strong', t)).toBe('Strong');
  });

  it('does not translate the empty string', () => {
    expect(friendlyLabel('', t)).toBe('');
  });
});

describe('cleanCompensation', () => {
  it('passes a clean short value through untouched', () => {
    expect(cleanCompensation('$5,000')).toBe('$5,000');
    expect(cleanCompensation('Stipend provided')).toBe('Stipend provided');
    expect(cleanCompensation('Unpaid')).toBe('Unpaid');
  });

  it('extracts the dollar amount from a scraped metadata blob', () => {
    const blob =
      '(40 hours/week maximum) and provides a stipend and housing allowance. Students ' +
      'awarded | d housing allowance. Students awarded a paid fellowship are responsible ' +
      'for securing | Science & Technology Duration 10 weeks Compensation $7,000 ' +
      'Citizenship Requirement No Citiz';
    expect(cleanCompensation(blob)).toBe('$7,000');
  });

  it('extracts a qualitative value when there is no dollar amount', () => {
    const blob =
      '& Behavior Duration Varies Compensation Paid Program Citizenship Requirement No Citi | ial Sciences & Behavior';
    expect(cleanCompensation(blob)).toBe('Paid Program');
  });

  it('returns empty when the blob has no usable pay value (caller falls back)', () => {
    expect(
      cleanCompensation('Some Department Duration 8 weeks Citizenship Requirement US Citiz | x'),
    ).toBe('');
  });

  it('handles missing input', () => {
    expect(cleanCompensation(undefined)).toBe('');
    expect(cleanCompensation('')).toBe('');
    expect(cleanCompensation(null)).toBe('');
  });
});

describe('noDeadlineKind', () => {
  const meta = { is_active: true, confidence_score: 0.9 };

  it('classifies faculty records as profiles with no opening deadline', () => {
    expect(noDeadlineKind({ source_type: 'faculty_research', metadata: meta })).toBe('faculty');
    // Faculty beats the note: a directory profile has no listed opening
    // deadline, but that does not prove rolling recruitment.
    expect(
      noDeadlineKind({
        source_type: 'faculty_research',
        metadata: { ...meta, deadline_note: 'Rolling admissions' },
      }),
    ).toBe('faculty');
  });

  it('returns rolling only with scraped rolling evidence in deadline_note', () => {
    expect(
      noDeadlineKind({ source_type: 'campus_program', metadata: { ...meta, deadline_note: 'Rolling admissions' } }),
    ).toBe('rolling');
    expect(
      noDeadlineKind({ source_type: 'campus_program', metadata: { ...meta, deadline_note: 'Applications reviewed on a ROLLING basis' } }),
    ).toBe('rolling');
  });

  it('returns none when the blanket is_rolling default is the only signal', () => {
    expect(noDeadlineKind({ source_type: 'campus_program', metadata: meta })).toBe('none');
    expect(
      noDeadlineKind({ source_type: 'campus_program', metadata: { ...meta, deadline_note: 'See department page' } }),
    ).toBe('none');
    expect(noDeadlineKind({ metadata: meta })).toBe('none');
  });
});

describe('allowsProfessorFraming', () => {
  it('accepts professor-like ranks at any modifier', () => {
    expect(allowsProfessorFraming('Professor')).toBe(true);
    expect(allowsProfessorFraming('Assistant Professor')).toBe(true);
    expect(allowsProfessorFraming('Adjunct Professor')).toBe(true);
    expect(allowsProfessorFraming('associate professor of chemistry')).toBe(true);
  });

  it('does not grant the professor claim to an unknown rank', () => {
    // W11: the honorific is earned by a stated professor rank; unknown
    // stays neutral ("Draft Email", neutral works note).
    expect(allowsProfessorFraming(undefined)).toBe(false);
    expect(allowsProfessorFraming(null)).toBe(false);
    expect(allowsProfessorFraming('')).toBe(false);
    expect(allowsProfessorFraming('   ')).toBe(false);
  });

  it('rejects known non-professor ranks', () => {
    expect(allowsProfessorFraming('Senior Lecturer')).toBe(false);
    expect(allowsProfessorFraming('Research Scientist')).toBe(false);
    expect(allowsProfessorFraming('Instructor')).toBe(false);
    expect(allowsProfessorFraming('Professional Specialist')).toBe(false);
  });

  it('accepts abbreviated professor ranks', () => {
    expect(allowsProfessorFraming('Prof.')).toBe(true);
    expect(allowsProfessorFraming('Asst. Prof')).toBe(true);
  });
});

describe('currentFacts', () => {
  const en: TFunc = (key, vars) => translate('en', key, vars);
  const TRUTH = {
    listing_state: 'unknown', reference_only: false, actionable: true, accepting_state: 'unknown',
    reason_code: null, verified_at: '2026-07-22T07:01:58', expires_at: null,
  };
  const professor = (overrides: Record<string, unknown> = {}) => ({
    source_type: 'faculty_research', record_kind: 'faculty_contact', target_truth: TRUTH,
    last_seen_listed_at: '2026-12-28T10:00:00', faculty_availability_status: 'unknown', contact_email_status: 'sign_in_required',
    ...overrides,
  }) as unknown as Opportunity;
  const read = (opp: Opportunity, newestPaper: number | null = null, canWrite = true) => {
    const { facts, note } = currentFacts(opp, { newestPaper, canWrite, t: en });
    return { note, text: facts.map(({ label, value }) => `${label}: ${value}`) };
  };

  it('gives the day the school last listed a professor, the newest paper and what the page leaves out', () => {
    expect(read(professor(), 2026)).toEqual({
      text: [
        'On the department page: Last seen listed: 2026-12-28',
        'Newest paper on file: 2026',
        'Taking undergraduates?: We did not find this on the page. Ask in your email.',
      ],
      note: 'A listing date means the school still named this person on that day. It does not confirm they are on campus or have openings.',
    });
  });

  it('names the catalog a day came from, and only a well-formed edition', () => {
    expect(read(professor({ last_seen_listed_in: '2026-2027' })).text[0])
      .toBe('In the course catalog: Last seen listed: 2026-12-28, in the 2026-2027 course catalog');
    for (const edition of ['', 'this year', 2026, null]) {
      expect(read(professor({ last_seen_listed_in: edition })).text[0])
        .toBe('On the department page: Last seen listed: 2026-12-28');
    }
  });

  it('falls back to the day we read the page, without calling it a listing', () => {
    const { text, note } = read(professor({ last_seen_listed_at: null }));
    expect(text[0]).toBe('Last checked: Last verified: 2026-07-22');
    expect(note).toBeUndefined();
  });

  it('suggests asking by email only where there is an address to write to', () => {
    const asks = 'Taking undergraduates?: We did not find this on the page.';
    expect(read(professor({ contact_email_status: 'unavailable' })).text).toContain(asks);
    expect(read(professor(), null, false).text).toContain(asks);
    expect(read(professor({ faculty_availability_status: 'accepting_undergraduates' })).text.join()).not.toContain('undergraduates');
  });

  const listing = (overrides: Record<string, unknown>) => read({
    source_type: 'summer_program', record_kind: 'listing', url: 'https://www.example.edu/programs/1', target_truth: TRUTH, ...overrides,
  } as unknown as Opportunity);

  it('says where and when a program listing was read, and not to rely on it', () => {
    for (const source of ['uiuc_sro', 'ucb_urap_projects', 'ucsb_urca_projects', 'uw_research_programs', 'ucsd_labs', 'duke_external_research']) {
      const { text, note } = listing({ source });
      expect(text[0], source).toBe('Listing last read: 2026-07-22');
      expect(text[1], source).toMatch(/^Listed in: /);
      expect(note, source).toBe('We read this listing on example.edu. Check the program’s own page before you rely on a date or an amount.');
    }
  });

  it('names the list, not the linked page, where the list is all we read', () => {
    expect(listing({ source: 'simplify_internships' }).note)
      .toBe('This listing comes from Simplify Internships. Check the employer’s page before you rely on a date or an amount.');
    expect(listing({ source: 'nsf_reu' }).note)
      .toBe('This listing comes from NSF REU. Check the program’s own page before you rely on a date or an amount.');
    // A source nobody has looked at claims no reading either.
    for (const source of ['cmu_uro_projects', 'manual', 'a_new_source']) {
      expect(listing({ source }).note, source).not.toContain('We read');
    }
  });

  it('claims no reading of a program page with no day it was read on', () => {
    const { text, note } = listing({ source: 'uw_research_programs', target_truth: { ...TRUTH, verified_at: null } });
    expect(text.join()).not.toContain('last read');
    expect(note).toBe('This listing comes from UW Research Programs. Check the program’s own page before you rely on a date or an amount.');
  });
});

describe('deadlineCountdown', () => {
  const en: TFunc = (key, vars) => translate('en', key, vars);
  afterEach(() => vi.useRealTimers());
  it.each([
    ['2027-02-01', false, '31 days left'],
    ['2027-01-02', false, '1 day left'],
    ['2027-01-01', false, 'Due today'],
    ['2026-12-01', false, 'This date has passed.'],
    // A date we worked out ourselves is never counted down to, and never "passed".
    ['2027-02-01', true, 'This date is an estimate.'],
    ['2026-12-01', true, 'This date is an estimate.'],
    [null, false, null],
  ])('%s, estimated %s', (deadline, deadline_is_estimate, expected) => {
    vi.useFakeTimers({ now: new Date(2027, 0, 1, 12) });
    expect(deadlineCountdown({ deadline, deadline_is_estimate } as never, en)).toBe(expected);
  });
});

describe('splitDescription', () => {
  it('leaves a short text whole', () => {
    expect(splitDescription('One paragraph about a program.')).toBeNull();
    expect(splitDescription('a '.repeat(150))).toBeNull();
  });

  it('folds after the opening lines and loses nothing', () => {
    const lead = 'Students join a lab for ten weeks. '.repeat(6).trim();
    const rest = 'Projects and mentors follow here. '.repeat(20).trim();
    const parts = splitDescription(`${lead}\n\n${rest}`)!;
    expect(parts.lead).toBe(lead);
    expect(parts.rest).toBe(rest);
  });

  it('cuts one long line at the end of a sentence', () => {
    const text = 'This is one of many sentences in a single line. '.repeat(40).trim();
    const parts = splitDescription(text)!;
    expect(parts.lead.length).toBeLessThanOrEqual(701);
    expect(parts.lead.endsWith('.')).toBe(true);
    expect(`${parts.lead} ${parts.rest}`).toBe(text);
  });
});

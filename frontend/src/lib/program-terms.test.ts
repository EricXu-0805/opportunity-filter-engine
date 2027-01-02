import { describe, expect, it } from 'vitest';
import { translate } from '@/i18n/translate';
import type { Opportunity } from './types';
import { deadlineTerm, internationalTerm, payTerm } from './program-terms';

const t = (key: string, vars?: Record<string, string | number>) => translate('en', key, vars);
const NOW = new Date('2027-01-01T12:00:00Z');
const quote = { text: 'Applicants must be U.S. citizens.', source_url: 'https://program.example.edu', observed_at: '2026-12-29' };
const program = (facts: Record<string, unknown> = {}) => ({
  source: 'uiuc_sro', source_type: 'campus_program', eligibility: { international_friendly: 'unknown' }, ...facts,
}) as unknown as Opportunity;
const friendly = (international_friendly: string) => ({ eligibility: { international_friendly } });

describe('who may apply', () => {
  it('says "official page" only when the program\'s own page states it', () => {
    const listed = internationalTerm(program(friendly('no')), true, t)!;
    expect(listed.text).toContain('UIUC database, not checked');
    expect(listed.text).not.toContain('official page');
    const stated = internationalTerm(program({ ...friendly('no'), official_terms: { international: quote } }), true, t)!;
    expect(stated.text).toMatch(/ · official page$/);
    expect([listed.tone, stated.tone]).toEqual(['bad', 'bad']);
  });

  it('does not make the page\'s rule narrower or wider than its own words', () => {
    const official = (answer: string, text: string) => internationalTerm(
      program({ ...friendly(answer), official_terms: { international: { ...quote, text } } }), true, t)!;
    expect(official('no', 'domestic students (U.S. citizens, permanent residents, or non-U.S. citizens with DACA status)').text)
      .toBe('U.S. citizens, permanent residents and DACA students only · official page');
    expect(official('no', 'Be a citizen, permanent resident of the United States, or DACA/AB 540 student').text)
      .toBe('U.S. citizens, permanent residents and DACA/AB 540 students only · official page');
    const authorized = official('yes', 'Must be living in the United States and legally authorized to work in the United States.');
    expect(authorized).toEqual({ text: 'Must already be authorized to work in the U.S. · official page', tone: 'check' });
    expect(official('yes', 'international students with work authorization').text).toMatch(/^International students: yes/);
  });

  it('sends an intern to the employer and anyone else to the program', () => {
    expect(internationalTerm(program(), true, t)!.text).toMatch(/Ask the program\.$/);
    expect(internationalTerm(program({ opportunity_type: 'internship' }), true, t)!.text).toMatch(/Ask the employer\.$/);
  });

  it('calls our own reading a reading, never a rule', () => {
    for (const answer of ['yes', 'no']) {
      const term = internationalTerm(program({ ...friendly(answer), international_attribution: 'inferred' }), true, t)!;
      expect(term.text).toContain('our reading, not confirmed');
    }
  });

  it('does not turn a label about sponsorship into a citizenship rule', () => {
    const row = program({ source: 'simplify_internships', ...friendly('no'), international_basis: 'no_sponsorship' });
    expect(internationalTerm(row, true, t)!.text).not.toMatch(/citizens/i);
    expect(internationalTerm(row, false, t)).toBeNull();
  });

  it('tells a student who is not international only of a limit, and not in red', () => {
    expect(internationalTerm(program(friendly('yes')), false, t)).toBeNull();
    expect(internationalTerm(program(), false, t)).toBeNull();
    expect(internationalTerm(program(friendly('no')), false, t)!.tone).toBe('plain');
  });
});

describe('the deadline', () => {
  it('gives an estimated date as a month, past or near, with no countdown', () => {
    for (const deadline of ['2026-02-15', '2027-01-06']) {
      const term = deadlineTerm(program({ deadline, deadline_is_estimate: true }), 'en', t, NOW);
      expect(term.text).toMatch(/estimate/);
      expect(term.text).not.toMatch(/15|, 2027 ·|left|passed|\b6\b/i);
      expect(term.tone).toBe('plain');
    }
  });

  it('gives a stated date with who says so, and counts down within 30 days', () => {
    expect(deadlineTerm(program({ deadline: '2027-01-20' }), 'en', t, NOW).text)
      .toBe('Due Jan 20, 2027 · UIUC database, not checked · 19 days left');
    expect(deadlineTerm(program({ deadline: '2027-03-01', official_terms: { deadline: quote } }), 'en', t, NOW).text)
      .toBe('Due Mar 1, 2027 · official page');
    expect(deadlineTerm(program({ deadline: '2026-12-01' }), 'en', t, NOW).tone).toBe('bad');
  });

  it('says when there is none, and when applications are rolling', () => {
    expect(deadlineTerm(program(), 'en', t, NOW).text).toBe('No deadline on file');
    expect(deadlineTerm(program({ deadline_note_rolling: true }), 'en', t, NOW).text).toBe('Rolling');
    expect(deadlineTerm(program({ deadline: 'soon' }), 'en', t, NOW).text).toBe('No deadline on file');
  });
});

describe('the pay', () => {
  it('repeats the listing\'s amount, and marks an amount that is ours', () => {
    expect(payTerm(program({ compensation_details: '$7,000' }), t)).toBe('$7,000');
    expect(payTerm(program({ compensation_details: '$7,000', compensation_attribution: 'inferred' }), t)).not.toBe('$7,000');
  });

  it('does not read missing pay as unpaid', () => {
    expect(payTerm(program(), t)).not.toMatch(/unpaid/i);
    expect(payTerm(program({ paid: 'no' }), t)).toMatch(/unpaid/i);
  });
});

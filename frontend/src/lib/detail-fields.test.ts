import { describe, expect, it } from 'vitest';
import {
  BLOCK_FACETS, DETAIL_FACET_TOTAL, DETAIL_FIELD_NAMES, DETAIL_FIELDS_VERSION, FIELD_FACETS, readDate, readDetailFields,
} from './detail-fields';

function envelope(fields: Record<string, unknown>, version = DETAIL_FIELDS_VERSION) {
  return { detail_fields: { version, fields } };
}

describe('readDetailFields', () => {
  it('returns null — legacy sections, not "all confirmed" — when there is nothing to read', () => {
    expect(readDetailFields(undefined)).toBeNull();
    expect(readDetailFields({})).toBeNull();
    expect(readDetailFields({ detail_fields: null })).toBeNull();
    expect(readDetailFields(envelope({}, 'm03-v0'))).toBeNull();
    expect(readDetailFields({ detail_fields: 'm03-v1' })).toBeNull();
  });

  it('reports every field, and a missing field as unknown', () => {
    const fields = readDetailFields(envelope({}))!;
    expect(Object.keys(fields)).toEqual([...DETAIL_FIELD_NAMES]);
    for (const name of DETAIL_FIELD_NAMES) {
      expect(fields[name].state).toBe('unknown');
      expect(fields[name].facets.every((f) => f.truth.state === 'unknown')).toBe(true);
    }
  });

  it('reads source, inferred and unknown facets', () => {
    const fields = readDetailFields(envelope({
      funding: {
        state: 'inferred',
        explicit: { compensation: '$5,000' },
        inferred: { paid: { value: 'stipend', basis: 'collector_default' } },
        unknown: [],
        provenance: { source_url: 'https://example.edu/p', observed_at: '2026-09-01T00:00:00' },
      },
    }))!;
    const byFacet = Object.fromEntries(fields.funding.facets.map((f) => [f.facet, f.truth]));
    expect(byFacet.compensation).toEqual({ state: 'source', value: '$5,000' });
    expect(byFacet.paid).toEqual({ state: 'inferred', value: 'stipend', basis: 'collector_default' });
    expect(fields.funding.sourceUrl).toBe('https://example.edu/p');
    expect(fields.funding.observedAt).toBe('2026-09-01');
  });

  it('reads the page\'s sentence for a source facet only', () => {
    const quote = { text: 'Fellows receive a stipend.', source_url: 'https://example.edu/f', observed_at: '2026-09-02T12:00:00+00:00' };
    const fields = readDetailFields(envelope({
      funding: {
        explicit: { paid: 'stipend', compensation: '$5,000' },
        inferred: {},
        quotes: { paid: quote, compensation: 'Fellows receive $5,000.' },
      },
      eligibility: {
        explicit: { class_year: ['junior'] },
        inferred: { majors: { value: ['Biology'], basis: 'collector_default' } },
        quotes: {
          majors: { text: 'Open to Biology majors.', source_url: null, observed_at: null },
          class_year: { text: 'Open to juniors.', source_url: 'javascript:alert(1)', observed_at: 'yesterday' },
        },
      },
    }))!;
    const funding = Object.fromEntries(fields.funding.facets.map((f) => [f.facet, f.truth]));
    expect(funding.paid).toEqual({
      state: 'source',
      value: 'stipend',
      quote: { text: 'Fellows receive a stipend.', sourceUrl: 'https://example.edu/f', observedAt: '2026-09-02' },
    });
    // A malformed quote is dropped; the stated value stays.
    expect(funding.compensation).toEqual({ state: 'source', value: '$5,000' });
    // A quote beside an inference never turns it into the page's word.
    const majors = fields.eligibility.facets.find((f) => f.facet === 'majors')!.truth;
    expect(majors).toEqual({ state: 'inferred', value: ['Biology'], basis: 'collector_default' });
    // An unsafe link or an unreadable date is dropped; the sentence stays.
    const years = fields.eligibility.facets.find((f) => f.facet === 'class_year')!.truth;
    expect(years).toEqual({
      state: 'source', value: ['junior'], quote: { text: 'Open to juniors.', sourceUrl: null, observedAt: null },
    });
  });

  it('keeps the directory section beside the role from the individual biography', () => {
    const supplied = readDetailFields(envelope({
      professor_or_lab: {
        explicit: { faculty_rank: 'Associate Professor', faculty_directory_section: 'Adjunct faculty' },
        quotes: {
          faculty_rank: { text: 'Associate Professor', source_url: 'https://dept.edu/people/lee' },
          faculty_directory_section: { text: 'Adjunct faculty', source_url: 'https://dept.edu/faculty' },
        },
      },
    }))!;
    const person = supplied.professor_or_lab.facets;
    expect(person.find((f) => f.facet === 'faculty_rank')?.truth).toMatchObject({
      state: 'source', value: 'Associate Professor', quote: { sourceUrl: 'https://dept.edu/people/lee' },
    });
    expect(person.find((f) => f.facet === 'faculty_directory_section')?.truth).toMatchObject({
      state: 'source', value: 'Adjunct faculty', quote: { sourceUrl: 'https://dept.edu/faculty' },
    });
    expect(readDetailFields(envelope({}))!.professor_or_lab.facets.some((f) => f.facet === 'faculty_directory_section'))
      .toBe(false);
  });

  it('keeps a stated value and our derived one side by side', () => {
    const fields = readDetailFields(envelope({
      research_content: {
        explicit: { research_areas: 'Number theory' },
        inferred: { research_areas: { value: ['number theory'], basis: 'external_enrichment' } },
      },
    }))!;
    expect(fields.research_content.facets.map((f) => f.truth.state)).toEqual(['source', 'inferred']);
  });

  it('accepts a named provider only for an external inference', () => {
    const fields = readDetailFields(envelope({
      research_content: {
        inferred: { research_areas: { value: ['Genomics'], basis: 'text_scan', source_name: 'OpenAlex' } },
      },
    }))!;
    expect(fields.research_content.facets[0].truth).toEqual({ state: 'inferred', value: ['Genomics'], basis: 'text_scan' });
  });

  it('reads where we read about a value we typed in, on an inferred facet only', () => {
    const evidence = { source_url: 'https://news.example.edu/ada', reviewed_on: '2026-11-26' };
    const fields = readDetailFields(envelope({
      professor_or_lab: {
        explicit: { principal_investigator: 'Ada Example' },
        inferred: { faculty_rank: { value: 'Professor of Chemistry', basis: 'configured', evidence } },
      },
      funding: { inferred: { paid: { value: 'stipend', basis: 'configured', evidence: { source_url: 'javascript:alert(1)' } } } },
    }))!;
    const truth = (field: 'professor_or_lab' | 'funding', name: string) =>
      fields[field].facets.find((f) => f.facet === name)!.truth;
    expect(truth('professor_or_lab', 'faculty_rank')).toEqual({
      state: 'inferred', value: 'Professor of Chemistry', basis: 'configured',
      evidence: { sourceUrl: 'https://news.example.edu/ada', reviewedOn: '2026-11-26' },
    });
    // Nothing usable in it: no evidence rather than an empty one.
    expect(truth('funding', 'paid')).toEqual({ state: 'inferred', value: 'stipend', basis: 'configured' });
  });

  it('fails closed: malformed values and unknown bases become unknown, never source', () => {
    const fields = readDetailFields(envelope({
      funding: {
        state: 'source',
        explicit: { paid: { nested: 'object' }, compensation: '   ' },
        inferred: {},
      },
      eligibility: {
        inferred: {
          majors: { value: ['CS'], basis: 'vibes' },
          class_year: 'junior',
          international_students: { value: ['yes', 3], basis: 'text_scan' },
        },
      },
    }))!;
    expect(fields.funding.state).toBe('unknown');
    expect(fields.eligibility.state).toBe('unknown');
  });

  it('recomputes the field state from its facets instead of trusting the summary', () => {
    const fields = readDetailFields(envelope({
      funding: { state: 'source', explicit: {}, inferred: {} },
    }))!;
    expect(fields.funding.state).toBe('unknown');
  });

  it('drops a non-http source url', () => {
    const fields = readDetailFields(envelope({
      school: { explicit: { institution: 'X' }, provenance: { source_url: 'javascript:alert(1)' } },
    }))!;
    expect(fields.school.sourceUrl).toBeNull();
  });
});

describe('readDate', () => {
  it.each([
    ['2026-11-04T15:41:29.960406', '2026-11-04'],
    ['2026-11-04', '2026-11-04'],
    ['2026-11', null],
    ['2026-11-4', null],
    ['seen 2026-11-04', null],
    [' 2026-11-04', null],
    ['26-11-04', null],
    ['2026/11/04', null],
    [20261104, null],
    [null, null],
  ])('reads %s as %s', (value, day) => {
    expect(readDate(value)).toBe(day);
  });
});

describe('BLOCK_FACETS', () => {
  // A facet left out of the map would reach neither a block nor the list of
  // what we did not find, and nothing on the page would say so.
  it('puts every facet under exactly one question', () => {
    const placed = Object.values(BLOCK_FACETS).flat().map((pair) => pair.join('.'));
    expect(new Set(placed).size).toBe(placed.length);
    const classified = DETAIL_FIELD_NAMES.flatMap((name) => FIELD_FACETS[name].map((facet) => `${name}.${facet}`));
    expect(classified).toHaveLength(DETAIL_FACET_TOTAL);
    expect(placed).toEqual(expect.arrayContaining(classified));
    // The rest are the ones the server sends only when a page states them.
    const extra = Object.fromEntries(DETAIL_FIELD_NAMES.map((name) => [name, {
      explicit: Object.fromEntries(placed.filter((pair) => pair.startsWith(`${name}.`)).map((pair) => [pair.split('.')[1], 'x'])),
    }]));
    const read = readDetailFields(envelope(extra))!;
    const readable = DETAIL_FIELD_NAMES.flatMap((name) => read[name].facets
      .filter(({ truth }) => truth.state === 'source').map(({ facet }) => `${name}.${facet}`));
    expect([...readable].sort()).toEqual([...placed].sort());
  });
});

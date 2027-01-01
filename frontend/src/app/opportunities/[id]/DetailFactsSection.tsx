'use client';

import { ChevronDown } from 'lucide-react';
import { useId, useState, type ReactNode } from 'react';
import {
  BLOCK_FACETS,
  DETAIL_FACET_TOTAL,
  type DetailBlock,
  type DetailFields,
  type FacetTruth,
} from '@/lib/detail-fields';
import type { ApplicationOpening } from '@/lib/types';
import type { CurrentFact } from './detail-utils';
import { Section } from './DetailSections';
import { citeClass, FacetRow, metaClass, SourceLine, type FactRow } from './FacetRow';
import type { TFunc } from './types';

/** A value our own collector writes on every record says nothing about this one. */
function isFound(truth: FacetTruth): boolean {
  return truth.state === 'source' || (truth.state === 'inferred' && truth.basis !== 'collector_default');
}

function isExternal(truth: FacetTruth): boolean {
  return truth.state === 'inferred' && truth.basis === 'external_enrichment';
}

/**
 * One question and the facts that answer it. Rendered only when it has any.
 *
 * Rows read on the same page on the same day share one source line under the
 * block. As soon as two rows differ, or a topic came from an outside record
 * (whose page this is not), every row names its own.
 */
function FactBlock({ block, title, rows, fields, columns, noSponsorship, rowProps, before, after, children, t }: {
  block: DetailBlock;
  title: string;
  rows: FactRow[];
  fields: DetailFields;
  columns: string;
  noSponsorship: boolean;
  rowProps?: (row: FactRow) => Partial<Parameters<typeof FacetRow>[0]>;
  before?: ReactNode;
  after?: ReactNode;
  /** More rows for the same list, ones the server does not classify. */
  children?: ReactNode;
  t: TFunc;
}) {
  const citesField = ({ truth }: FactRow) => truth.state !== 'unknown' && !isExternal(truth)
    && !(truth.state === 'source' && truth.quote);
  const cited = rows.filter(citesField);
  const lines = new Set(cited.map(({ field }) => JSON.stringify([fields[field].sourceUrl, fields[field].observedAt])));
  const shared = lines.size === 1 && !rows.some(({ truth }) => isExternal(truth));
  return (
    <Section title={title}>
      <div data-testid={`fact-block-${block}`}>
        {before}
        {(rows.length > 0 || children) && (
          <dl className={`grid grid-cols-1 gap-x-6 gap-y-4 ${columns}`}>
            {rows.map((row) => (
              <FacetRow
                key={`${row.facet}:${row.truth.state}`}
                row={row}
                noSponsorship={noSponsorship}
                provenance={!shared && citesField(row) ? fields[row.field] : undefined}
                t={t}
                {...rowProps?.(row)}
              />
            ))}
            {children}
          </dl>
        )}
        {shared && <SourceLine provenance={fields[cited[0].field]} as="p" t={t} />}
        {after}
      </div>
    </Section>
  );
}

/** Everything we looked for and did not find: one counted line, and the list behind it. */
function MissingFacts({ rows, inferred, isFaculty, t }: {
  rows: FactRow[];
  inferred: number;
  isFaculty: boolean;
  t: TFunc;
}) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (rows.length === 0) return null;
  const missing = rows.length;
  return (
    <Section title={t('detail.missing.title')}>
      <p className="text-[14px] leading-relaxed text-gray-700" data-testid="facts-missing-summary">
        {[
          ...(isFaculty ? [t('detail.missing.faculty')] : []),
          t('detail.missing.found', { found: DETAIL_FACET_TOTAL - missing, total: DETAIL_FACET_TOTAL }),
          ...(inferred > 0 ? [t('detail.missing.inferred', { inferred })] : []),
          t('detail.missing.rest', { missing }),
        ].join(t('detail.missing.join'))}
      </p>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen((value) => !value)}
        className="-mx-2 -mb-2 mt-1 inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-[13px] font-medium text-indigo-700 hover:bg-indigo-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
      >
        {t(open ? 'detail.missing.hide' : 'detail.missing.show', { missing })}
        <ChevronDown className={`h-4 w-4 motion-safe:transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
      <div id={listId} hidden={!open} data-testid="facts-missing-list">
        <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-3 border-t border-gray-100 pt-4 sm:grid-cols-2">
          {rows.map((row) => (
            <FacetRow key={`${row.field}:${row.facet}`} row={row} noSponsorship={false} t={t} />
          ))}
        </dl>
      </div>
    </Section>
  );
}

/**
 * The facts as the questions a student asks. A block shows each facet the
 * server read or inferred, tagged and sourced, with the page's own sentence
 * where there is one; whatever it did not find goes into one counted line.
 * Renders what the server classified and nothing else (see `readDetailFields`
 * for why this never re-derives a state from the flat record).
 */
export function DetailFactsSection({
  fields,
  isFaculty,
  noSponsorship = false,
  opening = null,
  title,
  broadFieldOnly = false,
  description,
  publications,
  current = [],
  currentNote,
  deadlineNote,
  contact,
  t,
}: {
  fields: DetailFields;
  isFaculty: boolean;
  // The record's `international_basis` is "no_sponsorship" (M121).
  noSponsorship?: boolean;
  // The opening the program's page states, while it is still ahead
  // (`pendingApplicationOpening`). The client decides "ahead" by its own
  // clock, so it is not one of the server's timing facets.
  opening?: ApplicationOpening | null;
  /** The header's own text. A program name that repeats it is not shown twice. */
  title?: string;
  /** The professor's page states nothing narrower than a field. */
  broadFieldOnly?: boolean;
  description?: ReactNode;
  publications?: ReactNode;
  /** When we last saw the record, and the like: dates the server keeps outside the facets. */
  current?: CurrentFact[];
  currentNote?: string;
  deadlineNote?: string;
  /** The address, the contact rules and the official page. */
  contact?: ReactNode;
  t: TFunc;
}) {
  const hasSourceWindow = fields.timing.facets.some(({ facet, truth }) =>
    facet === 'application_window' && truth.state === 'source' && typeof truth.value === 'string');
  const everyRow = (Object.keys(BLOCK_FACETS) as DetailBlock[]).map((block) => [
    block,
    BLOCK_FACETS[block].flatMap(([field, facet]): FactRow[] =>
      fields[field].facets.filter((entry) => entry.facet === facet).map(({ truth }) => ({ field, facet, truth }))),
  ] as const);
  const answered = (row: FactRow, block: readonly FactRow[]) =>
    block.some((other) => other.facet === row.facet && isFound(other.truth))
    || (row.facet === 'deadline' && hasSourceWindow);
  const shown = Object.fromEntries(everyRow.map(([block, rows]) =>
    [block, rows.filter((row) => answered(row, rows))])) as Record<DetailBlock, FactRow[]>;
  const missing = everyRow.flatMap(([, rows]) => rows.filter((row) => !answered(row, rows)));
  const facets = Object.values(shown).flat();
  const inferred = new Set(facets.filter(({ facet, truth }) => truth.state === 'inferred'
    && !facets.some((other) => other.facet === facet && other.truth.state === 'source')).map(({ facet }) => facet)).size;

  // The header already says the school, the department and, for a professor,
  // the name and rank. One comes down here only when it needs its label: we
  // inferred it, or the page's own words are on file for it.
  const inHeader = new Set(['institution', 'department', ...(isFaculty ? ['principal_investigator', 'faculty_rank'] : [])]);
  const identity = shown.identity.filter(({ facet, truth }) => {
    if (truth.state === 'inferred' || (truth.state === 'source' && truth.quote)) return true;
    if (facet === 'lab_or_program') return truth.state === 'source' && truth.value !== title;
    return !inHeader.has(facet);
  });
  const about = [...shown.about, ...identity];
  // Once the block cites its page under the rows, a second link says nothing new.
  const timingCited = shown.current.some(({ truth }) => isFound(truth) && !(truth.state === 'source' && truth.quote));
  const common = { fields, noSponsorship, t };

  return (
    <>
      {(about.length > 0 || description || publications) && (
        <FactBlock
          {...common}
          block="about"
          title={t(isFaculty ? 'detail.blocks.aboutFaculty' : 'detail.blocks.aboutListing')}
          rows={about}
          columns="sm:grid-cols-2"
          rowProps={({ facet }) => ({ wide: isFaculty && facet === 'research_areas' })}
          before={description && (
            <div className={about.length > 0 ? 'mb-5 border-b border-gray-100 pb-4' : ''}>{description}</div>
          )}
          after={<>
            {broadFieldOnly && (
              <p className="mt-4 text-[13px] text-gray-700" data-testid="facts-broad-field">{t(publications ? 'detail.broadFieldOnly' : 'detail.broadFieldNoPaper')}</p>
            )}
            {publications ? (
              <div className={about.length > 0 ? 'mt-5 border-t border-gray-100 pt-5' : ''}>{publications}</div>
            ) : isFaculty && (
              <p className="mt-4 text-[13px] text-gray-600">{t('detail.noPublications')}</p>
            )}
          </>}
        />
      )}
      {shown.eligible.length > 0 && (
        <FactBlock {...common} block="eligible" title={t('detail.blocks.eligible')} rows={shown.eligible} columns="sm:grid-cols-2" />
      )}
      {(shown.current.length > 0 || current.length > 0 || opening) && (
        <FactBlock
          {...common}
          block="current"
          title={t('detail.blocks.current')}
          rows={shown.current}
          columns="sm:grid-cols-3"
          rowProps={({ facet, truth }) => facet !== 'deadline' ? {} : {
            seeApplicationWindow: truth.state === 'unknown',
            note: truth.state === 'unknown' ? undefined : deadlineNote,
          }}
          after={currentNote && <p className="mt-4 text-[12px] leading-relaxed text-gray-600">{currentNote}</p>}
        >
          {opening && (
            <FacetRow
              row={{
                field: 'timing',
                facet: 'application_opens',
                truth: {
                  state: 'source',
                  value: opening.text,
                  quote: { text: opening.quote, sourceUrl: opening.source_url, observedAt: null },
                },
              }}
              noSponsorship={noSponsorship}
              t={t}
            />
          )}
          {current.map(({ label, value, href }) => (
            <div key={label} className="flex min-w-0 flex-col gap-1">
              <dt className="text-[11px] text-gray-500 uppercase tracking-wider">{label}</dt>
              <dd className="break-words text-[14px] leading-relaxed text-gray-800">{value}</dd>
              {href && !timingCited && (
                <dd className={metaClass}>
                  <a href={href} target="_blank" rel="noopener noreferrer" className={citeClass}>
                    {t('detail.facts.sourceLink')}
                  </a>
                </dd>
              )}
            </div>
          ))}
        </FactBlock>
      )}
      {(shown.how.length > 0 || contact) && (
        <FactBlock
          {...common}
          block="how"
          title={t(isFaculty ? 'detail.blocks.howFaculty' : 'detail.blocks.howListing')}
          rows={shown.how}
          columns="sm:grid-cols-2"
          rowProps={({ facet }) => facet === 'application_url' && opening
            ? { heldText: t('badges.applicationsOpenOn', { date: opening.text }) } : {}}
          after={contact && (
            <div className={shown.how.length > 0 ? 'mt-5 border-t border-gray-100 pt-5' : ''}>{contact}</div>
          )}
        />
      )}
      <MissingFacts rows={missing} inferred={inferred} isFaculty={isFaculty} t={t} />
    </>
  );
}

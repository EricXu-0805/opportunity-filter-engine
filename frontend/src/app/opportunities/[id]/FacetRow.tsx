'use client';

import { ExternalLink } from 'lucide-react';
import {
  type DetailFieldName,
  type FacetTruth,
  type FacetValue,
  type FieldTruth,
  safeHttpUrl,
} from '@/lib/detail-fields';
import { hostOf, isNsfAwardPage } from './detail-utils';
import type { TFunc } from './types';

// Three tones for three states, each with its own words — never colour alone.
const STATE_STYLE: Record<FacetTruth['state'], string> = {
  source: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  inferred: 'bg-amber-50 text-amber-800 border-amber-200 border-dashed',
  unknown: 'bg-gray-50 text-gray-500 border-gray-200',
};

// Enumerated wire values → display keys. Anything not listed renders as the
// raw string: it is source text (a department, a duration), not a code.
const VALUE_KEYS: Record<string, Record<string, string>> = {
  paid: { yes: 'paidYes', stipend: 'paidStipend', no: 'paidNo' },
  international_students: { yes: 'intlYes', no: 'intlNo' },
  citizenship: { required: 'citizenshipRequired', not_required: 'citizenshipNotRequired' },
  remote_option: { remote: 'remote', hybrid: 'hybrid', no: 'onsite' },
  effort: { low: 'low', high: 'high' },
};
const LIST_VALUE_KEYS: Record<string, Record<string, string>> = {
  requirements: {
    resume: 'resume',
    cover_letter: 'cover_letter',
    transcript: 'transcript',
    recommendation: 'recommendation',
    three_recommendations: 'three_recommendations',
  },
};

// A program's own value, typed into our config: the note the legacy sections
// give the same list or deadline note (`majors_basis`,
// `deadline_note_attribution`). Its pay, intl answer and citizenship rule take
// the generic `detail.facts.basis.configured`. A faculty rank is the one
// configured value that is not a program's: our reviewed-profile table's.
const CONFIGURED_BASIS_KEYS: Record<string, string> = {
  faculty_rank: 'detail.rankReviewed',
  majors: 'detail.majorsConfigured',
  class_year: 'detail.yearConfigured',
  application_window: 'detail.rollingInferred',
  rolling: 'detail.rollingInferred',
};

/** The dictionary key that says how an inferred facet was produced. */
export function basisKey(facet: string, basis: string): string {
  return (basis === 'configured' && CONFIGURED_BASIS_KEYS[facet]) || `detail.facts.basis.${basis}`;
}

function formatValue(facet: string, value: FacetValue, t: TFunc, noSponsorship = false): string {
  if (typeof value === 'boolean') {
    // The only boolean facet is `rolling`, and the server sends it only as
    // true. A false here would be a claim the server never makes.
    return facet === 'rolling' && value ? t('detail.facts.values.rolling') : '';
  }
  if (Array.isArray(value)) {
    const keys = LIST_VALUE_KEYS[facet];
    return value.map((v) => (keys?.[v] ? t(`detail.facts.values.${keys[v]}`) : v)).join(', ');
  }
  // A Simplify listing's "Does Not Offer Sponsorship" label is not "not open
  // to international students" (M121); the row keeps its state and basis.
  if (facet === 'international_students' && value === 'no' && noSponsorship) {
    return t('detail.facts.values.intlNoSponsorship');
  }
  const key = VALUE_KEYS[facet]?.[String(value)];
  return key ? t(`detail.facts.values.${key}`) : String(value);
}

export function StateTag({ truth, t }: { truth: FacetTruth; t: TFunc }) {
  return (
    <span
      className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[10px] font-semibold uppercase tracking-wide ${STATE_STYLE[truth.state]}`}
      data-state={truth.state}
    >
      {t(`detail.facts.state.${truth.state}`)}
    </span>
  );
}

const UNKNOWN_HINT_FACETS = new Set([
  'international_students',
  'citizenship',
  'paid',
  'deadline',
  'location',
]);

const SOURCE_WINDOW_ID = 'source-application-window';

/** One facet of one detail field, as the server classified it. */
export interface FactRow {
  field: DetailFieldName;
  facet: string;
  truth: FacetTruth;
}
type Provenance = Pick<FieldTruth, 'sourceUrl' | 'observedAt'>;

export const metaClass = 'text-[11px] text-gray-500 flex flex-wrap gap-x-3 gap-y-0.5';
// A citation stays a small line of text; on a phone its touch area is 44 px.
const touchClass = 'inline-block max-lg:-my-3.5 max-lg:py-3.5';
export const citeClass = `${touchClass} underline underline-offset-2 hover:text-gray-700`;

export function SourceLine({ provenance, as: Tag = 'dd', t }: { provenance: Provenance; as?: 'dd' | 'p'; t: TFunc }) {
  const href = safeHttpUrl(provenance.sourceUrl);
  if (!href && !provenance.observedAt) return null;
  return (
    <Tag className={`${Tag === 'p' ? 'mt-4 ' : ''}${metaClass}`}>
      {href && (
        <a href={href} target="_blank" rel="noopener noreferrer" className={citeClass}>
          {t('detail.facts.sourceLink')}
        </a>
      )}
      {href && <span>{hostOf(href)}</span>}
      {provenance.observedAt && <span>{t('detail.facts.observed', { date: provenance.observedAt })}</span>}
    </Tag>
  );
}

export function FacetRow({ row, noSponsorship, provenance, heldText, seeApplicationWindow, note, wide, t }: {
  row: FactRow;
  noSponsorship: boolean;
  /** Set when this row does not share the block's own source line. */
  provenance?: Provenance;
  // Said in place of the application link while the program's stated
  // opening is ahead: the link waits, as Apply does.
  heldText?: string;
  seeApplicationWindow?: boolean;
  /** A plain line under the value, such as the days left before a deadline. */
  note?: string;
  wide?: boolean;
  t: TFunc;
}) {
  const { field, facet, truth } = row;
  const label = t(`detail.facts.facets.${facet}`);
  const isLink = facet === 'application_url' && truth.state !== 'unknown';
  const held = isLink && heldText !== undefined;
  const href = isLink && !held && typeof truth.value === 'string' ? safeHttpUrl(truth.value) : null;
  const text = truth.state === 'unknown' ? null : held ? heldText : formatValue(facet, truth.value, t, noSponsorship);
  const quote = truth.state === 'source' ? truth.quote : undefined;
  const quoteHref = quote?.sourceUrl ? safeHttpUrl(quote.sourceUrl) : null;
  const evidence = truth.state === 'inferred' ? truth.evidence : undefined;
  const evidenceHref = safeHttpUrl(evidence?.sourceUrl);
  return (
    <div
      className={`flex min-w-0 flex-col gap-1 ${wide ? 'sm:col-span-full' : ''}`}
      id={facet === 'application_window' && truth.state === 'source' ? SOURCE_WINDOW_ID : undefined}
      data-testid={`fact-${field}-${facet}`}
      data-state={truth.state}
    >
      <dt className="flex items-center gap-2 flex-wrap">
        <span className="text-[11px] text-gray-500 uppercase tracking-wider">{label}</span>
        {/* An item in the "not found" list needs no tag: the list says it. */}
        {truth.state !== 'unknown' && <StateTag truth={truth} t={t} />}
      </dt>
      <dd className={`break-words ${truth.state === 'unknown' ? 'text-[13px] text-gray-600' : 'text-[14px] leading-relaxed text-gray-800'}`}>
        {seeApplicationWindow ? (
          <a href={`#${SOURCE_WINDOW_ID}`} className={`${touchClass} text-indigo-600 hover:underline`}>
            {t('detail.facts.seeApplicationWindow')}
          </a>
        ) : truth.state === 'unknown'
          ? (UNKNOWN_HINT_FACETS.has(facet)
            ? t(`detail.facts.unknownHint.${facet}`)
            : t('detail.facts.state.unknown'))
          : href
            ? (
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-indigo-600 hover:underline max-lg:-my-3 max-lg:py-3"
              >
                {t(isNsfAwardPage(href) ? 'detail.facts.values.openAwardPage' : 'detail.facts.values.openLink')}
                <ExternalLink className="w-3 h-3" aria-hidden="true" />
              </a>
            )
            : text}
      </dd>
      {href && <dd className={metaClass}>{hostOf(href)}</dd>}
      {/* Counted from the reader's own clock, which can be a day off the server's. */}
      {note && <dd className="text-[12px] text-gray-600" suppressHydrationWarning>{note}</dd>}
      {quote && (
        <dd className="text-[12px] text-gray-500">
          <q data-testid={`fact-${field}-${facet}-quote`}>{quote.text}</q>
          {(quoteHref || quote.observedAt) && (
            <span
              className="ml-2 text-[11px] text-gray-500 inline-flex flex-wrap gap-x-2"
              data-testid={`fact-${field}-${facet}-quote-source`}
            >
              {quoteHref && (
                <a href={quoteHref} target="_blank" rel="noopener noreferrer" className={citeClass}>
                  {t('detail.facts.sourceLink')}
                </a>
              )}
              {quote.observedAt && <span>{t('detail.facts.observed', { date: quote.observedAt })}</span>}
            </span>
          )}
        </dd>
      )}
      {truth.state === 'inferred' && (
        <dd className="text-[11px] text-amber-700" data-testid={`fact-${field}-${facet}-basis`}>
          {truth.basis === 'external_enrichment' && truth.sourceName
            ? t('detail.facts.externalSource', { source: truth.sourceName })
            : t(basisKey(facet, truth.basis))}
        </dd>
      )}
      {evidence && (
        <dd className={metaClass} data-testid={`fact-${field}-${facet}-evidence`}>
          {evidenceHref && (
            <a href={evidenceHref} target="_blank" rel="noopener noreferrer" className={citeClass}>
              {t('detail.facts.evidenceLink')}
            </a>
          )}
          {evidence.reviewedOn && <span>{t('detail.facts.reviewed', { date: evidence.reviewedOn })}</span>}
        </dd>
      )}
      {provenance && <SourceLine provenance={provenance} t={t} />}
    </div>
  );
}

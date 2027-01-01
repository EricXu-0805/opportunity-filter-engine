'use client';

import { useState, type ReactNode } from 'react';
import {
  AlertTriangle,
  Briefcase,
  Calendar,
  ChevronDown,
  Clock,
  DollarSign,
  Globe,
  GraduationCap,
  Mail,
  Users,
} from 'lucide-react';
import { parseResearchContext } from '@/lib/research-context';
import { pendingApplicationOpening, targetPosture } from '@/lib/target-truth';
import type { Opportunity } from '@/lib/types';
import { facultySafeInternational, isNoSponsorshipListing, opportunityRecordKind } from '@/lib/match-utils';
import {
  allowsProfessorFraming,
  cleanCompensation,
  friendlyLabel,
  noDeadlineKind,
  splitDescription,
  type NoDeadlineKind,
} from './detail-utils';
import type { TFunc } from './types';

// Evidence-gated wording for records without a fixed deadline — see
// `noDeadlineKind` in detail-utils.ts. "Rolling" renders only with actual
// scraped rolling evidence; the blanket `is_rolling` default never does.
const NO_DEADLINE_KEYS: Record<NoDeadlineKind, string> = {
  faculty: 'detail.fields.facultyNoOpeningDeadline',
  rolling: 'detail.fields.rollingBasis',
  none: 'detail.fields.noDeadlineListed',
};

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="bg-white rounded-2xl shadow-[0_1px_8px_rgba(0,0,0,0.05)] p-5 sm:p-7 mb-4">
      <h2 className="text-[14px] font-semibold text-gray-900 mb-4 tracking-tight">{title}</h2>
      {children}
    </section>
  );
}

export function DetailRow({
  icon,
  label,
  value,
  warn,
  note,
  noteTestId,
}: {
  icon: ReactNode;
  label: string;
  value: string;
  warn?: boolean;
  /** Provenance under the value — where this came from, when it was not the
   *  record's own statement. */
  note?: string;
  noteTestId?: string;
}) {
  return (
    <div className="flex items-start gap-3">
      <span className={`shrink-0 mt-0.5 text-gray-400 ${warn ? 'text-amber-500' : ''}`} aria-hidden="true">
        {icon}
      </span>
      <div className="min-w-0">
        <dt className="text-[11px] text-gray-500 uppercase tracking-wider mb-0.5">{label}</dt>
        <dd className={`text-[14px] break-words ${warn ? 'text-amber-700' : 'text-gray-800'}`}>{value}</dd>
        {note && (
          <dd className="mt-1 text-[11px] text-gray-500" data-testid={noteTestId}>{note}</dd>
        )}
      </div>
    </div>
  );
}

const proseClass = 'text-[14px] sm:text-[15px] text-gray-700 leading-relaxed whitespace-pre-wrap break-words';

export function DescriptionSection({ description, t }: { description: string; t: TFunc }) {
  if (!description) return null;
  return (
    <Section title={t('detail.sections.description')}>
      <p className={proseClass}>
        {description}
      </p>
    </Section>
  );
}

/** A long description opens with its first lines; the rest is one press away. */
export function FoldedDescription({ description, t }: { description: string; t: TFunc }) {
  const [open, setOpen] = useState(false);
  const parts = splitDescription(description);
  if (!parts) return <p className={proseClass}>{description}</p>;
  return (
    <>
      <p className={proseClass}>{parts.lead}</p>
      <p id="description-rest" hidden={!open} className={`${proseClass} mt-2`}>{parts.rest}</p>
      <button
        type="button"
        aria-expanded={open}
        aria-controls="description-rest"
        onClick={() => setOpen((value) => !value)}
        className="-mx-2 inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-[13px] font-medium text-indigo-700 hover:bg-indigo-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
      >
        {t(open ? 'detail.hideFullText' : 'detail.showFullText')}
        <ChevronDown className={`h-4 w-4 motion-safe:transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
    </>
  );
}

export function AtAGlanceSection({ opp, t }: { opp: Opportunity; t: TFunc }) {
  const isFaculty = opp.source_type === 'faculty_research';
  const compensation = isFaculty ? '' : cleanCompensation(opp.compensation_details);
  const opening = !isFaculty && targetPosture(opp) === 'actionable' ? pendingApplicationOpening(opp) : null;
  return (
    <Section title={t('detail.sections.atGlance')}>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-y-4 gap-x-6">
        {!isFaculty && opp.deadline && (
          <DetailRow
            icon={<Calendar />}
            label={t('detail.fields.deadline')}
            value={opp.deadline_is_estimate
              ? `${opp.deadline} ${t('detail.fields.deadlineEstimate')}`
              : opp.deadline}
          />
        )}
        {(isFaculty || (!opp.deadline && opp.is_rolling)) && (
          // "Rolling" read off a note a campus program spec typed into our
          // config, which its page does not state, is ours, as the facts say.
          <DetailRow
            icon={<Calendar />}
            label={t('detail.fields.deadline')}
            value={t(NO_DEADLINE_KEYS[noDeadlineKind(opp)])}
            note={noDeadlineKind(opp) === 'rolling' && opp.deadline_note_attribution === 'inferred'
              ? t('detail.rollingInferred') : undefined}
            noteTestId="rolling-inferred-note"
          />
        )}
        {opening && (
          <DetailRow
            icon={<Calendar />}
            label={t('detail.fields.applicationsOpen')}
            value={opening.text}
            note={t('detail.openingQuote', { quote: opening.quote })}
            noteTestId="opening-quote"
          />
        )}
        {!isFaculty && opp.start_date && (
          <DetailRow icon={<Calendar />} label={t('detail.fields.startDate')} value={opp.start_date} />
        )}
        {!isFaculty && opp.duration && (
          <DetailRow icon={<Clock />} label={t('detail.fields.duration')} value={opp.duration} />
        )}
        {compensation && (
          <DetailRow
            icon={<DollarSign />}
            label={t('detail.fields.compensation')}
            value={compensation}
            note={opp.compensation_attribution === 'inferred' ? t('detail.facts.basis.configured') : undefined}
            noteTestId="compensation-inferred-note"
          />
        )}
        {!isFaculty && opp.posted_date && (
          <DetailRow icon={<Calendar />} label={t('detail.fields.posted')} value={opp.posted_date} />
        )}
        {opp.lab_or_program && (
          <DetailRow icon={<Briefcase />} label={t('detail.fields.lab')} value={opp.lab_or_program} />
        )}
        {opp.pi_name && (
          <DetailRow
            icon={<Users />}
            label={t(isFaculty ? 'detail.fields.facultyMember' : 'detail.fields.pi')}
            value={opp.pi_name}
          />
        )}
      </dl>
    </Section>
  );
}

export function EligibilitySection({ opp, t }: { opp: Opportunity; t: TFunc }) {
  if (!opp.eligibility) return null;
  const e = opp.eligibility;
  const isFaculty = opp.source_type === 'faculty_research';
  const effectiveIntl = facultySafeInternational(opp);
  const statedYears = (e.preferred_year ?? []).filter(
    (year) => year.toLowerCase() !== 'unknown',
  );
  return (
    <Section title={t('detail.sections.eligibility')}>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-y-4 gap-x-6">
        {!isFaculty && statedYears.length > 0 && (
          // The variable is called statedYears, and for 70 records it is not:
          // the tagger read "graduating HIGH SCHOOL seniors" out of one
          // program's own sentence and wrote ['senior']. #895 stopped the
          // matcher grading students against those; this stops the page
          // printing one as the program's own class-year restriction.
          <DetailRow
            icon={<GraduationCap />}
            label={t(opp.preferred_year_attribution === 'inferred' ? 'detail.fields.preferredYearMentioned' : 'detail.fields.preferredYear')}
            value={statedYears.join(', ')}
            note={opp.preferred_year_attribution === 'inferred'
              ? t(opp.preferred_year_basis === 'configured' ? 'detail.yearConfigured' : 'detail.yearInferred') : undefined}
            noteTestId="year-inferred-note"
          />
        )}
        {!isFaculty && e.majors?.length > 0 && (
          // Same rule as the skills row: 433 records carry a list our keyword
          // bank wrote from the program's research areas, and #862 already
          // stopped the matcher calling it a stated preference. Printing it
          // under "MAJORS" made the same guess read as the program's terms.
          <DetailRow
            icon={<GraduationCap />}
            label={t(opp.majors_attribution === 'inferred' ? 'detail.fields.majorsApproximate' : 'detail.fields.majors')}
            value={e.majors.join(', ')}
            note={opp.majors_attribution === 'inferred'
              ? t(opp.majors_basis === 'configured' ? 'detail.majorsConfigured' : 'detail.majorsInferred') : undefined}
            noteTestId="majors-inferred-note"
          />
        )}
        {!isFaculty && e.skills_required?.length > 0 && (
          // Checked for 'inferred', never for absence — same rule as
          // KeywordsSection. 2,767 records carry a list the LLM tagger wrote
          // from prose that names no skills; "REQUIRED SKILLS / Python /
          // MATLAB" on a wet-lab biology REU was one of them.
          <DetailRow
            icon={<Briefcase />}
            label={t(opp.skills_attribution === 'inferred' ? 'detail.fields.skillsMentioned' : 'detail.fields.skills')}
            value={e.skills_required.join(', ')}
            note={opp.skills_attribution === 'inferred' ? t('detail.skillsInferred') : undefined}
            noteTestId="skills-inferred-note"
          />
        )}
        {/* The most expensive guess on this page: a student who reads "not
            open to international students" self-selects out and never
            applies. 32 live listings carry that value because the tagger
            matched a federal-organisation or title substring. NSF Sites are
            not marked — their solicitation really does restrict eligibility.
            A Simplify listing's "Does Not Offer Sponsorship" label is not a
            "No" either (M121). */}
        <DetailRow
          icon={<Globe />}
          label={t('detail.fields.international')}
          value={isNoSponsorshipListing(opp)
            ? t('detail.facts.values.intlNoSponsorship')
            : friendlyLabel(effectiveIntl ?? 'unknown', t)}
          note={opp.international_attribution === 'inferred' ? t('detail.eligibilityInferred') : undefined}
          noteTestId="international-inferred-note"
        />
        {e.citizenship_required && (
          <DetailRow
            icon={<AlertTriangle />}
            label={t('detail.fields.citizenship')}
            value={t('detail.fields.citizenshipNote')}
            note={opp.citizenship_attribution === 'inferred' ? t('detail.eligibilityInferred') : undefined}
            noteTestId="citizenship-inferred-note"
            warn
          />
        )}
      </dl>
    </Section>
  );
}

// Only translate collector/schema enum values. Imported source instructions
// can use the same fields and must retain their wording.
const CONTACT_METHOD_KEYS = new Map([
  ['application_form', 'detail.applicationValues.methodApplicationForm'],
  ['email', 'detail.applicationValues.methodEmail'],
  ['portal', 'detail.applicationValues.methodPortal'],
  ['website', 'detail.applicationValues.methodWebsite'],
  ['online', 'detail.applicationValues.methodOnline'],
  ['online_application', 'detail.applicationValues.methodOnlineApplication'],
]);
const APPLICATION_EFFORT_KEYS = new Map([
  ['low', 'detail.applicationValues.effortLow'],
  ['medium', 'detail.applicationValues.effortMedium'],
  ['high', 'detail.applicationValues.effortHigh'],
]);
function applicationValue(value: string, keys: ReadonlyMap<string, string>, t: TFunc): string {
  const key = keys.get(value);
  return key ? t(key) : value;
}

export function ApplicationSection({ opp, t }: { opp: Opportunity; t: TFunc }) {
  if (!opp.application) return null;
  const a = opp.application;
  const isFaculty = opp.source_type === 'faculty_research';
  return (
    <Section title={t(isFaculty ? 'detail.sections.outreach' : 'detail.sections.application')}>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-y-4 gap-x-6">
        {a.contact_method && a.contact_method !== 'unknown' && (
          <DetailRow
            icon={<Mail />}
            label={t(isFaculty ? 'detail.fields.suggestedOutreach' : 'detail.fields.contactMethod')}
            value={applicationValue(a.contact_method, CONTACT_METHOD_KEYS, t)}
          />
        )}
        {!isFaculty && a.requires_resume && (
          <DetailRow icon={<Briefcase />} label={t('detail.fields.resume')} value={friendlyLabel(a.requires_resume, t)} />
        )}
        {!isFaculty && a.requires_cover_letter && (
          <DetailRow icon={<Briefcase />} label={t('detail.fields.coverLetter')} value={friendlyLabel(a.requires_cover_letter, t)} />
        )}
        {!isFaculty && a.requires_recommendation && (
          <DetailRow icon={<Users />} label={t('detail.fields.recommendation')} value={friendlyLabel(a.requires_recommendation, t)} />
        )}
        {!isFaculty && a.application_effort && a.application_effort !== 'unknown' && (
          <DetailRow icon={<Clock />} label={t('detail.fields.effort')} value={applicationValue(a.application_effort, APPLICATION_EFFORT_KEYS, t)} />
        )}
      </dl>
    </Section>
  );
}

/**
 * A record's publications, and the year of the newest. Null when none may be
 * shown: no verified match, or a research record this build cannot read.
 */
export function recentWorks(opp: Opportunity, t: TFunc): { content: ReactNode; newestYear: number | null } | null {
  const research = parseResearchContext(opp.research_context);
  if ('research_context' in opp && !research) return null;
  if (research?.snapshot) {
    const snapshot = research.snapshot;
    return { newestYear: newestYear(snapshot.works), content: <>
      <p className="mb-3 text-[12px] text-gray-500" data-testid="research-source-status">
        {t(research.status === 'stale' ? 'detail.researchSourcesStale' : 'detail.researchSourcesNote')}
      </p>
      <p className="mb-3 text-[11px] text-gray-500">{t('detail.researchCheckedAt')} {snapshot.checked_at}</p>
      <ul className="space-y-4">
        {snapshot.works.map(work => <li key={work.work_id} className="min-w-0 text-[13px] leading-relaxed">
          <a href={work.source_url} target="_blank" rel="noopener noreferrer" className="break-words text-indigo-700 hover:underline">{work.title}</a>
          <span className="ml-2 text-gray-500">({work.year})</span>
          {work.abstract_status === 'present'
            ? <details className="mt-2"><summary className="cursor-pointer text-gray-600">{t('detail.researchAbstract')}</summary><p className="mt-2 whitespace-pre-wrap break-words text-gray-600">{work.abstract}</p></details>
            : <p className="mt-2 text-[12px] text-gray-500">{t('detail.researchAbstractMissing')}</p>}
        </li>)}
      </ul>
    </> };
  }
  if (opp.metadata && 'research_snapshot' in opp.metadata) return null;
  const works = opp.metadata?.recent_works;
  if (!works?.length) return null;
  // Publication trust boundary: only works with explicitly verified
  // attribution may be presented as this professor's publications. The
  // backend already strips unverified works from the detail payload; this
  // gate fails closed on stale caches / older payloads too (name_match,
  // absent, or unknown status → the section does not render at all).
  const verified = opp.metadata?.publication_attribution_status === 'verified_author_id';
  if (!verified) return null;
  return { newestYear: newestYear(works), content: (
    <>
      <ul className="lg:space-y-2.5">
        {works.slice(0, 5).map((w) => (
          <li key={w.title} className="flex items-baseline gap-2.5 text-[13px] leading-snug">
            {w.year != null && (
              <span className="shrink-0 font-mono text-[11px] text-gray-500 tabular-nums">{w.year}</span>
            )}
            <a
              href={`https://scholar.google.com/scholar?q=${encodeURIComponent(`"${w.title}"`)}`}
              target="_blank"
              rel="noopener noreferrer"
              className="text-indigo-700 hover:underline max-lg:min-h-11 max-lg:py-1.5"
            >
              {w.title}
            </a>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-[11px] text-gray-500">{t('detail.researchLegacySearchNote')}</p>
      {targetPosture(opp) === 'actionable' && (
        <p className="mt-1 text-[11px] text-gray-500">
          {t(allowsProfessorFraming(opp.metadata?.faculty_title)
            ? 'detail.recentWorksNote'
            : 'detail.recentWorksNoteNeutral')}
        </p>
      )}
    </>
  ) };
}

function newestYear(works: readonly { year?: number | null }[]): number | null {
  const years = works.flatMap(({ year }) => (typeof year === 'number' ? [year] : []));
  return years.length > 0 ? Math.max(...years) : null;
}

export function RecentWorksSection({ opp, t }: { opp: Opportunity; t: TFunc }) {
  const works = recentWorks(opp, t);
  return works && <Section title={t('detail.sections.recentWorks')}>{works.content}</Section>;
}


export function KeywordsSection({ opp, t }: { opp: Opportunity; t: TFunc }) {
  if (!opp.keywords?.length) return null;
  // Checked for 'inferred', never for absence: a record that never went
  // through enrichment carries nothing here and is stated by default.
  const inferred = opp.keywords_attribution === 'inferred';
  // A faculty row's inferred topics come from a matched publication record or
  // a department tag; a listing's from our keyword bank, category map or
  // listing config.
  let note = 'detail.keywordsInferredListing';
  if (opportunityRecordKind(opp) === 'faculty_contact') {
    note = targetPosture(opp) === 'actionable' ? 'detail.keywordsInferred' : 'favorites.keywordsInferred';
  }
  return (
    <Section title={t('detail.sections.keywords')}>
      <div className="flex flex-wrap gap-1.5">
        {opp.keywords.map((k) => (
          <span key={k} className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-gray-100 text-gray-600">
            {k}
          </span>
        ))}
      </div>
      {inferred && (
        <p className="mt-2 text-[11px] text-gray-500" data-testid="keywords-inferred-note">
          {t(note)}
        </p>
      )}
    </Section>
  );
}

import { sourceLabel } from '@/app/results/types';
import { readDate, safeHttpUrl } from '@/lib/detail-fields';
import { daysUntil, opportunityRecordKind } from '@/lib/match-utils';
import { hasFacultyInquiryContact } from '@/lib/record-kind';
import { facultyDirectoryUrl, facultyProfileUrl, opportunityCitationUrl } from '@/lib/target-truth';
import type { Opportunity } from '@/lib/types';
import type { TFunc } from './types';

export function hostOf(url: string): string {
  return new URL(url).hostname.replace(/^www\./, '');
}

/** The page to read for this record, and what to call it. */
export function officialPage(opp: Opportunity): { kind: 'profile' | 'directory' | 'source'; url: string } | null {
  if (opportunityRecordKind(opp) === 'faculty_contact') {
    const profile = facultyProfileUrl(opp);
    if (profile) return { kind: 'profile', url: profile };
    const directory = facultyDirectoryUrl(opp);
    if (directory) return { kind: 'directory', url: directory };
  }
  const source = opportunityCitationUrl(opp);
  return source ? { kind: 'source', url: source } : null;
}

export const OFFICIAL_PAGE_LABEL = {
  profile: 'detail.viewFacultyProfile',
  directory: 'detail.viewDepartmentDirectory',
  source: 'detail.viewSource',
} as const;

/**
 * Days before a listed deadline, in words. Null when there is none to count to.
 * A date we worked out ourselves is only named as one: no countdown, and never
 * a verdict that it passed (the rule of `getDeadlineUrgency`).
 */
export function deadlineCountdown(opp: Pick<Opportunity, 'deadline' | 'deadline_is_estimate'>, t: TFunc): string | null {
  const days = daysUntil(opp.deadline);
  if (days === null) return null;
  if (opp.deadline_is_estimate) return t('detail.current.estimated');
  return days < 0 ? t('detail.current.datePassed')
    : days === 0 ? t('detail.current.today')
      : days === 1 ? t('detail.current.dayLeft') : t('detail.current.daysLeft', { days });
}

/** The award record NSF keeps for an REU site. It describes a grant and has no form. */
export function isNsfAwardPage(url: string): boolean {
  const { hostname, pathname } = new URL(url);
  return /^(?:www\.)?nsf\.gov$/.test(hostname) && pathname.toLowerCase().startsWith('/awardsearch');
}

/**
 * Sources whose collector requests the page a record cites. Any other source
 * is a list somebody else keeps (Simplify cites each employer's own job page,
 * NSF an award page), and we read the list, not the page it links to.
 */
const READS_THE_CITED_PAGE = /^(?:uiuc_(?:sro|siebel|other|drp|urap|ursa)|ucb_urap(?:_projects)?|ucsb_urca_projects|[a-z0-9_]+_(?:research_programs|labs|external_research))$/;

export interface CurrentFact {
  label: string;
  value: string;
  href?: string;
}

/**
 * How fresh a live record is: dates and standing the server keeps outside the
 * detail fields. `note` says what those dates do not prove.
 */
export function currentFacts(
  opp: Opportunity, { newestPaper, canWrite, t }: { newestPaper: number | null; canWrite: boolean; t: TFunc },
): { facts: CurrentFact[]; note?: string } {
  const listedOn = readDate(opp.last_seen_listed_at);
  // From the truth envelope, not metadata: the server stopped serving
  // metadata.last_verified once target_truth carried it, and one timestamp
  // cannot disagree with itself.
  const readOn = readDate(opp.target_truth?.verified_at);
  const facts: CurrentFact[] = [];
  if (opportunityRecordKind(opp) === 'faculty_contact') {
    // A faculty row's fields were read on verified_at, but a merged duplicate
    // can carry a later day the person was listed; the server sends that day.
    if (listedOn) {
      // Set only when that day's sighting came from a yearly course catalog.
      const edition = typeof opp.last_seen_listed_in === 'string' && /^20\d\d-20\d\d$/.test(opp.last_seen_listed_in)
        ? opp.last_seen_listed_in : null;
      facts.push({
        label: t(edition ? 'detail.current.inCatalog' : 'detail.current.onDepartmentPage'),
        value: edition
          ? t('detail.lastSeenListedCatalog', { date: listedOn, edition })
          : t('detail.lastSeenListed', { date: listedOn }),
      });
    } else if (readOn) {
      facts.push({ label: t('detail.current.lastChecked'), value: t('detail.lastVerified', { date: readOn }) });
    }
    if (newestPaper !== null) {
      facts.push({ label: t('detail.current.newestPaper'), value: String(newestPaper) });
    }
    if (opp.faculty_availability_status === 'unknown') {
      facts.push({
        label: t('detail.current.undergraduates'),
        value: t(canWrite && hasFacultyInquiryContact(opp)
          ? 'detail.current.undergraduatesAsk' : 'detail.current.undergraduatesUnknown'),
      });
    }
    return { facts, ...(listedOn ? { note: t('detail.current.facultyNote') } : {}) };
  }
  if (readOn) facts.push({ label: t('detail.current.lastRead'), value: readOn });
  const source = safeHttpUrl(opportunityCitationUrl(opp));
  if (opp.source) {
    facts.push({ label: t('detail.current.listedIn'), value: sourceLabel(opp.source, t), ...(source ? { href: source } : {}) });
  }
  if (source && readOn && READS_THE_CITED_PAGE.test(opp.source ?? '')) {
    return { facts, note: t('detail.current.listingNote', { host: hostOf(source) }) };
  }
  if (!opp.source) return { facts };
  return {
    facts,
    note: t(opp.source === 'simplify_internships' ? 'detail.current.listingFromEmployers' : 'detail.current.listingFrom',
      { source: sourceLabel(opp.source, t) }),
  };
}

/**
 * Where to fold a long description: the opening lines, up to a whole sentence.
 * Null when the text is short enough to show as it is.
 */
export function splitDescription(text: string): { lead: string; rest: string } | null {
  const lines = text.split('\n');
  let lead = '';
  while (lines.length > 0 && lead.trim().length < 160) lead += `${lines.shift()}\n`;
  if (lead.length > 700) {
    const sentence = Math.max(...['. ', '! ', '? ', '。'].map((end) => lead.lastIndexOf(end, 700)));
    const word = lead.lastIndexOf(' ', 700);
    lead = lead.slice(0, sentence > 160 ? sentence + 1 : word > 160 ? word : 700);
  }
  const rest = text.slice(lead.length).trim();
  return rest.length < 200 ? null : { lead: lead.trim(), rest };
}

/**
 * Truthful no-deadline classification. `is_rolling=true` is a blanket
 * collector default on all faculty records and most campus programs — NOT
 * scraped evidence of rolling admissions — so displays must never read it as
 * a fact on its own:
 *   - 'faculty'   — a faculty profile with no listed opening deadline; this
 *     says nothing about whether the lab is currently recruiting;
 *   - 'rolling'   — actual scraped evidence: metadata.deadline_note mentions
 *     rolling;
 *   - 'none'      — everything else: we only know no deadline was listed.
 * Shared by the detail page and the compare surfaces so the evidence gate
 * lives in exactly one place.
 */
export type NoDeadlineKind = 'faculty' | 'rolling' | 'none';

export function noDeadlineKind(
  opp: Pick<Opportunity, 'source_type' | 'metadata'>,
): NoDeadlineKind {
  if (opp.source_type === 'faculty_research') return 'faculty';
  const note = opp.metadata?.deadline_note;
  if (note && /rolling/i.test(note)) return 'rolling';
  return 'none';
}

/**
 * Whether a record's scraped faculty rank supports "Professor" framing
 * ("Email Professor" CTA, "this professor's publication record"). A rank
 * claim is EARNED by a stated professor rank ("Professor", "Assistant
 * Professor", "Prof.", …) — an unknown rank ('' / absent) gets the neutral
 * framing, and a stated non-professor rank ("Senior Lecturer", "Research
 * Scientist") must never be framed as a professor. Mirrors the backend's
 * src/evidence.is_professor_rank, including rejecting "Professional …".
 */
export function allowsProfessorFraming(facultyTitle?: string | null): boolean {
  const rank = (facultyTitle ?? '').trim();
  return /\bprof(?:essor|\.|\b)/i.test(rank);
}

/**
 * Clean a `compensation_details` value for display. ~4% of scraped records
 * carry a garbled blob — raw ` | ` delimiters plus leaked, concatenated
 * metadata, e.g. "…Duration 10 weeks Compensation $7,000 Citizenship
 * Requirement No Citiz…" — where the real value is just "$7,000". Duration and
 * citizenship have their own fields, so we surface only the pay value. A clean
 * short string passes through untouched. Returns '' when nothing usable is
 * found, so the caller can fall back to the `paid` flag.
 */
export function cleanCompensation(raw?: string | null): string {
  if (!raw) return '';
  const text = raw.trim();
  const looksDirty =
    / \| /.test(text) ||
    /citizenship requirement|duration\s+\d|compensation\s+(\$|paid|stipend|unpaid)/i.test(text) ||
    text.length > 120;
  if (!looksDirty) return text;
  // 1) an explicit dollar amount wins
  const dollar = text.match(/\$\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:\/|per)\s?\w+)?/i);
  if (dollar) return dollar[0].replace(/\s+/g, ' ').trim();
  // 2) a "Compensation <qualitative value>" token
  const qual = text.match(/compensation\s+(paid(?:\s+program)?|stipend(?:\s+provided)?|funded|unpaid)/i);
  if (qual) return qual[1].replace(/\s+/g, ' ').trim().replace(/\b\w/g, (m) => m.toUpperCase());
  // 3) a bare mention
  if (/\bstipend\b/i.test(text)) return 'Stipend provided';
  if (/\bpaid\b/i.test(text)) return 'Paid';
  if (/\bunpaid\b/i.test(text)) return 'Unpaid';
  // 4) nothing usable — let the caller fall back
  return '';
}

export function friendlyLabel(v: string, t: TFunc): string {
  if (v === 'yes') return t('common.yes');
  if (v === 'no') return t('common.no');
  if (v === 'unknown') return t('common.notSpecified');
  return v;
}

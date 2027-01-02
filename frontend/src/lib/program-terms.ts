import { cleanCompensation } from '@/app/opportunities/[id]/detail-utils';
import type { Opportunity } from '@/lib/types';
import { daysUntil, facultySafeInternational, isNoSponsorshipListing } from '@/lib/match-utils';

/**
 * A program's terms as the results list says them: what we hold, then whose
 * word it is. Most of our programs come from a directory that lists them, so
 * a term is "official page" only where the server says a page of the program
 * states it (`official_terms`). Everything else names the list it came from.
 */
export type TermTone = 'good' | 'bad' | 'check' | 'plain';
export interface ProgramTerm { text: string; tone: TermTone }

type T = (path: string, vars?: Record<string, string | number>) => string;
type Terms = Pick<Opportunity,
  | 'source' | 'source_type' | 'opportunity_type' | 'eligibility' | 'international_attribution' | 'international_basis'
  | 'citizenship_attribution' | 'official_terms' | 'deadline' | 'deadline_is_estimate' | 'deadline_note_rolling'
  | 'compensation_details' | 'compensation_attribution' | 'paid' | 'paid_attribution'>;

const withWho = (text: string, who: string): string => `${text} · ${who}`;

/** Whose list a term came from, when no page of the program states it. */
export function listedBy(source: string | undefined, t: T): string {
  if (source === 'uiuc_sro') return t('card.terms.who.uiucDatabase');
  if (source === 'nsf_reu') return t('card.terms.who.nsfList');
  if (source === 'simplify_internships') return t('card.terms.who.simplify');
  return t('card.terms.who.listing');
}

/**
 * Who may apply. An international student always gets a line; anyone else gets
 * one only where the program is limited to U.S. citizens and permanent
 * residents.
 */
export function internationalTerm(opp: Terms, international: boolean, t: T): ProgramTerm | null {
  const answer = facultySafeInternational(opp);
  const official = opp.official_terms?.international;
  if (isNoSponsorshipListing(opp)) {
    return international ? { text: t('card.terms.noSponsorship'), tone: 'check' } : null;
  }
  if (answer === 'no') {
    const tone = international ? 'bad' : 'plain';
    if (official) {
      const also = /\bDACA\b(?:\/AB ?540)?/.exec(official.text)?.[0];
      const rule = also ? t('card.terms.citizensAnd', { also }) : t('card.terms.citizensOnly');
      return { text: withWho(rule, t('card.terms.who.official')), tone };
    }
    if (opp.international_attribution === 'inferred' || opp.citizenship_attribution === 'inferred') {
      return { text: withWho(t('card.terms.citizensMaybe'), t('card.terms.who.reading')), tone };
    }
    const who = opp.source === 'nsf_reu' ? t('card.terms.who.nsfRule') : listedBy(opp.source, t);
    return { text: withWho(t('card.terms.citizensOnly'), who), tone };
  }
  if (!international) return null;
  if (answer === 'yes') {
    if (official) {
      // A page that asks for work authorization and names no international
      // student has not said that they may apply.
      const onlyAuthorized = /authorized to work/i.test(official.text) && !/international|foreign|visa/i.test(official.text);
      return {
        text: withWho(t(onlyAuthorized ? 'card.terms.workAuthorized' : 'card.terms.intlOfficial'), t('card.terms.who.official')),
        tone: onlyAuthorized ? 'check' : 'good',
      };
    }
    if (opp.international_attribution === 'inferred') {
      return { text: withWho(t('card.terms.intlMaybe'), t('card.terms.who.reading')), tone: 'check' };
    }
    return { text: withWho(t('card.terms.intlListed'), listedBy(opp.source, t)), tone: 'check' };
  }
  return { text: t(opp.opportunity_type === 'internship' ? 'card.terms.intlUnknownEmployer' : 'card.terms.intlUnknown'), tone: 'check' };
}

function dateText(iso: string, locale: string, monthOnly = false): string | null {
  const at = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(at.getTime())) return null;
  return new Intl.DateTimeFormat(locale === 'zh' ? 'zh-CN' : 'en-US', {
    year: 'numeric', month: 'short', ...(monthOnly ? {} : { day: 'numeric' }), timeZone: 'UTC',
  }).format(at);
}

/** When it closes. An estimated date is a month, never a day or a countdown. */
export function deadlineTerm(opp: Terms, locale: string, t: T, now: Date = new Date()): ProgramTerm {
  const date = opp.deadline ? dateText(opp.deadline, locale, !!opp.deadline_is_estimate) : null;
  if (!opp.deadline || !date) {
    return { text: t(opp.deadline_note_rolling ? 'badges.rolling' : 'card.terms.noDeadline'), tone: 'plain' };
  }
  if (opp.deadline_is_estimate) return { text: t('card.terms.estimate', { month: date }), tone: 'plain' };
  const who = opp.official_terms?.deadline ? t('card.terms.who.official') : listedBy(opp.source, t);
  const days = daysUntil(opp.deadline, now) ?? 0;
  if (days < 0) return { text: withWho(t('card.terms.passed', { date }), who), tone: 'bad' };
  const left = days === 0 ? t('card.terms.dueToday')
    : t(days === 1 ? 'card.terms.dayLeft' : 'card.terms.daysLeft', { count: days });
  return {
    text: withWho(t('card.terms.due', { date }), who) + (days <= 30 ? ` · ${left}` : ''),
    tone: days <= 14 ? 'check' : 'plain',
  };
}

/** The pay the listing gives. */
export function payTerm(opp: Terms, t: T): string {
  const compensation = cleanCompensation(opp.compensation_details);
  if (compensation) {
    return opp.compensation_attribution === 'inferred'
      ? t('card.compensationInferred', { compensation }) : compensation;
  }
  if (opp.paid === 'no') return t(opp.paid_attribution === 'inferred' ? 'badges.unpaidInferred' : 'badges.unpaid');
  if (opp.paid !== 'yes' && opp.paid !== 'stipend') return t('card.terms.payUnlisted');
  if (opp.paid_attribution === 'inferred') {
    return t(opp.paid === 'yes' ? 'badges.fundingMentioned' : 'badges.payUnconfirmed');
  }
  return t('card.terms.paidNoAmount');
}

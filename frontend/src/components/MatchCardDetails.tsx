'use client';

import { useState } from 'react';
import {
  AlertTriangle, ArrowRight, BookOpen, CheckCircle2, ExternalLink, FileText, Loader2,
} from 'lucide-react';
import MatchUnknowns from '@/components/MatchUnknowns';
import { sourceLabel, typeLabel } from '@/app/results/types';
import { cleanCompensation } from '@/app/opportunities/[id]/detail-utils';
import { useT } from '@/i18n/client';
import { getGapAnalysis, type GapAnalysis } from '@/lib/api';
import { researchAreasText } from '@/lib/match-basis';
import { localizeMatchReasons, type MatchReasonKey } from '@/lib/match-reasons';
import { opportunityRecordKind, readableTitle } from '@/lib/match-utils';
import { profileInputMessage } from '@/lib/profile-input';
import { facultyOutreachLabel } from '@/lib/record-kind';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { opportunitySourceUrl, targetPosture } from '@/lib/target-truth';
import type { MatchResult, ProfileData } from '@/lib/types';
import Badge from './Badge';
import ScoreBar from './ScoreBar';

// Lines that are true of most rows of a kind say nothing about this one. They
// were counted over three profiles' lists (each on more than 60% of a kind's
// rows) and are said once, under "How this list is built".
const COMMON = new Set([
  'outreach_comfortable', 'type_match',
  // Professors
  'brand_faculty_university', 'brand_faculty_institution', 'faculty_unconfirmed', 'intl_unstated_faculty', 'step_email_pi',
  // Programs
  'year_accepts', 'major_field_may_fit',
]);
// What the row above already says, with whose word it is.
const ON_THE_ROW = new Set([
  'paid', 'stipend', 'deadline_soon', 'deadline_passed', 'step_apply_before', 'intl_open', 'intl_open_listing', 'intl_open_read',
  'intl_unclear', 'citizenship_required', 'citizenship_listing', 'citizenship_read',
  'citizenship_listing_and_read', 'citizenship_no_sponsorship', 'research_summary',
]);
// Most programs state no list of majors; the row says when pay, the deadline
// or the rule for international students is missing.
const LISTING_COMMON_UNKNOWNS = new Set([
  'opportunity.majors', 'opportunity.paid', 'opportunity.deadline', 'opportunity.international_friendly',
]);

/** The part of a match card that opens under its row: what is particular to this match. */
export default function MatchCardDetails({ id, match, profile, tier, namesTopic, reasonOnRow }: {
  id: string;
  match: MatchResult;
  profile?: ProfileData | null;
  tier: { label: string; variant: 'green' | 'blue' | 'yellow' | 'gray' };
  /** The professor's page names one of the student's topics. */
  namesTopic: boolean;
  /** The fit line the row already shows. */
  reasonOnRow?: string;
}) {
  const { t, locale } = useT();
  const [gaps, setGaps] = useState<GapAnalysis | null>(null);
  const [gapLoading, setGapLoading] = useState(false);
  const [gapError, setGapError] = useState<unknown>(null);
  const { opportunity: opp } = match;
  const kind = opportunityRecordKind(opp);
  const isFaculty = kind === 'faculty_contact';
  const posture = targetPosture(opp);
  const isCurrentListing = kind === 'listing' && posture === 'actionable';

  const particular = (lines: string[], keys: (MatchReasonKey | null)[] | null | undefined): string[] => {
    const shown = localizeMatchReasons(locale, lines, keys);
    if (!Array.isArray(keys) || keys.length !== lines.length) return shown;
    return shown.filter((_, i) => {
      const key = keys[i]?.key;
      if (!key) return true;
      // The page lists the topic; a line that the area looks different is wrong.
      if (key === 'topic_mismatch' && namesTopic) return false;
      return key !== reasonOnRow && !COMMON.has(key) && !(ON_THE_ROW.has(key) && posture === 'actionable');
    });
  };
  const fitLines = particular(match.reasons_fit, match.reasons_fit_keys);
  const gapLines = particular(match.reasons_gap, match.reasons_gap_keys);
  const nextSteps = particular(match.next_steps, match.next_step_keys);
  const unknowns = isCurrentListing
    ? match.unknowns?.filter((field) => !LISTING_COMMON_UNKNOWNS.has(field)) : match.unknowns;

  const areas = isFaculty && opp.research_areas?.trim() ? researchAreasText({
    researchAreas: opp.research_areas, keywords: opp.keywords, keywordsAttribution: opp.keywords_attribution,
  }) : undefined;
  const compensation = cleanCompensation(opp.compensation_details);
  const official = isCurrentListing
    ? (['international', 'deadline', 'pay'] as const).flatMap((name) => {
      const term = opp.official_terms?.[name];
      return term ? [{ name, term }] : [];
    }) : [];
  const listingUrl = isCurrentListing && opp.application?.application_url ? opportunitySourceUrl(opp) : undefined;
  const readDate = (iso: string | null) => {
    const at = iso ? new Date(`${iso.slice(0, 10)}T00:00:00Z`) : null;
    return at && !Number.isNaN(at.getTime())
      ? new Intl.DateTimeFormat(locale === 'zh' ? 'zh-CN' : 'en-US', { dateStyle: 'medium', timeZone: 'UTC' }).format(at)
      : null;
  };
  const heading = 'text-xs font-semibold uppercase tracking-widest mb-1.5';

  return (
    <div id={id} className="border-t border-black/[0.05] px-4 sm:pl-12 sm:pr-6 py-4 space-y-4 animate-in">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Badge variant={tier.variant} dot>{tier.label}</Badge>
        <div className="flex min-w-[200px] max-w-xs flex-1 items-center gap-2">
          <span className="text-[12px] text-gray-600">{t('card.matchLabel')}</span>
          <div className="flex-1"><ScoreBar score={match.final_score} size="md" bucket={match.bucket} /></div>
        </div>
        {isFaculty && posture === 'actionable' && opp.faculty_availability_status !== 'research_inactive' && (
          <span className="text-[12px] text-gray-600">{t(facultyOutreachLabel(opp))}</span>
        )}
      </div>

      {isFaculty && (
        <div>
          <h4 className={`${heading} text-gray-600`}>{t('card.titleHeading')}</h4>
          <p className="text-[13px] text-gray-700">
            {[readableTitle(opp.faculty_title), opp.department, opp.organization].filter(Boolean).join(' · ')}
          </p>
          {opp.location && (
            <p className="text-[12px] text-gray-500">{t('card.facultyAffiliationLocation', { location: opp.location })}</p>
          )}
        </div>
      )}
      {areas && (
        <div>
          <h4 className={`${heading} text-gray-600`}>{t('card.researchAreas')}</h4>
          <p className="text-[13px] leading-relaxed text-gray-700 [overflow-wrap:anywhere]">{areas}</p>
        </div>
      )}
      {/* Publication trust boundary: a paper renders only with explicitly
          verified attribution. The backend already serves verified-only,
          but stale caches / older payloads must fail closed here too. */}
      {opp.publication_attribution_status === 'verified_author_id' && opp.recent_works?.[0]?.title && (
        <p className="flex items-start gap-1.5 text-[13px] text-gray-700">
          <FileText className="w-3.5 h-3.5 mt-0.5 shrink-0 text-gray-400" aria-hidden="true" />
          <span>
            {t('card.recentWork')}: {opp.recent_works[0].title}
            {opp.recent_works[0].year ? ` (${opp.recent_works[0].year})` : ''}
          </span>
        </p>
      )}

      {official.length > 0 && (
        <div>
          <h4 className={`${heading} text-gray-600`}>{t('card.officialHeading')}</h4>
          <ul className="space-y-1.5">
            {official.map(({ name, term }) => {
              const read = readDate(term.observed_at);
              const said = <>“{term.text}”</>;
              return (
                <li key={name} className="text-[13px] leading-relaxed text-gray-700">
                  <span className="text-gray-500">{t(`card.officialTerm.${name}`)}: </span>
                  {term.source_url ? (
                    <a href={term.source_url} target="_blank" rel="noopener noreferrer" className="tap-area underline decoration-gray-300 underline-offset-2 hover:text-indigo-600">{said}</a>
                  ) : said}
                  {read && <span className="text-gray-500"> · {t('card.readOn', { date: read })}</span>}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {isCurrentListing && (
        <div>
          <h4 className={`${heading} text-gray-600`}>{t('card.atAGlance')}</h4>
          <p className="flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-gray-700">
            <span>{typeLabel(opp.opportunity_type, t)}</span>
            {opp.duration && <span>{opp.duration}</span>}
            {/* A program spec's prose its page does not state is ours. */}
            {compensation && (
              <span>{opp.compensation_attribution === 'inferred' ? t('card.compensationInferred', { compensation }) : compensation}</span>
            )}
            {opp.application?.requires_resume === 'yes' && <span>{t('card.resumeRequired')}</span>}
            {opp.application?.requires_recommendation === 'yes' && <span>{t('card.recLetterNeeded')}</span>}
            {opp.source && (listingUrl ? (
              <a href={listingUrl} target="_blank" rel="noopener noreferrer" className="tap-area inline-flex items-center gap-1 text-indigo-600 hover:underline">
                {t('card.listingPage')}: {sourceLabel(opp.source, t)}
                <ExternalLink className="w-3 h-3" aria-hidden="true" />
              </a>
            ) : <span>{t('card.listingPage')}: {sourceLabel(opp.source, t)}</span>)}
          </p>
        </div>
      )}

      {fitLines.length > 0 && (
        <div>
          <h4 className="text-xs font-semibold text-emerald-700 uppercase tracking-widest mb-1.5">
            {t('card.whyItFits')}
          </h4>
          <ul className="space-y-1.5">
            {fitLines.map((s, i) => (
              <li key={i} className="flex items-start gap-2.5 text-[13px] text-gray-600 leading-relaxed">
                <CheckCircle2 className="w-4 h-4 text-emerald-400 mt-0.5 shrink-0" />
                <span>{s}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {gapLines.length > 0 && (
        <div>
          <h4 className="text-xs font-semibold text-amber-700 uppercase tracking-widest mb-1.5">
            {t('card.potentialConcerns')}
          </h4>
          <ul className="space-y-1.5">
            {gapLines.map((c, i) => (
              <li key={i} className="flex items-start gap-2.5 text-[13px] text-gray-600 leading-relaxed">
                <AlertTriangle className="w-4 h-4 text-amber-400 mt-0.5 shrink-0" />
                <span>{c}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <MatchUnknowns fields={unknowns} currentListing={isCurrentListing} />

      {nextSteps.length > 0 && (
        <div>
          <h4 className="text-xs font-semibold text-indigo-600 uppercase tracking-widest mb-1.5">
            {t('card.nextSteps')}
          </h4>
          <ul className="space-y-1.5">
            {nextSteps.map((n, i) => (
              <li key={i} className="flex items-start gap-2.5 text-[13px] text-gray-600 leading-relaxed">
                <ArrowRight className="w-4 h-4 text-indigo-400 mt-0.5 shrink-0" />
                <span>{n}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {isCurrentListing && opp.eligibility?.skills_required?.length > 0 && (
        <div className="pt-1">
          <h4 className="text-xs font-semibold text-indigo-600 uppercase tracking-widest mb-2">
            {t(opp.skills_attribution === 'inferred' ? 'favorites.skillsMentioned' : 'favorites.requiredSkills')}
          </h4>
          <div className="flex flex-wrap gap-1.5">
            {opp.eligibility?.skills_required?.map((skill) => (
              <span key={skill} className="px-2.5 py-1 rounded-lg bg-indigo-50 text-indigo-700 text-[12px] font-medium">
                {skill}
              </span>
            ))}
          </div>
        </div>
      )}

      {RELEASE_SCOPE.roadmap && profile && posture === 'actionable' && !gaps && (
        <button
          type="button"
          disabled={gapLoading}
          onClick={async () => {
            // The server refuses this target with a 409 anyway; not
            // calling is the difference between a clean no-op and a
            // spinner that ends in an error the user cannot act on.
            if (posture !== 'actionable') return;
            setGapLoading(true);
            setGapError(null);
            try {
              const data = await getGapAnalysis(profile, opp.id);
              setGaps(data);
            } catch (error) { setGapError(error); }
            finally { setGapLoading(false); }
          }}
          className="inline-flex items-center gap-2 px-4 py-2 text-[12px] font-medium text-teal-700 bg-teal-50 rounded-xl hover:bg-teal-100 transition-colors"
        >
          {gapLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <BookOpen className="w-3.5 h-3.5" />}
          {gapLoading ? 'Analyzing...' : 'Show preparation plan'}
        </button>
      )}

      {RELEASE_SCOPE.roadmap && profileInputMessage(gapError, t) && <p role="alert" className="text-sm text-amber-700">{profileInputMessage(gapError, t)}</p>}
      {RELEASE_SCOPE.roadmap && gaps && (
        <div className="space-y-4 pt-1">
          {gaps.missing_skills.length > 0 && (
            <div>
              <h4 className="text-xs font-semibold text-red-600 uppercase tracking-widest mb-2">
                {t('card.skillsToLearn')}
              </h4>
              <div className="flex flex-wrap gap-1.5">
                {gaps.missing_skills.map((s) => (
                  <span key={s} className="px-2.5 py-1 rounded-lg bg-red-50 text-red-700 text-[12px] font-medium">{s}</span>
                ))}
              </div>
            </div>
          )}

          {gaps.suggested_coursework.length > 0 && (
            <div>
              <h4 className="text-xs font-semibold text-teal-700 uppercase tracking-widest mb-2">
                {t('card.recommendedCourses')}
              </h4>
              <div className="flex flex-wrap gap-1.5">
                {gaps.suggested_coursework.map((c) => (
                  <span key={c} className="px-2.5 py-1 rounded-lg bg-teal-50 text-teal-700 text-[12px] font-medium">{c}</span>
                ))}
              </div>
            </div>
          )}

          {gaps.preparation_timeline.length > 0 && (
            <div>
              <h4 className="text-xs font-semibold text-violet-600 uppercase tracking-widest mb-2">
                {t('card.preparationTimeline')}
              </h4>
              <div className="space-y-1.5">
                {gaps.preparation_timeline.map((item) => (
                  <div key={item.skill} className="flex items-center gap-3 text-[13px]">
                    <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${item.priority === 'high' ? 'bg-red-400' : 'bg-amber-400'}`} />
                    <span className="font-medium text-gray-700">{item.skill}</span>
                    <span className="text-gray-500">—</span>
                    <span className="text-gray-500">{item.estimated_time}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {gaps.resume_tips.length > 0 && (
            <div>
              <h4 className="text-xs font-semibold text-orange-700 uppercase tracking-widest mb-2">
                Resume tips
              </h4>
              <ul className="space-y-1.5">
                {gaps.resume_tips.map((tip, i) => (
                  <li key={i} className="text-[13px] text-gray-600 leading-relaxed pl-4 relative before:content-['•'] before:absolute before:left-0 before:text-orange-400">
                    {tip}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {gaps.missing_skills.length === 0 && gaps.suggested_coursework.length === 0 && (
            <p className="text-[13px] text-emerald-700 flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4" />
              Your profile already covers the requirements for this position.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

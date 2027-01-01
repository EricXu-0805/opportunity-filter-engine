// Page-local types + constants shared across the /results sub-components
// and hooks. Kept in this directory (not src/lib) because the Filters
// shape is intentionally stricter than the SavedSearchFilters in
// lib/saved-searches.ts (source is a union here, plain string there) —
// the saved-searches loader widens at the boundary.

import { Filter, Zap, Target, TrendingUp, Star } from 'lucide-react';
import type { SeekingType } from '../home/types';
import type { ScopeValue } from '@/lib/discovery-scope';
import { bySlug } from '@/lib/schools';
import type { DeadlineFilterValue, ProfileData } from '@/lib/types';

export type Tab = 'all' | 'high_priority' | 'good_match' | 'reach' | 'starred';

export type SortKey = 'score' | 'deadline' | 'newest';

export interface Filters {
  opportunityType?: SeekingType;
  researchTopic?: string;
  // The list leaves out professors whose card says their research area looks
  // different from the student's interests, until the student asks for them.
  allProfessors?: boolean;
  paid: '' | 'yes' | 'no';
  intl: '' | 'yes' | 'no';
  // Any source key present in the corpus ('' = all). Options are derived from
  // the actual match results (see sourceLabel + the FilterRail sourceOptions
  // prop) so newer sources like 'simplify_internships' aren't silently
  // un-filterable; equality-matched by the server's match view
  // (backend/routes/matches.py), so a plain string.
  source: string;
  onCampus: '' | 'yes' | 'no';
  // 'rolling' exists because it is the only value this axis can offer most of
  // the corpus: 98.7% of records are rolling and 0.6% carry a deadline at all
  // (a professor's lab has no closing date). Without it the whole control was
  // four ways to get an empty page.
  deadline: DeadlineFilterValue;
  minScore: number;
  // Discovery scope (PR #187): '' = everything the backend returned,
  // 'campus' = home-school records only, 'open' = open/unknown audience.
  scope: ScopeValue;
}

export const DEFAULT_FILTERS: Filters = {
  paid: '',
  intl: '',
  source: '',
  onCampus: '',
  deadline: '',
  minScore: 0,
  scope: '',
};

export const TABS: {
  key: Tab;
  labelKey: string;
  icon: React.ElementType;
  color: string;
}[] = [
  { key: 'all', labelKey: 'results.tabs.all', icon: Filter, color: 'text-gray-600' },
  { key: 'high_priority', labelKey: 'results.tabs.highPriority', icon: Zap, color: 'text-emerald-600' },
  { key: 'good_match', labelKey: 'results.tabs.goodMatch', icon: Target, color: 'text-indigo-600' },
  { key: 'reach', labelKey: 'results.tabs.reach', icon: TrendingUp, color: 'text-amber-600' },
  { key: 'starred', labelKey: 'results.tabs.starred', icon: Star, color: 'text-amber-500' },
];

// Subset of match-utils SEARCH_ALIASES surfaced in the "(also matching: …)"
// hint under the search box. Intentionally narrower than the expansion
// table — only the bigrams we want to advertise to users live here.
export const SEARCH_ALIASES_FOR_HINT: Record<string, string[]> = {
  ml: ['machine learning'],
  ai: ['artificial intelligence'],
  nlp: ['natural language processing'],
  cv: ['computer vision'],
  dl: ['deep learning'],
  rl: ['reinforcement learning'],
  ds: ['data science'],
  se: ['software engineering'],
  db: ['database'],
  hci: ['human computer interaction'],
  cs: ['computer science'],
  ece: ['electrical'],
};

// Compatibility projection shared by storage acceptance and fresh read receipts.
export { migrateProfile, type LegacyProfileShape } from '@/lib/profile-compat';

// i18n translator signature used by every leaf in /results. Kept narrow
// (only the shape callers actually use) so the sub-components don't have
// to import the full useT type surface.
export type TFunc = (
  path: string,
  vars?: Record<string, string | number>,
) => string;

export function deadlineFilterLabel(value: DeadlineFilterValue, t: TFunc): string {
  const suffixes: Record<DeadlineFilterValue, string> = {
    '': 'All', rolling: 'Rolling', '7': '7', '14': '14', '30': '30', passed: 'Passed',
  };
  return t(`results.filters.deadline${suffixes[value]}`);
}

// Known source keys map to a translated label; anything else (newer/RSS
// sources) is humanized from the key so it still reads cleanly in the filter.
const SOURCE_LABEL_KEY: Record<string, string> = {
  uiuc_sro: 'results.filters.sourceUiucSro',
  nsf_reu: 'results.filters.sourceNsfReu',
  uiuc_faculty: 'results.filters.sourceUiucFaculty',
  handshake: 'results.filters.sourceHandshake',
  handshake_ucb: 'results.filters.sourceHandshakeUcb',
  handshake_umich: 'results.filters.sourceHandshakeUmich',
  manual: 'results.filters.sourceManual',
  uiuc_our_rss: 'results.filters.sourceOurRss',
  ucb_urap: 'results.filters.sourceUcbUrap',
  ucb_urap_projects: 'results.filters.sourceUcbUrapProjects',
  cmu_uro_projects: 'results.filters.sourceCmuUroProjects',
  ucsb_urca_projects: 'results.filters.sourceUcsbUrcaProjects',
  // UC Berkeley department faculty directories. One label per collector so the
  // source filter never falls back to a humanized "Ucb <Dept> Faculty" string.
  // Keep in lockstep with the ucb_*_faculty collectors wired in refresh_all.
  ucb_eecs_faculty: 'results.filters.sourceUcbEecsFaculty',
  ucb_stat_faculty: 'results.filters.sourceUcbStatFaculty',
  ucb_chem_faculty: 'results.filters.sourceUcbChemFaculty',
  ucb_cee_faculty: 'results.filters.sourceUcbCeeFaculty',
  ucb_anthro_faculty: 'results.filters.sourceUcbAnthroFaculty',
  ucb_arch_faculty: 'results.filters.sourceUcbArchFaculty',
  ucb_astro_faculty: 'results.filters.sourceUcbAstroFaculty',
  ucb_bioe_faculty: 'results.filters.sourceUcbBioeFaculty',
  ucb_cbe_faculty: 'results.filters.sourceUcbCbeFaculty',
  ucb_dcrp_faculty: 'results.filters.sourceUcbDcrpFaculty',
  ucb_econ_faculty: 'results.filters.sourceUcbEconFaculty',
  ucb_eps_faculty: 'results.filters.sourceUcbEpsFaculty',
  ucb_espm_faculty: 'results.filters.sourceUcbEspmFaculty',
  ucb_ib_faculty: 'results.filters.sourceUcbIbFaculty',
  ucb_ieor_faculty: 'results.filters.sourceUcbIeorFaculty',
  ucb_larch_faculty: 'results.filters.sourceUcbLarchFaculty',
  ucb_law_faculty: 'results.filters.sourceUcbLawFaculty',
  ucb_ling_faculty: 'results.filters.sourceUcbLingFaculty',
  ucb_math_faculty: 'results.filters.sourceUcbMathFaculty',
  ucb_mcb_faculty: 'results.filters.sourceUcbMcbFaculty',
  ucb_me_faculty: 'results.filters.sourceUcbMeFaculty',
  ucb_mse_faculty: 'results.filters.sourceUcbMseFaculty',
  ucb_ne_faculty: 'results.filters.sourceUcbNeFaculty',
  ucb_nst_faculty: 'results.filters.sourceUcbNstFaculty',
  ucb_physics_faculty: 'results.filters.sourceUcbPhysicsFaculty',
  ucb_pmb_faculty: 'results.filters.sourceUcbPmbFaculty',
  ucb_polisci_faculty: 'results.filters.sourceUcbPolisciFaculty',
  ucb_psych_faculty: 'results.filters.sourceUcbPsychFaculty',
  ucb_soc_faculty: 'results.filters.sourceUcbSocFaculty',
  ucb_education_faculty: 'results.filters.sourceUcbEducationFaculty',
  ucb_english_faculty: 'results.filters.sourceUcbEnglishFaculty',
  ucb_extra_faculty: 'results.filters.sourceUcbExtraFaculty',
  ucb_geog_faculty: 'results.filters.sourceUcbGeogFaculty',
  ucb_haas_faculty: 'results.filters.sourceUcbHaasFaculty',
  ucb_history_faculty: 'results.filters.sourceUcbHistoryFaculty',
  ucb_journalism_faculty: 'results.filters.sourceUcbJournalismFaculty',
  ucb_philos_faculty: 'results.filters.sourceUcbPhilosFaculty',
  ucb_socwel_faculty: 'results.filters.sourceUcbSocwelFaculty',
  ucb_sph_faculty: 'results.filters.sourceUcbSphFaculty',
  ucb_music_faculty: 'results.filters.sourceUcbMusicFaculty',
  ucb_complit_faculty: 'results.filters.sourceUcbComplitFaculty',
  ucb_german_faculty: 'results.filters.sourceUcbGermanFaculty',
  ucb_french_faculty: 'results.filters.sourceUcbFrenchFaculty',
  ucb_slavic_faculty: 'results.filters.sourceUcbSlavicFaculty',
  ucb_tdps_faculty: 'results.filters.sourceUcbTdpsFaculty',
  ucb_rhetoric_faculty: 'results.filters.sourceUcbRhetoricFaculty',
  ucb_spanish_portuguese_faculty: 'results.filters.sourceUcbSpanishPortugueseFaculty',
  ucb_scandinavian_faculty: 'results.filters.sourceUcbScandinavianFaculty',
  ucb_filmmedia_faculty: 'results.filters.sourceUcbFilmmediaFaculty',
  ucb_classics_faculty: 'results.filters.sourceUcbClassicsFaculty',
  ucb_publicpolicy_faculty: 'results.filters.sourceUcbPublicpolicyFaculty',
  // UC Berkeley campus-wide opportunity graph (campus collector emit buckets).
  ucb_research_programs: 'results.filters.sourceUcbResearchPrograms',
  ucb_external_research: 'results.filters.sourceUcbExternalResearch',
  ucb_labs: 'results.filters.sourceUcbLabs',
  // Campus-graph schools (US-News Top-50 rollout). Same three emit buckets
  // per school. Princeton (#1) is first.
  princeton_research_programs: 'results.filters.sourcePrincetonResearchPrograms',
  princeton_external_research: 'results.filters.sourcePrincetonExternalResearch',
  princeton_labs: 'results.filters.sourcePrincetonLabs',
  umich_research_programs: 'results.filters.sourceUmichResearchPrograms',
  umich_external_research: 'results.filters.sourceUmichExternalResearch',
  umich_labs: 'results.filters.sourceUmichLabs',
  umich_faculty: 'results.filters.sourceUmichFaculty',
  ucsd_research_programs: 'results.filters.sourceUcsdResearchPrograms',
  ucsd_external_research: 'results.filters.sourceUcsdExternalResearch',
  ucsd_labs: 'results.filters.sourceUcsdLabs',
  ucsd_faculty: 'results.filters.sourceUcsdFaculty',
  uci_research_programs: 'results.filters.sourceUciResearchPrograms',
  uci_external_research: 'results.filters.sourceUciExternalResearch',
  uci_labs: 'results.filters.sourceUciLabs',
  uci_faculty: 'results.filters.sourceUciFaculty',
  ucsb_research_programs: 'results.filters.sourceUcsbResearchPrograms',
  ucsb_external_research: 'results.filters.sourceUcsbExternalResearch',
  ucsb_labs: 'results.filters.sourceUcsbLabs',
  ucsb_faculty: 'results.filters.sourceUcsbFaculty',
  boulder_research_programs: 'results.filters.sourceBoulderResearchPrograms',
  boulder_labs: 'results.filters.sourceBoulderLabs',
  boulder_faculty: 'results.filters.sourceBoulderFaculty',
};

// The profile form's own labels for what a student is seeking, reused so a
// card and the form never name the same thing two ways. Anything the corpus
// invents that the form does not know is humanized rather than shown raw.
const TYPE_LABEL_KEY: Record<string, string> = {
  research: 'home.form.seekingResearch',
  summer_program: 'home.form.seekingSummer',
  internship: 'home.form.seekingInternship',
  fellowship: 'home.form.seekingFellowship',
};

// The empty page is the one place the product speaks about the student's WHOLE
// match set ("None of your matches have a set deadline"), and it was deciding
// that from `data.results`. But it is only ever read when `filtered_total === 0`,
// and both come from the same response — so the array was empty by
// construction and `[].some(...)` was always false. The claim printed itself.
//
// `deadline_facets` is counted over the visible universe BEFORE the view
// filters, so it survives them and can actually establish the claim.
export function noMatchCarriesADeadline(
  deadline: string,
  facets: Record<string, number> | undefined,
): boolean {
  if (!deadline || deadline === 'rolling') return false;
  return !Object.values(facets ?? {}).some((count) => count > 0);
}

export function typeLabel(type: string, t: TFunc): string {
  const key = Object.prototype.hasOwnProperty.call(TYPE_LABEL_KEY, type) ? TYPE_LABEL_KEY[type] : undefined;
  if (key) return t(key);
  return humanizeSlug(type);
}

// The four buckets every campus-graph school emits. SOURCE_LABEL_KEY names
// them school by school and stopped at 86 entries while the registry grew to
// 114 schools, so most of the corpus fell to the humanizer and read "Jhu
// Faculty" / "Uw External Research". The school's display name is already in
// the catalog; composing it with the kind covers the rest without adding a
// dictionary entry per school.
const SOURCE_KIND_KEY: Record<string, string> = {
  faculty: 'results.filters.kindFaculty',
  research_programs: 'results.filters.kindResearchPrograms',
  labs: 'results.filters.kindLabs',
  external_research: 'results.filters.kindExternalResearch',
};

function humanizeSlug(slug: string): string {
  return slug.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

export function sourceLabel(source: string, t: TFunc): string {
  const key = SOURCE_LABEL_KEY[source];
  if (key) return t(key);
  const cut = source.indexOf('_');
  if (cut > 0) {
    const school = bySlug(source.slice(0, cut));
    const kindKey = SOURCE_KIND_KEY[source.slice(cut + 1)];
    if (school && kindKey) return `${school.shortName} ${t(kindKey)}`;
  }
  return humanizeSlug(source);
}

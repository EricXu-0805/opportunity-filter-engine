/* @vitest-environment jsdom */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { FilterRail, FilterToolbar } from './FilterRail';
import { sourceLabel } from './types';
import { DEFAULT_FILTERS, type Filters, type TFunc } from './types';

const t: TFunc = (key, vars) => {
  if (vars && 'count' in vars) return `${key}:${vars.count}`;
  return key;
};

function renderRail(overrides: {
  filters?: Filters;
  international?: boolean;
  showDismissed?: boolean;
  dismissedCount?: number;
  sourceOptions?: Array<[string, string]>;
  topicSuggestions?: string[];
  deadlineOptions?: Array<[string, string]>;
  scopeOptions?: Array<[string, string]>;
  includeCrossSchool?: boolean;
} = {}) {
  const onFiltersChange = vi.fn();
  const onShowDismissedChange = vi.fn();
  const onIncludeCrossSchoolChange = vi.fn();
  render(
    <FilterRail
      filters={overrides.filters ?? DEFAULT_FILTERS}
      onFiltersChange={onFiltersChange}
      topicSuggestions={overrides.topicSuggestions}
      international={overrides.international ?? false}
      showDismissed={overrides.showDismissed ?? false}
      onShowDismissedChange={onShowDismissedChange}
      dismissedCount={overrides.dismissedCount ?? 0}
      sourceOptions={overrides.sourceOptions ?? [['', 'All sources'], ['uiuc_faculty', 'UIUC Faculty']]}
      deadlineOptions={overrides.deadlineOptions ?? [['', 'Any deadline'], ['rolling', 'Rolling']]}
      scopeOptions={overrides.scopeOptions ?? []}
      includeCrossSchool={overrides.includeCrossSchool ?? false}
      crossSchoolDisabled={false}
      crossSchoolFailed={false}
      onCrossSchoolRetry={() => {}}
      onIncludeCrossSchoolChange={onIncludeCrossSchoolChange}
      t={t}
    />,
  );
  return { onFiltersChange, onShowDismissedChange, onIncludeCrossSchoolChange };
}

function renderToolbar(props: Partial<React.ComponentProps<typeof FilterToolbar>> = {}) {
  const onSortByChange = vi.fn();
  const onOpenChange = vi.fn();
  render(
    <FilterToolbar sortBy="score" onSortByChange={onSortByChange} open={false} onOpenChange={onOpenChange}
      activeCount={0} t={t} {...props} />,
  );
  return { onSortByChange, onOpenChange };
}

describe('FilterToolbar — the sort, and the one button for the other filters at every width', () => {
  it('says it is closed, names the panel it opens, and asks to open it', () => {
    const { onOpenChange } = renderToolbar();
    const toggle = screen.getByRole('button', { name: 'results.filtersMobileExpandAria' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveAttribute('aria-controls', 'filter-rail-chips');
    fireEvent.click(toggle);
    expect(onOpenChange).toHaveBeenCalledWith(true);
  });

  it('says it is open, and asks to close', () => {
    const { onOpenChange } = renderToolbar({ open: true });
    const toggle = screen.getByRole('button', { name: 'results.filtersMobileCollapseAria' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(toggle);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('counts the filters set in the panel, in its name too, and shows no count at 0', () => {
    renderToolbar({ activeCount: 3 });
    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'results.filtersMobileExpandAria (results.filtersMobileActive:3)' })).toBeInTheDocument();
    renderToolbar();
    expect(screen.queryByText('0')).toBeNull();
  });

  it('sorts the list', () => {
    const { onSortByChange } = renderToolbar();
    const sort = screen.getByRole('combobox', { name: 'results.filters.sortAria' });
    expect(within(sort).getAllByRole('option').map((option) => option.getAttribute('value'))).toEqual(['score', 'deadline', 'newest']);
    fireEvent.change(sort, { target: { value: 'deadline' } });
    expect(onSortByChange).toHaveBeenCalledWith('deadline');
  });
});

describe('FilterRail — the choice about programs for U.S. citizens only', () => {
  const values = () => within(screen.getByRole('combobox', { name: 'results.filters.intlAria' }))
    .getAllByRole('option').map((option) => option.getAttribute('value'));

  it('is there for an international student, whose list leaves them out', () => {
    renderRail({ international: true });
    expect(values()).toEqual(['', 'yes', 'no']);
  });

  it('is not there for anyone else, whose list already has them', () => {
    renderRail();
    expect(values()).toEqual(['', 'yes']);
  });
});

describe('FilterRail — the panel', () => {
  it('renders the Show-dismissed button when dismissedCount > 0', () => {
    renderRail({ dismissedCount: 5, showDismissed: false });
    const btn = screen.getByText('results.showDismissedLabel:5');
    expect(btn).toBeTruthy();
  });

  it('hides the Show-dismissed button when dismissedCount is 0', () => {
    renderRail({ dismissedCount: 0 });
    expect(screen.queryByText(/showDismissedLabel/)).toBeNull();
    expect(screen.queryByText(/hideDismissedLabel/)).toBeNull();
  });

  it('all filter selects + min-score render inside the chips container', () => {
    renderRail();
    const chips = document.getElementById('filter-rail-chips');
    expect(chips).toBeTruthy();
    // Scope is absent for this fixture, and min-score has its own button.
    const selects = within(chips!).getAllByRole('combobox');
    expect(selects.length).toBe(6);
  });
});

describe('FilterRail — discovery-scope facet', () => {
  const SCOPE_OPTIONS: Array<[string, string]> = [
    ['', 'results.filters.scopeAll'],
    ['campus', 'results.filters.scopeMySchool'],
    ['open', 'results.filters.scopeOpen'],
  ];

  it('hides the scope select when scopeOptions is empty (no scope metadata)', () => {
    renderRail({ scopeOptions: [] });
    expect(screen.queryByText('results.filters.scopeAll')).toBeNull();
  });

  it('renders the scope select when options are provided', () => {
    renderRail({ scopeOptions: SCOPE_OPTIONS });
    expect(screen.getByText('results.filters.scopeAll')).toBeInTheDocument();
    expect(screen.getByText('results.filters.scopeMySchool')).toBeInTheDocument();
    expect(screen.getByText('results.filters.scopeOpen')).toBeInTheDocument();
    const chips = document.getElementById('filter-rail-chips');
    expect(within(chips!).getAllByRole('combobox').length).toBe(7);
  });

  it('selecting a scope updates filters.scope', () => {
    const { onFiltersChange } = renderRail({ scopeOptions: SCOPE_OPTIONS });
    const chips = document.getElementById('filter-rail-chips');
    const scopeSelect = within(chips!)
      .getAllByRole('combobox')
      .find((el) => within(el).queryByText('results.filters.scopeMySchool'));
    expect(scopeSelect).toBeTruthy();
    fireEvent.change(scopeSelect!, { target: { value: 'campus' } });
    expect(onFiltersChange).toHaveBeenCalledWith({ ...DEFAULT_FILTERS, scope: 'campus' });
  });
});

describe('FilterRail — every dropdown says what it filters', () => {
  // A screen reader announced seven unnamed comboboxes; after picking
  // "Unpaid / not disclosed" nothing said it was the pay filter.
  it('names each select, the scope facet included', () => {
    renderRail({ scopeOptions: [['', 'results.filters.scopeAll'], ['campus', 'results.filters.scopeMySchool']] });
    const chips = document.getElementById('filter-rail-chips');
    const names = within(chips!).getAllByRole('combobox').map((select) => select.getAttribute('aria-label'));
    expect(names).toEqual([
      'results.filters.topicTag', 'results.filters.paidAria', 'results.filters.intlAria', 'results.filters.sourceAria',
      'results.filters.scopeAria', 'results.filters.locAria', 'results.filters.deadlineAria',
    ]);
    expect(screen.getByRole('combobox', { name: 'results.filters.paidAria' })).toHaveValue('');
  });

  it('submits any whole research tag, preserving other filters, and clears only that tag on an empty submission', () => {
    const filters: Filters = { ...DEFAULT_FILTERS, paid: 'yes', researchTopic: 'robotics' };
    const { onFiltersChange } = renderRail({ filters, topicSuggestions: ['robotics', 'control systems'] });
    const input = screen.getByRole('combobox', { name: 'results.filters.topicTag' });
    expect(input).toHaveValue('robotics');
    const suggestions = document.getElementById(input.getAttribute('list')!)!;
    expect(Array.from(suggestions.querySelectorAll('option'), option => option.value)).toEqual(['robotics', 'control systems']);
    fireEvent.change(input, { target: { value: '  graph neural networks  ' } });
    expect(onFiltersChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'results.filters.applyTopic' }));
    expect(onFiltersChange).toHaveBeenLastCalledWith({ ...filters, researchTopic: 'graph neural networks' });
    fireEvent.change(input, { target: { value: ' ' } });
    fireEvent.click(screen.getByRole('button', { name: 'results.filters.applyTopic' }));
    expect(onFiltersChange).toHaveBeenLastCalledWith({ ...filters, researchTopic: undefined });
  });

  it('has a name for each select in both languages', async () => {
    const { translate } = await import('@/i18n/translate');
    for (const key of ['paidAria', 'intlAria', 'sourceAria', 'scopeAria', 'locAria', 'deadlineAria', 'sortAria']) {
      for (const locale of ['en', 'zh'] as const) {
        expect(translate(locale, `results.filters.${key}`), `${locale} ${key}`).not.toBe(`results.filters.${key}`);
      }
      expect(translate('zh', `results.filters.${key}`)).not.toBe(translate('en', `results.filters.${key}`));
    }
  });
});

describe('FilterRail — cross-school toggle', () => {
  it('offers the cross-school toggle now that the facet is accepted', () => {
    renderRail();
    expect(screen.getByRole('button', { name: /crossSchool$/ })).toBeInTheDocument();
  });
});

describe('sourceLabel (derived source filter)', () => {
  const t = (k: string) => k;
  it('uses the i18n key for a known source', () => {
    expect(sourceLabel('uiuc_faculty', t)).toBe('results.filters.sourceUiucFaculty');
  });
  it('uses i18n keys for the UC Berkeley sources', () => {
    expect(sourceLabel('ucb_urap', t)).toBe('results.filters.sourceUcbUrap');
    expect(sourceLabel('ucb_urap_projects', t)).toBe('results.filters.sourceUcbUrapProjects');
    expect(sourceLabel('ucb_eecs_faculty', t)).toBe('results.filters.sourceUcbEecsFaculty');
    expect(sourceLabel('ucb_stat_faculty', t)).toBe('results.filters.sourceUcbStatFaculty');
    expect(sourceLabel('ucb_chem_faculty', t)).toBe('results.filters.sourceUcbChemFaculty');
    expect(sourceLabel('ucb_cee_faculty', t)).toBe('results.filters.sourceUcbCeeFaculty');
  });
  it('names the CMU project-list snapshot instead of humanizing its key', () => {
    expect(sourceLabel('cmu_uro_projects', t)).toBe('results.filters.sourceCmuUroProjects');
  });
  it('uses i18n keys for the UC Berkeley campus opportunity-graph sources', () => {
    // These three emit buckets must map to real labels — not the humanized
    // fallback ("Ucb Research Programs"), which reads as a bug in the UI.
    expect(sourceLabel('ucb_research_programs', t)).toBe(
      'results.filters.sourceUcbResearchPrograms',
    );
    expect(sourceLabel('ucb_external_research', t)).toBe(
      'results.filters.sourceUcbExternalResearch',
    );
    expect(sourceLabel('ucb_labs', t)).toBe('results.filters.sourceUcbLabs');
  });
  it('uses i18n keys for the campus-graph schools (Princeton)', () => {
    // The Top-50 rollout reuses the same three emit buckets per school; each
    // must resolve to a real label, not the humanized fallback.
    expect(sourceLabel('princeton_research_programs', t)).toBe(
      'results.filters.sourcePrincetonResearchPrograms',
    );
    expect(sourceLabel('princeton_external_research', t)).toBe(
      'results.filters.sourcePrincetonExternalResearch',
    );
    expect(sourceLabel('princeton_labs', t)).toBe('results.filters.sourcePrincetonLabs');
    expect(sourceLabel('umich_research_programs', t)).toBe(
      'results.filters.sourceUmichResearchPrograms',
    );
    expect(sourceLabel('umich_external_research', t)).toBe(
      'results.filters.sourceUmichExternalResearch',
    );
    expect(sourceLabel('umich_labs', t)).toBe('results.filters.sourceUmichLabs');
    expect(sourceLabel('umich_faculty', t)).toBe('results.filters.sourceUmichFaculty');
  });
  it('names the school for a source the label map never grew to cover', () => {
    // The map stopped at 86 entries while the registry reached 114 schools, so
    // 89.7% of active records fell to the humanizer and cards read "Jhu
    // Faculty" / "Uw External Research". The school's own catalog name is
    // already on hand; only the kind needs a phrase.
    expect(sourceLabel('jhu_faculty', t)).toBe('Johns Hopkins results.filters.kindFaculty');
    expect(sourceLabel('unc_faculty', t)).toBe('UNC Chapel Hill results.filters.kindFaculty');
    expect(sourceLabel('uw_external_research', t)).toBe('UW results.filters.kindExternalResearch');
    expect(sourceLabel('utexas_research_programs', t)).toBe(
      'UT Austin results.filters.kindResearchPrograms',
    );
    expect(sourceLabel('wisc_labs', t)).toBe('UW–Madison results.filters.kindLabs');
  });
  it('still humanizes a source whose school or kind it cannot name', () => {
    // simplify_internships is an aggregator, not a school; an unregistered
    // school and one-off kinds must still fall back to a readable label.
    expect(sourceLabel('simplify_internships', t)).toBe('Simplify Internships');
    expect(sourceLabel('unregistered_faculty', t)).toBe('Unregistered Faculty');
    expect(sourceLabel('jhu_urca_projects', t)).toBe('Jhu Urca Projects');
  });
  it('names the UCSB project list instead of reading its key aloud', () => {
    expect(sourceLabel('ucsb_urca_projects', t)).toBe('results.filters.sourceUcsbUrcaProjects');
  });
  it('every UC Berkeley faculty source maps to a label (no humanized fallback)', () => {
    // Mirrors the ucb_*_faculty collectors wired in refresh_all
    // (deactivate_stale_faculty.FACULTY_SOURCES). Each MUST resolve to a real
    // i18n key — never the "Ucb <Dept> Faculty" humanizer fallback, which reads
    // as a bug in the source filter once these collectors' records ship.
    const UCB_FACULTY_SOURCES = [
      'ucb_eecs_faculty', 'ucb_stat_faculty', 'ucb_chem_faculty', 'ucb_cee_faculty',
      'ucb_anthro_faculty', 'ucb_arch_faculty', 'ucb_astro_faculty', 'ucb_bioe_faculty',
      'ucb_cbe_faculty', 'ucb_dcrp_faculty', 'ucb_econ_faculty', 'ucb_eps_faculty',
      'ucb_espm_faculty', 'ucb_ib_faculty', 'ucb_ieor_faculty', 'ucb_larch_faculty',
      'ucb_law_faculty', 'ucb_ling_faculty', 'ucb_math_faculty', 'ucb_mcb_faculty',
      'ucb_me_faculty', 'ucb_mse_faculty', 'ucb_ne_faculty', 'ucb_nst_faculty',
      'ucb_physics_faculty', 'ucb_pmb_faculty', 'ucb_polisci_faculty',
      'ucb_psych_faculty', 'ucb_soc_faculty',
      // batch-2 departments (all 38 wired in refresh_all must be labeled)
      'ucb_education_faculty', 'ucb_english_faculty', 'ucb_geog_faculty',
      'ucb_haas_faculty', 'ucb_history_faculty', 'ucb_journalism_faculty',
      'ucb_philos_faculty', 'ucb_socwel_faculty', 'ucb_sph_faculty',
    ];
    expect(UCB_FACULTY_SOURCES).toHaveLength(38);
    for (const src of UCB_FACULTY_SOURCES) {
      // identity t returns the key when one is mapped; the humanizer would
      // return a "Ucb …" string with no 'results.filters.' prefix.
      expect(sourceLabel(src, t), src).toMatch(/^results\.filters\.sourceUcb\w+Faculty$/);
    }
  });
  it('humanizes an unknown source key (e.g. simplify_internships)', () => {
    expect(sourceLabel('simplify_internships', t)).toBe('Simplify Internships');
  });
});

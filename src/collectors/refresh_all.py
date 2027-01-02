"""
Refresh all opportunity data sources.
Runs enabled collectors, merges results, and prints a summary.

Usage:
    python -m src.collectors.refresh_all                    # refresh all sources
    python -m src.collectors.refresh_all --no-deep          # skip deep scraping
    python -m src.collectors.refresh_all --schools uw,wisc  # only those schools' collectors
    python -m src.collectors.refresh_all --national         # only school-less sources
"""

import inspect
import json
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from src.normalizers import duplicate_programs
from src.normalizers.deactivate_past import deactivate_past
from src.normalizers.deactivate_stale_faculty import (
    FACULTY_SOURCES,
    deactivate_deceased_faculty,
    deactivate_not_a_person_faculty,
    deactivate_retired_title_faculty,
    deactivate_staff_faculty,
    deactivate_stale_faculty,
    deactivate_trainee_faculty,
    finalize_unit_ledger,
    observed_profile_pages,
)
from src.normalizers.reviewed_faculty_profiles import apply_reviewed_faculty_profiles
from src.school_scope import deactivate_unsupported_schools


def _faculty_unit_ledger(scraped: list[dict]) -> dict[str, int]:
    """How many records this run's scrape produced, per department.

    The unit of proof for stale retirement. A department whose directory URL
    rotted appears with 0 (or not at all, which the pass treats the same way),
    so its stored records are preserved instead of being read as departures.
    """
    ledger: dict[str, int] = {}
    for record in scraped:
        unit = record.get("department")
        if isinstance(unit, str) and unit.strip():
            ledger[unit.strip()] = ledger.get(unit.strip(), 0) + 1
    return ledger
from src.normalizers.school_audience import SOURCE_DEFAULTS, apply_school_audience
from src.parsers.llm_tagger import apply_updates, needs_tagging, rule_based_tag
from src.publication_remediation import invalidate_population, population_summary, take_off_namesakes
from src.publication_trust import CURRENT_WORKS_GATE

from . import faculty_graph, source_health
from .atomic_json import atomic_write_json, atomic_write_text
from .campus_graph import (
    fetch_and_normalize_with_evidence as fetch_campus_graph_with_evidence,
)
from .campus_graph import (
    merge_into_processed as merge_campus_graph,
)
from .campus_graph import (
    national_source,
    retire_discovered_pages,
)
from .cmu_uro_projects import fetch_and_normalize as fetch_cmu_uro_projects
from .cmu_uro_projects import merge_into_processed as merge_cmu_uro_projects
from .faculty_condition_refresh import refresh_faculty_condition_sources
from .nsf_reu import deactivate_unlisted as deactivate_reu_unlisted
from .nsf_reu import fetch_and_normalize_with_evidence as fetch_reu_with_evidence
from .nsf_reu import merge_into_processed as merge_reu
from .nsf_reu import yield_to_stated_dates as yield_reu_to_stated_dates
from .pi_enricher import enrich_opportunities as enrich_pi
from .refresh_contract import (
    CONFIRMED_EMPTY_SOURCES,
    DAILY_NATIONAL_SOURCES,
    NATIONAL_SHARD,
    NATIONAL_SOURCES,
    UIUC_EMPTY_DEPARTMENT_KIND,
    evaluate_refresh_summary,
    expected_sources,
    shard_of_source,
    uiuc_empty_departments_degrade,
)
from .schools import SCHOOL_CONFIGS
from .schools.amherst_faculty import fetch_and_normalize as fetch_amherst_faculty
from .schools.amherst_faculty import merge_into_processed as merge_amherst_faculty
from .schools.arizona_faculty import fetch_and_normalize as fetch_arizona_faculty
from .schools.arizona_faculty import merge_into_processed as merge_arizona_faculty
from .schools.asu_faculty import fetch_and_normalize as fetch_asu_faculty
from .schools.asu_faculty import merge_into_processed as merge_asu_faculty
from .schools.barnard_faculty import fetch_and_normalize as fetch_barnard_faculty
from .schools.barnard_faculty import merge_into_processed as merge_barnard_faculty
from .schools.bates_faculty import fetch_and_normalize as fetch_bates_faculty
from .schools.bates_faculty import merge_into_processed as merge_bates_faculty

# Wave-3 batch 1 (2026-07-20)
from .schools.bc_faculty import fetch_and_normalize as fetch_bc_faculty
from .schools.bc_faculty import merge_into_processed as merge_bc_faculty
from .schools.boulder_faculty import fetch_and_normalize as fetch_boulder_faculty
from .schools.boulder_faculty import merge_into_processed as merge_boulder_faculty
from .schools.bowdoin_faculty import fetch_and_normalize as fetch_bowdoin_faculty
from .schools.bowdoin_faculty import merge_into_processed as merge_bowdoin_faculty
from .schools.brown_faculty import fetch_and_normalize as fetch_brown_faculty
from .schools.brown_faculty import merge_into_processed as merge_brown_faculty
from .schools.brynmawr_faculty import fetch_and_normalize as fetch_brynmawr_faculty
from .schools.brynmawr_faculty import merge_into_processed as merge_brynmawr_faculty
from .schools.bu_faculty import fetch_and_normalize as fetch_bu_faculty
from .schools.bu_faculty import merge_into_processed as merge_bu_faculty
from .schools.buffalo_faculty import fetch_and_normalize as fetch_buffalo_faculty
from .schools.buffalo_faculty import merge_into_processed as merge_buffalo_faculty
from .schools.caltech_faculty import fetch_and_normalize as fetch_caltech_faculty
from .schools.caltech_faculty import merge_into_processed as merge_caltech_faculty
from .schools.carleton_faculty import fetch_and_normalize as fetch_carleton_faculty
from .schools.carleton_faculty import merge_into_processed as merge_carleton_faculty
from .schools.casewestern_faculty import fetch_and_normalize as fetch_casewestern_faculty
from .schools.casewestern_faculty import merge_into_processed as merge_casewestern_faculty
from .schools.cincinnati_faculty import fetch_and_normalize as fetch_cincinnati_faculty
from .schools.cincinnati_faculty import merge_into_processed as merge_cincinnati_faculty
from .schools.clemson_faculty import fetch_and_normalize as fetch_clemson_faculty
from .schools.clemson_faculty import merge_into_processed as merge_clemson_faculty
from .schools.cmc_faculty import fetch_and_normalize as fetch_cmc_faculty
from .schools.cmc_faculty import merge_into_processed as merge_cmc_faculty
from .schools.cmu_faculty import fetch_and_normalize as fetch_cmu_faculty
from .schools.cmu_faculty import merge_into_processed as merge_cmu_faculty
from .schools.colby_faculty import fetch_and_normalize as fetch_colby_faculty
from .schools.colby_faculty import merge_into_processed as merge_colby_faculty
from .schools.colgate_faculty import fetch_and_normalize as fetch_colgate_faculty
from .schools.colgate_faculty import merge_into_processed as merge_colgate_faculty
from .schools.coloradocollege_faculty import fetch_and_normalize as fetch_coloradocollege_faculty
from .schools.coloradocollege_faculty import merge_into_processed as merge_coloradocollege_faculty
from .schools.colostate_faculty import fetch_and_normalize as fetch_colostate_faculty
from .schools.colostate_faculty import merge_into_processed as merge_colostate_faculty
from .schools.columbia_faculty import fetch_and_normalize as fetch_columbia_faculty
from .schools.columbia_faculty import merge_into_processed as merge_columbia_faculty
from .schools.cornell_faculty import fetch_and_normalize as fetch_cornell_faculty
from .schools.cornell_faculty import merge_into_processed as merge_cornell_faculty
from .schools.dartmouth_faculty import fetch_and_normalize as fetch_dartmouth_faculty
from .schools.dartmouth_faculty import merge_into_processed as merge_dartmouth_faculty
from .schools.davidson_faculty import fetch_and_normalize as fetch_davidson_faculty
from .schools.davidson_faculty import merge_into_processed as merge_davidson_faculty
from .schools.drexel_faculty import fetch_and_normalize as fetch_drexel_faculty
from .schools.drexel_faculty import merge_into_processed as merge_drexel_faculty
from .schools.duke_faculty import fetch_and_normalize as fetch_duke_faculty
from .schools.duke_faculty import merge_into_processed as merge_duke_faculty
from .schools.emory_faculty import fetch_and_normalize as fetch_emory_faculty
from .schools.emory_faculty import merge_into_processed as merge_emory_faculty
from .schools.fsu_faculty import fetch_and_normalize as fetch_fsu_faculty
from .schools.fsu_faculty import merge_into_processed as merge_fsu_faculty
from .schools.gatech_faculty import fetch_and_normalize as fetch_gatech_faculty
from .schools.gatech_faculty import merge_into_processed as merge_gatech_faculty
from .schools.georgetown_faculty import fetch_and_normalize as fetch_georgetown_faculty
from .schools.georgetown_faculty import merge_into_processed as merge_georgetown_faculty

# LAC ranks 11-25 (2026-07-23)
from .schools.grinnell_faculty import fetch_and_normalize as fetch_grinnell_faculty
from .schools.grinnell_faculty import merge_into_processed as merge_grinnell_faculty
from .schools.hamilton_faculty import fetch_and_normalize as fetch_hamilton_faculty
from .schools.hamilton_faculty import merge_into_processed as merge_hamilton_faculty
from .schools.harvard_faculty import fetch_and_normalize as fetch_harvard_faculty
from .schools.harvard_faculty import merge_into_processed as merge_harvard_faculty
from .schools.haverford_faculty import fetch_and_normalize as fetch_haverford_faculty
from .schools.haverford_faculty import merge_into_processed as merge_haverford_faculty
from .schools.houston_faculty import fetch_and_normalize as fetch_houston_faculty
from .schools.houston_faculty import merge_into_processed as merge_houston_faculty
from .schools.iastate_faculty import fetch_and_normalize as fetch_iastate_faculty
from .schools.iastate_faculty import merge_into_processed as merge_iastate_faculty
from .schools.indiana_faculty import fetch_and_normalize as fetch_indiana_faculty
from .schools.indiana_faculty import merge_into_processed as merge_indiana_faculty
from .schools.jhu_faculty import fetch_and_normalize as fetch_jhu_faculty
from .schools.jhu_faculty import merge_into_processed as merge_jhu_faculty
from .schools.kenyon_faculty import fetch_and_normalize as fetch_kenyon_faculty
from .schools.kenyon_faculty import merge_into_processed as merge_kenyon_faculty
from .schools.lehigh_faculty import fetch_and_normalize as fetch_lehigh_faculty
from .schools.lehigh_faculty import merge_into_processed as merge_lehigh_faculty
from .schools.lsu_faculty import fetch_and_normalize as fetch_lsu_faculty
from .schools.lsu_faculty import merge_into_processed as merge_lsu_faculty
from .schools.macalester_faculty import fetch_and_normalize as fetch_macalester_faculty
from .schools.macalester_faculty import merge_into_processed as merge_macalester_faculty
from .schools.miami_faculty import fetch_and_normalize as fetch_miami_faculty
from .schools.miami_faculty import merge_into_processed as merge_miami_faculty
from .schools.middlebury_faculty import fetch_and_normalize as fetch_middlebury_faculty
from .schools.middlebury_faculty import merge_into_processed as merge_middlebury_faculty
from .schools.mit_faculty import fetch_and_normalize as fetch_mit_faculty
from .schools.mit_faculty import merge_into_processed as merge_mit_faculty
from .schools.msu_faculty import fetch_and_normalize as fetch_msu_faculty
from .schools.msu_faculty import merge_into_processed as merge_msu_faculty
from .schools.ncsu_faculty import fetch_and_normalize as fetch_ncsu_faculty
from .schools.ncsu_faculty import merge_into_processed as merge_ncsu_faculty
from .schools.nd_faculty import fetch_and_normalize as fetch_nd_faculty
from .schools.nd_faculty import merge_into_processed as merge_nd_faculty
from .schools.neu_faculty import fetch_and_normalize as fetch_neu_faculty
from .schools.neu_faculty import merge_into_processed as merge_neu_faculty
from .schools.njit_faculty import fetch_and_normalize as fetch_njit_faculty
from .schools.njit_faculty import merge_into_processed as merge_njit_faculty
from .schools.northwestern_faculty import fetch_and_normalize as fetch_northwestern_faculty
from .schools.northwestern_faculty import merge_into_processed as merge_northwestern_faculty
from .schools.nyu_faculty import fetch_and_normalize as fetch_nyu_faculty
from .schools.nyu_faculty import merge_into_processed as merge_nyu_faculty
from .schools.oregonstate_faculty import fetch_and_normalize as fetch_oregonstate_faculty
from .schools.oregonstate_faculty import merge_into_processed as merge_oregonstate_faculty
from .schools.osu_faculty import fetch_and_normalize as fetch_osu_faculty
from .schools.osu_faculty import merge_into_processed as merge_osu_faculty
from .schools.pitt_faculty import fetch_and_normalize as fetch_pitt_faculty
from .schools.pitt_faculty import merge_into_processed as merge_pitt_faculty
from .schools.pomona_faculty import fetch_and_normalize as fetch_pomona_faculty
from .schools.pomona_faculty import merge_into_processed as merge_pomona_faculty
from .schools.princeton_faculty import fetch_and_normalize as fetch_princeton_faculty
from .schools.princeton_faculty import merge_into_processed as merge_princeton_faculty
from .schools.psu_faculty import fetch_and_normalize as fetch_psu_faculty
from .schools.psu_faculty import merge_into_processed as merge_psu_faculty
from .schools.purdue_faculty import fetch_and_normalize as fetch_purdue_faculty
from .schools.purdue_faculty import merge_into_processed as merge_purdue_faculty
from .schools.rice_faculty import fetch_and_normalize as fetch_rice_faculty
from .schools.rice_faculty import merge_into_processed as merge_rice_faculty
from .schools.rochester_faculty import fetch_and_normalize as fetch_rochester_faculty
from .schools.rochester_faculty import merge_into_processed as merge_rochester_faculty
from .schools.rpi_faculty import fetch_and_normalize as fetch_rpi_faculty
from .schools.rpi_faculty import merge_into_processed as merge_rpi_faculty
from .schools.rutgers_faculty import fetch_and_normalize as fetch_rutgers_faculty
from .schools.rutgers_faculty import merge_into_processed as merge_rutgers_faculty
from .schools.sbu_faculty import fetch_and_normalize as fetch_sbu_faculty
from .schools.sbu_faculty import merge_into_processed as merge_sbu_faculty
from .schools.smith_faculty import fetch_and_normalize as fetch_smith_faculty
from .schools.smith_faculty import merge_into_processed as merge_smith_faculty
from .schools.stanford_faculty import fetch_and_normalize as fetch_stanford_faculty
from .schools.stanford_faculty import merge_into_processed as merge_stanford_faculty

# Wave-5 batch 1 (2026-07-20)
from .schools.stevens_faculty import fetch_and_normalize as fetch_stevens_faculty
from .schools.stevens_faculty import merge_into_processed as merge_stevens_faculty
from .schools.swarthmore_faculty import fetch_and_normalize as fetch_swarthmore_faculty
from .schools.swarthmore_faculty import merge_into_processed as merge_swarthmore_faculty
from .schools.syracuse_faculty import fetch_and_normalize as fetch_syracuse_faculty
from .schools.syracuse_faculty import merge_into_processed as merge_syracuse_faculty
from .schools.tamu_faculty import fetch_and_normalize as fetch_tamu_faculty
from .schools.tamu_faculty import merge_into_processed as merge_tamu_faculty
from .schools.tufts_faculty import fetch_and_normalize as fetch_tufts_faculty
from .schools.tufts_faculty import merge_into_processed as merge_tufts_faculty
from .schools.ucd_faculty import fetch_and_normalize as fetch_ucd_faculty
from .schools.ucd_faculty import merge_into_processed as merge_ucd_faculty
from .schools.ucf_faculty import fetch_and_normalize as fetch_ucf_faculty
from .schools.ucf_faculty import merge_into_processed as merge_ucf_faculty
from .schools.uchicago_faculty import fetch_and_normalize as fetch_uchicago_faculty
from .schools.uchicago_faculty import merge_into_processed as merge_uchicago_faculty
from .schools.uci_faculty import fetch_and_normalize as fetch_uci_faculty
from .schools.uci_faculty import merge_into_processed as merge_uci_faculty
from .schools.ucla_faculty import fetch_and_normalize as fetch_ucla_faculty
from .schools.ucla_faculty import merge_into_processed as merge_ucla_faculty
from .schools.uconn_faculty import fetch_and_normalize as fetch_uconn_faculty
from .schools.uconn_faculty import merge_into_processed as merge_uconn_faculty
from .schools.ucr_faculty import fetch_and_normalize as fetch_ucr_faculty
from .schools.ucr_faculty import merge_into_processed as merge_ucr_faculty
from .schools.ucsb_faculty import fetch_and_normalize as fetch_ucsb_faculty
from .schools.ucsb_faculty import merge_into_processed as merge_ucsb_faculty
from .schools.ucsc_faculty import fetch_and_normalize as fetch_ucsc_faculty
from .schools.ucsc_faculty import merge_into_processed as merge_ucsc_faculty
from .schools.ucsd_faculty import fetch_and_normalize as fetch_ucsd_faculty
from .schools.ucsd_faculty import merge_into_processed as merge_ucsd_faculty
from .schools.udel_faculty import fetch_and_normalize as fetch_udel_faculty
from .schools.udel_faculty import merge_into_processed as merge_udel_faculty
from .schools.uf_faculty import fetch_and_normalize as fetch_uf_faculty
from .schools.uf_faculty import merge_into_processed as merge_uf_faculty
from .schools.uga_faculty import fetch_and_normalize as fetch_uga_faculty
from .schools.uga_faculty import merge_into_processed as merge_uga_faculty
from .schools.uiowa_faculty import fetch_and_normalize as fetch_uiowa_faculty
from .schools.uiowa_faculty import merge_into_processed as merge_uiowa_faculty
from .schools.uky_faculty import fetch_and_normalize as fetch_uky_faculty
from .schools.uky_faculty import merge_into_processed as merge_uky_faculty
from .schools.umass_faculty import fetch_and_normalize as fetch_umass_faculty
from .schools.umass_faculty import merge_into_processed as merge_umass_faculty
from .schools.umd_faculty import fetch_and_normalize as fetch_umd_faculty
from .schools.umd_faculty import merge_into_processed as merge_umd_faculty
from .schools.umich_faculty import fetch_and_normalize as fetch_umich_faculty
from .schools.umich_faculty import merge_into_processed as merge_umich_faculty
from .schools.umn_faculty import fetch_and_normalize as fetch_umn_faculty
from .schools.umn_faculty import merge_into_processed as merge_umn_faculty
from .schools.unc_faculty import fetch_and_normalize as fetch_unc_faculty
from .schools.unc_faculty import merge_into_processed as merge_unc_faculty
from .schools.unl_faculty import fetch_and_normalize as fetch_unl_faculty
from .schools.unl_faculty import merge_into_processed as merge_unl_faculty
from .schools.upenn_faculty import fetch_and_normalize as fetch_upenn_faculty
from .schools.upenn_faculty import merge_into_processed as merge_upenn_faculty
from .schools.usc_faculty import fetch_and_normalize as fetch_usc_faculty
from .schools.usc_faculty import merge_into_processed as merge_usc_faculty
from .schools.usf_faculty import fetch_and_normalize as fetch_usf_faculty
from .schools.usf_faculty import merge_into_processed as merge_usf_faculty
from .schools.utah_faculty import fetch_and_normalize as fetch_utah_faculty
from .schools.utah_faculty import merge_into_processed as merge_utah_faculty
from .schools.utdallas_faculty import fetch_and_normalize as fetch_utdallas_faculty
from .schools.utdallas_faculty import merge_into_processed as merge_utdallas_faculty
from .schools.utexas_faculty import fetch_and_normalize as fetch_utexas_faculty
from .schools.utexas_faculty import merge_into_processed as merge_utexas_faculty
from .schools.utk_faculty import fetch_and_normalize as fetch_utk_faculty
from .schools.utk_faculty import merge_into_processed as merge_utk_faculty
from .schools.uva_faculty import fetch_and_normalize as fetch_uva_faculty
from .schools.uva_faculty import merge_into_processed as merge_uva_faculty
from .schools.uw_faculty import fetch_and_normalize as fetch_uw_faculty
from .schools.uw_faculty import merge_into_processed as merge_uw_faculty
from .schools.vanderbilt_faculty import fetch_and_normalize as fetch_vanderbilt_faculty
from .schools.vanderbilt_faculty import merge_into_processed as merge_vanderbilt_faculty
from .schools.vassar_faculty import fetch_and_normalize as fetch_vassar_faculty
from .schools.vassar_faculty import merge_into_processed as merge_vassar_faculty

# Wave-2 batch 1 (2026-07-18).
from .schools.vt_faculty import fetch_and_normalize as fetch_vt_faculty
from .schools.vt_faculty import merge_into_processed as merge_vt_faculty
from .schools.washu_faculty import fetch_and_normalize as fetch_washu_faculty
from .schools.washu_faculty import merge_into_processed as merge_washu_faculty
from .schools.wellesley_faculty import fetch_and_normalize as fetch_wellesley_faculty
from .schools.wellesley_faculty import merge_into_processed as merge_wellesley_faculty
from .schools.wesleyan_faculty import fetch_and_normalize as fetch_wesleyan_faculty
from .schools.wesleyan_faculty import merge_into_processed as merge_wesleyan_faculty

# Top-10 liberal arts colleges (2026-07-21)
from .schools.wisc_faculty import fetch_and_normalize as fetch_wisc_faculty
from .schools.wisc_faculty import merge_into_processed as merge_wisc_faculty
from .schools.wlu_faculty import fetch_and_normalize as fetch_wlu_faculty
from .schools.wlu_faculty import merge_into_processed as merge_wlu_faculty
from .schools.wpi_faculty import fetch_and_normalize as fetch_wpi_faculty
from .schools.wpi_faculty import merge_into_processed as merge_wpi_faculty
from .schools.yale_faculty import fetch_and_normalize as fetch_yale_faculty
from .schools.yale_faculty import merge_into_processed as merge_yale_faculty
from .simplify_internships import deactivate_stale as deactivate_simplify_stale
from .simplify_internships import fetch_and_normalize as fetch_simplify
from .simplify_internships import merge_into_processed as merge_simplify
from .ucb_anthro_faculty import fetch_and_normalize as fetch_ucb_anthro
from .ucb_arch_faculty import fetch_and_normalize as fetch_ucb_arch
from .ucb_astro_faculty import fetch_and_normalize as fetch_ucb_astro
from .ucb_bioe_faculty import fetch_and_normalize as fetch_ucb_bioe
from .ucb_campus import (
    fetch_and_normalize_with_evidence as fetch_ucb_campus_with_evidence,
)
from .ucb_campus import merge_into_processed as merge_ucb_campus
from .ucb_campus import national_source as ucb_national_source
from .ucb_cbe_faculty import fetch_and_normalize as fetch_ucb_cbe
from .ucb_cee_faculty import fetch_and_normalize as fetch_ucb_cee
from .ucb_chem_faculty import fetch_and_normalize as fetch_ucb_chem
from .ucb_classics_faculty import fetch_and_normalize as fetch_ucb_classics
from .ucb_common import (
    REFUSAL_REASONS,
    collapse_ucb_joint_appointments,
    rejected_certificate_report,
    reset_certificate_circuit,
)
from .ucb_common import (
    _null_shared_contact_emails as _null_ucb_shared_contact_emails,
)
from .ucb_common import merge_into_processed as merge_ucb_cee
from .ucb_common import merge_into_processed as merge_ucb_chem
from .ucb_common import merge_into_processed as merge_ucb_eecs
from .ucb_common import merge_into_processed as merge_ucb_faculty
from .ucb_common import merge_into_processed as merge_ucb_stat
from .ucb_complit_faculty import fetch_and_normalize as fetch_ucb_complit
from .ucb_datascience_faculty import fetch_and_normalize as fetch_ucb_datascience
from .ucb_dcrp_faculty import fetch_and_normalize as fetch_ucb_dcrp
from .ucb_econ_faculty import fetch_and_normalize as fetch_ucb_econ
from .ucb_education_faculty import fetch_and_normalize as fetch_ucb_education
from .ucb_eecs_faculty import fetch_and_normalize as fetch_ucb_eecs
from .ucb_english_faculty import fetch_and_normalize as fetch_ucb_english
from .ucb_eps_faculty import fetch_and_normalize as fetch_ucb_eps
from .ucb_espm_faculty import fetch_and_normalize as fetch_ucb_espm
from .ucb_extra_faculty import fetch_and_normalize as fetch_ucb_extra
from .ucb_filmmedia_faculty import fetch_and_normalize as fetch_ucb_filmmedia
from .ucb_french_faculty import fetch_and_normalize as fetch_ucb_french
from .ucb_geog_faculty import fetch_and_normalize as fetch_ucb_geog
from .ucb_german_faculty import fetch_and_normalize as fetch_ucb_german
from .ucb_haas_faculty import fetch_and_normalize as fetch_ucb_haas
from .ucb_history_faculty import fetch_and_normalize as fetch_ucb_history
from .ucb_ib_faculty import fetch_and_normalize as fetch_ucb_ib
from .ucb_ieor_faculty import fetch_and_normalize as fetch_ucb_ieor
from .ucb_journalism_faculty import fetch_and_normalize as fetch_ucb_journalism
from .ucb_larch_faculty import fetch_and_normalize as fetch_ucb_larch
from .ucb_law_faculty import fetch_and_normalize as fetch_ucb_law
from .ucb_ling_faculty import fetch_and_normalize as fetch_ucb_ling
from .ucb_math_faculty import fetch_and_normalize as fetch_ucb_math
from .ucb_mcb_faculty import fetch_and_normalize as fetch_ucb_mcb
from .ucb_me_faculty import fetch_and_normalize as fetch_ucb_me
from .ucb_mse_faculty import fetch_and_normalize as fetch_ucb_mse
from .ucb_music_faculty import fetch_and_normalize as fetch_ucb_music
from .ucb_ne_faculty import fetch_and_normalize as fetch_ucb_ne
from .ucb_neuro_faculty import fetch_and_normalize as fetch_ucb_neuro
from .ucb_nst_faculty import fetch_and_normalize as fetch_ucb_nst
from .ucb_philos_faculty import fetch_and_normalize as fetch_ucb_philos
from .ucb_physics_faculty import fetch_and_normalize as fetch_ucb_physics
from .ucb_pmb_faculty import fetch_and_normalize as fetch_ucb_pmb
from .ucb_polisci_faculty import fetch_and_normalize as fetch_ucb_polisci
from .ucb_psych_faculty import fetch_and_normalize as fetch_ucb_psych
from .ucb_publicpolicy_faculty import fetch_and_normalize as fetch_ucb_publicpolicy
from .ucb_rhetoric_faculty import fetch_and_normalize as fetch_ucb_rhetoric
from .ucb_scandinavian_faculty import fetch_and_normalize as fetch_ucb_scandinavian
from .ucb_slavic_faculty import fetch_and_normalize as fetch_ucb_slavic
from .ucb_soc_faculty import fetch_and_normalize as fetch_ucb_soc
from .ucb_socwel_faculty import fetch_and_normalize as fetch_ucb_socwel
from .ucb_spanish_portuguese_faculty import fetch_and_normalize as fetch_ucb_spanish_portuguese
from .ucb_sph_faculty import fetch_and_normalize as fetch_ucb_sph
from .ucb_stat_faculty import fetch_and_normalize as fetch_ucb_stat
from .ucb_tdps_faculty import fetch_and_normalize as fetch_ucb_tdps
from .ucb_urap import fetch_and_normalize as fetch_ucb_urap
from .ucb_urap import merge_into_processed as merge_ucb_urap
from .ucb_urap_projects import fetch_and_normalize as fetch_ucb_urap_projects
from .ucb_urap_projects import merge_into_processed as merge_ucb_urap_projects
from .ucsb_urca_projects import (
    fetch_and_normalize_with_evidence as fetch_ucsb_urca_projects_with_evidence,
)
from .ucsb_urca_projects import (
    merge_snapshot_into_processed as merge_ucsb_urca_projects,
)
from .uiuc_drp import fetch_and_normalize as fetch_drp
from .uiuc_drp import merge_into_processed as merge_drp
from .uiuc_faculty import (
    _null_shared_admin_emails,
    _null_unit_inbox_emails,
    _strip_furniture_keywords,
    deactivate_gone_profiles,
    deactivate_unlisted_emeritus,
    enforce_final_shared_keyword_invariant,
)
from .uiuc_faculty import fetch_and_normalize as fetch_faculty
from .uiuc_faculty import merge_into_processed as merge_faculty
from .uiuc_faculty import missing_departments as faculty_missing_departments
from .uiuc_faculty import refused_departments as faculty_refused_departments
from .uiuc_html_faculty import fetch_and_normalize as fetch_html_faculty
from .uiuc_html_faculty import refused_units as html_refused_units
from .uiuc_js_faculty import fetch_and_normalize as fetch_js_faculty
from .uiuc_json_faculty import fetch_and_normalize as fetch_json_faculty
from .uiuc_other import fetch_and_normalize as fetch_other
from .uiuc_other import merge_into_processed as merge_other
from .uiuc_our_rss import delist_old_posts as delist_rss_old_posts
from .uiuc_our_rss import fetch_and_normalize as fetch_rss
from .uiuc_our_rss import merge_into_processed as merge_rss
from .uiuc_siebel import fetch_and_normalize as fetch_siebel
from .uiuc_siebel import merge_into_processed as merge_siebel
from .uiuc_sro import deactivate_unlisted as deactivate_sro_unlisted
from .uiuc_sro import fetch_and_normalize_with_evidence as fetch_sro_with_evidence
from .uiuc_sro import merge_into_processed as merge_sro
from .uiuc_urap import fetch_and_normalize as fetch_urap
from .uiuc_urap import merge_into_processed as merge_urap
from .uiuc_ursa import fetch_and_normalize as fetch_ursa
from .uiuc_ursa import merge_into_processed as merge_ursa

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_FILE = PROJECT_ROOT / "data" / "processed" / "opportunities.json"
STATUS_FILE = PROJECT_ROOT / "data" / "processed" / "collector_status.json"
STATUS_HISTORY_FILE = PROJECT_ROOT / "data" / "processed" / "collector_status_history.jsonl"
TRACKING_FILE = PROJECT_ROOT / "data" / "processed" / "professor_tracking.json"

STATUS_HISTORY_MAX_ENTRIES = 200
_BASE_SHA_RE = re.compile(r"[0-9a-f]{40}")
_RUN_NUMBER_RE = re.compile(r"[1-9][0-9]*")


def _run_start_corpus(
    path: Path,
) -> tuple[frozenset[str], dict[str, dict], dict[tuple[str | None, str], frozenset[str]],
           frozenset[str]]:
    """Every record id in the corpus file at ``path``, the archive stamps of the
    duplicates the same-person collapse keeps there, the profile pages it
    holds a capture of that is not marked failed, with the fields their rows
    hold, and the ids of its active rows; none when it is absent."""
    if not path.exists():
        return frozenset(), {}, {}, frozenset()
    with open(path, encoding="utf-8") as f:
        rows = [o for o in json.load(f) if isinstance(o, dict) and o.get("id")]
    return (frozenset(o["id"] for o in rows), faculty_graph.duplicate_archive_stamps(rows),
            faculty_graph.captured_profile_pages(rows),
            frozenset(o["id"] for o in rows
                      if (o.get("metadata") or {}).get("is_active") is not False))


def _list_duplicate_programs_again(path: Path) -> dict[str, str]:
    """Put the rows the last run's duplicate pass hid back on the listings of the
    corpus file at ``path``, and return the day each left; none when it is absent."""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    since = duplicate_programs.show_again(rows)
    if since:
        atomic_write_json(path, rows)
    return since


def _stored_active_rows(path: Path, source: str) -> list[dict]:
    """The active rows the corpus file at ``path`` holds for ``source``; none
    when it is absent. Read only when a source or one of its departments came
    back empty, to tell one with rows to keep from one that never had any."""
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [o for o in json.load(f)
                if isinstance(o, dict) and o.get("source") == source
                and (o.get("metadata") or {}).get("is_active") is not False]


def _trim_history_to_max(path: Path, max_entries: int) -> None:
    """Drop the oldest entries when the JSONL grows past ``max_entries``.

    Cheap line-count + slice rewrite — collector_status_history.jsonl is
    written 1x/day so this never crosses 200KB. Idempotent.
    """
    try:
        with path.open("r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) <= max_entries:
            return
        atomic_write_text(path, "".join(lines[-max_entries:]))
    except OSError as e:
        logger.warning("Failed to trim collector history: %s", e)


def write_status(summary: dict) -> None:
    """Persist a per-collector run summary for the admin dashboard.

    Writes two artifacts:

      * ``collector_status.json`` — overwritten each run, contains the
        latest snapshot. The ``/admin/collector-status`` endpoint reads this.
      * ``collector_status_history.jsonl`` — append-only log capped at
        ``STATUS_HISTORY_MAX_ENTRIES`` rows (~6 months at the daily shard
        cadence). The ``/admin/collector-status/history`` endpoint reads
        this for the per-source freshness trend chart.
    """
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(STATUS_FILE, summary, sort_keys=True)
    except OSError as e:
        # The latest snapshot is publication evidence. Returning success here
        # would let the artifact builder pair new shards with a stale green
        # status file left by an earlier run.
        logger.error("Failed to write collector status: %s", e)
        raise

    history_entry = {
        "t": summary.get("timestamp"),
        "duration_seconds": summary.get("duration_seconds"),
        "total_new": summary.get("total_new", 0),
        "total_updated": summary.get("total_updated", 0),
        "total_in_file": summary.get("total_in_file", 0),
        "sources": {
            name: {
                "status": info.get("status"),
                "new": info.get("new"),
                "updated": info.get("updated"),
                "fetched": info.get("fetched"),
            }
            for name, info in (summary.get("sources") or {}).items()
            if isinstance(info, dict)
        },
    }
    try:
        with STATUS_HISTORY_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(history_entry, sort_keys=True) + "\n")
        _trim_history_to_max(STATUS_HISTORY_FILE, STATUS_HISTORY_MAX_ENTRIES)
    except OSError as e:
        logger.warning("Failed to append collector status history: %s", e)


def refresh_run_ok(summary: dict) -> bool:
    """True iff no source in this run's summary reported an error.

    This is the release-gate's honest "refresh_ok" input: pipeline execution
    alone is not a successful refresh — any failed fetch/merge in the run
    (status "error") disqualifies it, while sources this shard simply did not
    attempt write nothing into the summary and are judged by the tracking
    freshness TTL instead.
    """
    return not any(
        isinstance(info, dict) and info.get("status") == "error"
        for info in (summary.get("sources") or {}).values()
    )


def _update_professor_tracking(
    all_opps: list[dict],
    summary: dict,
    *,
    refresh_ok: bool,
) -> None:
    """Append verified professor change events derived from this refresh.

    Never raises: professor tracking is an additive artifact and a failure
    here must not fail the refresh or block the corpus write that already
    happened. Errors are logged and surfaced in the summary only.

    Runs after every collector has reported, so the artifact's release block
    is computed from this run's real per-source statuses.
    """
    try:
        from src.tracking.professor_profiles import update_tracking_file

        stats = update_tracking_file(
            all_opps, TRACKING_FILE, refresh_ok=refresh_ok,
        )
        summary["sources"]["professor_tracking"] = {
            **stats,
            "status": "ok",
            "publication_status": "local_only_not_in_refresh_artifact",
        }
        logger.info(
            "professor_tracking: %d profile baseline(s), %d event(s) (%d new), "
            "release_ready=%s (freshness %s%%, %d fully-stale school(s))",
            stats["profiles"], stats["events"], stats["new_events"],
            stats["release_ready"], stats["freshness_pct"],
            stats["fully_stale_school_count"],
        )
    except Exception as e:
        logger.error(f"Professor tracking update failed (non-fatal): {e}")
        summary["sources"]["professor_tracking"] = {"status": "error", "error": str(e)}


def validate_shard_selection(
    schools: set[str] | frozenset[str] | None,
    *,
    national: bool = False,
    national_sources: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Raise ValueError for a shard request refresh_all would refuse.

    One function so the runtime check and the workflow-contract test share
    the same rules — the 2026-08-08 dispatch crashed 15 minutes in because
    the workflow's Saturday shard string still listed ucd after the engine
    adopted the ucd singleton rule, and nothing pinned the two together.
    """
    if national and schools is not None:
        raise ValueError("national and school shards are mutually exclusive")
    if national_sources:
        if schools is None:
            raise ValueError("national sources ride a school shard; the national "
                             "and full runs already refresh them")
        unknown = set(national_sources) - DAILY_NATIONAL_SOURCES
        if unknown:
            raise ValueError(
                f"not a national source a school shard can refresh: {sorted(unknown)}; "
                f"known: {sorted(DAILY_NATIONAL_SOURCES)}")
    if schools is not None:
        if not schools:
            raise ValueError("schools shard must name at least one school slug")
        if "ucd" in schools and len(schools) != 1:
            raise ValueError("ucd must run as an isolated single-school shard")
        known = {school for school, _ in SOURCE_DEFAULTS.values() if school}
        unknown = set(schools) - known
        if unknown:
            raise ValueError(
                f"unknown school slug(s): {sorted(unknown)}; known: {sorted(known)}")


class _ConditionCheckpoint:
    """Batch full-corpus snapshots; normal/error exit must explicitly flush.

    Hard process termination can lose at most batch_pages - 1 changed page
    attempts. Source truth is never dated until the corresponding fetch; this
    buffer only limits full-corpus disk I/O, not network request accounting.
    """
    def __init__(self, path, records, *, batch_pages=20, interval_seconds=60, clock=time.monotonic):
        self.path, self.records = path, records
        self.batch_pages, self.interval_seconds, self.clock = batch_pages, interval_seconds, clock
        self.pending = 0
        self.last_flush = clock()

    def __call__(self):
        self.pending += 1
        if self.pending >= self.batch_pages or self.clock() - self.last_flush >= self.interval_seconds:
            self.flush()

    def flush(self):
        if self.pending:
            atomic_write_json(self.path, self.records)
            self.pending = 0
            self.last_flush = self.clock()


def refresh_all(
    deep: bool = True,
    schools: set[str] | None = None,
    national: bool = False,
    provenance: dict | None = None,
    time_budget_minutes: float | None = None,
    condition_max_requests: int = 100,
    condition_max_pages: int = 100,
    national_sources: set[str] | frozenset[str] = frozenset(),
) -> dict:
    """Run enabled collectors and merge results.

    ``schools`` shards the run to collectors belonging to those school slugs;
    ``national`` selects the school-less sources (SRO catalog, NSF REU,
    Simplify, and the campus programs open to every school). Neither flag =
    full run. ``national_sources`` adds those national sources, and no other,
    to a ``schools`` run (DAILY_NATIONAL_SOURCES: the internship list, which
    every scheduled day reads). Skipped collectors write NOTHING into
    ``summary["sources"]`` — deactivate_stale_faculty only considers sources
    reporting "ok" in this run's summary, so a shard run provably cannot
    deactivate another school's records.

    The no-selector full run remains a local maintenance mode; the publication
    workflow and artifact boundary require an explicit bounded shard. UCD's
    singleton rule therefore applies to explicit publication shards without
    removing the local diagnostic full-run path.

    Returns a summary dict with counts per source and totals.
    """
    validate_shard_selection(schools, national=national, national_sources=national_sources)
    for name, value in (("condition_max_requests", condition_max_requests),
                        ("condition_max_pages", condition_max_pages)):
        if type(value) is not int or not 0 <= value <= 10000:
            raise ValueError(f"Invalid {name}.")
    sharded = national or schools is not None
    # A certificate rejected in an earlier call is not this run's evidence.
    reset_certificate_circuit()
    # A row that gave way to another list's row for the same program is an
    # ordinary row until the end of this run: a merge writes its metadata anew,
    # and the retirement passes leave alone what is already off the listings.
    gave_way = _list_duplicate_programs_again(PROCESSED_FILE)
    # Ids a student may already hold (saved, linked, emailed): the corpus before
    # any collector merges into it. The uiuc merge's dedups and the same-person
    # collapse archive these, and need the stamps of the rows archived before: a
    # merge replaces them. The monthly profile pass skips the people whose
    # page was captured and whose row holds the fields it reads. The retirement
    # pass weighs a unit's read against the rows that were active then.
    published_ids, archive_stamps, captured_pages, active_at_start = _run_start_corpus(
        PROCESSED_FILE)

    def selected(school: str | None) -> bool:
        if not sharded:
            return True
        if school is None:
            return national
        return schools is not None and school in schools

    summary = {
        "timestamp": datetime.now(UTC).replace(tzinfo=None).isoformat(),
        "request": {
            "schools": sorted(schools) if schools is not None else None,
            "national": national,
            "deep": deep,
        },
        "sources": {},
        "total_new": 0,
        "total_updated": 0,
        "total_in_file": 0,
    }
    if national_sources:
        summary["request"]["national_sources"] = sorted(national_sources)
    if provenance is not None:
        summary["provenance"] = dict(provenance)
    if sharded:
        summary["shard"] = {"schools": sorted(schools or []), "national": national}

    # Wall-clock budget: when exhausted, stop STARTING sources. The CI job's
    # hard timeout kills the process mid-write and publishes nothing (the
    # 2026-08-07 scheduled run died at the 300-minute cap inside jhu_faculty
    # after ucsd ate 4.5h) — deferring the un-started tail instead lets every
    # completed school still publish. A deferred source reports
    # ``deferred_deadline``, never "ok", so deactivate_stale_faculty provably
    # cannot retire its records off a run that skipped it.
    deadline = (
        time.monotonic() + time_budget_minutes * 60
        if time_budget_minutes is not None else None
    )
    summary["time_budget"] = {
        "budget_minutes": time_budget_minutes, "deferred": 0, "partial": 0,
    }

    def defer(source_name: str) -> bool:
        if deadline is None or time.monotonic() < deadline:
            return False
        summary["sources"][source_name] = {"status": "deferred_deadline"}
        summary["time_budget"]["deferred"] += 1
        logger.warning("%s deferred: run time budget exhausted", source_name)
        return True

    def budget_seconds_remaining() -> float | None:
        # Feeds faculty_graph.source_budget so a source STARTED under the
        # deadline still stops AT the deadline (partial harvest) instead of
        # running unbounded into the CI job's hard kill — defer() alone left
        # that hole open (ucsd's 4.5h, 2026-08-07).
        if deadline is None:
            return None
        return max(0.0, deadline - time.monotonic())

    # 1. OUR RSS feed
    if selected("uiuc"):
        logger.info("=" * 50)
        logger.info("Collecting from UIUC OUR RSS feed...")
        try:
            rss_opps = fetch_rss()
            added, updated = merge_rss(rss_opps)
            summary["sources"]["uiuc_our_rss"] = {
                "fetched": len(rss_opps),
                "new": added,
                "updated": updated,
                "status": "ok",
            }
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(f"RSS: {len(rss_opps)} fetched, {added} new, {updated} updated")
        except Exception as e:
            logger.error(f"RSS collection failed: {e}")
            summary["sources"]["uiuc_our_rss"] = {"status": "error", "error": str(e)}

    # 2. SRO database (with optional deep scraping). National: it catalogs
    # external programs hosted elsewhere (school=None in SOURCE_DEFAULTS).
    # Only a listing read to its last page, every row parsed and normalized,
    # fills sro_listed_ids for the deactivate_sro_unlisted pass below, with one
    # listed page as its control.
    sro_listed_ids: set[str] = set()
    sro_control_url = ""
    if selected(None):
        logger.info("=" * 50)
        logger.info(f"Collecting from UIUC SRO database (deep={deep})...")
        try:
            sro_opps, sro_evidence = fetch_sro_with_evidence(deep=deep)
            added, updated = merge_sro(sro_opps)
            if sro_evidence.get("list_complete") is True and sro_evidence.get("normalization_failed") == 0:
                sro_listed_ids = {o["id"] for o in sro_opps}
                sro_control_url = sro_opps[0]["url"] if sro_opps else ""
            summary["sources"]["uiuc_sro"] = {
                **sro_evidence,
                "fetched": len(sro_opps),
                "new": added,
                "updated": updated,
                "deep": deep,
                "status": "ok",
            }
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(f"SRO: {len(sro_opps)} fetched, {added} new, {updated} updated")
        except Exception as e:
            logger.error(f"SRO collection failed: {e}")
            summary["sources"]["uiuc_sro"] = {"status": "error", "error": str(e)}

    # 3. NSF REU database (national)
    reu_read_ids: set[str] = set()
    reu_listed_ids: set[str] = set()
    reu_left_out: list[str] = []
    if selected(None):
        logger.info("=" * 50)
        logger.info("Collecting from NSF REU Awards API...")
        try:
            reu_opps, reu_evidence = fetch_reu_with_evidence()
            reu_left_out = reu_evidence.pop("left_out", [])
            reu_complete = reu_evidence.get("list_complete") is True
            added, updated = merge_reu(reu_opps, complete=reu_complete)
            reu_read_ids = {o["id"] for o in reu_opps}
            if reu_complete:
                reu_listed_ids = reu_read_ids
            summary["sources"]["nsf_reu"] = {
                **reu_evidence,
                "fetched": len(reu_opps),
                "new": added,
                "updated": updated,
                "status": "ok",
            }
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(f"NSF REU: {len(reu_opps)} fetched, {added} new, {updated} updated")
        except Exception as e:
            logger.error(f"NSF REU collection failed: {e}")
            summary["sources"]["nsf_reu"] = {"status": "error", "error": str(e)}

    # 4. UIUC Faculty directories
    if selected("uiuc") and not defer("uiuc_faculty"):
        logger.info("=" * 50)
        logger.info("Collecting from UIUC Faculty directories...")
        try:
            faculty_opps = fetch_faculty(enrich=deep)
            components: dict[str, dict] = {
                "static": {
                    "status": "ok" if faculty_opps else "error",
                    "fetched": len(faculty_opps),
                }
            }
            if not faculty_opps:
                components["static"]["error"] = (
                    "static UIUC faculty directories fetched zero records"
                )

            def collect_required_component(name: str, fetch_fn) -> list[dict]:
                try:
                    records = fetch_fn()
                except Exception as exc:
                    logger.error(
                        "UIUC %s faculty collection failed: %s",
                        name,
                        exc,
                    )
                    components[name] = {
                        "status": "error",
                        "fetched": 0,
                        "error": str(exc),
                    }
                    return []
                components[name] = {
                    "status": "ok" if records else "error",
                    "fetched": len(records),
                }
                if not records:
                    components[name]["error"] = (
                        f"{name} UIUC faculty component fetched zero records"
                    )
                    logger.error(components[name]["error"])
                return records

            # The 4 ACES departments (Animal Sci, Crop Sci, NRES, FSHN) render their
            # directory via Drupal Views AJAX, so the static scraper misses them;
            # uiuc_js_faculty drives headless Chromium to recover them. Its records
            # share source='uiuc_faculty', so they merge into the same source and its
            # count is folded into the fetched total that gates deactivate_stale_faculty
            # — otherwise those ~152 professors are retired as "absent from re-scrape".
            # Browser-backed, so deep mode only; Playwright is imported lazily and
            # yields [] when Chromium is unavailable — logged as an error so a silent
            # failure is caught before the grace window retires them.
            js_opps: list[dict] = []
            if deep:
                js_opps = collect_required_component("js", fetch_js_faculty)
            # AHS, School of Social Work, and Gies publish their directories as
            # paginated JSON APIs (no per-profile HTML fetch). uiuc_json_faculty
            # returns ~430 faculty; like js_opps these share source='uiuc_faculty',
            # so they fold into the same merge + fetched count that gates
            # deactivate_stale_faculty — otherwise they'd be retired as "absent from
            # re-scrape". Cheap + reliable but grouped with the deep faculty work.
            json_opps: list[dict] = []
            if deep:
                json_opps = collect_required_component(
                    "json",
                    fetch_json_faculty,
                )
            # Carle Medicine, College of Law, and LER have HTML directories the JSON
            # APIs don't cover (Law + LER enrich email per profile). Same
            # source='uiuc_faculty' contract as js/json, so folded into the same
            # merge + fetched count gating deactivate_stale_faculty.
            html_opps: list[dict] = []
            if deep:
                html_opps = collect_required_component(
                    "html",
                    fetch_html_faculty,
                )
            all_faculty = faculty_opps + js_opps + json_opps + html_opps
            # The active rows the corpus holds for each department that read
            # empty, counted before the merge: it can archive a stored row as
            # another department's duplicate.
            empty_depts = faculty_missing_departments(faculty_opps)
            empty_baselines: dict[str, int] = {}
            empty_refused: list[str] = []
            if empty_depts:
                stored_depts = [row.get("department") for row
                                in _stored_active_rows(PROCESSED_FILE, "uiuc_faculty")]
                empty_baselines = {dept: stored_depts.count(dept) for dept in empty_depts}
                refused = set(faculty_refused_departments())
                empty_refused = [dept for dept in empty_depts if dept in refused]
            added, updated = merge_faculty(all_faculty, published_ids=published_ids,
                                           archived=archive_stamps)
            # Surface the silent-scrape-failure class (a declared department whose
            # directory URL rotted and now scrapes 0 — see uiuc_faculty.matse). A
            # bare warning is invisible in the run log, so list empties in the
            # summary and ERROR-log each so the refresh's audit file flags it.
            # (Checked against the static DEPARTMENTS only; the JS depts aren't in it.)
            for dept in empty_depts:
                if dept in empty_refused:
                    logger.error(
                        "UIUC faculty department's directory answered 403 "
                        f"(the site turned the run away): {dept}"
                    )
                    continue
                logger.error(
                    "UIUC faculty department scraped ZERO records — likely URL rot / "
                    f"directory layout change (silent failure): {dept}"
                )
            component_errors = [
                f"{name}: {info.get('error', 'component failed')}"
                for name, info in components.items()
                if info.get("status") != "ok"
            ]
            # A few empty departments the corpus already holds rows for, and
            # any number whose site turned the run away, leave the source
            # "ok": none of their rows is retired and the release verdict
            # reports each as degraded (uiuc_empty_departments_degrade).
            if empty_depts and not uiuc_empty_departments_degrade(
                empty_depts, empty_baselines, empty_refused
            ):
                component_errors.append(
                    f"empty departments: {sorted(empty_depts)}"
                )
            faculty_summary = {
                "fetched": len(all_faculty),
                "js_fetched": len(js_opps),
                "json_fetched": len(json_opps),
                "html_fetched": len(html_opps),
                "new": added,
                "updated": updated,
                "enriched": deep,
                "empty_departments": empty_depts,
                "empty_department_baselines": empty_baselines,
                "empty_departments_refused": empty_refused,
                "refused_units": html_refused_units() if deep else {},
                "components": components,
                # The four producer families share one source value, so the
                # corpus cannot prove which component owned an old row, and a
                # nonzero-but-collapsed component must never retire old UIUC
                # faculty through the aggregate gate. The hold therefore
                # stands, and refresh_contract blocks a release that drops it.
                #
                # `stale_unit_ledger` below is the evidence for lifting it: the
                # producers own DISJOINT department sets, so the department a
                # record already carries is finer-grained lineage than the
                # component that produced it. A collapsed component takes every
                # department it owns to zero, which the per-unit gate skips.
                # While the hold stands the pass only REPORTS what that ledger
                # would retire; nothing is written.
                "stale_deactivation_authorized": False,
                "stale_unit_ledger": _faculty_unit_ledger(all_faculty),
                "status": "error" if component_errors else "ok",
            }
            if component_errors:
                faculty_summary["error"] = "; ".join(component_errors)
            summary["sources"]["uiuc_faculty"] = faculty_summary
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(
                f"Faculty: {len(all_faculty)} fetched "
                f"({len(faculty_opps)} static + {len(js_opps)} JS-rendered "
                f"+ {len(json_opps)} JSON-API + {len(html_opps)} HTML-dir), "
                f"{added} new, {updated} updated"
            )
        except Exception as e:
            logger.error(f"Faculty collection failed: {e}")
            summary["sources"]["uiuc_faculty"] = {"status": "error", "error": str(e)}

    # 5. Small-list collectors (URAP, URSA, DRP, Siebel program overviews).
    # ucb_urap emits one static overview record with no network call, so it is
    # safe in quick mode alongside the UIUC small lists.
    for source_name, fetch_fn, merge_fn, school in [
        ("uiuc_urap", fetch_urap, merge_urap, "uiuc"),
        ("uiuc_ursa", fetch_ursa, merge_ursa, "uiuc"),
        ("uiuc_drp", fetch_drp, merge_drp, "uiuc"),
        ("uiuc_siebel", fetch_siebel, merge_siebel, "uiuc"),
        ("uiuc_other", fetch_other, merge_other, "uiuc"),
        ("ucb_urap", fetch_ucb_urap, merge_ucb_urap, "ucb"),
        # Hand-exported snapshot of CMU's login-only project list: read from
        # data/snapshots, no network, so it runs in quick mode too.
        ("cmu_uro_projects", fetch_cmu_uro_projects, merge_cmu_uro_projects, "cmu"),
    ]:
        if not selected(school):
            continue
        if defer(source_name):
            continue
        logger.info("=" * 50)
        logger.info(f"Collecting from {source_name}...")
        try:
            new_opps = fetch_fn()
            added, updated = merge_fn(new_opps)
            summary["sources"][source_name] = {
                "fetched": len(new_opps),
                "new": added,
                "updated": updated,
                "status": "ok",
            }
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(f"{source_name}: {len(new_opps)} fetched, {added} new, {updated} updated")
        except Exception as e:
            logger.error(f"{source_name} collection failed: {e}")
            summary["sources"][source_name] = {"status": "error", "error": str(e)}

    # 5a. UC Berkeley campus-wide opportunity graph (announcements, programs,
    # department pages, career boards, lab recruiting). The curated seed layer
    # runs unconditionally (no network); the keyword-prioritized BFS crawl that
    # refines status and discovers extra postings only runs in deep mode.
    # Its programs open to every school publish in national.json, so the
    # national shard's run collects those and the ucb run the rest (see 5a-ii).
    ucb_national = ucb_national_source() if selected(None) else None
    ucb_runs = [("ucb_campus", False)] if selected("ucb") else []
    if ucb_national:
        ucb_runs.append((ucb_national, True))
    for source_key, national_part in ucb_runs:
        if defer(source_key):
            continue
        logger.info("=" * 50)
        logger.info(f"Collecting from UC Berkeley campus sources ({source_key}, deep={deep})...")
        try:
            campus_opps, campus_evidence = fetch_ucb_campus_with_evidence(
                deep=deep, national=national_part,
            )
            # The program keys (this file's and the other's) are merge inputs,
            # not report content.
            campus_evidence = dict(campus_evidence)
            listed_program_keys = campus_evidence.pop("listed_program_keys", None)
            other_file_program_keys = campus_evidence.pop("other_file_program_keys", None)
            added, updated = merge_ucb_campus(
                campus_opps,
                overlapping_discoveries=campus_evidence.pop("overlapping_discoveries", None),
                # Each run lists the keys of the sources it collected, and
                # retirement acts on the rows of the file it publishes.
                listed_program_keys=None if listed_program_keys is None else set(listed_program_keys),
                national=national_part,
                other_file_program_keys=None if other_file_program_keys is None else set(other_file_program_keys),
            )
            summary["sources"][source_key] = {
                "fetched": len(campus_opps),
                "new": added,
                "updated": updated,
                "deep": deep,
                **campus_evidence,
                "status": "ok",
            }
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(f"UCB campus ({source_key}): {len(campus_opps)} fetched, {added} new, {updated} updated")
        except Exception as e:
            logger.error(f"UCB campus collection failed ({source_key}): {e}")
            summary["sources"][source_key] = {"status": "error", "error": str(e)}

    # 5a-ii. Generic campus-graph schools (US-News Top-50 rollout). Same model
    # as ucb_campus — curated seed layer runs unconditionally (no network), the
    # keyword-prioritized BFS only runs in deep mode — but driven by the
    # ``schools/`` config registry so a new school is a config module, not new
    # refresh wiring. Each school is isolated: one failing config can't sink the
    # others or the rest of the run. Records carry their own school/audience from
    # the config's emit map, kept in lockstep with school_audience.SOURCE_DEFAULTS.
    logger.info("=" * 50)
    logger.info(f"Collecting from campus-graph schools (n={len(SCHOOL_CONFIGS)}, deep={deep})...")
    for school_cfg in SCHOOL_CONFIGS:
        slug = school_cfg.get("school_slug", "unknown")
        # A program open to every school stamps no school, so it publishes in
        # national.json, which only the national shard writes. That shard's run
        # collects it, under the source its records carry, and the school's run
        # collects the rest. Collected on the school's day, it was dropped at
        # the split (refresh-data.yml splits --only-shards) and never published.
        national_key = national_source(school_cfg) if selected(None) else None
        runs = [(f"campus_graph:{slug}", False)] if selected(slug) else []
        if national_key:
            runs.append((national_key, True))
        for source_key, national_part in runs:
            if defer(source_key):
                continue
            try:
                school_opps, graph_evidence = (
                    fetch_campus_graph_with_evidence(
                        school_cfg,
                        deep=deep,
                        national=national_part,
                    )
                )
                # Failure/revocation receipts and the program keys (this file's and
                # the other's) are merge inputs, not public report content. Keep
                # the collector's original evidence object untouched.
                graph_evidence = dict(graph_evidence)
                condition_capture_updates = graph_evidence.pop("condition_capture_updates", None)
                listed_program_keys = graph_evidence.pop("listed_program_keys", None)
                other_file_program_keys = graph_evidence.pop("other_file_program_keys", None)
                added, updated = merge_campus_graph(
                    school_opps,
                    condition_capture_updates=condition_capture_updates,
                    # Each run lists the keys of the sources it collected, and
                    # retirement acts on the rows of the file it publishes.
                    listed_program_keys=None if listed_program_keys is None else set(listed_program_keys),
                    national=national_part,
                    other_file_program_keys=None if other_file_program_keys is None else set(other_file_program_keys),
                    school_slug=slug,
                )
                summary["sources"][source_key] = {
                    "fetched": len(school_opps),
                    "new": added,
                    "updated": updated,
                    "deep": deep,
                    **graph_evidence,
                    "status": "ok",
                }
                summary["total_new"] += added
                summary["total_updated"] += updated
                logger.info(f"campus-graph {source_key}: {len(school_opps)} fetched, {added} new, {updated} updated")
            except Exception as e:
                logger.error(f"campus-graph collection failed for {source_key}: {e}")
                summary["sources"][source_key] = {"status": "error", "error": str(e)}

    # 5b. UC Berkeley faculty directories — deep-only, same class as the
    # uiuc_faculty enrichment hop: each collector visits every profile page for
    # the email (~0.75s politeness delay each) and some scrape external campus
    # sites. All 29 department directories run here.
    #
    # Order matters for joint-appointment dedup (ucb_common drops an incoming
    # record whose email/name already exists under another ucb_* source, keeping
    # the one already merged this run). EECS must merge before STAT so the EECS
    # record (richer inline keywords) wins their shared appointments; the rest
    # follow alphabetically, so the dedup's existing-corpus-wins policy just
    # fixes which department keeps a cross-listed professor on a from-scratch
    # rebuild. Every collector shares ucb_common.merge_into_processed
    # (merge_ucb_faculty); the four originals keep their own merge_ucb_<dept>
    # aliases so the eecs-before-stat ordering test can monkeypatch them.
    #
    # Every source listed here MUST also be in
    # deactivate_stale_faculty.FACULTY_SOURCES (else its stale professors are
    # never retired) — test_refresh_all guards that invariant in both directions.
    if deep:
        for source_name, fetch_fn, merge_fn in [
            ("ucb_eecs_faculty", fetch_ucb_eecs, merge_ucb_eecs),
            ("ucb_stat_faculty", fetch_ucb_stat, merge_ucb_stat),
            ("ucb_chem_faculty", fetch_ucb_chem, merge_ucb_chem),
            ("ucb_cee_faculty", fetch_ucb_cee, merge_ucb_cee),
            ("ucb_anthro_faculty", fetch_ucb_anthro, merge_ucb_faculty),
            ("ucb_arch_faculty", fetch_ucb_arch, merge_ucb_faculty),
            ("ucb_astro_faculty", fetch_ucb_astro, merge_ucb_faculty),
            ("ucb_bioe_faculty", fetch_ucb_bioe, merge_ucb_faculty),
            ("ucb_cbe_faculty", fetch_ucb_cbe, merge_ucb_faculty),
            ("ucb_dcrp_faculty", fetch_ucb_dcrp, merge_ucb_faculty),
            ("ucb_econ_faculty", fetch_ucb_econ, merge_ucb_faculty),
            ("ucb_eps_faculty", fetch_ucb_eps, merge_ucb_faculty),
            ("ucb_espm_faculty", fetch_ucb_espm, merge_ucb_faculty),
            ("ucb_ib_faculty", fetch_ucb_ib, merge_ucb_faculty),
            ("ucb_ieor_faculty", fetch_ucb_ieor, merge_ucb_faculty),
            ("ucb_larch_faculty", fetch_ucb_larch, merge_ucb_faculty),
            ("ucb_law_faculty", fetch_ucb_law, merge_ucb_faculty),
            ("ucb_ling_faculty", fetch_ucb_ling, merge_ucb_faculty),
            ("ucb_math_faculty", fetch_ucb_math, merge_ucb_faculty),
            ("ucb_mcb_faculty", fetch_ucb_mcb, merge_ucb_faculty),
            ("ucb_me_faculty", fetch_ucb_me, merge_ucb_faculty),
            ("ucb_mse_faculty", fetch_ucb_mse, merge_ucb_faculty),
            ("ucb_ne_faculty", fetch_ucb_ne, merge_ucb_faculty),
            ("ucb_nst_faculty", fetch_ucb_nst, merge_ucb_faculty),
            ("ucb_physics_faculty", fetch_ucb_physics, merge_ucb_faculty),
            ("ucb_pmb_faculty", fetch_ucb_pmb, merge_ucb_faculty),
            ("ucb_polisci_faculty", fetch_ucb_polisci, merge_ucb_faculty),
            ("ucb_psych_faculty", fetch_ucb_psych, merge_ucb_faculty),
            ("ucb_soc_faculty", fetch_ucb_soc, merge_ucb_faculty),
            ("ucb_education_faculty", fetch_ucb_education, merge_ucb_faculty),
            ("ucb_english_faculty", fetch_ucb_english, merge_ucb_faculty),
            ("ucb_extra_faculty", fetch_ucb_extra, merge_ucb_faculty),
            ("ucb_geog_faculty", fetch_ucb_geog, merge_ucb_faculty),
            ("ucb_haas_faculty", fetch_ucb_haas, merge_ucb_faculty),
            ("ucb_history_faculty", fetch_ucb_history, merge_ucb_faculty),
            ("ucb_journalism_faculty", fetch_ucb_journalism, merge_ucb_faculty),
            ("ucb_philos_faculty", fetch_ucb_philos, merge_ucb_faculty),
            ("ucb_socwel_faculty", fetch_ucb_socwel, merge_ucb_faculty),
            ("ucb_sph_faculty", fetch_ucb_sph, merge_ucb_faculty),
            ("ucb_music_faculty", fetch_ucb_music, merge_ucb_faculty),
            ("ucb_complit_faculty", fetch_ucb_complit, merge_ucb_faculty),
            ("ucb_german_faculty", fetch_ucb_german, merge_ucb_faculty),
            ("ucb_french_faculty", fetch_ucb_french, merge_ucb_faculty),
            ("ucb_slavic_faculty", fetch_ucb_slavic, merge_ucb_faculty),
            ("ucb_tdps_faculty", fetch_ucb_tdps, merge_ucb_faculty),
            ("ucb_rhetoric_faculty", fetch_ucb_rhetoric, merge_ucb_faculty),
            ("ucb_spanish_portuguese_faculty", fetch_ucb_spanish_portuguese, merge_ucb_faculty),
            ("ucb_scandinavian_faculty", fetch_ucb_scandinavian, merge_ucb_faculty),
            ("ucb_filmmedia_faculty", fetch_ucb_filmmedia, merge_ucb_faculty),
            ("ucb_classics_faculty", fetch_ucb_classics, merge_ucb_faculty),
            ("ucb_publicpolicy_faculty", fetch_ucb_publicpolicy, merge_ucb_faculty),
            # Helen Wills Neuroscience LAST: it is an institute of mostly jointly
            # appointed faculty, so merging it after every home department lets
            # drop_joint_appointment_duplicates keep the home-dept record and add
            # only the neuroscience-primary faculty net-new.
            ("ucb_neuro_faculty", fetch_ucb_neuro, merge_ucb_faculty),
            # CDSS / Data Science ALSO an overlay of home departments (EECS, Stats,
            # MCB, IB, …); merged after them so drop_joint_appointment_duplicates
            # keeps the home-dept record and adds only the CDSS-primary faculty.
            ("ucb_datascience_faculty", fetch_ucb_datascience, merge_ucb_faculty),
            # University of Michigan curated faculty (via faculty_graph engine).
            # Single source across departments; its own school-scoped merge (not
            # ucb_common's) so a Michigan prof sharing a name with a Berkeley one
            # is never false-dropped.
            ("umich_faculty", fetch_umich_faculty, merge_umich_faculty),
            # UW faculty (live-scraped via faculty_graph): ECE ships fully
            # keyworded; the Arts & Sciences Drupal departments ship as
            # emailed cold-email targets pending per-profile enrichment.
            ("uw_faculty", fetch_uw_faculty, merge_uw_faculty),
            # Georgia Tech faculty (live-scraped via faculty_graph): College of
            # Computing, paginated.
            ("gatech_faculty", fetch_gatech_faculty, merge_gatech_faculty),
            # Stanford faculty (live-scraped via faculty_graph): School of
            # Engineering departments (shared stanford-person template).
            ("stanford_faculty", fetch_stanford_faculty, merge_stanford_faculty),
            # UT Austin faculty (live-scraped via faculty_graph): CS (keyworded
            # via research groups) + ECE.
            ("utexas_faculty", fetch_utexas_faculty, merge_utexas_faculty),
            # UW-Madison faculty (live-scraped via faculty_graph): Computer
            # Sciences.
            ("wisc_faculty", fetch_wisc_faculty, merge_wisc_faculty),
            # UCLA faculty (WordPress-REST via faculty_graph): Chemistry,
            # MCDB (taxonomy keywords) + Psychology (per-profile rank/area).
            ("ucla_faculty", fetch_ucla_faculty, merge_ucla_faculty),
            # Princeton faculty (via faculty_graph): Mathematics (central-Drupal
            # person-card grid, ladder-filtered). Most Princeton dept subdomains
            # are Cloudflare-walled, so coverage grows as reachable dirs are found.
            ("princeton_faculty", fetch_princeton_faculty, merge_princeton_faculty),
            ("brown_faculty", fetch_brown_faculty, merge_brown_faculty),
            ("cornell_faculty", fetch_cornell_faculty, merge_cornell_faculty),
            ("rice_faculty", fetch_rice_faculty, merge_rice_faculty),
            ("vanderbilt_faculty", fetch_vanderbilt_faculty, merge_vanderbilt_faculty),
            ("dartmouth_faculty", fetch_dartmouth_faculty, merge_dartmouth_faculty),
            ("columbia_faculty", fetch_columbia_faculty, merge_columbia_faculty),
            ("mit_faculty", fetch_mit_faculty, merge_mit_faculty),
            ("harvard_faculty", fetch_harvard_faculty, merge_harvard_faculty),
            # Wave-1 final seven (live-scraped via faculty_graph, 2026-07-17).
            ("usc_faculty", fetch_usc_faculty, merge_usc_faculty),
            ("umn_faculty", fetch_umn_faculty, merge_umn_faculty),
            ("osu_faculty", fetch_osu_faculty, merge_osu_faculty),
            ("nd_faculty", fetch_nd_faculty, merge_nd_faculty),
            ("rochester_faculty", fetch_rochester_faculty, merge_rochester_faculty),
            ("uf_faculty", fetch_uf_faculty, merge_uf_faculty),
            ("umass_faculty", fetch_umass_faculty, merge_umass_faculty),
            # Yale faculty (live-scraped via faculty_graph): 42 departments
            # across three YaleSites generations (Drupal-7 people tables with
            # inline emails, node-teaser cards, directory-listing cards) plus
            # the SEAS Worx JSON endpoint and SOM/School of Music.
            ("yale_faculty", fetch_yale_faculty, merge_yale_faculty),
            # CMU faculty (live-scraped via faculty_graph): 18 departments —
            # central-CMS filterable cards + MCS profile blocks + the
            # engineering bio grid + SCS Drupal (CSD table, HCII teasers).
            ("cmu_faculty", fetch_cmu_faculty, merge_cmu_faculty),
            # Wave-2 batch 1 (live-scraped via faculty_graph, 2026-07-18).
            ("vt_faculty", fetch_vt_faculty, merge_vt_faculty),
            ("tamu_faculty", fetch_tamu_faculty, merge_tamu_faculty),
            ("umd_faculty", fetch_umd_faculty, merge_umd_faculty),
            ("neu_faculty", fetch_neu_faculty, merge_neu_faculty),
            ("sbu_faculty", fetch_sbu_faculty, merge_sbu_faculty),
            ("bu_faculty", fetch_bu_faculty, merge_bu_faculty),
            ("washu_faculty", fetch_washu_faculty, merge_washu_faculty),
            ("rutgers_faculty", fetch_rutgers_faculty, merge_rutgers_faculty),
            ("ncsu_faculty", fetch_ncsu_faculty, merge_ncsu_faculty),
            ("psu_faculty", fetch_psu_faculty, merge_psu_faculty),
            # Wave-2 batch 2 (live-scraped via faculty_graph, 2026-07-19).
            ("ucsc_faculty", fetch_ucsc_faculty, merge_ucsc_faculty),
            ("arizona_faculty", fetch_arizona_faculty, merge_arizona_faculty),
            ("ucr_faculty", fetch_ucr_faculty, merge_ucr_faculty),
            ("asu_faculty", fetch_asu_faculty, merge_asu_faculty),
            ("pitt_faculty", fetch_pitt_faculty, merge_pitt_faculty),
            ("msu_faculty", fetch_msu_faculty, merge_msu_faculty),
            # Wave-4 batch 1 (2026-07-20).
            ("buffalo_faculty", fetch_buffalo_faculty, merge_buffalo_faculty),
            ("fsu_faculty", fetch_fsu_faculty, merge_fsu_faculty),
            ("usf_faculty", fetch_usf_faculty, merge_usf_faculty),
            ("utk_faculty", fetch_utk_faculty, merge_utk_faculty),
            ("clemson_faculty", fetch_clemson_faculty, merge_clemson_faculty),
            ("colostate_faculty", fetch_colostate_faculty, merge_colostate_faculty),
            ("oregonstate_faculty", fetch_oregonstate_faculty, merge_oregonstate_faculty),
            ("drexel_faculty", fetch_drexel_faculty, merge_drexel_faculty),
            # Wave-5 batch 1 (2026-07-20).
            ("stevens_faculty", fetch_stevens_faculty, merge_stevens_faculty),
            ("njit_faculty", fetch_njit_faculty, merge_njit_faculty),
            ("wpi_faculty", fetch_wpi_faculty, merge_wpi_faculty),
            ("uky_faculty", fetch_uky_faculty, merge_uky_faculty),
            ("lehigh_faculty", fetch_lehigh_faculty, merge_lehigh_faculty),
            ("syracuse_faculty", fetch_syracuse_faculty, merge_syracuse_faculty),
            ("cincinnati_faculty", fetch_cincinnati_faculty, merge_cincinnati_faculty),
            ("unl_faculty", fetch_unl_faculty, merge_unl_faculty),
            ("lsu_faculty", fetch_lsu_faculty, merge_lsu_faculty),
            ("utdallas_faculty", fetch_utdallas_faculty, merge_utdallas_faculty),
            # Wave-3 batch 1 (2026-07-19).
            ("casewestern_faculty", fetch_casewestern_faculty, merge_casewestern_faculty),
            ("houston_faculty", fetch_houston_faculty, merge_houston_faculty),
            ("iastate_faculty", fetch_iastate_faculty, merge_iastate_faculty),
            ("indiana_faculty", fetch_indiana_faculty, merge_indiana_faculty),
            ("miami_faculty", fetch_miami_faculty, merge_miami_faculty),
            ("rpi_faculty", fetch_rpi_faculty, merge_rpi_faculty),
            ("ucf_faculty", fetch_ucf_faculty, merge_ucf_faculty),
            ("uconn_faculty", fetch_uconn_faculty, merge_uconn_faculty),
            ("udel_faculty", fetch_udel_faculty, merge_udel_faculty),
            ("uiowa_faculty", fetch_uiowa_faculty, merge_uiowa_faculty),
            ("utah_faculty", fetch_utah_faculty, merge_utah_faculty),
            # Georgia faculty (statewide-Drupal views-row directories via
            # faculty_graph): Franklin + professional colleges, live 2026-07-18.
            ("uga_faculty", fetch_uga_faculty, merge_uga_faculty),
            # UCSD faculty (live-scraped via faculty_graph): Jacobs School +
            # Physical/Social Sciences + HDSI (13 departments, three markup
            # families; Physics via its public JSON profile API).
            ("ucsd_faculty", fetch_ucsd_faculty, merge_ucsd_faculty),
            # Purdue faculty (server-rendered via faculty_graph): Computer Science.
            ("purdue_faculty", fetch_purdue_faculty, merge_purdue_faculty),
            # Duke faculty (render-mode via faculty_graph): Pratt School of
            # Engineering (ECE/BME/MEMS/CEE), rich .faculty-overview cards.
            ("duke_faculty", fetch_duke_faculty, merge_duke_faculty),
            # JHU faculty (headless Krieger TablePress via faculty_graph): the
            # entire Krieger School of Arts & Sciences (22 depts) from one table.
            ("jhu_faculty", fetch_jhu_faculty, merge_jhu_faculty),
            # Northwestern faculty (shared Weinberg Cascade theme via faculty_graph):
            # 25 Weinberg College departments, server-rendered listings.
            ("northwestern_faculty", fetch_northwestern_faculty, merge_northwestern_faculty),
            # UChicago faculty (via faculty_graph): 8 live-scraped directories
            # (CS/Stat/Math/Physics/Astro/Econ/Psych/PME) + 6 curated API-dump
            # departments (Chemistry + the five BSD sites, JS-only shells).
            ("uchicago_faculty", fetch_uchicago_faculty, merge_uchicago_faculty),
            # UC Irvine faculty (live-scraped via faculty_graph): Samueli
            # Engineering (shared Drupal-7 selectors), Physical Sciences, the
            # social-science DataTable, Social Ecology, Economics, and the Bio
            # WordPress-REST roster (22 departments).
            ("uci_faculty", fetch_uci_faculty, merge_uci_faculty),
            # UC Santa Barbara faculty (live-scraped via faculty_graph): all
            # Drupal (SiteFarm) in five Views card families across Engineering,
            # the sciences, social sciences, and Bren (18 departments).
            ("ucsb_faculty", fetch_ucsb_faculty, merge_ucsb_faculty),
            # CU Boulder faculty (live-scraped via faculty_graph): one VIVO
            # template (experts.colorado.edu dept pages) across 51 departments;
            # research chips + emails ride the gated per-profile pass.
            ("boulder_faculty", fetch_boulder_faculty, merge_boulder_faculty),
            # UPenn faculty (live-scraped via faculty_graph): 70 departments
            # across all 12 schools — SAS Drupal themes, the SEAS directory,
            # Wharton platform listings, WP REST APIs (SP2/Vet/DBEI), the
            # Dental sitemap walk, and the Imperva-throttled PSOM templates
            # (Genetics is render-mode).
            ("upenn_faculty", fetch_upenn_faculty, merge_upenn_faculty),
            # Caltech faculty (shared person-teaser CMS via faculty_graph):
            # all six divisions incl. every EAS/PMA option site; emails are
            # Cloudflare-shielded on profiles (cf-email decode + gated enrich).
            ("caltech_faculty", fetch_caltech_faculty, merge_caltech_faculty),
            ("grinnell_faculty", fetch_grinnell_faculty, merge_grinnell_faculty),
            ("colby_faculty", fetch_colby_faculty, merge_colby_faculty),
            ("hamilton_faculty", fetch_hamilton_faculty, merge_hamilton_faculty),
            ("vassar_faculty", fetch_vassar_faculty, merge_vassar_faculty),
            ("smith_faculty", fetch_smith_faculty, merge_smith_faculty),
            ("wlu_faculty", fetch_wlu_faculty, merge_wlu_faculty),
            ("colgate_faculty", fetch_colgate_faculty, merge_colgate_faculty),
            ("wesleyan_faculty", fetch_wesleyan_faculty, merge_wesleyan_faculty),
            ("haverford_faculty", fetch_haverford_faculty, merge_haverford_faculty),
            ("bates_faculty", fetch_bates_faculty, merge_bates_faculty),
            ("barnard_faculty", fetch_barnard_faculty, merge_barnard_faculty),
            ("coloradocollege_faculty", fetch_coloradocollege_faculty, merge_coloradocollege_faculty),
            ("macalester_faculty", fetch_macalester_faculty, merge_macalester_faculty),
            ("kenyon_faculty", fetch_kenyon_faculty, merge_kenyon_faculty),
            ("brynmawr_faculty", fetch_brynmawr_faculty, merge_brynmawr_faculty),
            ("amherst_faculty", fetch_amherst_faculty, merge_amherst_faculty),
            ("swarthmore_faculty", fetch_swarthmore_faculty, merge_swarthmore_faculty),
            ("pomona_faculty", fetch_pomona_faculty, merge_pomona_faculty),
            ("wellesley_faculty", fetch_wellesley_faculty, merge_wellesley_faculty),
            ("bowdoin_faculty", fetch_bowdoin_faculty, merge_bowdoin_faculty),
            ("carleton_faculty", fetch_carleton_faculty, merge_carleton_faculty),
            ("cmc_faculty", fetch_cmc_faculty, merge_cmc_faculty),
            ("middlebury_faculty", fetch_middlebury_faculty, merge_middlebury_faculty),
            ("davidson_faculty", fetch_davidson_faculty, merge_davidson_faculty),
            ("bc_faculty", fetch_bc_faculty, merge_bc_faculty),
            ("emory_faculty", fetch_emory_faculty, merge_emory_faculty),
            ("georgetown_faculty", fetch_georgetown_faculty, merge_georgetown_faculty),
            ("nyu_faculty", fetch_nyu_faculty, merge_nyu_faculty),
            ("tufts_faculty", fetch_tufts_faculty, merge_tufts_faculty),
            ("uva_faculty", fetch_uva_faculty, merge_uva_faculty),
            # UC Davis (render-mode SiteFarm via faculty_graph; WAF best-effort).
            ("ucd_faculty", fetch_ucd_faculty, merge_ucd_faculty),
            # UNC-Chapel Hill (via faculty_graph): A&S + Gillings + SOM basic
            # science + professional schools. UNC ITS fronts *.unc.edu with a
            # burst-rate WAF, so every listing hit is pre_delay-throttled.
            ("unc_faculty", fetch_unc_faculty, merge_unc_faculty),
        ]:
            # Direct SOURCE_DEFAULTS index: an unregistered source must fail
            # loudly here (KeyError) rather than silently run outside the shard
            # scoping — the registration tests run this loop stubbed.
            if not selected(SOURCE_DEFAULTS[source_name][0]):
                continue
            if defer(source_name):
                continue
            logger.info("=" * 50)
            logger.info(f"Collecting from {source_name}...")
            try:
                # These sources all harvest via the faculty_graph engine, which
                # checks this budget at its loop boundaries: a source mid-flight
                # at the run deadline returns its partial harvest. The partial
                # still merges (upsert-only; richer-guard protects committed
                # enrichment) but reports partial_deadline — never "ok" — so
                # deactivate_stale_faculty cannot read the unvisited
                # departments' absence as staleness.
                # The per-unit collection ledger: one observation per
                # department, produced by the collector that did the scraping.
                # It is what lets deactivate_stale_faculty tell "this
                # professor is gone" from "this collector did not see this
                # professor" — the school-wide `fetched` count below can only
                # ever prove the second.
                unit_ledger: dict = {}
                accepts_ledger = "unit_ledger" in inspect.signature(
                    fetch_fn).parameters
                with faculty_graph.source_budget(
                    budget_seconds_remaining()
                ) as source_clock, faculty_graph.run_start_ids(published_ids), \
                        faculty_graph.run_start_profiles(captured_pages):
                    new_opps = (fetch_fn(unit_ledger=unit_ledger)
                                if accepts_ledger else fetch_fn())
                added, updated = merge_fn(new_opps)
                # Stored rows that another official list named are merged
                # with their sighting and are not rows the source read: a
                # source refused at every unit stays the zero it is below.
                attested = sum(entry.get("attested_count", 0) for entry in unit_ledger.values()
                               if isinstance(entry, dict))
                info = {
                    "fetched": len(new_opps) - attested,
                    "new": added,
                    "updated": updated,
                    "status": "ok",
                }
                if attested:
                    info["attested"] = attested
                if accepts_ledger and unit_ledger:
                    # Raw observations only. Completeness is decided against
                    # the corpus at the retirement boundary below — never here,
                    # and never by the scraper itself.
                    info["stale_unit_ledger"] = unit_ledger
                    info["unit_ledger_units"] = len(unit_ledger)
                if source_clock.exhausted:
                    # A truncated run never visited some departments; their
                    # ledger entries would read as "observed nothing", which
                    # is exactly the false retirement the ledger exists to
                    # prevent. Drop it rather than publish a partial proof.
                    info.pop("stale_unit_ledger", None)
                    info["status"] = "partial_deadline"
                    info["skipped_departments"] = (
                        source_clock.skipped_departments
                    )
                    summary["time_budget"]["partial"] += 1
                    logger.warning(
                        "%s truncated at the run time budget: %d record(s) "
                        "kept, %d department(s) skipped",
                        source_name, len(new_opps),
                        source_clock.skipped_departments,
                    )
                summary["sources"][source_name] = info
                summary["total_new"] += added
                summary["total_updated"] += updated
                logger.info(f"{source_name}: {info['fetched']} fetched, {added} new, {updated} updated")
            except Exception as e:
                logger.error(f"{source_name} collection failed: {e}")
                summary["sources"][source_name] = {"status": "error", "error": str(e)}

        # 5b-ii. URAP live project database (deep + seasonal). Scrapes the
        # status=Open listings at urapprojects.berkeley.edu — hundreds of
        # faculty-posted projects during the application window, 0 off-season —
        # plus the status=Closed archive (~860 past projects, seeded as
        # non-actionable references). The merge leaves the corpus untouched on
        # an empty scrape.
        if selected("ucb") and not defer("ucb_urap_projects"):
            logger.info("=" * 50)
            logger.info("Collecting from UC Berkeley URAP project database...")
            try:
                list_errors: list[str] = []
                urap_proj = fetch_ucb_urap_projects(status="Open", list_errors=list_errors)
                urap_proj += fetch_ucb_urap_projects(status="Closed", list_errors=list_errors)
                added, updated = merge_ucb_urap_projects(urap_proj)
                summary["sources"]["ucb_urap_projects"] = {
                    "fetched": len(urap_proj),
                    "list_errors": list_errors,
                    "normalization_failed": sum(
                        row["metadata"]["urap_status"] == "unknown" for row in urap_proj
                    ),
                    "new": added,
                    "updated": updated,
                    "status": "ok",
                }
                summary["total_new"] += added
                summary["total_updated"] += updated
                logger.info(f"URAP projects: {len(urap_proj)} fetched, {added} new, {updated} updated")
            except Exception as e:
                logger.error(f"URAP projects collection failed: {e}")
                summary["sources"]["ucb_urap_projects"] = {"status": "error", "error": str(e)}

        if selected("ucsb") and not defer("ucsb_urca_projects"):
            logger.info("=" * 50)
            logger.info("Collecting from UC Santa Barbara URCA project directory...")
            try:
                urca_proj, urca_evidence = (
                    fetch_ucsb_urca_projects_with_evidence()
                )
                sitemap_is_complete = (
                    urca_evidence.get("sitemap_complete") is True
                )
                added, updated, deactivated = merge_ucsb_urca_projects(
                    urca_proj,
                    snapshot_complete=sitemap_is_complete,
                )
                summary["sources"]["ucsb_urca_projects"] = {
                    "fetched": len(urca_proj),
                    "new": added,
                    "updated": updated,
                    "deactivated": deactivated,
                    **urca_evidence,
                    "status": "ok" if sitemap_is_complete else "error",
                }
                if not sitemap_is_complete:
                    summary["sources"]["ucsb_urca_projects"]["error"] = (
                        "URCA sitemap evidence is incomplete or has unknown locations"
                    )
                summary["total_new"] += added
                summary["total_updated"] += updated
                logger.info(f"URCA projects: {len(urca_proj)} fetched, {added} new, {updated} updated")
            except Exception as e:
                logger.error(f"URCA projects collection failed: {e}")
                summary["sources"]["ucsb_urca_projects"] = {"status": "error", "error": str(e)}

    # 5c. SimplifyJobs internships (autonomous GitHub raw fetch — no auth).
    # National source, and the one a school shard's run reads too when asked
    # (national_sources); when skipped, simplify_ok stays False so the
    # deactivate_simplify_stale pass below cannot run.
    simplify_active_ids: set[str] = set()
    simplify_ok = False
    if selected(None) or "simplify_internships" in national_sources:
        logger.info("=" * 50)
        logger.info("Collecting from SimplifyJobs internships...")
        try:
            simplify_opps = fetch_simplify()
            # A list of fewer than half the internships the corpus holds open
            # is a broken list, not that many closures since the last read:
            # its rows merge, it retires nothing, and the source check is
            # reported incomplete below. Counted before the merge, which
            # writes every listed row as open.
            held_open = (len(_stored_active_rows(PROCESSED_FILE, "simplify_internships"))
                         if simplify_opps else 0)
            collapsed = 2 * len(simplify_opps) < held_open
            if simplify_opps and not collapsed:
                simplify_active_ids = {o["id"] for o in simplify_opps}
                simplify_ok = True
            added, updated = merge_simplify(simplify_opps)
            summary["sources"]["simplify_internships"] = {
                "fetched": len(simplify_opps),
                "new": added,
                "updated": updated,
                "status": "ok",
            }
            if collapsed:
                summary["sources"]["simplify_internships"]["list_errors"] = [
                    f"the list holds {len(simplify_opps)} internships and the corpus "
                    f"{held_open} open ones; nothing was retired on this read"
                ]
                # What the data PR and the operator alert say of this read
                # (scripts/publishable_shards.py --unread) is built from this.
                summary["sources"]["simplify_internships"]["collapsed_list_baseline"] = held_open
            summary["total_new"] += added
            summary["total_updated"] += updated
            logger.info(f"Simplify: {len(simplify_opps)} fetched, {added} new, {updated} updated")
        except Exception as e:
            logger.error(f"Simplify internships collection failed: {e}")
            summary["sources"]["simplify_internships"] = {"status": "error", "error": str(e)}

    # Persist useful partial harvests without claiming a complete source check.
    # Failed/unsupported condition capture is distinct from a supported empty.
    for name, info in summary["sources"].items():
        if not isinstance(info, dict) or info.get("status") != "ok":
            continue
        incomplete, invalid = source_health.collection_evidence_issues(info)
        if invalid or incomplete:
            info["status"] = "error" if invalid or not info.get("fetched") else "partial_failure"
            info["incomplete_reasons"] = invalid + incomplete
            info["error"] = "Source check incomplete: " + ", ".join(invalid + incomplete)
            # A national list source that read nothing behind valid evidence
            # of failed pages is a suspicious zero when the corpus holds rows
            # for it, not an error: every national source shares one shard,
            # and on 2026-11-15 an unreadable SRO list withheld all of them.
            # Its rows are untouched (the merge upserts, and the unlisted pass
            # needs a complete list), and its last success does not advance.
            if info["status"] == "error" and not invalid and name in NATIONAL_SOURCES:
                baseline = len(_stored_active_rows(PROCESSED_FILE, name))
                if baseline:
                    info["status"] = source_health.SUSPICIOUS_ZERO
                    info["suspicious_zero_baseline"] = baseline

    # Condition checks have their own freshness and do not count as directory
    # observations, successful source health, or evidence of faculty departure.
    summary["condition_refresh"] = {
        "version": 1, "status": "skipped" if not deep or national else "unavailable",
        "reason": "quick_mode" if not deep else "national_only" if national else "missing_corpus",
    }

    # 6. PI enrichment pass
    logger.info("=" * 50)
    logger.info("Running PI / contact email enrichment...")
    if PROCESSED_FILE.exists():
        with open(PROCESSED_FILE, encoding="utf-8") as f:
            all_opps = json.load(f)

        if deep and not national:
            condition_pool = [
                record for record in all_opps
                if record.get("source_type") == "faculty_research"
                and not (isinstance(record.get("metadata"), dict) and record["metadata"].get("is_active") is False)
                and selected(record.get("school")
                             or SOURCE_DEFAULTS.get(record.get("source") or "", (None, ""))[0])
            ]
            # Save only the complete corpus, never a shard subset. Batch costly
            # snapshots, and flush completed pages even if a later page raises.
            checkpoint = _ConditionCheckpoint(PROCESSED_FILE, all_opps)
            try:
                condition_stats = refresh_faculty_condition_sources(
                    condition_pool, max_requests=condition_max_requests,
                    max_pages=condition_max_pages, deadline=deadline,
                    persist=checkpoint,
                )
            finally:
                checkpoint.flush()
            summary["condition_refresh"] = {
                "version": 1,
                "status": "partial" if any(condition_stats[k] for k in ("backlog", "skipped_records", "source_limit", "storage_rejected")) else "ok",
                "records_in_scope": len(condition_pool),
                **condition_stats,
            }

        # max_scrapes: with the enricher now covering every school's faculty the
        # missing-email backlog is ~9k profile pages; at DELAY=2s an uncapped run
        # is ~7h — past the GitHub Actions 6h job limit. 1000 pages ≈ 45 min per
        # run; successes stop being re-scraped, so the budget window advances
        # through the backlog run over run.
        #
        # The pass also stops at the run deadline. It starts only after the
        # sources, so on a day they spend the whole budget (the first week of
        # the month, when OFE_ENRICH_PROFILES followed every profile link) its
        # ~45 minutes used to run past the job's hard timeout and the run
        # published nothing: 09-01, 09-02, 09-04, 09-05, 09-07 and 10-01 2026
        # all entered this pass at 10:09-10:26 UTC and were killed at 11:04.
        #
        # Sharded runs scope the pool to the shard's schools (school fallback
        # mirrors pi_enricher._school_domains: fresh records aren't stamped
        # until apply_school_audience later in this block) and pass save=False:
        # enrich_pi(save=True) writes its INPUT list to PROCESSED_FILE, so a
        # subset would truncate the corpus. The pool holds references into
        # all_opps, and this block's final write persists the enrichment.
        if sharded:
            pi_pool = [
                o for o in all_opps
                if selected(o.get("school")
                            or SOURCE_DEFAULTS.get(o.get("source") or "", (None, ""))[0])
            ]
        else:
            pi_pool = all_opps
        pi_stats = enrich_pi(pi_pool, save=not sharded, max_scrapes=1000,
                             deadline=deadline)
        summary["sources"]["pi_enricher"] = {
            "scraped": pi_stats["scraped"],
            "enriched": pi_stats["enriched"],
            "already_had": pi_stats["already_has_email"],
            "skipped_budget": pi_stats["skipped_budget"],
            "skipped_deadline": pi_stats.get("skipped_deadline", 0),
            "skipped_tombstoned": pi_stats.get("skipped_tombstoned", 0),
            "skipped_roster_backfill": pi_stats.get("skipped_roster_backfill", 0),
            "skipped_shared_page": pi_stats.get("skipped_shared_page", 0),
            "skipped_certificate": pi_stats.get("skipped_certificate", 0),
            "skipped_crawl_delay": pi_stats.get("skipped_crawl_delay", 0),
            "skipped_forbidden": pi_stats.get("skipped_forbidden", 0),
            "skipped_robots": pi_stats.get("skipped_robots", 0),
            "skipped_inactive": pi_stats.get("skipped_inactive", 0),
            "status": "ok",
        }
        logger.info(
            f"PI enricher: {pi_stats['enriched']} new emails found "
            f"({pi_stats['skipped_budget']} left for next run by the scrape budget, "
            f"{pi_stats.get('skipped_deadline', 0)} by the run deadline)")

        # Final deterministic collapse of ucb_* joint-appointment duplicates.
        # pi_enricher above (and _carry_forward_enrichment at merge time) can
        # re-add a professor's personal email to a department directory that was
        # rate-limited (429) during its own merge — recreating a same-person
        # cross-appointment collision (e.g. Tony Keaveny in both ucb_me_faculty
        # and ucb_bioe_faculty, sharing tonykeaveny@berkeley.edu) AFTER every
        # merge-time ucb dedup/null pass has run. The corpus-wide
        # _null_shared_admin_emails below only fires at 3+ distinct names, so a
        # 2-way share survives it and trips test_no_ucb_joint_appointment_duplicates.
        # Drop the same-person duplicate here (keeping the real contact on the
        # richer/earlier-merged home record), then null any remaining ucb mailbox
        # shared by 2 DIFFERENT people. Order-independent — guarantees the R70A
        # ucb invariant (no two ucb_* faculty share a non-null email or normalized
        # name) regardless of merge/enrichment order.
        ucb_collapse = collapse_ucb_joint_appointments(
            all_opps, published_ids=published_ids, archived=archive_stamps)
        all_opps = ucb_collapse["kept"]
        ucb_shared_nulled = _null_ucb_shared_contact_emails(all_opps)
        if ucb_collapse["removed"] or ucb_collapse["archived"] or ucb_shared_nulled:
            logger.info(
                "UCB joint-appointment collapse: %d same-person duplicate(s) "
                "deleted, %d published duplicate(s) newly archived, %d "
                "shared-mailbox email(s) nulled",
                ucb_collapse["removed"], ucb_collapse["archived"], ucb_shared_nulled,
            )
        summary["sources"]["faculty_joint_collapse"] = {
            "duplicates_removed": ucb_collapse["removed"],
            "duplicates_archived": ucb_collapse["archived"],
            "shared_mailbox_nulled": ucb_shared_nulled,
            "status": "ok",
        }

        # The PI enricher re-scrapes profile pages for records still missing a
        # contact email and can re-attach a shared department/advising inbox the
        # faculty merge already nulled. Re-run the threshold + pattern null
        # passes so a shared/unit inbox never reaches the corpus as a cold-email
        # target. These (and the furniture strip) cover every school's faculty;
        # running them here also cleans the non-UIUC records merged AFTER the
        # uiuc_faculty merge's corpus-wide DQ pass in this same run.
        renulled = _null_shared_admin_emails(all_opps)
        if renulled:
            logger.info(f"Re-nulled {renulled} shared department/admin inbox(es) re-attached by PI enrichment")
        summary["sources"]["pi_enricher"]["renulled_shared_emails"] = renulled
        unit_nulled = _null_unit_inbox_emails(all_opps)
        if unit_nulled:
            logger.info(f"Nulled {unit_nulled} department/unit mailbox contact email(s)")
        summary["sources"]["pi_enricher"]["nulled_unit_inboxes"] = unit_nulled
        furniture = _strip_furniture_keywords(all_opps)
        if furniture:
            logger.info(f"Stripped junk keyword(s) from {furniture} faculty record(s)")

        # R70-C: deactivate past-deadline records. Previously only run as a
        # separate CI step (.github/workflows/refresh-data.yml) so local
        # refresh runs left expired opps live in the dataset. Running it here
        # closes that gap and keeps the JSON file in sync with what would land
        # in CI on the next push.
        deact_counts = deactivate_past(all_opps)

        # People a directory lists as having died, then emeritus and retired
        # titles, then graduate students and postdocs, then office jobs, then rows
        # named for an office or a page label, are retired on every run, before any
        # unit ledger counts active rows (deactivate_deceased_faculty,
        # deactivate_retired_title_faculty, deactivate_trainee_faculty,
        # deactivate_staff_faculty, deactivate_not_a_person_faculty), in every school
        # the run refreshes. One exception: UIUC's collector decides which emeritus
        # titles stay listed, so the retired-title pass counts UIUC's rows and leaves them.
        # Apply reviewed source titles before the normal retirement passes so
        # their per-school reports include the people just classified.
        reviewed_profiles = apply_reviewed_faculty_profiles(all_opps, selected, classify_title=False)
        if reviewed_profiles:
            logger.info("Applied %d reviewed faculty profile corrections", reviewed_profiles)
        deceased = deactivate_deceased_faculty(all_opps, selected)
        retired_titles = deactivate_retired_title_faculty(
            all_opps, selected, held=frozenset({"uiuc"}))
        trainees = deactivate_trainee_faculty(all_opps, selected)
        staff = deactivate_staff_faculty(all_opps, selected)
        labels = deactivate_not_a_person_faculty(all_opps, selected)

        if simplify_ok:
            simplify_stale = deactivate_simplify_stale(all_opps, simplify_active_ids)
            summary["sources"]["simplify_internships"]["deactivated_stale"] = simplify_stale
            logger.info("Simplify: %d stale internships deactivated", simplify_stale)

        if sro_listed_ids:
            sro_unlisted = deactivate_sro_unlisted(all_opps, sro_listed_ids, sro_control_url)
            summary["sources"]["uiuc_sro"]["unlisted"] = sro_unlisted
            logger.info("SRO: %d programs no longer listed deactivated, %d kept (control page %s)",
                        sro_unlisted["deactivated"], sro_unlisted["kept"], sro_unlisted["control"])

        if reu_listed_ids:
            reu_unlisted, reu_held = deactivate_reu_unlisted(all_opps, reu_listed_ids, reu_left_out)
            summary["sources"]["nsf_reu"]["deactivated_unlisted"] = reu_unlisted
            logger.info("NSF REU: %d sites no longer listed deactivated", reu_unlisted)
            if reu_held:
                # Reported like any list not read whole, before the ledger below.
                left_out = (f"the list leaves out {reu_held} open sites, too many of them still "
                            "funded for the coming summer; nothing was retired on this read")
                summary["sources"]["nsf_reu"].update(
                    status="partial_failure", list_errors=[left_out], incomplete_reasons=["list_errors"],
                    error=f"Source check incomplete: {left_out}")

        if "nsf_reu" in summary["sources"]:
            reu_elsewhere = yield_reu_to_stated_dates(all_opps, reu_read_ids)
            summary["sources"]["nsf_reu"]["listed_elsewhere"] = reu_elsewhere
            logger.info("NSF REU: %d sites shown under another source's stated date", reu_elsewhere)

        if "uiuc_our_rss" in summary["sources"]:
            rss_delisted = delist_rss_old_posts(all_opps)
            summary["sources"]["uiuc_our_rss"]["delisted_old_posts"] = rss_delisted
            logger.info("RSS: %d old posts delisted", rss_delisted)

        # Classify every source's output BEFORE anything reads its status.
        # A collector that fetched nothing because its department moved host
        # (ucb_ling_faculty), was re-themed (colgate_faculty), or was refused
        # by a bot wall (swarthmore_faculty from CI egress) used to report
        # {"fetched": 0, "status": "ok"} — indistinguishable from a department
        # that genuinely has no faculty. Two things then went wrong at once:
        # the release contract read the zero as an accuracy failure and
        # withheld the source's ENTIRE SCHOOL, and the operator queue read the
        # "ok" as a verified recovery and closed the alert. Naming the outcome
        # here fixes both, and does it before deactivate_stale_faculty's
        # status=="ok" gate below, so a suspicious zero also loses its
        # authority to retire records for absence.
        baselines = source_health.active_baselines(all_opps)
        zero_classes: dict[str, str] = {}
        for name, info in summary["sources"].items():
            if not isinstance(info, dict) or "fetched" not in info:
                continue
            if info.get("status") not in ("ok", None):
                # error / deferred_deadline / partial_deadline already say
                # what happened; re-labelling them would lose that detail.
                continue
            outcome = source_health.classify(
                emitted=info.get("fetched"),
                baseline=baselines.get(name, 0),
                allow_confirmed_empty=name in CONFIRMED_EMPTY_SOURCES,
            )
            zero_classes[name] = outcome
            info["zero_class"] = outcome
            if outcome == source_health.SUSPICIOUS_ZERO:
                baseline = baselines.get(name, 0)
                info["status"] = source_health.SUSPICIOUS_ZERO
                info["suspicious_zero_baseline"] = baseline
                units = info.get("stale_unit_ledger")
                reasons = ({unit.get("failure_reason") if isinstance(unit, dict) else None
                            for unit in units.values()} if isinstance(units, dict) else set())
                if reasons == {"robots_disallowed"}:
                    # Nothing went wrong and nothing will change next week:
                    # every roster address of this source is one its host's
                    # robots.txt shuts out, so the run asked for none. The
                    # outcome stays a zero that is not a success (the rows
                    # are kept, the school publishes, its freshness ages),
                    # under its own reason and without the error.
                    info["zero_reason"] = "robots_disallowed"
                    logger.info(
                        "%s was not read: robots.txt shuts out every roster "
                        "address of its %d unit(s); its %d active record(s) "
                        "are kept as they are", name, len(units), baseline,
                    )
                elif reasons and reasons <= REFUSAL_REASONS | {"robots_disallowed"}:
                    # The same zero, chosen by the site: every unit was
                    # answered with a 401, a 403 or a challenge page (or is
                    # shut out by robots.txt), and a refused page is not read
                    # some other way. A warning, not an error: a request the
                    # collector builds wrongly can be refused too.
                    info["zero_reason"] = "refused"
                    logger.warning(
                        "%s was not read: the site refuses the request at every "
                        "roster address of its %d unit(s) (%s); its %d active "
                        "record(s) are kept as they are%s", name, len(units),
                        ", ".join(sorted(reasons)), baseline,
                        f", {info['attested']} of them dated by another official list that names them"
                        if info.get("attested") else "",
                    )
                else:
                    logger.error(
                        "%s emitted 0 records while the corpus holds %d active "
                        "record(s) for it — treating as a suspicious zero: its "
                        "records are preserved, its school still publishes, and "
                        "the source is reported degraded",
                        name, baseline,
                    )
        summary["zero_classes"] = zero_classes

        # Faculty records have no deadline, so deactivate_past never retires
        # them; this source-specific pass deactivates professors who have been
        # absent from their directory re-scrape past the grace window. Only
        # sources that reported success in THIS run are eligible.
        # Prefer the per-unit ledger wherever the collector produced one: a
        # school-wide int can only ever prove how many rows the whole scrape
        # yielded, which is why every aggregate source has been skipped for
        # missing lineage on every run. The int remains the fallback, and
        # still authorises nothing but a single-named-unit source.
        faculty_fetched: dict[str, object] = {}
        for name, info in summary["sources"].items():
            if name not in FACULTY_SOURCES or info.get("status") != "ok":
                continue
            ledger = info.get("stale_unit_ledger")
            if isinstance(ledger, dict) and ledger:
                faculty_fetched[name] = finalize_unit_ledger(
                    ledger, all_opps, name,
                )
                info["unit_ledger_authorized_units"] = sum(
                    1 for e in ledger.values()
                    if isinstance(e, dict) and e.get("retirement_authorized")
                )
            else:
                faculty_fetched[name] = info.get("fetched", 0)

        # Fold this run into the per-source freshness ledger. This is the
        # only place last_success_at can advance, and it advances only for a
        # source that actually produced trustworthy output this run - the
        # discipline that makes a permanently broken department visible
        # behind its fresh siblings instead of being masked by them.
        try:
            # Derived from PROCESSED_FILE so a run pointed at a tmp corpus
            # writes that corpus's ledger, never the committed one.
            ledger_path = source_health.ledger_path_for(PROCESSED_FILE.parent)
            ledger = source_health.load_ledger(ledger_path)
            now = datetime.now(UTC)
            required = expected_sources(schools, national=national, deep=deep,
                                        national_sources=national_sources)
            for name, info in summary["sources"].items():
                if not isinstance(info, dict):
                    continue
                status = info.get("status")
                if "fetched" not in info and not (name in required and status in ("error", "deferred_deadline")):
                    continue
                if status in ("error", "partial_failure"):
                    outcome = source_health.FAILED
                    reason = str(info.get("error") or "collector reported an error")
                elif status == source_health.SUSPICIOUS_ZERO:
                    outcome = source_health.SUSPICIOUS_ZERO
                    reason = (
                        f"not read: robots.txt shuts out every roster address "
                        f"({info.get('suspicious_zero_baseline')} active record(s) kept)"
                        if info.get("zero_reason") == "robots_disallowed" else
                        f"not read: the site refuses the request at every roster address "
                        f"({info.get('suspicious_zero_baseline')} active record(s) kept)"
                        if info.get("zero_reason") == "refused" else
                        f"emitted 0 records against a baseline of "
                        f"{info.get('suspicious_zero_baseline')} active record(s)"
                    )
                elif status in ("deferred_deadline", "partial_deadline"):
                    # Truncated by the run clock, not broken - but it did not
                    # complete, so it has not earned a fresh success stamp.
                    outcome = source_health.FAILED
                    reason = f"stopped at the run time budget ({status})"
                else:
                    outcome = zero_classes.get(name) or source_health.SUCCESS_NONZERO
                    reason = None
                source_health.record_attempt(
                    ledger,
                    source=name,
                    school=shard_of_source(name),
                    outcome=outcome,
                    emitted=info.get("fetched"),
                    baseline=baselines.get(name, 0),
                    now=now,
                    failure_reason=reason,
                )
            source_health.record_faculty_unit_checks(ledger, summary["sources"], now)
            source_health.save_ledger(ledger, ledger_path)
            summary["source_health"] = source_health.corpus_report(ledger, now)
        except Exception as e:  # noqa: BLE001
            # Diagnostic artifact: a ledger write must never lose a scrape.
            logger.warning("source_health ledger update failed: %s", e)

        held_sources = {"uiuc_faculty"}
        if "uiuc_faculty" in faculty_fetched:
            # The hold stands: uiuc_faculty is reported as not authorized, and
            # refresh_contract still blocks a release that says otherwise. It
            # keeps its entry in fetched_counts — as the per-unit ledger — so
            # the pass can report what lifting the hold would retire without
            # retiring anything.
            ledger = (
                summary["sources"]["uiuc_faculty"].get("stale_unit_ledger") or {}
            )
            faculty_fetched["uiuc_faculty"] = ledger
        # Reported for every held source this run was to collect, whatever its
        # status: the pass writes nothing for a held source and is never given
        # one that did not report "ok". Reporting it only for "ok" made the
        # verdict say the hold was lost whenever a UIUC department failed.
        deactivation_not_authorized = sorted(
            held_sources & set(expected_sources(schools, national=national, deep=deep))
        )
        stale_faculty = deactivate_stale_faculty(
            all_opps, faculty_fetched, held_sources=held_sources,
            run_start_active_ids=active_at_start,
        )
        # The hold leaves a UIUC row one way out: no roster has listed it for
        # more than 14 days and its own profile page answers 404 or 410, or
        # names nobody. A department whose list page read empty in this run
        # listed nobody, so its rows are not asked about: the release verdict
        # reports them as preserved untouched, and it counts them to tell that
        # department from one that never had rows. A unit whose site refused
        # its list page is not asked for its people's pages either.
        if "uiuc_faculty" in summary["sources"]:
            # First, so a row retired on its stored emeritus title is not
            # asked about below. Only rows of a department this run read.
            summary["sources"]["uiuc_faculty"]["unlisted_emeritus"] = deactivate_unlisted_emeritus(
                all_opps, summary["sources"]["uiuc_faculty"].get("stale_unit_ledger") or (),
            )
            profile_gone = deactivate_gone_profiles(
                all_opps,
                unread_departments=[*(summary["sources"]["uiuc_faculty"].get("empty_departments") or ()),
                                    *(summary["sources"]["uiuc_faculty"].get("refused_units") or ())],
            )
            summary["sources"]["uiuc_faculty"]["profile_gone"] = profile_gone
            logger.info(
                "uiuc_faculty: %d row(s) unlisted for more than 14 days, %d profile "
                "page(s) asked for, %d gone and retired; kept %s",
                profile_gone["candidates"], profile_gone["probed"],
                profile_gone["deactivated"], profile_gone["kept"],
            )
        # Schools the product no longer offers are held inactive on EVERY run,
        # not deactivated once: a merge is an upsert that writes is_active back
        # to True, so a one-time pass would be undone by the next harvest that
        # touched the school. Runs after the retirement passes so an already
        # retired record keeps the reason it was retired for.
        unsupported = deactivate_unsupported_schools(all_opps)
        summary["sources"]["unsupported_schools"] = {**unsupported, "status": "ok"}
        summary["sources"]["deceased_listings"] = {**deceased, "status": "ok"}
        if deceased["deactivated"]:
            logger.info(
                "deceased_listings: retired %d row(s) whose name or title says the "
                "person has died %s",
                deceased["deactivated"], deceased["by_school"],
            )
        summary["sources"]["retired_titles"] = {**retired_titles, "status": "ok"}
        if retired_titles["deactivated"] or retired_titles["held"]:
            logger.info(
                "retired_titles: retired %d emeritus/retired row(s) %s; left %s to "
                "UIUC's collector",
                retired_titles["deactivated"], retired_titles["by_school"],
                retired_titles["held"],
            )
        summary["sources"]["trainee_titles"] = {**trainees, "status": "ok"}
        if trainees["deactivated"]:
            logger.info(
                "trainee_titles: retired %d graduate student/postdoc row(s) %s",
                trainees["deactivated"], trainees["by_school"],
            )
        summary["sources"]["staff_titles"] = {**staff, "status": "ok"}
        if staff["deactivated"]:
            logger.info(
                "staff_titles: retired %d office, advising or school job row(s) %s",
                staff["deactivated"], staff["by_school"],
            )
        summary["sources"]["not_a_person_rows"] = {**labels, "status": "ok"}
        if labels["deactivated"]:
            logger.info(
                "not_a_person_rows: retired %d row(s) named for an office or a "
                "page label %s",
                labels["deactivated"], labels["by_school"],
            )
        if unsupported["deactivated"]:
            logger.info(
                "unsupported_schools: held %d record(s) inactive across %s",
                unsupported["deactivated"], unsupported["by_school"],
            )
        summary["sources"]["deactivate_stale_faculty"] = {
            "newly_deactivated": stale_faculty["newly_deactivated"],
            "kept_fresh": stale_faculty["kept_fresh"],
            "skipped_partial_scrape": stale_faculty["skipped_partial_scrape"],
            "skipped_missing_unit_ledger": (
                stale_faculty["skipped_missing_unit_ledger"]
            ),
            "deactivation_not_authorized": deactivation_not_authorized,
            # What a held source WOULD retire. Capped: this is a review aid in
            # a summary artifact, not the corpus.
            "would_deactivate": stale_faculty["would_deactivate"][:200],
            "would_deactivate_total": len(stale_faculty["would_deactivate"]),
            # Stored people kept because a walk still lists them, whatever
            # the title gate made of their row.
            "records_preserved_still_listed": (
                stale_faculty["records_preserved_still_listed"]
            ),
            # Stored people kept because another unit read the same person
            # this run: all of them counted, their ids capped as
            # would_deactivate is. Ids only: an identity can be an address or
            # a listed-row digest.
            "records_preserved_moved_unit": (
                stale_faculty["records_preserved_moved_unit"]
            ),
            "moved_unit_ids": [
                moved["entity_id"] for moved in stale_faculty["moved"][:200]
            ],
            # Stored list-page people whose own page no longer shows them,
            # archived under the row another unit read for them this run
            # (``duplicate_of`` on the row). Counted and capped likewise.
            "records_archived_moved_unit": (
                stale_faculty["records_archived_moved_unit"]
            ),
            "archived_moved_unit_ids": [
                moved["entity_id"]
                for moved in stale_faculty["archived_moved"][:200]
            ],
            # A department's reviewed holds: the absent rows one kept this
            # run, the holds past their lapse date (they keep nobody) and
            # the holds within 30 days of it, each with its evidence.
            "reviewed_holds": stale_faculty["reviewed_holds"],
            "lapsed_holds": stale_faculty["lapsed_holds"],
            "holds_lapsing_soon": stale_faculty["holds_lapsing_soon"],
            # Units whose read accounts for fewer than half of the people
            # they held before the run: their absent rows wait
            # LOW_READ_GRACE_DAYS to retire.
            "low_reads": stale_faculty["low_reads"],
            "status": "ok",
        }
        if stale_faculty["low_reads"]:
            logger.warning(
                "deactivate_stale_faculty: %d unit(s) read fewer than half of "
                "their stored people; their absent rows wait (unit, absent, stored): %s",
                len(stale_faculty["low_reads"]),
                [(low["unit"], low["absent_count"], low["stored_count"])
                 for low in stale_faculty["low_reads"][:20]],
            )
        if stale_faculty["lapsed_holds"] or stale_faculty["holds_lapsing_soon"]:
            logger.warning(
                "deactivate_stale_faculty: reviewed hold(s) lapsed on %s; lapsing "
                "within 30 days on %s",
                [hold["entity_id"] for hold in stale_faculty["lapsed_holds"]],
                [hold["entity_id"] for hold in stale_faculty["holds_lapsing_soon"]],
            )
        logger.info(
            "deactivate_stale_faculty: %d newly deactivated, %d kept fresh, "
            "%d partial source(s) and %d aggregate source(s) gated",
            stale_faculty["newly_deactivated"],
            stale_faculty["kept_fresh"],
            len(stale_faculty["skipped_partial_scrape"]),
            len(stale_faculty["skipped_missing_unit_ledger"]),
        )

        # Multi-university Phase 1: stamp source-level school + audience on
        # every record so freshly merged rows can never reach the corpus
        # untagged (the DQ gate asserts both fields on all records).
        school_audience_counts = apply_school_audience(all_opps)
        summary["sources"]["school_audience"] = {
            "tagged": sum(school_audience_counts.values()),
            "by_source": school_audience_counts,
            "status": "ok",
        }
        logger.info(
            "school_audience: %d record(s) stamped across %d source(s)",
            sum(school_audience_counts.values()),
            len(school_audience_counts),
        )

        # Publication-trust remediation: withdraw trust from any record whose
        # papers a SUPERSEDED gate approved.
        #
        # This runs every refresh, unconditionally, and that is the point. The
        # publication-trust boundary rests on "papers a living rule approved",
        # and until now the only thing that could enforce it was a person
        # remembering to run a CLI. Two ways that fails on its own: bumping
        # CURRENT_WORKS_GATE retires thousands of records in one commit with
        # nothing to notice, and a re-scrape can walk an old gate-1 stamp back
        # into the corpus through a merge, a shard restore or a carried-forward
        # enrichment.
        #
        # Cheap by construction — a dict lookup per faculty record, no network,
        # no API key — and idempotent, so a clean corpus reports zero and
        # writes nothing. The expensive half (re-harvesting the withdrawn
        # records through metered OpenAlex) stays in
        # scripts/remediate_publications.py, where a budget is spent
        # deliberately and a ledger records what it bought.
        withdrawn = invalidate_population(all_opps)
        # Papers and topics a reader found to be another person's of that name,
        # which a later harvest brings back.
        taken_off = take_off_namesakes(all_opps)
        remediation_state = population_summary(all_opps)
        summary["sources"]["publication_remediation"] = {
            **withdrawn,
            "namesakes_taken_off": taken_off,
            "pending_professors": remediation_state["pending_professors"],
            "pending_relationships": remediation_state["pending_relationships"],
            "current_gate_professors": remediation_state["current_gate_professors"],
            "works_gate": CURRENT_WORKS_GATE,
            "status": "ok",
        }
        if withdrawn["professors_withdrawn"]:
            logger.warning(
                "publication_remediation: withdrew trust from %d professor(s) / %d "
                "relationship(s) chosen by a superseded gate — untrusted everywhere "
                "until scripts/remediate_publications.py re-harvests them",
                withdrawn["professors_withdrawn"],
                withdrawn["relationships_withdrawn"],
            )
        else:
            logger.info(
                "publication_remediation: no superseded-gate trust in the corpus "
                "(%d awaiting re-harvest, %d verified at gate %d)",
                remediation_state["pending_professors"],
                remediation_state["current_gate_professors"],
                CURRENT_WORKS_GATE,
            )

        if taken_off["professors"]:
            logger.warning(
                "publication_remediation: took %d paper(s) and %d topic(s) of a namesake off %d professor(s)",
                taken_off["papers_removed"], taken_off["topics_removed"], taken_off["professors"],
            )

        # Rule-based auto-tag: fill unknown paid / international-friendly / skill /
        # year fields from text heuristics (free — no LLM). Collectors leave these
        # "unknown" when the listing doesn't state them; resolving the easy ones
        # gives the matcher more signal (esp. international_friendly, the F-1
        # lever). The LLM tagging pass stays a manual opt-in (cost-controlled).
        tagged = 0
        for opp in all_opps:
            if needs_tagging(opp) and apply_updates(opp, rule_based_tag(opp)):
                tagged += 1
        summary["sources"]["auto_tagger"] = {"rule_based_tagged": tagged, "status": "ok"}
        logger.info("auto_tagger: %d record(s) rule-tagged (filled unknown fields)", tagged)

        # Observability (MASTER_PLAN §2.5): the set the matcher historically
        # mishandled — citizenship_required=True yet international_friendly still
        # "unknown". rank_all hard-filters citizenship_required, so this is a
        # defense-in-depth tripwire: a non-zero count flags a reconciliation gap a
        # future scrape introduced, not a live F-1 leak.
        unreconciled = sum(
            1 for o in all_opps
            if (o.get("eligibility") or {}).get("citizenship_required") is True
            and (o.get("eligibility") or {}).get("international_friendly") == "unknown"
        )
        summary["sources"]["intl_reconciliation"] = {
            "citizenship_required_but_intl_unknown": unreconciled,
            "status": "ok",
        }
        logger.info(
            "intl_reconciliation: %d record(s) citizenship_required + intl unknown",
            unreconciled,
        )

        # Corpus-wide faculty hygiene (idempotent, so it also guards against a
        # future scrape reintroducing junk/duplicate keywords or a duplicate
        # person). Keyword hygiene first (edge-strip, comma-fold, junk/prose
        # drop, order-preserving de-dupe + title-parenthetical rebuild), then
        # collapse same-school same-person duplicates the joint-appointment
        # de-dup can't reach (cross-run same-email listings + umbrella rosters).
        from .faculty_graph import (
            clean_corpus_faculty_keywords,
            collapse_same_person_faculty,
        )
        kw_cleaned = clean_corpus_faculty_keywords(all_opps)
        # A kept row takes another unit's sighting only through a profile page
        # the retirement pass above counted as observed.
        collapse = collapse_same_person_faculty(
            all_opps, person_pages=observed_profile_pages(faculty_fetched),
            unlisted_profile_ids=frozenset(stale_faculty["unlisted_profile_ids"]),
            published_ids=published_ids, archived=archive_stamps)
        all_opps = collapse["kept"]
        removed_dupes = sum(collapse["removed_by_school"].values())
        archived_dupes = sum(collapse["archived_by_school"].values())
        final_uiuc_dq = enforce_final_shared_keyword_invariant(all_opps)
        summary["sources"]["faculty_hygiene"] = {
            "keywords_cleaned": kw_cleaned,
            "duplicates_removed": removed_dupes,
            "removed_by_school": collapse["removed_by_school"],
            "archived_by_school": collapse["archived_by_school"],
            "shared_inbox_nulled": collapse["nulled_by_school"],
            **final_uiuc_dq,
            "status": "ok",
        }
        logger.info(
            "faculty_hygiene: %d keyword list(s) cleaned, %d duplicate person(s) "
            "removed, %d published duplicate(s) newly archived, %d post-cleanup "
            "shared set(s) demoted",
            kw_cleaned,
            removed_dupes,
            archived_dupes,
            final_uiuc_dq["shared_keyword_demoted"],
        )

        found_by_link = retire_discovered_pages(all_opps)
        summary["sources"]["campus_discovery_quarantine"] = {
            "quarantined": found_by_link,
            "status": "ok",
        }
        if found_by_link:
            logger.info("Took %d page(s) found by following a link off the listings", found_by_link)

        # Last, when every other pass has decided which rows are listed.
        hidden_duplicates = duplicate_programs.hide(all_opps, gave_way)
        left_their_list = duplicate_programs.left_their_list(all_opps)
        summary["sources"]["duplicate_programs"] = {
            "hidden": hidden_duplicates, "left_their_list": left_their_list, "status": "ok"}
        logger.info("duplicate_programs: %d row(s) hidden, their program listed in another row", hidden_duplicates)
        if left_their_list:
            logger.warning("duplicate_programs: no list holds %s any more; a program that was renamed is listed "
                           "twice until GIVES_WAY names its new row", ", ".join(left_their_list))

        atomic_write_json(PROCESSED_FILE, all_opps)

        # How many of each attempted faculty source's active rows were
        # re-observed, for the public school status, and which of its units
        # read nobody. Counted in the rows just persisted: the retirement and
        # same-person passes ran after the attempts were recorded and removed
        # some.
        if "source_health" in summary:
            try:
                ledger_path = source_health.ledger_path_for(PROCESSED_FILE.parent)
                health = source_health.load_ledger(ledger_path)
                attempted_at = datetime.fromisoformat(summary["source_health"]["generated_at"])
                source_health.record_faculty_sightings(health, all_opps, attempted_at)
                try:
                    source_health.record_faculty_unit_reads(
                        health, summary["sources"], all_opps, attempted_at)
                except Exception as e:  # noqa: BLE001
                    # Operator's list only: it must not cost the count above.
                    logger.warning("source_health unread faculty unit count failed: %s", e)
                source_health.save_ledger(health, ledger_path)
                # The counts decide which schools are fully fresh.
                summary["source_health"] = source_health.corpus_report(health, attempted_at)
            except Exception as e:  # noqa: BLE001
                logger.warning("source_health faculty sighting count failed: %s", e)

        # Professor tracking ledger: derive verified change events from the
        # exact corpus just persisted. The tracking artifact's own refresh_ok
        # marker comes from the complete target-source contract, not merely
        # "the process did not crash". Professor Updates remains hidden and
        # this global ledger is deliberately excluded from target-shard
        # artifacts, so a tracking error is diagnostic rather than authority
        # over the opportunity-data publication.
        preliminary_release = evaluate_refresh_summary(
            summary,
            schools=schools,
            national=national,
            deep=deep,
            require_tracking=False,
            national_sources=national_sources,
        )
        # Two gates, deliberately different widths. The opportunity corpus
        # publishes on a degraded verdict - withholding a whole school
        # because one department emitted nothing is the bug this release
        # removes. Professor tracking is stricter and stays fail-closed: its
        # baselines are per-professor claims about what a directory says
        # today, so a mandatory producer that emitted nothing is not a
        # successful producing refresh for it, even though the corpus is
        # still safe to publish.
        #
        # A national source that rode a school shard lists no professor, so
        # neither its empty read nor its withheld shard is tracking's: the
        # run's schools are judged without it.
        suspicious = [
            item["source"]
            for item in preliminary_release.get("degradations") or ()
            if item.get("kind") in (source_health.SUSPICIOUS_ZERO, "partial_failure",
                                    UIUC_EMPTY_DEPARTMENT_KIND)
            and item.get("source") not in national_sources
        ]
        if suspicious:
            logger.warning(
                "professor tracking treats this run as unsuccessful: "
                "%d source(s) were empty or incompletely checked (%s)",
                len(suspicious), ", ".join(sorted(suspicious)[:8]),
            )
        tracking_ready = preliminary_release["ready"]
        if national_sources:
            tracking_ready = not preliminary_release["structural_reasons"] and all(
                verdict["ready"]
                for unit, verdict in preliminary_release["by_unit"].items()
                if unit != NATIONAL_SHARD
            )
        _update_professor_tracking(
            all_opps,
            summary,
            refresh_ok=tracking_ready and not suspicious,
        )

        summary["sources"]["deactivate_past"] = {
            "newly_deactivated": deact_counts["newly_deactivated"],
            "already_inactive": deact_counts["already_inactive"],
            "kept_active": deact_counts["kept_active"],
            "skipped_rolling": deact_counts["skipped_rolling"],
            "status": "ok",
        }
        logger.info(
            "deactivate_past: %d newly deactivated, %d already inactive, %d kept active",
            deact_counts["newly_deactivated"],
            deact_counts["already_inactive"],
            deact_counts["kept_active"],
        )

        summary["total_in_file"] = len(all_opps)
    else:
        summary["total_in_file"] = 0

    # The digests of the rows a walk listed, and of the names and addresses a
    # page showed, are for deactivate_stale_faculty alone, and most of those
    # rows are staff and students. The summary is committed, so each unit keeps
    # only its ``listed_rows`` count, whether or not the pass ran (it does not
    # without a corpus file).
    for info in summary["sources"].values():
        ledger = info.get("stale_unit_ledger") if isinstance(info, dict) else None
        for entry in ledger.values() if isinstance(ledger, dict) else ():
            if isinstance(entry, dict):
                entry.pop("listed_identities", None)
                entry.pop("page_people", None)
                # (Read by finalize_unit_ledger, which a source that fetched
                # nothing never reaches.)
                entry.pop("left_out_identities", None)

    # Hosts whose certificate failed verification this run, with the fetches
    # skipped after the first failure (the PI pass's included).
    summary["rejected_certificates"] = rejected_certificate_report()
    summary["release"] = evaluate_refresh_summary(
        summary,
        schools=schools,
        national=national,
        deep=deep,
        require_tracking=False,
        national_sources=national_sources,
    )
    return summary


def print_summary(summary: dict) -> None:
    """Print a human-readable summary of the refresh."""
    print("\n" + "=" * 50)
    print("REFRESH SUMMARY")
    print("=" * 50)
    print(f"Timestamp: {summary['timestamp']}")
    print()

    for source, info in summary["sources"].items():
        status = info.get("status", "unknown")
        if status == "ok":
            print(f"  {source}:")
            for label, key in (("Fetched", "fetched"), ("Scraped", "scraped"),
                               ("New", "new"), ("Updated", "updated"),
                               ("Enriched", "enriched")):
                if key in info:
                    print(f"    {label}: {info[key]}")
            if "deep" in info:
                print(f"    Deep:    {info['deep']}")
        elif status == "partial_failure":
            print(f"  {source}: PARTIAL - {info.get('error', 'source check incomplete')}")
        elif status == "deferred_deadline":
            print(f"  {source}: DEFERRED - run time budget exhausted before start")
        elif status == "partial_deadline":
            print(f"  {source}: PARTIAL - truncated at the run time budget "
                  f"({info.get('fetched', 0)} fetched, "
                  f"{info.get('skipped_departments', 0)} department(s) skipped)")
        else:
            print(f"  {source}: ERROR - {info.get('error', 'unknown')}")
        print()

    print(f"Total new:     {summary['total_new']}")
    print(f"Total updated: {summary['total_updated']}")
    print(f"Total in file: {summary['total_in_file']}")
    print("=" * 50)


def main(argv: list[str] | None = None) -> int:
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="Refresh all opportunity data sources")
    parser.add_argument("--no-deep", action="store_true", help="Skip deep scraping of SRO detail pages")
    parser.add_argument(
        "--time-budget-minutes", type=float, default=None,
        help="Stop starting new sources once this much wall-clock has elapsed; "
             "un-started sources report deferred_deadline and completed schools "
             "still publish (keep below the CI job's hard timeout-minutes)",
    )
    parser.add_argument("--condition-max-requests", type=int, default=100,
                        help="Maximum condition-check HTTP requests, including redirect hops (0 disables requests)")
    parser.add_argument("--condition-max-pages", type=int, default=100,
                        help="Maximum condition pages attempted after collector merges")
    parser.add_argument("--base-sha")
    parser.add_argument("--run-id")
    parser.add_argument("--run-attempt")
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument(
        "--schools",
        help="Comma-separated school slugs to shard this run to (e.g. uw,wisc)",
    )
    selector.add_argument(
        "--national",
        action="store_true",
        help="Run only the national (school-less) sources: SRO catalog, NSF REU, Simplify, "
             "and the campus programs open to every school",
    )
    parser.add_argument(
        "--national-sources",
        help="With --schools: comma-separated national sources this run also refreshes, "
             "and no other (the internship list, which every scheduled day reads)",
    )
    args = parser.parse_args(argv)

    provenance_values = (args.base_sha, args.run_id, args.run_attempt)
    provenance = None
    if any(value is not None for value in provenance_values):
        if any(value is None for value in provenance_values):
            parser.error(
                "--base-sha, --run-id, and --run-attempt must be provided together"
            )
        if _BASE_SHA_RE.fullmatch(args.base_sha) is None:
            parser.error("--base-sha must be a lowercase 40-character Git SHA")
        if _RUN_NUMBER_RE.fullmatch(args.run_id) is None:
            parser.error("--run-id must be a positive integer")
        if _RUN_NUMBER_RE.fullmatch(args.run_attempt) is None:
            parser.error("--run-attempt must be a positive integer")
        provenance = {
            "base_sha": args.base_sha,
            "run_id": args.run_id,
            "run_attempt": args.run_attempt,
        }

    schools = None
    if args.schools is not None:
        schools = {s.strip().lower() for s in args.schools.split(",") if s.strip()}
        if not schools:
            parser.error("--schools requires at least one school slug")
    national_sources = frozenset(
        s.strip() for s in (args.national_sources or "").split(",") if s.strip())

    start = time.time()
    try:
        summary = refresh_all(
            deep=not args.no_deep,
            schools=schools,
            national=args.national,
            provenance=provenance,
            time_budget_minutes=args.time_budget_minutes,
            condition_max_requests=args.condition_max_requests,
            condition_max_pages=args.condition_max_pages,
            national_sources=national_sources,
        )
    except Exception as e:
        elapsed = time.time() - start
        summary = {
            "timestamp": datetime.now(UTC).replace(tzinfo=None).isoformat(),
            "request": {
                "schools": sorted(schools) if schools is not None else None,
                "national": args.national,
                "deep": not args.no_deep,
                **({"national_sources": sorted(national_sources)} if national_sources else {}),
            },
            "sources": {},
            "total_new": 0,
            "total_updated": 0,
            "total_in_file": 0,
            "duration_seconds": round(elapsed, 1),
            "fatal_error": str(e),
        }
        if provenance is not None:
            summary["provenance"] = provenance
        write_status(summary)
        raise

    elapsed = time.time() - start
    summary["duration_seconds"] = round(elapsed, 1)

    write_status(summary)
    try:
        print_summary(summary)
    except Exception as e:
        logger.warning("print_summary failed (non-fatal): %s", e)
    release = summary.get("release") or {}
    for warning in release.get("warnings") or ():
        logger.warning("REFRESH RELEASE DEGRADED: %s", warning)
    if release.get("ready") is not True:
        for reason in release.get("reasons") or ["release contract did not pass"]:
            logger.error("REFRESH RELEASE BLOCKED: %s", reason)
        # Publication is per shard file. One school's broken source is not a
        # reason to withhold the others' fresh data — on 2026-08-08 a single
        # UCSB sitemap error discarded 2h42m of work for fifteen schools that
        # had nothing wrong with them. Exit 2 only when nothing at all is
        # publishable, which includes every structural failure.
        publishable = release.get("publishable")
        if not isinstance(publishable, list) or not publishable:
            return 2
        blocked = sorted(
            unit
            for unit, verdict in (release.get("by_unit") or {}).items()
            if not (verdict or {}).get("ready")
        )
        logger.error(
            "PARTIAL RELEASE: publishing %d unit(s); %d withheld (%s)",
            len(publishable),
            len(blocked),
            ", ".join(blocked) or "none",
        )
    print(f"\nCompleted in {elapsed:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

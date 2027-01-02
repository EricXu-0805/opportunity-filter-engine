"""Application windows read on each configured program's own pages.

A window belongs to one campus program spec (its school, collector key and
row URL) and holds only what the cited page states, in its words. A page that
refused us (HTTP 403, a bot check) gets no window: Johns Hopkins' academic-year
PURA page did on 2026-11-05.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class ProgramWindow:
    url: str
    page: str
    reviewed_on: date
    closes_on: date
    closes_quote: str
    opens_on: date | None = None
    opens_quote: str = ""
    zone: str = ""
    opens_text: str = ""  # the opening date as the page writes it

    @property
    def opens_at(self) -> datetime | None:
        """When the stated opening day begins on the campus, or None."""
        if self.opens_on is None:
            return None
        return datetime.combine(self.opens_on, time.min, ZoneInfo(self.zone)).astimezone(UTC)


_REVIEWED = date(2026, 11, 5)
_DSI_HOST = "https://datascience.uchicago.edu/education/summerlab/"
DSI_IDS = ("uchicago-8cd2def060b6", "sro-d6b78515")
DSI_WINDOW = ProgramWindow(
    _DSI_HOST, _DSI_HOST + "program-details/", date(2026, 11, 26), date(2027, 1, 11),
    "Application deadline: January 11, 2027, 11:59pm CT",
)
DSI_WORK_AUTHORIZATION = "All participants need U.S. work authorization and documentation for their stipend."
DSI_CLASS_YEARS = ("freshman", "sophomore", "junior")  # The host FAQ excludes graduating college seniors.
DSI_SUPPORT = (
    "$5,600 for eight weeks in 2027. Optional housing is free for college students. "
    "Selected NSF-funded undergraduates who are U.S. citizens or permanent residents "
    "receive an additional $1,800 for travel and food."
)
_DSI_CLOSES_AT = datetime.combine(DSI_WINDOW.closes_on, time(23, 59), ZoneInfo("America/Chicago"))
_DSI_2027_NOTES = (
    "Applications close January 11, 2027 at 11:59 p.m. Central.",
    "The 2026 program has concluded; the 2027 program application is not posted yet "
    "(the page says to check back in fall 2026). Graduating college seniors are not eligible.",
)
DSI_DIRECTORY = "https://researchops.web.illinois.edu/opportunity/data-science-institute-summer-lab"
_NCSA = "https://reu.ncsa.illinois.edu/"
_SUPERB = "https://eecs.berkeley.edu/resources/undergrads/undergraduate-research/superb/"
_SULI = "https://science.osti.gov/wdts/suli/How-to-Apply"
_SURF = "https://research.berkeley.edu/surf/"
_AMGEN = "https://amgenscholars.berkeley.edu/"
_STRONACH = "https://research.berkeley.edu/stronach-prize/"
SURF_DISCOVERY_ID = "ucb-6b34e0e60f71fc"
BERKELEY_2027_IDS = {
    "surf": "ucb-1aaa89ae1be6e5",
    "amgen_scholars": "ucb-d56c9a01d6e94e",
    "stronach": "ucb-dc0abb779c2d9d",
}
_HAAS = "https://research.berkeley.edu/haas-scholars/"
_SROP = "https://www.tgs.northwestern.edu/success/thoughtful-recruitment/summer-research-opportunity-program/"
_SFP = "https://sfp.caltech.edu/undergraduate-research/programs/"
_DUKE_FOCUS_DATES = "The form opens on April 1, 2026, and must be submitted by May 13, 2026."
_WISCONSIN_OLD_HOST = "https://wiscience.wisc.edu/IBS-SRP"
_WISCONSIN_HOST = "https://wiscience.wisc.edu/research/summer_research_program/"
_WISCONSIN_WINDOW = ProgramWindow(
    _WISCONSIN_OLD_HOST, _WISCONSIN_HOST, date(2026, 11, 26), date(2027, 2, 10),
    "Apply by February 10, 2027.", date(2026, 11, 1),
    "Open November 1, 2026–February 10, 2027.", "America/Chicago", "November 1, 2026",
)
STARS_HOST = "https://www.bumc.bu.edu/gms/students/summer-training-as-research-scholars-program/"
STARS_OLD_HOST = "https://www.bumc.bu.edu/gms/students/dei/undergraduate-summer-and-youth-programs/stars/"
STARS_WINDOW = ProgramWindow(
    STARS_HOST, STARS_HOST, date(2026, 11, 26), date(2027, 1, 15),
    "application due date January 15th, 2027 at 11:59pm",
)
_SSRP = "https://biosciences.stanford.edu/pathways/ssrp-amgen-scholars-program/"
_SSRP_WINDOW = ProgramWindow(
    _SSRP, _SSRP + "the-ssrp-amgen-scholars-program-application/",
    date(2026, 11, 26), date(2027, 2, 1), "Application Deadline: February 1, 2027 at 11:59 PM PDT",
    date(2026, 11, 1), "Application Open Date: November 1, 2026", "America/Los_Angeles", "November 1, 2026",
)
_MCNAIR_APPLICATION = "https://ucsd-research.academicworks.com/opportunities/2368"
_DART = "https://mga1.wlu.edu/campusnotices/view/web.php?id=9865&view=web"
_GRG = "https://undergradresearch.northwestern.edu/funding/grg/"
_SURG = "https://undergradresearch.northwestern.edu/funding/surg/"
_LURIE = "https://www.cancer.northwestern.edu/research/education-training/summer-research/lyric.html"
_IIN = "https://www.iinano.org/reu/"
_MRSEC = "https://mrsec.northwestern.edu/education/undergraduate-opportunities.html"
_COLUMBIA_AMGEN = "https://amgenscholars.com/university/columbia-university/"
_SPUR = "https://undergrad-inside.wharton.upenn.edu/research/spur/"
_SHIP = "https://curf.upenn.edu/content/summer-humanities-internship-program-ship"
_DEC_30 = date(2026, 12, 30)
_PRIME = "https://undergraduateresearch.duke.edu/duke-prime-cancer-research-program"
_BEINECKE = "https://undergradresearch.stanford.edu/fund-your-project/research-fellowships/listing/beinecke"
_UW_CHEM = "https://chem.washington.edu/scholarships-and-financial-support"
_MEMC_REU = "https://mem-c.washington.edu/undergraduates/reu/"
_HOLSTROM = "https://awards.advising.wisc.edu/all-scholarships/holstrom-enviromental-research-fellowship/"
_MINDCORE = "https://mindcore.sas.upenn.edu/research/summer/"
_LRSM = "https://www.lrsm.upenn.edu/outreach/reu/"
_SUMR = "https://ldi.upenn.edu/education/penn-ldi-training-programs/sumr/"
_BU_SURF = "https://www.bu.edu/surf/"
_TUNL = "https://tunl.duke.edu/education/reu"
_RISE = "https://aresty.rutgers.edu/programs-funding/the-research-intensive-summer-experience"
_IOT4AG = "https://iot4ag.us/reu-program/"
_LSSURP = "https://med.umn.edu/gps/undergraduate-research/life-sciences-summer"
_UTAH_SPUR = "https://our.utah.edu/research-scholarship-opportunities/spur/"
_UCLA_AMGEN = "https://sciences.ugresearch.ucla.edu/programs-and-scholarships/amgen-scholars/"
_SURE = "https://sure.gatech.edu"
_JAN_1 = date(2027, 1, 1)

# A page that writes its dates without a year ("March 1: Application
# deadline.") names the cycle elsewhere on the same page ("View the 2027
# program flyer!", "SURF 2027 application portal"); that is the year here.
WINDOWS: dict[tuple[str, str], ProgramWindow] = {
    ("bu", "stars"): STARS_WINDOW,
    ("stanford", "ssrp_amgen_scholars"): _SSRP_WINDOW,
    ("ucsd", "mcnair"): ProgramWindow(
        _MCNAIR_APPLICATION, _MCNAIR_APPLICATION, date(2026, 11, 26), date(2026, 11, 20), "Deadline: 11/20/2026",
    ),
    ("duke", "focus_program"): ProgramWindow(
        "https://focus.duke.edu/", "https://focus.duke.edu/for-students/prospective-students/entryprocess",
        date(2026, 11, 26), date(2026, 5, 13), _DUKE_FOCUS_DATES,
        date(2026, 4, 1), _DUKE_FOCUS_DATES,
        "America/New_York", "April 1, 2026",
    ),
    ("manual", "ext-uiuc-ncsa-reu"): ProgramWindow(
        _NCSA, _NCSA, date(2026, 11, 26), date(2027, 2, 15),
        "Online application: December 15, 2026 – February 15, 2027",
        date(2026, 12, 15), "Online application: December 15, 2026 – February 15, 2027",
        "America/Chicago", "December 15, 2026",
    ),
    ("manual", "ext-stanford-surf"): ProgramWindow(
        "https://engineering.stanford.edu/SURFBayArea", "https://engineering.stanford.edu/SURF", _JAN_1,
        date(2027, 2, 1), "Application dates: Nov 1, 2026 - Feb 1, 2027",
    ),
    ("ucb", "surf"): ProgramWindow(
        _SURF, _SURF, date(2026, 12, 22), date(2027, 3, 19),
        "12:00 NOON (Pacific Time) on Friday, March 19, 2027",
    ),
    ("ucb", "amgen_scholars"): ProgramWindow(
        _AMGEN, _AMGEN, date(2026, 12, 22), date(2027, 2, 1),
        "Application Deadline: February 1, 2027",
    ),
    ("ucb", "stronach"): ProgramWindow(
        _STRONACH, _STRONACH, date(2026, 12, 22), date(2027, 3, 1),
        "Application Deadline: March 1, 2027",
    ),
    ("ucb", "eecs_sure"): ProgramWindow(
        _SUPERB, _SUPERB, date(2026, 11, 25), date(2025, 1, 25),
        "Application deadline: January 25th 2025, 11:59 PM ET",
    ),
    ("ucb", "lbl_suli"): ProgramWindow(
        _SULI, _SULI, date(2026, 11, 25), date(2027, 1, 6),
        "Applications are due January 6, 2027 at 5:00 PM ET.",
    ),
    ("ucb", "haas_scholars"): ProgramWindow(
        _HAAS, _HAAS + "how-to-apply/", date(2026, 11, 25), date(2026, 3, 13),
        "Application deadline: Friday, March 13, 2026 at 12:00 PM Noon Pacific Time.",
    ),
    ("northwestern", "nu_tgs_srop"): ProgramWindow(
        _SROP, _SROP + "srop-faq.html", _REVIEWED, date(2027, 2, 10),
        "The official BTAA application opens November 1, 2026 and closes Tuesday, February 10, 2027.",
        date(2026, 11, 1),
        "The official BTAA application opens November 1, 2026 and closes Tuesday, February 10, 2027.",
        "America/Chicago", "November 1, 2026",
    ),
    ("northwestern", "nu_circumnavigator_grant"): ProgramWindow(
        _GRG, _GRG, date(2026, 11, 16), date(2026, 11, 19),
        "DEADLINE Thursday, November 19, 2026 (11:59 PM CST)",
    ),
    ("northwestern", "nu_surg"): ProgramWindow(
        _SURG, _SURG, _DEC_30, date(2027, 3, 5),
        "The deadline for Summer 2027 is Friday, March 5 (11:59 PM CST).",
    ),
    ("northwestern", "nu_surg_advanced"): ProgramWindow(
        _SURG + "summer-urg-advanced/", _SURG + "summer-urg-advanced/", _DEC_30, date(2027, 3, 5),
        "The deadline for Summer 2027 is Friday, March 5 (11:59 PM CST).",
    ),
    ("northwestern", "nu_lurie_cancer_summer_internship"): ProgramWindow(
        _LURIE, _LURIE, _DEC_30, date(2027, 2, 14),
        "Your completed application must be received by midnight on Sunday, February 14, 2027.",
    ),
    ("northwestern", "nu_iin_nanotech_reu"): ProgramWindow(
        _IIN, _IIN, _DEC_30, date(2027, 2, 8), "Deadline to apply is February 8, 2027",
    ),
    ("northwestern", "nu_mrsec_reu"): ProgramWindow(
        _MRSEC, _MRSEC, _DEC_30, date(2027, 2, 12), "Application deadline: Friday, February 12, 2027",
    ),
    ("columbia", "amgen_columbia"): ProgramWindow(
        _COLUMBIA_AMGEN, _COLUMBIA_AMGEN, _DEC_30, date(2027, 2, 1), "APPLICATION DEADLINE: February 1, 2027",
    ),
    # Penn's PURM page heads itself with the faculty deadline and calls the
    # students' date tentative, so that program has no window.
    ("upenn", "ship"): ProgramWindow(_SHIP, _SHIP, _DEC_30, date(2027, 2, 21), "Deadline: 02/21/2027"),
    ("upenn", "mindcore_fellowship"): ProgramWindow(
        _MINDCORE, _MINDCORE, _JAN_1, date(2027, 1, 10), "The application deadline is January 10, 2027.",
    ),
    ("upenn", "lrsm_reu"): ProgramWindow(
        _LRSM, _LRSM, _JAN_1, date(2027, 2, 1),
        "Application window opens on November 17, 2026 – February 1, 2027 (11:59 PM, EST)",
    ),
    ("upenn", "sumr"): ProgramWindow(
        _SUMR, _SUMR, _JAN_1, date(2027, 2, 1),
        "The SUMR 2027 application is open until February 1, 2027, 11:59 pm ET.",
    ),
    # Its FAQ says "approximately April 15, 2027"; the program page's day is earlier.
    ("bu", "surf"): ProgramWindow(
        _BU_SURF, _BU_SURF, _JAN_1, date(2027, 4, 1),
        "The application period for the Summer 2027 SURF program will run from late January, 2027 until April 1, 2027.",
    ),
    ("duke", "tunl_reu"): ProgramWindow(
        _TUNL, _TUNL + "/apply", _JAN_1, date(2027, 1, 28),
        "The deadline for the submission of all application materials will be 11:59 PM EST on Thursday, "
        "January 28, 2027",
    ),
    ("rutgers", "dimacs_reu"): ProgramWindow(
        "http://reu.dimacs.rutgers.edu/", "https://dimacs.rutgers.edu/information-about-dimacs-reu", _JAN_1,
        date(2027, 1, 31), "The application deadline is January 31, 2027.",
    ),
    ("rutgers", "aresty_rise"): ProgramWindow(
        _RISE, _RISE, _JAN_1, date(2027, 2, 15), "Applications close February 15, 2027.",
    ),
    ("purdue", "iot4ag_reu"): ProgramWindow(
        _IOT4AG, _IOT4AG, _JAN_1, date(2027, 2, 28), "Applications Accepted through February 28, 2027",
    ),
    ("umn", "lssurp"): ProgramWindow(
        _LSSURP, _LSSURP, _JAN_1, date(2027, 2, 1),
        "Please check with them to ensure these have been submitted by the application deadline, February 1, 2027.",
    ),
    ("utah", "utah_spur"): ProgramWindow(
        _UTAH_SPUR, _UTAH_SPUR, _JAN_1, date(2027, 1, 24), "Applications are due January 24, 2027.",
    ),
    ("ucla", "amgen_scholars_ucla"): ProgramWindow(
        _UCLA_AMGEN, _UCLA_AMGEN, _JAN_1, date(2027, 2, 1),
        "All materials must be received by the posted deadline of February 1, 2027.",
    ),
    ("gatech", "sure_reu"): ProgramWindow(
        _SURE, _SURE, _JAN_1, date(2027, 2, 15), "February 15, 2027 Application Deadline",
    ),
    ("upenn", "wharton_spur"): ProgramWindow(
        _SPUR, _SPUR, _DEC_30, date(2027, 3, 22), "The application deadline is March 22, 2027.",
    ),
    ("caltech", "surf_exchange_iceland"): ProgramWindow(
        _SFP + "exchange_programs", _SFP + "exchange_programs", _DEC_30, date(2027, 3, 1),
        "A completed application, personal statement, two faculty recommendations, and an unofficial "
        "transcript are due by March 1, 2027, 5:00 pm.",
    ),
    ("unl", "unl_summer_research_program"): ProgramWindow(
        "https://summerprogram.unl.edu/", "https://summerprogram.unl.edu/", _REVIEWED, date(2027, 3, 1),
        "March 1: Application deadline.",
        date(2026, 11, 15), "November 15: Online application opens.", "America/Chicago", "November 15",
    ),
    ("uchicago", "dsi_summer_lab"): DSI_WINDOW,
    ("jhu", "summer_pura"): ProgramWindow(
        "https://hour.jhu.edu/opportunities/summerpura/", "https://hour.jhu.edu/opportunities/summerpura/",
        _REVIEWED, date(2027, 2, 1),
        "The Summer PURA program is accepting applications for summer 2027 projects starting 11/1/2026 "
        "through 2/1/2027.",
        date(2026, 11, 1),
        "The Summer PURA program is accepting applications for summer 2027 projects starting 11/1/2026 "
        "through 2/1/2027.",
        "America/New_York", "11/1/2026",
    ),
    ("caltech", "surf"): ProgramWindow(
        _SFP + "surf", _SFP + "surf/application_information", _REVIEWED, date(2027, 2, 22),
        "SURF applications are due on February 22.",
    ),
    ("caltech", "surf_jpl"): ProgramWindow(
        _SFP + "surfjpl", _SFP + "surfjpl/application-information", _REVIEWED, date(2027, 2, 22),
        "SURF@JPL applications are due on February 22.",
    ),
    ("caltech", "wave_fellows"): ProgramWindow(
        _SFP + "wavefellows", _SFP + "wavefellows/application_information", _REVIEWED, date(2027, 1, 8),
        "Applications are due on or before January 8.",
    ),
    ("caltech", "amgen_scholars_caltech"): ProgramWindow(
        _SFP + "amgen_scholars", "https://amgenscholars.com/university/caltech/", _JAN_1, date(2027, 2, 1),
        "APPLICATION DEADLINE: February 1, 2027",
    ),
    ("duke", "prime_cancer"): ProgramWindow(
        _PRIME, "https://undergraduateresearch.duke.edu/application-instructions", _JAN_1, date(2027, 2, 1),
        "The deadline for receipt of COMPLETE application materials is February 1, 2027 at 11:59 pm",
    ),
    ("stanford", "beinecke"): ProgramWindow(
        _BEINECKE, _BEINECKE, _JAN_1, date(2027, 3, 4), "Campus Deadline: Thu, March 4, 2027 @ 3:00 pm.",
    ),
    ("uw", "chem_summer_awards"): ProgramWindow(
        _UW_CHEM, _UW_CHEM, _JAN_1, date(2027, 1, 15), "The application deadline is January 15, 2027, 11:59 pm PT",
    ),
    ("uw", "memc_summer_reu"): ProgramWindow(
        _MEMC_REU, _MEMC_REU, _JAN_1, date(2027, 2, 5), "Application Deadline: 2/5/2027",
        date(2026, 12, 16), "Application Opens: 12/16/2026", "America/Los_Angeles", "12/16/2026",
    ),
    ("wisc", "holstrom_fellowship"): ProgramWindow(
        _HOLSTROM, _HOLSTROM, _JAN_1, date(2027, 2, 14), "DEADLINE: February 14, 2027 at 11:59 p.m.",
    ),
    ("wisc", "ibs_srp_cmbs_reu"): _WISCONSIN_WINDOW,
    ("wlu", "wlu_dart"): ProgramWindow(
        _DART, _DART, date(2026, 11, 26), date(2026, 2, 8),
        "via email by February 8th",
    ),
}


# Aggregator IDs can outlive the cohort their source pages described. Keep the
# exact incoming estimate with the host window so it cannot migrate to another
# year, a replaced program, or a newly confirmed date.
NCSA_DIRECTORY = (
    "https://researchops.web.illinois.edu/opportunity/"
    "future-discovery-training-students-build-and-apply-open-source-machine-learning-models"
)
WISCONSIN_DIRECTORY = "https://researchops.web.illinois.edu/opportunity/cellular-and-molecular-biology-stress-summer-research-program"
_CRISP_DIRECTORY = "https://researchops.web.illinois.edu/opportunity/cancer-research-internship-summer-program-crisp"
_CRISP_HOST = "https://cancer.iu.edu/education/summer/acs-cancer-research-internship.html"
_CRISP_DATES = "Applications open Nov. 15, 2026 and close Jan. 31, 2027."
SMU_DIRECTORY = "https://researchops.web.illinois.edu/opportunity/reu-advancing-data-science-public-interest"
_SMU_PROGRAM = (
    "https://www.smu.edu/Provost/saes/academic-enrichment/engaged-learning/"
    "research/research-experiences-undergraduates/data-science-reu"
)
_SMU_DATES = "11/19/2026 - 02/22/2027 11:59 PM ET"
SMU_WINDOW = ProgramWindow(
    "https://www.nsf.gov/awardsearch/showAward?AWD_ID=2447670",
    "https://etap.nsf.gov/award/8314/opportunity/12305",
    date(2026, 11, 26), date(2027, 2, 22), _SMU_DATES,
    date(2026, 11, 19), _SMU_DATES, "America/New_York", "11/19/2026",
)
STARS_SRO_IDS = ("sro-60f60fbd", "sro-bc33bc08")
_STARS_SRO = "https://researchops.web.illinois.edu/opportunity/summer-training-research-scholars"
STARS_SRO_CURRENT = _STARS_SRO + "-stars-program"
STARS_SRO_ALIAS = _STARS_SRO + "-program-stars"
_SRO = "https://researchops.web.illinois.edu/opportunity/"
_MICHHERS_DIRECTORY = _SRO + "michigan-humanities-emerging-research-scholars-program-michhers"
_MICHHERS = "https://rackham.umich.edu/prospective-students/michhers/"
_MICROSURP_DIRECTORY = _SRO + "microbiology-summer-undergraduate-research-program-microsurp-trainee-program"
_MICROSURP = "https://med.uth.edu/mmg/summer-research-program/"
# Directory entries whose own date differs from the one the program's page
# gave on 2026-12-29.
_DIRECTORY_READ = date(2026, 12, 29)
_WAVE_DIRECTORY = _SRO + "caltech-wave-fellows-program"
_PME_DIRECTORY = _SRO + "pritzker-school-molecular-engineering-reu"
_PME = "https://pme.uchicago.edu/educational-outreach/research-experiences-undergraduates"
_STOWERS_DIRECTORY = _SRO + "stowers-summer-scholars-program"
_STOWERS = "https://www.stowers.org/gradschool/summer-scholars"
_QSURE_ID = "sro-e8d10e51"
_QSURE_DIRECTORY = _SRO + "quantitative-sciences-undergraduate-research-experience-qsure"
_QSURE = (
    "https://www.mskcc.org/departments/epidemiology-biostatistics/educational-opportunities/"
    "quantitative-sciences-summer-undergraduate-research-experience-qsure"
)
_BRI_SURE_DIRECTORY = _SRO + "brain-research-institute-summer-undergraduate-research-experience-bri-sure"
_BRI_SURE = "https://bri.ucla.edu/outreach/undergraduate-summer-research-programs/bri-sure/"
SRO_WINDOW_ORGANIZATIONS = {
    "sro-d6b78515": "University of Chicago",
    **dict.fromkeys(STARS_SRO_IDS, "Boston University"),
    "sro-e74d89e9": "University of Michigan",
    "sro-7f860ddc": "McGovern Medical School",
    "sro-595e912d": "University of Wisconsin-Madison",
    "sro-3c378261": "University of Wisconsin-Madison",
    "sro-2dc0f649": "Caltech",
    "sro-77a8cb9c": "University of Chicago",
    "sro-02cfe029": "Stowers Graduate School",
    _QSURE_ID: "Memorial Sloan Kettering Cancer Center",
    "sro-207838fe": "University of California, Los Angeles",
}
_AGGREGATOR_WINDOWS = {
    ("uiuc_sro", "sro-d6b78515"): ("2027-01-12", replace(DSI_WINDOW, url=DSI_DIRECTORY)),
    ("uiuc_sro", "sro-e74d89e9"): ("2027-02-10", ProgramWindow(
        _MICHHERS_DIRECTORY, _MICHHERS, date(2026, 11, 26), date(2027, 2, 1),
        "Application Close: Monday, February 1, 2027", date(2026, 12, 2),
        "Application Open: Wednesday, December 2, 2026", "America/Detroit", "December 2, 2026",
    )),
    ("uiuc_sro", "sro-7f860ddc"): ("2027-02-01", ProgramWindow(
        _MICROSURP_DIRECTORY, _MICROSURP, date(2026, 11, 26), date(2027, 2, 1),
        "due by midnight on Monday, February 1, 2027.", date(2026, 12, 1),
        "Application is open on Tuesday, December 1, 2026", "America/Chicago", "December 1, 2026",
    )),
    ("uiuc_sro", "sro-60f60fbd"): ("2027-02-01", replace(STARS_WINDOW, url=STARS_SRO_CURRENT)),
    ("uiuc_sro", "sro-bc33bc08"): ("2027-02-01", replace(STARS_WINDOW, url=STARS_SRO_ALIAS)),
    ("uiuc_sro", "sro-3ec4ea4e"): ("2027-02-01", ProgramWindow(
        _CRISP_DIRECTORY, _CRISP_HOST, date(2026, 11, 26), date(2027, 1, 31), _CRISP_DATES,
        date(2026, 11, 15), _CRISP_DATES, "America/Indiana/Indianapolis", "Nov. 15, 2026",
    )),
    ("uiuc_sro", "sro-44f176cd"): ("2027-02-15", replace(SMU_WINDOW, url=SMU_DIRECTORY)),
    ("nsf_reu", "nsf-reu-2447670"): ("2027-02-01", SMU_WINDOW),
    ("uiuc_sro", "sro-1532726e"): (
        "2027-03-15", replace(WINDOWS[("manual", "ext-uiuc-ncsa-reu")], url=NCSA_DIRECTORY),
    ),
    ("uiuc_sro", "sro-595e912d"): (
        "2027-02-15", replace(_WISCONSIN_WINDOW, url=WISCONSIN_DIRECTORY + "-0"),
    ),
    ("uiuc_sro", "sro-3c378261"): (
        "2027-02-15", replace(_WISCONSIN_WINDOW, url=WISCONSIN_DIRECTORY),
    ),
    ("uiuc_sro", "sro-2dc0f649"): ("2027-01-09", replace(
        WINDOWS[("caltech", "wave_fellows")], url=_WAVE_DIRECTORY, reviewed_on=_DIRECTORY_READ,
    )),
    # The directory's link redirects to the page read.
    ("uiuc_sro", "sro-77a8cb9c"): ("2027-01-15", ProgramWindow(
        _PME_DIRECTORY,
        "https://pme.uchicago.edu/academics/stem-education-community-outreach/"
        "summer-research-experiences-programs/research",
        _DIRECTORY_READ, date(2027, 2, 15), "complete the online application by February 15, 2027",
    )),
    ("uiuc_sro", "sro-02cfe029"): ("2027-01-17", ProgramWindow(
        _STOWERS_DIRECTORY, _STOWERS, _DIRECTORY_READ, date(2027, 1, 16),
        "The final deadline for all completed applications is 11:59 pm (Eastern Time) on January 16, 2027.",
    )),
    ("uiuc_sro", _QSURE_ID): ("2027-01-18", ProgramWindow(
        _QSURE_DIRECTORY, _QSURE, _DIRECTORY_READ, date(2027, 1, 19),
        "Applications will close at 8:00 a.m. (Eastern time) on Tuesday, January 19th.",
    )),
    # The directory anticipates 2027-12-04. The page dates the summer 2027
    # program June 14 to August 06, 2027, and its applications a year earlier.
    ("uiuc_sro", "sro-207838fe"): ("2027-12-04", ProgramWindow(
        _BRI_SURE_DIRECTORY, _BRI_SURE, _DIRECTORY_READ, date(2026, 12, 4),
        "Applications are due by December 04, 2026, at 11:59 PM PST.",
    )),
}
# Entries whose differing date the directory gave as its own, not as anticipated.
_STATED_DIRECTORY_DATES = {STARS_SRO_CURRENT, _WAVE_DIRECTORY, _PME_DIRECTORY, _STOWERS_DIRECTORY, _QSURE_DIRECTORY}


_SRO_APPLICATION_LINKS = {
    DSI_DIRECTORY: {_DSI_HOST, _DSI_HOST + "#program-overview"},
    _MICHHERS_DIRECTORY: {_MICHHERS, "https://rackham.umich.edu/rackham-life/diversity-equity-and-inclusion/michhers/"},
    _MICROSURP_DIRECTORY: {_MICROSURP},
    STARS_SRO_CURRENT: {STARS_HOST},
    STARS_SRO_ALIAS: {STARS_OLD_HOST, STARS_HOST},
    _CRISP_DIRECTORY: {_CRISP_DIRECTORY, _CRISP_HOST},
    SMU_DIRECTORY: {SMU_DIRECTORY, _SMU_PROGRAM, _SMU_PROGRAM.lower()},
    WISCONSIN_DIRECTORY: {WISCONSIN_DIRECTORY, _WISCONSIN_HOST, "https://wiscience.wisc.edu/research/srp/"},
    NCSA_DIRECTORY: {NCSA_DIRECTORY, _NCSA},
    WISCONSIN_DIRECTORY + "-0": {WISCONSIN_DIRECTORY + "-0", _WISCONSIN_HOST, _WISCONSIN_OLD_HOST},
    _WAVE_DIRECTORY: {_SFP + "wavefellows"},
    _PME_DIRECTORY: {_PME},
    _STOWERS_DIRECTORY: {_STOWERS},
    _QSURE_DIRECTORY: {_QSURE + "?trk=feed-detail_main-feed-card-text"},
    _BRI_SURE_DIRECTORY: {_BRI_SURE},
}


def _aggregator_window(record: dict, original_estimate: str, window: ProgramWindow) -> ProgramWindow | None:
    if record.get("url") != window.url:
        return None
    deadline = record.get("deadline")
    if deadline != window.closes_on.isoformat() and not (
        deadline == original_estimate and (
            record.get("deadline_is_estimate") is True
            or (window.url in _STATED_DIRECTORY_DATES and record.get("deadline_is_estimate") is False)
        )
    ):
        return None
    source_url = record.get("source_url")
    if record["source"] == "nsf_reu":
        award_id = str(record["metadata"].get("nsf_award_id"))
        if source_url != window.url or record["id"] != f"nsf-reu-{award_id}":
            return None
        if window is SMU_WINDOW and (
            record.get("lab_or_program") != "Advancing Data Science in the Public Interest"
            or record.get("organization") != "Southern Methodist University"
        ):
            return None
    else:
        # SRO records the pagination URL as source_url. The stable detail URL
        # identifies the entry; the deep page supplies its external host link.
        if not isinstance(source_url, str) or source_url.split("?", 1)[0] != "https://researchops.web.illinois.edu/":
            return None
        organization = SRO_WINDOW_ORGANIZATIONS.get(record["id"])
        observed_organization = record.get("organization")
        if organization and observed_organization != organization:
            # The legacy Wisconsin calendar was also verified by the stable
            # directory permalink before shallow reads included a host name.
            if window.page != _WISCONSIN_HOST or observed_organization:
                return None
        application = record.get("application")
        if not isinstance(application, dict) or application.get("application_url") not in _SRO_APPLICATION_LINKS[window.url]:
            return None
    return window


def reviewed_window(record: object) -> ProgramWindow | None:
    """The window of the configured program ``record`` is, or None.

    None for a discovered page, and for a row whose URL is not the one we
    read the window for: a config that moved the program to a new page has
    not had the new page read.
    """
    metadata = record.get("metadata") if isinstance(record, dict) else None
    if not isinstance(metadata, dict):
        return None
    if record.get("id") == SURF_DISCOVERY_ID:
        # This exact program page was previously found through Berkeley
        # News. Only the verified target may keep its old bookmark and cutoff.
        application = record.get("application")
        surf = WINDOWS[("ucb", "surf")]
        if (metadata.get("discovered") is True and metadata.get("discovered_page_verified") is True
                and metadata.get("collector_source") == "ucb_research_news"
                and record.get("school") == "ucb" and record.get("source") == "ucb_research_programs"
                and record.get("url") == record.get("source_url") == surf.url
                and isinstance(application, dict) and application.get("application_url") == surf.url
                and record.get("deadline") in (None, surf.closes_on.isoformat())):
            return surf
        return None
    if metadata.get("discovered"):
        return None
    if record.get("source") in ("nsf_reu", "uiuc_sro"):
        identifier = record.get("id")
        if not isinstance(identifier, str):
            return None
        entry = _AGGREGATOR_WINDOWS.get((record["source"], identifier))
        return _aggregator_window(record, *entry) if entry else None
    school, key = metadata.get("collector_school"), metadata.get("collector_key")
    # A manual entry has a stable ID instead of collector coordinates. Its
    # two stored source URLs must still match the reviewed page below.
    if record.get("source") == "manual":
        school, key = "manual", record.get("id")
    # Berkeley's dedicated registry encodes its owner in its emitted source.
    # Both the old national row and its campus replacement carry the same key.
    if school is None and record.get("source") in {"ucb_external_research", "ucb_research_programs"}:
        school = "ucb"
    if not isinstance(school, str) or not isinstance(key, str):
        return None
    window = WINDOWS.get((school, key))
    if window is None or record.get("url") != window.url or record.get("source_url") != window.url:
        return None
    if school == "ucb" and key in BERKELEY_2027_IDS and (
        record.get("id") != BERKELEY_2027_IDS[key] or record.get("source") != "ucb_research_programs"
        or not isinstance(record.get("application"), dict) or record["application"].get("application_url") != window.url
        or record.get("school") != "ucb" or record.get("deadline") not in (None, window.closes_on.isoformat())
    ):
        return None
    if (school, key) == ("ucsd", "mcnair") and (
        record.get("id") != "ucsd-c6d547c9321a" or record.get("source") != "ucsd_research_programs"
        or record.get("deadline") not in (None, window.closes_on.isoformat())
    ):
        return None
    if school == "manual" and record.get("deadline") not in (None, window.closes_on.isoformat()):
        return None
    # The legacy Wisconsin host redirects to a multi-year program. A later
    # campus harvest with a different explicit date describes another cycle.
    if window is DSI_WINDOW and (
        record.get("id") != "uchicago-8cd2def060b6" or record.get("source") != "uchicago_external_research"
        or record.get("deadline") not in (None, window.closes_on.isoformat())
        or metadata.get("deadline_note") not in _DSI_2027_NOTES
    ):
        return None
    if window is _SSRP_WINDOW and (
        record.get("id") != "stanford-1a20b2e045cf" or record.get("source") != "stanford_external_research"
        or record.get("deadline") not in (None, window.closes_on.isoformat())
        or "February 1, 2027" not in str(metadata.get("deadline_note") or "")
    ):
        return None
    if window is STARS_WINDOW and (
        record.get("id") != "bu-bbc659c6ac92" or record.get("source") != "bu_research_programs"
        or record.get("deadline") not in (None, window.closes_on.isoformat())
    ):
        return None
    if window is _WISCONSIN_WINDOW and (
        record.get("id") != "wisc-86cba49b83d7" or record.get("source") != "wisc_external_research"
        or record.get("deadline") not in (None, window.closes_on.isoformat())
    ):
        return None
    return window


def reviewed_program_cutoff(record: dict) -> datetime | None:
    """Use an exact closing instant only when the program publishes a time."""
    if record.get("id") in (BERKELEY_2027_IDS["surf"], SURF_DISCOVERY_ID):
        window = reviewed_window(record)
        if window and window.page == _SURF and record.get("deadline") == window.closes_on.isoformat():
            return datetime.combine(window.closes_on, time(12), ZoneInfo("America/Los_Angeles")).astimezone(UTC)
        return None
    if record.get("id") == _QSURE_ID:
        window = reviewed_window(record)
        if window and record.get("deadline") == window.closes_on.isoformat():
            return datetime.combine(window.closes_on, time(8), ZoneInfo("America/New_York"))
        return None
    if record.get("id") not in DSI_IDS:
        return None
    window = reviewed_window(record)
    if window and window.page == DSI_WINDOW.page and record.get("deadline") == window.closes_on.isoformat():
        return _DSI_CLOSES_AT
    return None


def _apply_dsi_host_terms(record: dict) -> None:
    # The campus seed and previously stored rows can still have the old summary.
    # Preserve any accompanying text captured from the live university page.
    old_end = "Prior research experience is not required."
    restrictions = (
        "College applicants must remain enrolled in fall 2027; high school applicants must live and attend "
        "school in the Chicago area. International undergraduates can apply with documented U.S. work authorization."
    )
    for key in ("description", "description_clean", "description_raw"):
        value = record.get(key)
        if not isinstance(value, str):
            continue
        summary, separator, source_text = value.partition("\n\nFrom the program page: ")
        if summary.endswith(old_end):
            record[key] = f"{summary} {restrictions}{separator}{source_text}"
    if record.get("compensation_details") in (
        "$5,600 stipend for 8 weeks (2026), plus free optional housing",
        "$5,600 stipend for 8 weeks (2027), plus free optional housing",
    ):
        record["compensation_details"] = DSI_SUPPORT


def apply_program_window(record: dict) -> None:
    """Make the window's stated close the row's deadline, in place.

    The deadline is then a stated one (`src.evidence.stated_listing_deadline`):
    the row is offered until it passes and closed after. A row with a stated
    close is not rolling, so "No deadline listed" does not return it.
    """
    window = reviewed_window(record)
    if window is not None:
        if window is DSI_WINDOW:
            _apply_dsi_host_terms(record)
        elif window.page == DSI_WINDOW.page and record.get("compensation_details") == "$5,600":
            record["metadata"]["directory_compensation"] = record["compensation_details"]
            record["compensation_details"] = DSI_SUPPORT
        if window.page == DSI_WINDOW.page:
            if record.get("compensation_details") == DSI_SUPPORT and record.get("paid") in ("yes", "stipend"):
                record["paid"] = "yes"
                stamps = record["metadata"].get("inferred_fields")
                if isinstance(stamps, dict) and stamps.get("paid") == "default:configured_program":
                    stamps.pop("paid")
            eligibility = record.get("eligibility")
            if isinstance(eligibility, dict) and window is not DSI_WINDOW:
                # The directory page states no class year; its collector writes all four on every row.
                eligibility["preferred_year"] = list(DSI_CLASS_YEARS)
                stamps = record["metadata"].get("inferred_fields")
                if isinstance(stamps, dict):
                    stamps.pop("eligibility.preferred_year", None)
            if isinstance(eligibility, dict) and eligibility.get("citizenship_required") is not True:
                original = eligibility.get("work_auth_notes")
                if original in (None, "", "No Citizenship Requirements", DSI_WORK_AUTHORIZATION):
                    if original == "No Citizenship Requirements":
                        record["metadata"]["superseded_work_auth_notes"] = {"value": original, "source_url": record["url"]}
                    eligibility.update(work_auth_notes=DSI_WORK_AUTHORIZATION,
                                       citizenship_required=False, international_friendly="yes")
                    # The data loader stamps campus configuration before applying reviewed host terms.
                    # These two fields now come from the host FAQ, including on a previously stored row.
                    stamps = record["metadata"].get("inferred_fields")
                    if isinstance(stamps, dict):
                        for key in ("eligibility.citizenship_required", "eligibility.international_friendly"):
                            if stamps.get(key) in ("default:configured_program", "rule:sro_page_citizenship_keywords"):
                                stamps.pop(key)
        incoming_date = record.get("deadline")
        incoming_estimate = record.get("deadline_is_estimate")
        record["deadline"] = window.closes_on.isoformat()
        record["deadline_is_estimate"] = False
        record["is_rolling"] = False
        if record.get("source") in ("nsf_reu", "uiuc_sro"):
            metadata = record["metadata"]
            if window is SMU_WINDOW:
                metadata["superseded_award_deadline_estimate"] = {
                    "date": _AGGREGATOR_WINDOWS[(record["source"], record["id"])][0], "source_url": window.url,
                }
                application = record.get("application")
                if isinstance(application, dict) and application.get("application_url") == window.url:
                    application["application_url"] = window.page
            if record["source"] == "uiuc_sro":
                # The directory may publish an explicit date that differs from the host's.
                if window.page == STARS_HOST:
                    record["application"]["application_url"] = STARS_HOST
                original_estimate, _ = _AGGREGATOR_WINDOWS[(record["source"], record["id"])]
                if incoming_date == original_estimate and (incoming_estimate is True or incoming_date != record["deadline"]):
                    metadata["superseded_directory_deadline"] = {
                        "date": original_estimate,
                        "anticipated": incoming_estimate is True,
                        "source_url": window.url,
                    }
            metadata.pop("deadline_note", None)
            stamps = metadata.get("inferred_fields")
            if isinstance(stamps, dict):
                stamps.pop("deadline", None)


def read_before_opening(record: dict) -> bool:
    """Whether the row's page was last read before its window's stated opening.

    A status read then ("Apply now" left up from the last cycle) cannot say
    this cycle opened. A row with no readable read time counts as read
    before.
    """
    window = reviewed_window(record)
    opens_at = window.opens_at if window is not None else None
    if opens_at is None:
        return False
    try:
        read_at = datetime.fromisoformat(record["metadata"]["last_verified"])
    except (KeyError, TypeError, ValueError):
        return True
    if read_at.tzinfo is None:
        read_at = read_at.replace(tzinfo=UTC)  # the collectors write naive UTC
    return read_at < opens_at


def public_opening(record: dict) -> dict | None:
    """The stated opening a client shows until it passes, or None.

    ``at`` is when the opening day begins on the campus; a client compares it
    with its own clock, so a served payload never goes stale at the boundary.
    """
    window = reviewed_window(record)
    if window is None or window.opens_at is None:
        return None
    return {
        "on": window.opens_on.isoformat(),
        "at": window.opens_at.isoformat(),
        "text": window.opens_text,
        "quote": window.opens_quote,
        "source_url": window.page,
    }

"""Apply identity-checked corrections to older individual faculty profiles."""
from dataclasses import dataclass
from datetime import UTC, date, datetime

from src.contact_instructions import contact_instruction_pages, same_source_page
from src.evidence import (
    DECEASED_REASON,
    DEPARTMENT_FIELD_METHOD,
    FACULTY_PROFILE_CLOSINGS,
    RETIRED_TITLE_REASON,
    inferred_method,
    is_retired_title,
    stamp_inferred,
)

from .deactivate_stale_faculty import (
    deactivate_deceased_faculty,
    deactivate_retired_title_faculty,
    deactivate_trainee_faculty,
)
from .vanderbilt_profiles import MERGED_DIRECTORY_PROFILES, MERGED_UNITS


@dataclass(frozen=True)
class PageQuote:
    """Words copied from a page one of us read, with the page and the day."""
    text: str
    source_url: str
    read_on: date


@dataclass(frozen=True)
class ProfileReview:
    school: str
    department: str
    name: str
    previous_url: str
    profile_url: str
    roster_url: str
    reviewed_at: datetime
    title: str | None = None
    previous_title: str | None = None
    previous_department_label: str | None = None
    previous_is_directory: bool = False
    previous_name: str | None = None
    outside_unit_ladder: bool = False
    other_verified_names: tuple[str, ...] = ()
    appointment_summary: str | None = None
    independently_verified_profile: bool = False
    secondary_record_id: str | None = None
    staff_directory_reference: bool = False
    staff_title_zh: str | None = None
    # The page's own words for `title`. Without them the title is our entry:
    # the detail page shows it as the page's only when these words hold it.
    title_quote: PageQuote | None = None
    memorial_notice: bool = False

    @property
    def reviewed_on(self) -> date:
        return self.reviewed_at.date()


# The source runner finished reading the six identity-checked destinations at 12:01:59 UTC.
_OUTSIDE_UNIT_LADDER = "outside_unit_ladder"
_NOV_25 = datetime(2026, 11, 25, 12, 2, tzinfo=UTC)
_SBU_CS = "https://www.cs.stonybrook.edu/people/index.html"
_SBU_GEO = "https://www.stonybrook.edu/geosciences/people/faculty.html"
_SBU_GEO_REVIEW = datetime(2026, 11, 25, 17, 19, tzinfo=UTC)
_UCSD_NANO_FACULTY = "https://www.nanoengineering.ucsd.edu/index.php/fac"


def _read_nov_27(url: str, words: str) -> PageQuote:
    # One GET of each page on 2026-11-27; the words are copied from its text.
    return PageQuote(words, url, date(2026, 11, 27))


def _vt_che(name: str, profile_path: str, title: str, *, quoted: bool = False) -> ProfileReview:
    # The roster card links to the person but omits rank outside enrichment runs.
    # Only that exact, unranked row can inherit the title on the reviewed profile.
    profile = f"https://che.vt.edu/People/{profile_path}"
    return ProfileReview(
        "vt", "Department of Chemical Engineering", name, profile, profile, profile,
        datetime(2026, 11, 26, 8, 42, tzinfo=UTC),
        title=title, previous_title="", title_quote=_read_nov_27(profile, title) if quoted else None,
    )


def _umd_math_directory_profile(name: str, profile: str) -> ProfileReview:
    return ProfileReview(
        "umd", "Department of Mathematics", name, "https://www-math.umd.edu/people/faculty.html",
        f"https://www-math.umd.edu/signage-directory-faculty/{profile}.html",
        "https://www-math.umd.edu/signage-directory-faculty.html",
        datetime(2026, 11, 26, 12, 51, tzinfo=UTC), previous_is_directory=True,
    )


def _gatech_arch_emeritus(name: str, slug: str, previous_title: str, title: str) -> ProfileReview:
    profile = f"https://arch.gatech.edu/people/{slug}"
    return ProfileReview(
        "gatech", "School of Architecture", name, profile, profile, "https://arch.gatech.edu/people",
        datetime(2026, 11, 26, 15, 37, tzinfo=UTC), title=title, previous_title=previous_title,
        title_quote=_read_nov_27(profile, title),
    )


_MSU_WALTON = "https://directory.natsci.msu.edu/directory/Profiles/Person/104350"
_MSU_WILSON = "https://directory.natsci.msu.edu/directory/Profiles/Person/103481"
_MSU_MGI_DIRECTORY = "https://directory.natsci.msu.edu/Directory/Directory/Department/26"

def _ucsd_nano(name: str, previous_name: str, jacobs_id: int) -> ProfileReview:
    return ProfileReview(
        "ucsd", "Department of NanoEngineering", name,
        f"http://jacobsschool.ucsd.edu/faculty/faculty_bios/index.sfe?fmp_recid={jacobs_id}",
        f"https://jacobsschool.ucsd.edu/faculty/profile?id={jacobs_id}",
        "https://nanoengineering.ucsd.edu/fac/nanoe-faculty", datetime(2026, 11, 26, 17, 12, tzinfo=UTC),
        title="Professor Emeritus", previous_title="", previous_name=previous_name,
        title_quote=_read_nov_27(_UCSD_NANO_FACULTY, "Professor Emeritus"),
    )


def _ucsd_nano_adjunct(name: str, old_url: str, jacobs_id: int, *, previous_name: str | None = None) -> ProfileReview:
    return ProfileReview(
        "ucsd", "Department of NanoEngineering", name, old_url,
        f"https://jacobsschool.ucsd.edu/faculty/profile?id={jacobs_id}",
        _UCSD_NANO_FACULTY, datetime(2026, 11, 26, 17, 35, tzinfo=UTC),
        title="Adjunct Professor", previous_title="", previous_name=previous_name, outside_unit_ladder=True,
        title_quote=_read_nov_27(_UCSD_NANO_FACULTY, "Adjunct Professor"),
    )


# These are directory observations, not new mailbox or research checks.
# Keep each legacy appointment on the department that issued its ID.
_VANDERBILT_READ = datetime(2026, 12, 22, 5, 18, tzinfo=UTC)


def _vanderbilt_archived(short: str, name: str, old_slug: str, slug: str, heading: str,
                         *, listed_name: str = "") -> ProfileReview:
    unit = MERGED_UNITS[short]
    return ProfileReview(
        "vanderbilt", unit.old_department, name,
        f"https://as.vanderbilt.edu/{unit.previous}/bio/{old_slug}",
        f"https://as.vanderbilt.edu/{unit.current}/bio/{slug}/",
        unit.directory_url, _VANDERBILT_READ, title=heading, previous_title="",
        other_verified_names=(listed_name,) if listed_name else (),
        title_quote=PageQuote(heading, unit.directory_url, _VANDERBILT_READ.date()),
    )


_MIT_LITERATURE_DIRECTORY = "https://lit.mit.edu/our-people/faculty/"


def _mit_literature(name: str, previous: str, current: str) -> ProfileReview:
    return ProfileReview(
        "mit", "Literature Section", name,
        f"https://lit.mit.edu/{previous}/", f"https://lit.mit.edu/people/{current}/",
        _MIT_LITERATURE_DIRECTORY, datetime(2026, 12, 22, 5, 29, tzinfo=UTC),
    )


REVIEWS = {
    "faculty-mit-lit-598c64f9": _mit_literature("Sandy Alexandre", "salexandre", "sandy-alexandre"),
    "faculty-mit-lit-8c8e9d61": _mit_literature("Arthur Bahr", "abahr", "arthur-bahr"),
    "faculty-mit-lit-b4220b5a": _mit_literature("Joshua Bennett", "joshua-bennett", "joshua-bennett"),
    "faculty-mit-lit-ef25430c": _mit_literature("Eugenie Brinkema", "ebrinkema", "eugenie-brinkema"),
    "faculty-mit-lit-8d6dbcbd": _mit_literature("Wiebke Denecke", "denecke", "wiebke-denecke"),
    "faculty-mit-lit-27fda007": _mit_literature("Caitlyn Doyle", "doylec", "caitlyn-doyle"),
    "faculty-mit-lit-bcd304d6": _mit_literature("Eric Driscoll", "eric-driscoll", "eric-driscoll"),
    "faculty-mit-lit-138296cd": _mit_literature("Mary C. Fuller", "mfuller", "mary-c-fuller"),
    "faculty-mit-lit-0cfc8353": _mit_literature("Diana Henderson", "dhenderson", "diana-henderson"),
    "faculty-mit-lit-51b3bb2b": _mit_literature("Noel Jackson", "njackson", "noel-jackson"),
    "faculty-mit-lit-8a45447b": _mit_literature("Benjamin Mangrum", "bmangrum", "benjamin-mangrum"),
    "faculty-mit-lit-96873ac7": _mit_literature("Bruno Perreau", "bruno-perreau", "bruno-perreau"),
    "faculty-mit-lit-2f75890b": _mit_literature("Shankar Raman", "sraman", "shankar-raman"),
    "faculty-mit-lit-1c1e6c2d": _mit_literature("Margery Resnick", "mresnick", "margery-resnick"),
    "faculty-mit-lit-43a90093": _mit_literature("Jessica Ruffin", "jessica-ruffin", "jessica-ruffin"),
    "faculty-mit-lit-7dd299cd": _mit_literature("Stephanie Seed", "sseed", "stephanie-seed"),
    "faculty-mit-lit-2376027a": _mit_literature("Stephen Tapscott", "stapscott", "stephen-tapscott"),
    "faculty-mit-lit-1243ae30": _mit_literature("Joaquín Terrones", "jterrones", "joaquin-terrones"),
    **{
        oid: ProfileReview(
            "vanderbilt", profile.old_department, profile.old_name,
            profile.old_url, profile.url, profile.directory_url, _VANDERBILT_READ,
            other_verified_names=(profile.name,) if profile.name != profile.old_name else (),
        )
        for oid, profile in MERGED_DIRECTORY_PROFILES.items()
    },
    "faculty-vanderbilt-frit-b2e8b891": _vanderbilt_archived(
        "FRIT", "Tracy Barrett", "tracy-barrett", "tracy-barrett", "Emeriti"),
    "faculty-vanderbilt-frit-4388a977": _vanderbilt_archived(
        "FRIT", "Virginia Scott", "virginia-scott-emeriti", "virginia-scott", "Emeriti"),
    "faculty-vanderbilt-frit-ba7fb994": _vanderbilt_archived(
        "FRIT", "Patricia A. Ward", "patricia-ward", "patricia-ward", "Emeriti", listed_name="Patricia Ward"),
    "faculty-vanderbilt-frit-54451e4e": _vanderbilt_archived(
        "FRIT", "Elsa Filosa", "filosa-elsa", "elsa-filosa", "Retired"),
    "faculty-vanderbilt-thtr-048c15c8": _vanderbilt_archived(
        "THTR", "Phillip Franck", "phillipv-franck", "phillip-franck", "Emeritus Faculty"),
    "faculty-vanderbilt-thtr-2c73a060": _vanderbilt_archived(
        "THTR", "Jon W. Hallquist", "jon-hallquist-theatre", "jon-hallquist", "Emeritus Faculty",
        listed_name="Jon Hallquist"),
    "faculty-vanderbilt-thtr-0385137a": _vanderbilt_archived(
        "THTR", "Terryl W. Hallquist", "terryl-hallquist-theatre", "terryl-hallquist", "Emeritus Faculty",
        listed_name="Terryl Hallquist"),
    "faculty-law-be3dcbed": ProfileReview(
        "uiuc", "College of Law", "Thomas S. Ulen",
        "https://law.illinois.edu/faculty-research/faculty-profiles/thomas-s-ulen/",
        "https://law.illinois.edu/faculty-research/faculty-profiles/thomas-s-ulen/",
        "https://law.illinois.edu/remembering-tom-ulen-beloved-longtime-professor/",
        datetime(2026, 12, 22, 2, 22, tzinfo=UTC),
        title="In Memoriam — Research Professor", memorial_notice=True),
    # The LTI biography is still online. The institute's obituary names the
    # same research professor as the school's Dec 3 memorial announcement:
    # https://csd.cs.cmu.edu/calendar/2026-12-03/alex-hauptmann-celebration-of-life
    "faculty-cmu-lti-91ee2cae": ProfileReview(
        "cmu", "Language Technologies Institute", "Alexander Hauptmann",
        "https://lti.cs.cmu.edu/people/faculty/hauptmann-alexander.html",
        "https://lti.cs.cmu.edu/people/faculty/hauptmann-alexander.html",
        "https://lti.cmu.edu/news-and-events/news/2026/2026-11-18-hauptmann-obituary",
        datetime(2026, 12, 20, 17, 7, tzinfo=UTC),
        title="In Memoriam — Research Professor", memorial_notice=True),
    # The department still labels this card "Professor". His March 2026 CV
    # names Mechanical Engineering among his emeritus appointments from 2024.
    "faculty-udel-me-4b7217c7": ProfileReview(
        "udel", "Department of Mechanical Engineering", "John Gillespie Jr.",
        "https://me.udel.edu/faculty/john-w-gillespie-jr/",
        "https://me.udel.edu/faculty/john-w-gillespie-jr/",
        "https://me.udel.edu/wp-content/uploads/2022/07/3-5-2026_Current-JWG-CV.pdf",
        datetime(2026, 11, 26, 21, 35, tzinfo=UTC),
        title="Professor Emeritus", previous_title="Professor",
        appointment_summary="John Gillespie Jr. is a professor emeritus of mechanical engineering at the University of Delaware."),
    # Keep the former school's own named appointment as historical provenance.
    # The ordinary directory pass owns whether this old Georgia Tech ID is active.
    "faculty-gatech-arch-3a9c2373": ProfileReview(
        "gatech", "School of Architecture", "Elisa Dainese", "https://arch.gatech.edu/people/elisa-dainese",
        "https://arch.gatech.edu/feature/news-elisa-dainese-appointed-assistant-professor",
        "https://arch.gatech.edu/people", datetime(2026, 11, 26, 15, 41, tzinfo=UTC),
        previous_title="Assistant Professor"),
    "faculty-gatech-arch-e98bc4d9": _gatech_arch_emeritus(
        "Ellen Dunham-Jones", "ellen-dunham-jones", "Professor; Director, MS in Urban Design Program",
        "Professor Emeritus"),
    "faculty-gatech-arch-196687bf": _gatech_arch_emeritus(
        "W. Jude LeBlanc", "w-jude-leblanc", "Associate Professor", "Associate Professor Emeritus"),
    "faculty-gatech-itm-21b8dd50": ProfileReview(
        "gatech", "Information Technology Management (Scheller College of Business)", "Han Zhang",
        "https://www.scheller.gatech.edu/directory/faculty/zhang/index.html",
        "https://www.scheller.gatech.edu/directory/emeritus/zhang/index.html",
        "https://www.scheller.gatech.edu/directory/index.json", datetime(2026, 11, 26, 15, 26, tzinfo=UTC),
        title="Professor Emeritus", previous_title="Steven A. Denning Professor in Technology & Management",
        title_quote=_read_nov_27("https://www.scheller.gatech.edu/directory/emeritus/zhang/index.html",
                                 "Professor Emeritus")),
    "faculty-msu-mgi-6af109e0": ProfileReview(
        "msu", "Department of Microbiology, Genetics and Immunology", "Debbie Walton",
        _MSU_MGI_DIRECTORY, _MSU_WALTON, _MSU_WALTON, datetime(2026, 11, 26, 20, 42, tzinfo=UTC),
        title="Executive Assistant to the Chair and Communications Manager",
        previous_title="Executive Assistant to the Chair", previous_is_directory=True,
        outside_unit_ladder=True, staff_directory_reference=True, staff_title_zh="系主任行政助理兼传播事务经理",
        appointment_summary="Michigan State lists Debbie Walton as Executive Assistant to the Chair and "
                            "Communications Manager for the Department of Microbiology, Genetics and Immunology.",
    ),
    "faculty-msu-bmb-350c8c60": ProfileReview(
        "msu", "Department of Biochemistry and Molecular Biology", "John E. Wilson",
        "https://directory.natsci.msu.edu/Directory/Directory/Department/6", _MSU_WILSON,
        "https://bmb.natsci.msu.edu/_assets/files/alumni-and-friends/bmbmag04.pdf",
        datetime(2026, 11, 26, 20, 43, tzinfo=UTC), title="Professor Emeritus",
        previous_title="Barnett Rosenberg Chair", previous_is_directory=True,
        appointment_summary="Michigan State lists John E. Wilson as Professor Emeritus in Biochemistry "
                            "and Molecular Biology.",
    ),
    "faculty-msu-mgi-5ca9b09b": ProfileReview(
        "msu", "Department of Microbiology, Genetics and Immunology", "Kathleen A Hoag",
        _MSU_MGI_DIRECTORY, _MSU_MGI_DIRECTORY,
        "https://bld.natsci.msu.edu/news/dr-kathy-hoag-retires-after-25-years-at-the-BLD-Program.aspx",
        datetime(2026, 11, 26, 15, 48, tzinfo=UTC),
        title="Professor Emeritum", previous_title="Professor"),
    "faculty-ucsd-nano-2aa92754": _ucsd_nano_adjunct("Darren Lipomi", "https://www.lipomigroup.org/", 345),
    "faculty-ucsd-nano-04ac1d79": _ucsd_nano_adjunct("Ying Shirley Meng", "http://smeng.ucsd.edu/", 284,
                                                    previous_name="Shirley Meng"),
    "faculty-ucsd-nano-27240933": _ucsd_nano_adjunct("Sheng Xu", "http://xugroup.eng.ucsd.edu/", 387),
    "faculty-ucsd-nano-25a6d469": _ucsd_nano("Sadik Esener", "Esener", 31),
    "faculty-ucsd-nano-dc9e3de3": _ucsd_nano("Michael Heller", "Mike Heller", 1),
    "faculty-pitt-cs-0a7196f1": ProfileReview(
        "pitt", "Department of Computer Science", "Erin Walker",
        "https://www.cs.pitt.edu/people/full-time-faculty/erin-walker",
        "https://www.sci.pitt.edu/people/erin-walker",
        "https://www.sci.pitt.edu/sites/default/files/inline-images/PDFs/SCI_2025_Research_Report-compressed.pdf#page=15",
        datetime(2026, 11, 26, 20, 30, tzinfo=UTC),
        title="Associate Dean for Research, Professor, Department of Computer Science, Intelligent Systems Program, "
              "Research Scientist, Learning Research & Development Center",
        previous_title="Associate Professor; Research Scientist, LRDC; Associate Dean for Research, SCI",
        title_quote=_read_nov_27(
            "https://www.sci.pitt.edu/people/erin-walker",
            "Associate Dean for Research, Professor, Department of Computer Science, Intelligent Systems Program, "
            "Research Scientist, Learning Research & Development Center"),
        appointment_summary="Erin Walker is a Professor in the Department of Computer Science and Associate Dean "
                            "for Research in Pitt’s School of Computing and Information."),
    "faculty-pitt-ling-14fc90c7": ProfileReview(
        "pitt", "Department of Linguistics", "Charles Perfetti",
        "http://www.pitt.edu/~perfetti/charles-perfetti.htm",
        "https://www.psychology.pitt.edu/people/charles-perfetti-phd",
        "https://lrdc.pitt.edu/departments-and-services/communications-news-media/"
        "enduring-legacy-distinguished-university-professor-and-former-lrdc-director-charles-perfetti-retire",
        datetime(2026, 11, 26, 19, 12, tzinfo=UTC),
        title="Retired Distinguished University Professor of Psychology",
        previous_title="Professor of psychology and linguistics", independently_verified_profile=True,
        appointment_summary="Pitt reports that Charles Perfetti retired from the university on January 31, 2026."),
    "faculty-pitt-ling-00bb851a": ProfileReview(
        "pitt", "Department of Linguistics", "Natasha Tokowicz",
        "https://psychology.pitt.edu/people/natasha-tokowicz-phd",
        "https://psychology.pitt.edu/people/natasha-tokowicz-phd",
        "https://www.provost.pitt.edu/people/natasha-tokowicz",
        datetime(2026, 11, 26, 19, 12, tzinfo=UTC),
        title="Professor of Psychology and Linguistics", previous_title="Associate Professor, Department of Psychology",
        independently_verified_profile=True,
        title_quote=_read_nov_27(
            "https://www.provost.pitt.edu/people/natasha-tokowicz",
            "is also a Professor of Psychology and Linguistics and Senior Scientist at the Learning Research "
            "and Development Center"),
        appointment_summary="Natasha Tokowicz is a professor of psychology and linguistics at Pitt."),
    "faculty-pitt-ling-b87b919a": ProfileReview(
        "pitt", "Department of Linguistics", "Lori Levin",
        "https://www.cmu.edu/dietrich/linguistics/faculty/lori-levin.html",
        "https://www.lti.cmu.edu/people/faculty/levin-lori.html",
        "https://www.lti.cmu.edu/people/faculty/levin-lori.html",
        datetime(2026, 11, 26, 19, 8, tzinfo=UTC),
        title="Affiliated faculty in Linguistics (Pitt) · Research Professor (Carnegie Mellon)",
        previous_title="Associate Professor, Carnegie Mellon",
        independently_verified_profile=True, appointment_summary="Pitt lists Lori Levin as affiliated faculty in Linguistics. "
                            "Levin is a research professor in Carnegie Mellon's Language Technologies Institute."),
    "faculty-pitt-ling-84c5021c": ProfileReview(
        "pitt", "Department of Linguistics", "Mandy Simons",
        "https://www.cmu.edu/dietrich/linguistics/faculty/mandy-simons.html",
        "https://www.cmu.edu/dietrich/philosophy/people/faculty/simons.html",
        "https://www.cmu.edu/dietrich/philosophy/people/faculty/simons.html",
        datetime(2026, 11, 26, 19, 8, tzinfo=UTC),
        title="Adjunct in Linguistics (Pitt) · Professor of Philosophy (Carnegie Mellon)",
        previous_title="Professor of philosophy, Carnegie Mellon",
        independently_verified_profile=True, appointment_summary="Mandy Simons is a professor of philosophy at Carnegie Mellon "
                            "with an adjunct appointment in Linguistics at Pitt."),
    "faculty-pitt-ling-e0bda033": ProfileReview(
        "pitt", "Department of Linguistics", "Kate Stanton",
        "https://www.philosophy.pitt.edu/person/kate-stanton",
        "https://philosophy.pitt.edu/people/kstanton", "https://philosophy.pitt.edu/people/kstanton",
        datetime(2026, 11, 26, 19, 8, tzinfo=UTC),
        title="Associate Professor of Philosophy · Secondary appointment in Linguistics",
        previous_title="Assistant Professor, Philosophy &",
        independently_verified_profile=True, appointment_summary="Kate Stanton is an associate professor of philosophy at Pitt "
                            "with a secondary appointment in Linguistics."),
    "faculty-pitt-ling-0dbe04f3": ProfileReview(
        "pitt", "Department of Linguistics", "Amanda Godley",
        "https://www.education.pitt.edu/people/profile.aspx?f=amandagodley%20",
        "https://www.education.pitt.edu/faculty/directory/amanda-godley/",
        "https://www.education.pitt.edu/wp-content/uploads/2023/06/Amanda-Godley-CV.pdf",
        datetime(2026, 11, 26, 19, 40, tzinfo=UTC),
        title="Professor of Teaching, Learning and Leading · Secondary appointment in Linguistics",
        previous_title="Associate Professor, English Education and", independently_verified_profile=True,
        appointment_summary="Pitt lists Amanda Godley as a professor in the School of Education "
                            "with a secondary appointment in Linguistics."),
    "faculty-pitt-ling-84276229": ProfileReview(
        "pitt", "Department of Linguistics", "Richard Donato",
        "https://www.education.pitt.edu/people/profile.aspx?f=RichardDonato%20",
        "https://www.iise.pitt.edu/people/richard-donato", "https://www.app.education.pitt.edu/people/faculty",
        datetime(2026, 11, 26, 19, 40, tzinfo=UTC), title="Emeritus Faculty, School of Education",
        previous_title="Professor of foreign language education,", independently_verified_profile=True,
        appointment_summary="Pitt's School of Education identifies Richard Donato as emeritus faculty."),
    "faculty-pitt-phil-2930bf5f": ProfileReview(
        "pitt", "Department of Philosophy", "Kate Stanton", "https://www.philosophy.pitt.edu/people",
        "https://www.philosophy.pitt.edu/people/kstanton", "https://www.philosophy.pitt.edu/people/kstanton",
        datetime(2026, 11, 26, 19, 24, tzinfo=UTC),
        title="Associate Professor of Philosophy and Admissions Director (Spring 2027) · Secondary appointment in Linguistics",
        previous_title="Associate Professor of Philosophy and Admissions Director (Spring 2027)",
        previous_is_directory=True, independently_verified_profile=True, secondary_record_id="faculty-pitt-ling-e0bda033"),
    "faculty-duke-nurs-36cb4f9e": ProfileReview(
        "duke", "School of Nursing", "Lisa S. Lewis", "https://scholars.duke.edu/person/lisa.lewis",
        "https://dukeahead.duke.edu/profile/lisa-lewis",
        "https://nursing.duke.edu/sites/default/files/documents/Duke%20Nursing%20Magazine%20Fall-Winter%202026.pdf#page=21",
        datetime(2026, 11, 26, 19, 8, tzinfo=UTC),
        title="Retired Associate Clinical Professor", previous_title="Associate Professor",
        independently_verified_profile=True, appointment_summary="Duke's School of Nursing lists Lisa S. Lewis among its retiring faculty in 2026."),
    "faculty-vt-che-be391032": _vt_che("Donald Baird",
        "faculty/Baird.html", "Professor Emeritus", quoted=True),
    "faculty-vt-che-762a80d6": _vt_che("David Cox",
        "faculty/Cox.html", "Professor Emeritus"),
    "faculty-vt-che-8d99f667": _vt_che("Ted Oyama",
        "faculty/Oyama.html", "Professor Emeritus"),
    "faculty-vt-che-23e0354e": _vt_che("Gary Whiting",
        "faculty/Whiting.html", "Joseph H. Collie Professor Emeritus", quoted=True),
    "faculty-vt-che-2b84e643": _vt_che("Qiang Gao",
        "postdoctoral-researchers/qiang-gao.html", "Postdoctoral researchers"),
    "faculty-vt-che-b0225752": _vt_che("Fangxi Wang",
        "postdoctoral-researchers/fangxi-wang.html", "Postdoctoral researcher"),
    "faculty-vt-che-e1d3b3cb": ProfileReview(
        "vt", "Department of Chemical Engineering", "Julia Ross",
        "https://che.vt.edu/People/faculty/Ross.html",
        "https://www.provost.vt.edu/who_we_are/julie-ross-bio.html",
        "https://che.vt.edu/People/faculty.html",
        datetime(2026, 11, 26, 16, 15, 3, tzinfo=UTC)),
    "faculty-utexas-neuro-ed6d4734": ProfileReview(
        "utexas", "Department of Neuroscience", "Harold Zakon",
        "https://neuroscience.utexas.edu/directory/harold-zakon",
        "https://research.utexas.edu/profiles/harold-zakon",
        "https://catalog.utexas.edu/graduate/gsc-committees/",
        datetime(2026, 11, 25, 21, 35, 18, tzinfo=UTC), previous_department_label="Neuroscience"),
    "faculty-sbu-geo-07129e92": ProfileReview(
        "sbu", "Department of Geosciences", "Gilbert Hanson",
        "https://www.stonybrook.edu/commcms/geosciences/people/_faculty/hanson.php",
        "https://www.stonybrook.edu/geosciences/about/long-island-geologists/gilbert-hanson.html",
        _SBU_GEO, _SBU_GEO_REVIEW, "In Memoriam — Distinguished Professor Emeritus"),
    "faculty-sbu-geo-d49b7576": ProfileReview(
        "sbu", "Department of Geosciences", "Scott McLennan",
        "https://www.stonybrook.edu/commcms/geosciences/people/_faculty/mclennan.php",
        "https://www.stonybrook.edu/geosciences/people/faculty_profiles/scott-mclennan.html",
        _SBU_GEO, _SBU_GEO_REVIEW, "Distinguished Professor Emeritus"),
    "faculty-osu-fabe-1abc04a0": ProfileReview(
        "osu", "Department of Food, Agricultural and Biological Engineering", "S. Dee Jepsen",
        "https://fabe.osu.edu/our-people/s-dee-jepsen", "https://agsafety.osu.edu/people/dee-jepsen-phd",
        "https://agsafety.osu.edu/people", _NOV_25),
    "faculty-sbu-cs-7c922688": ProfileReview(
        "sbu", "Department of Computer Science", "Paola Cascante-Bonilla",
        "https://www.cs.stonybrook.edu/people/faculty/paolacascante-bonilla",
        "https://researchconnect.stonybrook.edu/en/persons/paola-cascante-bonilla/",
        _SBU_CS, _NOV_25),
    "faculty-sbu-cs-890dcd54": ProfileReview(
        "sbu", "Department of Computer Science", "Ting Wang", "https://www.cs.stonybrook.edu/people/faculty/tingwang",
        "https://alps-lab.github.io/", _SBU_CS, _NOV_25),
    "faculty-tamu-ece-d96cfd82": ProfileReview(
        "tamu", "Department of Electrical and Computer Engineering", "Serap Savari",
        "https://engineering.tamu.edu/electrical/profiles/ssavari.html",
        "https://catalog.tamu.edu/graduate/colleges-schools-interdisciplinary/engineering/electrical-computer/"
        "#faculty:~:text=Savari%2C%20Serap%20A%2C%20Associate%20Professor",
        "https://catalog.tamu.edu/graduate/colleges-schools-interdisciplinary/engineering/electrical-computer/#faculty",
        datetime(2026, 11, 26, 17, 42, tzinfo=UTC)),
    "faculty-tamu-inta-c32e8252": ProfileReview(
        "tamu", "Department of International Affairs", "John Schuessler", "https://bush.tamu.edu/faculty/jschuessler",
        "https://bush.tamu.edu/directory/john-schuessler/",
        "https://bush.tamu.edu/directory/john-schuessler/", _NOV_25),
    "faculty-ucf-cs-edfc1c62": ProfileReview(
        "ucf", "Department of Computer Science", "Ali Al Kinoon",
        "http://www.cs.ucf.edu/person/alialkinoon/", "https://www.cecs.ucf.edu/faculty/alialkinoon/",
        "https://www.cecs.ucf.edu/faculty/alialkinoon/", datetime(2026, 11, 26, 18, 23, tzinfo=UTC),
        other_verified_names=("Ali Alkinoon",)),
    "faculty-umd-math-0f940cb3": _umd_math_directory_profile("Uri Bader", "2138-bader-uri"),
    "faculty-umd-math-36800e3a": _umd_math_directory_profile("Henri Berestycki", "2050-berestycki-henri"),
    "faculty-umd-math-dcee82bf": _umd_math_directory_profile("Giovanni Forni", "1261-gforni"),
    "faculty-umd-math-90a4b94e": _umd_math_directory_profile("David H. Hamilton", "1285-dhh"),
    "faculty-umd-math-9eb3e2a4": _umd_math_directory_profile("Or Hershkovits", "2175-hershkovits-or"),
    "faculty-umd-math-93280e3c": _umd_math_directory_profile("Bogdan Zavyalov", "2172-zavyalov"),
    "faculty-umd-math-0300a4bb": ProfileReview(
        "umd", "Department of Mathematics", "James A. Yorke", "http://yorke.umd.edu/",
        "https://ipst.umd.edu/people/james-a-yorke", "https://www-math.umd.edu/people/faculty.html",
        datetime(2026, 11, 26, 12, 46, tzinfo=UTC)),
    "faculty-umd-math-1516d149": ProfileReview(
        "umd", "Department of Mathematics", "Shiferaw Berhanu", "https://www-math.umd.edu/people/faculty/item/1694-sberhanu.html",
        "https://www-math.umd.edu/signage-directory-faculty/2025-sberhanu.html",
        "https://www-math.umd.edu/people/faculty.html", _NOV_25),
    # The individual directory lists Faculty Type "Emeriti"; the department
    # spells out "Professor Emerita in History". Keep her research appointment.
    "faculty-ucsc-hist-d64a8110": ProfileReview(
        "ucsc", "Department of History", "Gail B Hershatter",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=gbhers",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=gbhers",
        "https://directory.ucsc.edu/cd_detail?guid=G001719517",
        datetime(2026, 11, 25, 17, 40, tzinfo=UTC),
        title="Research Professor and Distinguished Professor of History Emerita",
        previous_title="Research Professor and Distinguished Professor of History Emer."),
    "faculty-ucsc-envs-c7e85a3f": ProfileReview(
        "ucsc", "Department of Environmental Studies", "Gregory S Gilbert",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=ggilbert",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=ggilbert",
        "https://envs.ucsc.edu/people/faculty/",
        datetime(2026, 11, 25, 19, 8, tzinfo=UTC),
        title="Distinguished Professor Emeritus; Director of UCSC Forest Ecology Research Plot",
        previous_title="Distinguished Professor"),
    "faculty-ucsc-lit-f8043691": ProfileReview(
        "ucsc", "Department of Literature", "Jody Greene",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=jgreene",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=jgreene",
        "https://campusdirectory.ucsc.edu/cd_detail?uid=jgreene",
        datetime(2026, 11, 25, 18, 2, tzinfo=UTC),
        title="Professor Emeritx of Literature; Founding Director, Teaching and Learning Center",
        previous_title="Professor of Literature"),
    "faculty-umd-phys-5e8e0edd": ProfileReview(
        "umd", "Department of Physics", "Elizabeth Beise", "https://umdphysics.umd.edu/people/faculty/current/item/43-beise.html",
        "https://umdphysics.umd.edu/directory/faculty/emeritus/beise.html",
        "https://umdphysics.umd.edu/people/faculty/emeritus.html", _NOV_25, "Professor Emerita",
        title_quote=_read_nov_27("https://umdphysics.umd.edu/directory/faculty/emeritus/beise.html",
                                 "Professor Emerita")),
}


def _old_page_restored(row: dict, review: ProfileReview) -> bool:
    """A later successful read of this person's exact old URL can restore the link."""
    # A department roster may continue to verify contact details for a person.
    # Its successful read cannot make it their individual profile.
    if review.previous_is_directory:
        return False
    pages = contact_instruction_pages(row)
    # Older shards may have padding only on the stored address while the fetch
    # recorded the clean URL. Recheck the existing identity-bound receipt on
    # that address; never rewrite the historical fetch observation.
    if not pages and row["url"] != row["url"].strip(" \t\r\n\f"):
        clean_row = dict(row, url=row["url"].strip(" \t\r\n\f"))
        if row.get("source_url") == row["url"]:
            clean_row["source_url"] = clean_row["url"]
        pages = contact_instruction_pages(clean_row)
    for page in pages:
        receipt = page.get("receipt") or {}
        if (receipt.get("status") in {"captured", "empty"}
                and same_source_page(page["requested_source_url"].strip(" \t\r\n\f"), review.previous_url)
                and same_source_page(receipt["source_url"].strip(" \t\r\n\f"), review.previous_url)
                and datetime.fromisoformat(receipt["attempted_at"]) > review.reviewed_at):
            return True
    return False


def _matches_review(row: dict, review: ProfileReview, *, also_urls: tuple[str, ...] = ()) -> bool:
    same_person = (
        row.get("school") == review.school
        and row.get("source") == f"{review.school}_faculty" and row.get("source_type") == "faculty_research"
        and (row.get("pi_name") in (review.name, *review.other_verified_names)
             or (review.previous_name is not None and row.get("pi_name") == review.previous_name))
    )
    if review.memorial_notice:
        # The id the review is filed under and the name are the person. A
        # roster that lists them again at another address, or under a renamed
        # unit, would otherwise bring the row back active with the card's
        # address, and every later pass would stop matching it too.
        return same_person and isinstance(row.get("url"), str)
    return (
        same_person and row.get("department") == review.department
        and isinstance(row.get("url"), str) and row["url"].strip(" \t\r\n\f") in (review.previous_url, review.profile_url, *also_urls)
    )


def reviewed_memorial(row: dict) -> bool:
    """The PI pass runs before retirement, while an old profile can still be active."""
    review = REVIEWS.get(row.get("id"))
    return bool(review and review.memorial_notice and date.today() >= review.reviewed_on and _matches_review(row, review))


def _remove_memorial_contact(row: dict) -> None:
    from src.collectors.ucb_common import clear_contact_evidence

    # The address might genuinely be the professor's. Do not invent a
    # negative identity review when withdrawing it from circulation.
    clear_contact_evidence(row, tombstone=row["metadata"].get("identity_bound") is False)
    row["contact_email"] = None
    if isinstance(row.get("application"), dict):
        row["application"].update(contact_method="unknown", application_url=None)
    invitation = " " + FACULTY_PROFILE_CLOSINGS["unknown"]
    for fields, key in ((row, "description_clean"), (row, "description_raw"),
                        (row.get("eligibility") or {}, "eligibility_text_raw")):
        text = fields.get(key)
        if isinstance(text, str) and text.startswith("Faculty research profile for "):
            fields[key] = text.removesuffix(invitation)


def _restore_reviewed_name(row: dict, review: ProfileReview) -> None:
    if not (review.previous_name or review.outside_unit_ladder):
        return
    previous_name = review.previous_name or review.name
    if row.get("pi_name") != previous_name:
        return
    row["pi_name"] = review.name
    if row.get("title", "").startswith(previous_name + " — "):
        row["title"] = review.name + row["title"][len(previous_name):]
    # Replace only this collector's unranked boilerplate. Other material,
    # including reviewed research text and evidence, stays in its own field.
    old_text = (f"Faculty research profile for {previous_name} in the {review.department} at {row.get('organization')}. "
                "Contact this faculty member to ask whether undergraduate research opportunities are currently available.")
    new_text = f"{review.name} is listed as {review.title} in the {review.department} at {row.get('organization')}."
    for fields, key in ((row, "description_clean"), (row, "description_raw"),
                        (row.get("eligibility") or {}, "eligibility_text_raw")):
        if fields.get(key) == old_text:
            fields[key] = new_text


def reviewed_department_staff_role(row: dict) -> dict[str, str] | None:
    """Publish a staff role only while the same saved person and reviewed source still agree."""
    review = REVIEWS.get(row.get("id"))
    if not review or not review.staff_directory_reference or not review.staff_title_zh or not review.title:
        return None
    metadata = row.get("metadata") or {}
    receipt = metadata.get("faculty_profile_review") or {}
    if (row.get("source_type") == "campus_department" and row.get("source") == f"{review.school}_faculty"
            and row.get("school") == review.school and row.get("department") == review.department
            and row.get("pi_name") == review.name and row.get("url") == review.profile_url
            and (row.get("source_url") or row.get("url")) == review.profile_url
            and metadata.get("is_active") is False and metadata.get("reference_only") is True
            and metadata.get("deactivation_reason") == _OUTSIDE_UNIT_LADDER and metadata.get("faculty_title") == review.title
            and isinstance(receipt, dict) and receipt.get("source_url") == review.roster_url
            and receipt.get("reviewed_on") == review.reviewed_on.isoformat()):
        return {"en": review.title, "zh": review.staff_title_zh}
    return None


def reviewed_primary_appointment(group: list[dict]) -> dict | None:
    """Prefer a confirmed primary appointment when two current roles share one person's profile."""
    if len(group) != 2:
        return None
    first, second = group
    for primary, secondary in ((first, second), (second, first)):
        review = REVIEWS.get(primary.get("id"))
        if not review or not review.secondary_record_id or secondary.get("id") != review.secondary_record_id:
            continue
        appointments = ((primary, review), (secondary, REVIEWS[review.secondary_record_id]))
        # The two rosters use www/non-www spellings for the same verified person.
        profiles = tuple(appointment.profile_url for _, appointment in appointments)
        if all(_matches_review(row, appointment, also_urls=profiles) and (row.get("metadata") or {}).get("faculty_title")
               in (appointment.previous_title, appointment.title) for row, appointment in appointments):
            return primary
    return None


def carry_forward_reviewed_appointment(previous: dict, incoming: dict) -> None:
    """Preserve reviewed memorials and unranked re-reads of a verified appointment."""
    review = REVIEWS.get(incoming.get("id"))
    if (not review or previous.get("id") != incoming.get("id")
            or not _matches_review(previous, review) or not _matches_review(incoming, review)):
        return
    old = previous.get("metadata") or {}
    if review.memorial_notice and old.get("is_active") is False and old.get("deactivation_reason") == DECEASED_REASON:
        if apply_reviewed_faculty_profile(incoming) and old.get("deactivated_at"):
            incoming["metadata"]["deactivated_at"] = old["deactivated_at"]
        return
    if review.previous_title != "":
        return
    new = incoming.get("metadata") or {}
    old_title = old.get("faculty_title")
    if not old_title or new.get("faculty_title") not in (None, "", old_title) or new.get("is_active") is False:
        return
    if old.get("is_active") is False:
        prior_review = old.get("faculty_profile_review") or {}
        if (old_title != review.title or prior_review.get("source_url") != review.roster_url
                or prior_review.get("reviewed_on") != review.reviewed_on.isoformat()
                or old.get("deactivation_reason") not in ("retired_title", "trainee_title", _OUTSIDE_UNIT_LADDER)):
            return
        _restore_reviewed_name(incoming, review)
        new.update(is_active=False, deactivated_at=old.get("deactivated_at"),
                   deactivation_reason=old["deactivation_reason"], faculty_profile_review=prior_review.copy())
    elif (old.get("last_seen_at") or "")[:10] < review.reviewed_on.isoformat():
        return
    new["faculty_title"] = old_title


# On 2026-12-21 the two Classics names were section headings. UCI lists
# the first rejected address under Maureen Albia on the roster and the
# second under Undergraduate Programs at /about/offices-staff/. Neither
# address identifies the dean. A later, different address needs its own review.
_CLASSICS = "https://classics.case.edu/people/"
_ILLINOIS_LAW = "https://law.illinois.edu/faculty-research/faculty-profiles/"
_DIRECTORY_CONTACTS = {
    # Each profile lists the campus address under Assistant, below the
    # professor's own Contact block. Checked 2026-12-22.
    "faculty-law-ecd2f6d6": ("uiuc", "John Bradley", _ILLINOIS_LAW + "john-bradley/", "brw@illinois.edu"),
    "faculty-law-73dff257": ("uiuc", "Eugene L. Miller", _ILLINOIS_LAW + "eugene-l-miller/", "ssosa@illinois.edu"),
    "faculty-law-8f0454b9": ("uiuc", "Timothy K. Sendek", _ILLINOIS_LAW + "timothy-k-sendek/", "ched16@illinois.edu"),
    "faculty-casewestern-clsc-3c4b57e5": ("casewestern", "Cooperating Faculty", _CLASSICS, None),
    "faculty-casewestern-clsc-f0229346": ("casewestern", "Adjunct Faculty", _CLASSICS, None),
    "faculty-uci-pubhlth-651c620a": (
        "uci", "Jan D. Hirsch", "https://publichealth.uci.edu/about/our-faculty/", "malbia@hs.uci.edu"),
    "faculty-uci-pubhlth-b4ab017b": (
        "uci", "Jan D. Hirsch, BS Pharm", "https://publichealth.uci.edu/faculty/jan-d-hirsch-bs-pharm-phd/",
        "phuao@uci.edu"),
}


def _reject_directory_contact(row: dict, selected, today: date | None) -> bool:
    from src.collectors.ucb_common import clear_contact_claim

    school, name, url, rejected = _DIRECTORY_CONTACTS[row["id"]]
    meta = row.get("metadata")
    if (not isinstance(meta, dict) or row.get("source_type") != "faculty_research"
            or row.get("school") != school or row.get("source") != school + "_faculty"
            or row.get("pi_name") != name or row.get("url") != url or row.get("source_url") != url
            or (selected is not None and not selected(school))
            or (today or date.today()) < date(2026, 12, 22 if school == "uiuc" else 21)):
        return False
    if rejected:
        if (row.get("contact_email") or "").strip().lower() != rejected:
            return False
    else:
        # Keep old saved IDs resolvable. Neither heading is a person, and
        # one cannot be the surviving profile of the other's duplicate.
        if (meta.get("is_active") is False and meta.get("deactivation_reason") == "profile_identity_mismatch"
                and not row.get("contact_email") and meta.get("identity_bound") is False):
            return False
        meta.update(is_active=False, deactivation_reason="profile_identity_mismatch")
        meta["deactivated_at"] = meta.get("deactivated_at") or "2026-12-21"
        meta.pop("duplicate_of", None)
    clear_contact_claim(row)
    return True


# The school's directory still lists the person; a page of their own says
# they left.
DEPARTED_REASON = "reviewed_departure"
DEPARTURES = {
    # The Siebel School directory lists him as Professor. His biography says
    # he was a professor at Illinois from 2001 until 2018 and became one at
    # the University of Oulu in 2018; https://www.oulu.fi/en/researchers/steven-lavalle
    # lists him as Professor, Computer Science and Engineering.
    "faculty-cs-bbc2c2c8": ("uiuc", "Steven M. LaValle", PageQuote(
        "I was a professor there from 2001 until 2018", "https://lavalle.pl/bio.html", date(2026, 12, 29))),
    # Chemistry lists him as emeritus and Bioengineering as Professor, which
    # keeps the row live. His page at the University of Texas at Austin names
    # the Illinois chair he held until then.
    "faculty-chemistry-6076d2c3": ("uiuc", "Yi Lu", PageQuote(
        "In August of 2021, Lu joined The University of Texas at Austin",
        "https://chemistry.utexas.edu/directory/yi-lu", date(2026, 12, 29))),
}


# A named chair beside "Emeritus" reads as a current role: the UIUC collector
# cannot tell a chair someone holds from one kept as an honour. Each of these
# pages heads the profile with the emeritus title below, and none says the
# person takes students. Bognar's biography still calls the chair current; the
# page's own badge and title say emeritus, and they were followed. A different
# title on the card needs its own review.
_DEC_30 = date(2026, 12, 30)
EMERITUS_CHAIRS = {
    "faculty-chbe-61b22662": ("uiuc", "Richard C Alkire", PageQuote(
        "Charles and Dorothy Prizer Chair Emeritus Professor",
        "https://chbe.illinois.edu/people/profile/r-alkire", _DEC_30)),
    "faculty-chbe-65f0ba46": ("uiuc", "Charles F Zukoski", PageQuote(
        "Elio Eliakim Tarika Chair, Emeritus Professor",
        "https://chbe.illinois.edu/people/profile/czukoski", _DEC_30)),
    "faculty-economics-87548e05": ("uiuc", "Firouz Gahvari", PageQuote(
        "Leiby S. Hall Endowed Chair and Professor Emeritus",
        "https://economics.illinois.edu/profile/fgahvari", _DEC_30)),
    "faculty-media-d68c97bf": ("uiuc", "Leon Dash", PageQuote(
        "Swanlund Chair Professor Emeritus", "https://www.media.illinois.edu/dash-leon/", _DEC_30)),
    "faculty-architecture-32e334b0": ("uiuc", "Botond Bognar", PageQuote(
        "Professor Emeritus Edgar A. Tafel Endowed Chair in Architecture",
        "https://arch.illinois.edu/people/profiles/botond-bognar/", _DEC_30)),
}


# The Law School's page for a person above, whose card still gives the titles
# held before. Consolidation points one row at the other; with both withdrawn
# neither is a live record's duplicate.
_CHAIR_CARDS = {
    "faculty-law-a3cb8403": (
        "Swanlund Chair Professor of Journalism; Professor, Center for Advanced Study; Professor, "
        "African American Studies; Research Program Professor, Center of African Studies; Professor, "
        "Institute of Government and Public Affairs; Professor, College of Law (by courtesy)"),
}
EMERITUS_CHAIRS["faculty-law-a3cb8403"] = EMERITUS_CHAIRS["faculty-media-d68c97bf"]


def _retire_emeritus_chair(row: dict, selected, today: date | None) -> bool:
    """``_retire_departed`` for an emeritus chair, while the card's title is
    still the reviewed one. A card may put the person's name before it."""
    meta = row.get("metadata")
    if not isinstance(meta, dict):
        return False
    title = " ".join(str(meta.get("faculty_title") or "").split())
    school, name, quote = EMERITUS_CHAIRS[row["id"]]
    if title.removeprefix(name).strip() != _CHAIR_CARDS.get(row["id"], quote.text):
        return False
    if (meta.get("is_active") is False and meta.get("duplicate_of") in EMERITUS_CHAIRS
            and (selected is None or selected(school)) and (today or date.today()) >= quote.read_on):
        del meta["duplicate_of"]
        meta.update(deactivated_at=quote.read_on.isoformat(), deactivation_reason=RETIRED_TITLE_REASON)
        return True
    return _retire_reviewed(row, EMERITUS_CHAIRS[row["id"]], RETIRED_TITLE_REASON, selected, today)


def _retire_departed(row: dict, selected, today: date | None) -> bool:
    """Retire the row again each time its roster's card puts it back.

    The id and the name are the person: the collector builds the same id from
    the same card, and the row a UIUC merge leaves carries no ``school`` yet.
    The address stays on the row, as on an emeritus one.
    """
    return _retire_reviewed(row, DEPARTURES[row["id"]], DEPARTED_REASON, selected, today)


def _retire_reviewed(row: dict, review: tuple[str, str, PageQuote], reason: str, selected, today: date | None) -> bool:
    school, name, quote = review
    meta = row.get("metadata")
    if (not isinstance(meta, dict) or meta.get("is_active") is False
            or row.get("source_type") != "faculty_research" or row.get("source") != school + "_faculty"
            or row.get("pi_name") != name or (selected is not None and not selected(school))
            or (today or date.today()) < quote.read_on):
        return False
    meta.update(is_active=False, deactivated_at=quote.read_on.isoformat(), deactivation_reason=reason)
    return True


def _withdraw_legacy_literature_scan(row: dict, selected, today: date | None) -> bool:
    """The old biography still exists, but no longer lists a contact.

    The December directory does not list the lecturer. Neither observation
    proves departure. Withdraw only the unbound page scan on that old page.
    """
    from src.collectors.ucb_common import clear_contact_claim

    meta = row.get("metadata")
    if (not isinstance(meta, dict) or row.get("source_type") != "faculty_research"
            or row.get("school") != "mit" or row.get("source") != "mit_faculty"
            or row.get("department") != "Literature Section" or row.get("pi_name") != "Janet Sylvester"
            or row.get("url") != "https://lit.mit.edu/jsylvester/" or row.get("source_url") != row["url"]
            or meta.get("manually_reviewed") or meta.get("email_source") != "page_scan"
            or meta.get("identity_bound") is True or meta.get("contact_verified_at") or not row.get("contact_email")
            or (selected is not None and not selected("mit")) or (today or date.today()) < date(2026, 12, 22)):
        return False
    clear_contact_claim(row)
    application = row.get("application")
    if isinstance(application, dict) and application.get("contact_method") == "email":
        application["contact_method"] = "website"
    return True


def apply_reviewed_faculty_profile(row: dict, selected=None, *, today: date | None = None,
                                 classify_title: bool = True) -> bool:
    """Correct a known URL or appointment while a reset record still claims it."""
    if row.get("id") == "faculty-mit-lit-c9804bdd":
        return _withdraw_legacy_literature_scan(row, selected, today)
    if row.get("id") in _DIRECTORY_CONTACTS:
        return _reject_directory_contact(row, selected, today)
    if row.get("id") in DEPARTURES:
        return _retire_departed(row, selected, today)
    if row.get("id") in EMERITUS_CHAIRS:
        return _retire_emeritus_chair(row, selected, today)
    review = REVIEWS.get(row.get("id"))
    if (not review or (today or date.today()) < review.reviewed_on or not _matches_review(row, review)
            or (selected and not selected(review.school))):
        return False
    metadata = row.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("is_active") is False:
        return False
    matches_title = review.previous_title is None or (metadata.get("faculty_title") or "") == review.previous_title
    if not matches_title and not review.independently_verified_profile:
        return False
    # An old laboratory website can still belong to the person without
    # verifying their current appointment in this university's ladder roster.
    original_url = row["url"]
    clean_url = original_url.strip(" \t\r\n\f")
    destination = clean_url
    if (clean_url == review.previous_url and clean_url != review.profile_url
            and (review.outside_unit_ladder or not _old_page_restored(row, review))):
        destination = review.profile_url
    update_url = original_url != destination
    update_title = matches_title and review.title
    # Even a successful fetch of a restored URL establishes the address only.
    # An old directory title cannot overturn the appointment on the reviewed
    # emeritus roster and profile. A different appointment URL is outside this review.
    # The replacement profile identifies this as its department. Drop the old
    # label when replacing its source, preserving independently read research.
    label = review.previous_department_label
    if update_url and label and metadata.get("research_areas_raw") == label:
        if row.get("keywords") == [label] and not inferred_method(row, "keywords"):
            stamp_inferred(metadata, "keywords", DEPARTMENT_FIELD_METHOD)
        metadata["research_areas_raw"] = ""
        metadata.pop("research_areas_verified_at", None)
    if not update_url and not update_title:
        return False
    if update_url:
        # The current department is known only for the roster's primary
        # members. Keep an archived appointment under its original unit.
        moved = MERGED_DIRECTORY_PROFILES.get(row["id"])
        if moved and destination == moved.url:
            row["department"] = moved.department
        row["url"] = destination
        if row.get("source_url") in (original_url, review.previous_url):
            row["source_url"] = destination
        application = row.get("application")
        if isinstance(application, dict) and application.get("application_url") in (original_url, review.previous_url):
            application["application_url"] = destination
    metadata["faculty_profile_review"] = {
        "previous_url": review.previous_url, "source_url": review.roster_url,
        "reviewed_on": review.reviewed_on.isoformat(),
    }
    _restore_reviewed_name(row, review)
    if update_title:
        previous_title = metadata.get("faculty_title")
        metadata["faculty_profile_review"]["previous_title"] = previous_title
        if previous_title and is_retired_title(review.title) and row.get("organization"):
            # Older generated invitations optionally include a research-areas sentence.
            intro = (f"Research opportunity with {previous_title} {review.name} in the {review.department} "
                     f"at {row['organization']}.")
            invitation = " Contact the professor directly to inquire about undergraduate research positions in their lab."
            corrected = f"{row['organization']} lists {review.name} as {review.title} in {review.department}."
            for target, field in ((row, "description_clean"), (row, "description_raw"),
                                  (row.get("eligibility") or {}, "eligibility_text_raw")):
                text = target.get(field)
                if isinstance(text, str) and text.startswith(intro) and text.endswith(invitation):
                    research = text[len(intro):-len(invitation)]
                    if not research or research.startswith(" Research areas: "):
                        target[field] = corrected + research
        if review.appointment_summary and row.get("organization"):
            original = (f"Faculty research profile for {review.previous_title} {review.name} "
                        f"in the {review.department} at {row['organization']}. "
                        "Contact this faculty member to ask whether undergraduate research opportunities "
                        "are currently available.")
            for target, field in ((row, "description_clean"), (row, "description_raw"),
                                  (row.get("eligibility") or {}, "eligibility_text_raw")):
                if target.get(field) == original:
                    target[field] = review.appointment_summary
        metadata["faculty_title"] = review.title
        if review.memorial_notice:
            _remove_memorial_contact(row)
        if review.outside_unit_ladder:
            # This is the policy of the reviewed unit, not a reason to archive
            # this person's other appointments or adjuncts across the corpus.
            metadata.update(is_active=False, deactivated_at=review.reviewed_on.isoformat(),
                            deactivation_reason=_OUTSIDE_UNIT_LADDER)
            if review.staff_directory_reference:
                # Keep this official staff biography on its saved ID. A faculty
                # source type would generate a research profile on the public page.
                row.update(source_type="campus_department", source_url=review.profile_url, contact_email=None)
                metadata["reference_only"] = True
                application = row.get("application")
                if isinstance(application, dict):
                    application.update(contact_method="website", application_url=None)
        elif classify_title:
            deactivate_deceased_faculty([row], today=review.reviewed_on)
            deactivate_retired_title_faculty([row], today=review.reviewed_on)
            deactivate_trainee_faculty([row], today=review.reviewed_on)
    return True


def apply_reviewed_faculty_profiles(rows: list[dict], selected=None, *, today: date | None = None,
                                  classify_title: bool = True) -> int:
    return sum(apply_reviewed_faculty_profile(row, selected, today=today, classify_title=classify_title)
               for row in rows)

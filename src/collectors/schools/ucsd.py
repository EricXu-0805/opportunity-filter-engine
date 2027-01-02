"""UC San Diego campus opportunity-graph config (first stop of the UC-system rollout).

Curated seed records of UCSD's undergraduate-research landscape: the
Undergraduate Research Hub (URH) + its named academic-year programs (TRELS,
Faculty Mentor Program, RSRI, STARTneuro) and the paid SRP summer umbrella
(UC Scholars, URS, McNair, CAMP, …), the school-run department research pages,
career services, and research institutes with undergraduate involvement. URLs
verified against ugresearch.ucsd.edu (Jul 2026); the Qualcomm Institute is left
out for now (its site 403s non-browser clients, unverifiable).

Emit buckets → (source, school, audience), kept in lockstep with
school_audience.SOURCE_DEFAULTS:
    campus → ucsd_research_programs (ucsd / campus)
    open   → ucsd_external_research (national / open)
    lab    → ucsd_labs              (ucsd / unknown)
"""

from __future__ import annotations

from ..campus_graph import (
    ANNOUNCEMENT,
    CAREER,
    DEPARTMENT,
    LAB,
    PROGRAM,
    RECURSIVE,
    STATIC,
    program,
)

SCHOOL: dict = {
    "school_slug": "ucsd",
    "organization": "University of California, San Diego",
    "location": "La Jolla, CA",
    "emit": {
        "campus": ("ucsd_research_programs", "ucsd", "campus"),
        "open": ("ucsd_external_research", None, "open"),
        "lab": ("ucsd_labs", "ucsd", "unknown"),
    },
    "sources": [
        # ---- Announcements / URH hub --------------------------------------
        {
            "source_name": "ucsd_urh_hub",
            "source_type": ANNOUNCEMENT,
            "emit": "campus",
            "seeds": [
                "https://ugresearch.ucsd.edu/",
                "https://ugresearch.ucsd.edu/programs/index.html",
            ],
            "crawl": RECURSIVE,
            "crawl_depth": 2,
            "programs": [
                program(
                    "urh_hub",
                    "Undergraduate Research Hub (URH) — UC San Diego",
                    "https://ugresearch.ucsd.edu/",
                    "UC San Diego's Undergraduate Research Hub is the front door to "
                    "research programs in every major: academic-year programs (TRELS, "
                    "the Faculty Mentor Program, RSRI, STARTneuro), the paid Summer "
                    "Research Program umbrella, research conferences (SRC, URC), and "
                    "conference travel funding. Start here to find a program by class "
                    "year and field.",
                    lab_or_program="Undergraduate Research Hub",
                    preferred_year=["freshman", "sophomore", "junior", "senior"],
                    international_friendly="yes",
                    keywords=["undergraduate research", "mentorship"],
                ),
                program(
                    "urh_research_directory",
                    "Undergraduate Research Directory (URH, UC San Diego)",
                    "https://ugresearch.ucsd.edu/students/research-directory.html",
                    "The URH's campus-wide directory of undergraduate research "
                    "opportunities across UC San Diego departments, institutes, and "
                    "labs — the starting point for finding term-time and summer "
                    "openings beyond the named URH programs.",
                    lab_or_program="Undergraduate Research Hub",
                    preferred_year=["freshman", "sophomore", "junior", "senior"],
                    international_friendly="yes",
                    keywords=["undergraduate research", "research directory"],
                ),
            ],
        },
        # ---- Signature programs -------------------------------------------
        {
            "source_name": "ucsd_urh_programs",
            "source_type": PROGRAM,
            "emit": "campus",
            "seeds": [
                "https://ugresearch.ucsd.edu/programs/urh-academic-year/index.html",
                "https://ugresearch.ucsd.edu/programs/urh-summer/index.html",
                "https://ucsd-research.academicworks.com/opportunities/2368",
                "https://ugresearch.ucsd.edu/programs/all-urh-programs/tyler-center/index.html",
                "https://drc.ucsd.edu/fellowship/index.html",
                "https://oasis.ucsd.edu/programs/USI-folder/tus-scholarships.html",
                "https://aip.ucsd.edu/",
            ],
            "crawl": STATIC,
            "programs": [
                program(
                    "trels",
                    "TRELS — Triton Research and Experiential Learning Scholars (UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/trels/index.html",
                    "TRELS awards $1,000 for a quarter-long (winter or spring) "
                    "faculty-mentored project — research, guided artistic or creative "
                    "work, or public service — open to UC San Diego undergraduates in "
                    "any major.",
                    lab_or_program="TRELS",
                    opportunity_type="research",
                    paid="stipend",
                    compensation="$1,000 quarterly award",
                    preferred_year=["freshman", "sophomore", "junior", "senior"],
                    international_friendly="yes",
                    deadline_note="Awarded for the winter or spring quarter; apply the quarter before.",
                    keywords=["undergraduate research", "creative project", "funding"],
                ),
                program(
                    "fmp",
                    "Faculty Mentor Program (FMP) — Academic-Year Research (UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/fmp/index.html",
                    "The Faculty Mentor Program places students with at least "
                    "sophomore standing (45+ units) as research assistants to a UC San "
                    "Diego faculty member: 10+ hours/week during the academic year, 4 "
                    "units of independent-study credit per quarter, and a presentation "
                    "at the year-end Online Undergraduate Research Symposium.",
                    lab_or_program="Faculty Mentor Program",
                    opportunity_type="research",
                    preferred_year=["sophomore", "junior", "senior"],
                    international_friendly="yes",
                    deadline_note="Academic-year program; applications open in fall.",
                    keywords=["research assistant", "faculty mentor", "course credit"],
                ),
                program(
                    "srp_summer",
                    "UC San Diego Summer Research Programs — Program Directory",
                    "https://ugresearch.ucsd.edu/programs/urh-summer/index.html",
                    "UC San Diego's Undergraduate Research Hub lists the summer programs it coordinates, "
                    "including UC Scholars, McNair, CAMP, EMPOWER and the Undergraduate Research Scholarships. "
                    "Each has its own coordinator, eligibility and application. Select the individual program "
                    "for its requirements, timing and award details.",
                    lab_or_program="Summer Research Program directory",
                    opportunity_type="summer_program",
                    reference_only=True,
                    is_rolling=False,
                    preferred_year=[],
                    keywords=["summer research", "program directory"],
                ),
                program(
                    "uc_scholars",
                    "UC Scholars Program — 8-Week Summer Research (UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/uc-scholars/index.html",
                    "An 8-week, full-time summer research experience supported by UC "
                    "San Diego's Office of Student Affairs and the URH — open to "
                    "students of any major, building research skills and graduate-"
                    "school readiness with learning and networking opportunities.",
                    lab_or_program="UC Scholars",
                    opportunity_type="summer_program",
                    paid="stipend",
                    compensation="Summer stipend",
                    preferred_year=["freshman", "sophomore", "junior"],
                    international_friendly="yes",
                    keywords=["summer research", "any major", "graduate school prep"],
                ),
                program(
                    "urs",
                    "Undergraduate Research Scholarships (URS, UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/urs/index.html",
                    "Donor-funded scholarships across multiple research areas: "
                    "undergraduates use the funds for a summer research project "
                    "completed under the guidance of a UC San Diego faculty mentor.",
                    lab_or_program="Undergraduate Research Scholarships",
                    opportunity_type="summer_program",
                    paid="stipend",
                    compensation="Donor-funded research scholarship",
                    preferred_year=["freshman", "sophomore", "junior", "senior"],
                    international_friendly="yes",
                    keywords=["scholarship", "summer research", "funding"],
                ),
                program(
                    "rsri",
                    "Regents Scholar Research Initiative (RSRI, UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/rsri/index.html",
                    "RSRI provides research experiences for incoming Regents Scholars "
                    "to jump-start their UC San Diego career, with flexible, "
                    "customizable faculty-lab mentorship.",
                    lab_or_program="Regents Scholar Research Initiative",
                    opportunity_type="research",
                    preferred_year=["freshman"],
                    keywords=["regents scholars", "early research", "mentorship"],
                ),
                program(
                    "startneuro",
                    "STARTneuro — Transfer Students into Neuroscience Research (UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/start-neuro/index.html",
                    "STARTneuro trains, mentors, and funds incoming transfer students "
                    "entering neuroscience research: starting the summer before "
                    "matriculation and continuing for two years of academic-year and "
                    "summer research.",
                    lab_or_program="STARTneuro",
                    opportunity_type="research",
                    paid="stipend",
                    compensation="Funded research training",
                    eligibility_majors=["Neuroscience", "Neurobiology", "Cognitive Science"],
                    preferred_year=["junior"],
                    keywords=["neuroscience", "transfer students", "funded research"],
                ),
                program(
                    "mcnair",
                    "McNair Scholars Program — UC San Diego Undergraduate Research (2026–27)",
                    "https://ucsd-research.academicworks.com/opportunities/2368",
                    "UC San Diego undergraduates in any major can take part in mentored research "
                    "during winter, spring and summer. Applicants need 90 units by the end of fall, "
                    "U.S. citizenship or permanent residence, and federal TRIO eligibility. The "
                    "application lists a 2.8 cumulative GPA; a 3.0 is needed by summer. One "
                    "recommendation is required. Prior research is optional.",
                    lab_or_program="McNair Scholars Program",
                    opportunity_type="research",
                    paid="stipend",
                    compensation="$2,800 for eight weeks of summer research plus housing assistance",
                    preferred_year=["junior", "senior"],
                    international_friendly="no",
                    deadline_note="2026–27: the program overview describes the November 11 priority deadline. "
                                  "The application portal lists November 20, 2026; it separately gives "
                                  "October 29, 2026 at 11:59 p.m. for the recommendation.",
                    keywords=["mcnair", "doctoral preparation", "TRIO", "mentored research"],
                ),
                program(
                    "tyler_center",
                    "Tyler Center Fellowship for Global Studies (UCSD)",
                    "https://ugresearch.ucsd.edu/programs/all-urh-programs/tyler-center/index.html",
                    "A summer fellowship for independent, faculty-mentored research or creative "
                    "projects in international and global contexts, which can be carried out "
                    "abroad. Applicants must be full-time undergraduates, at least 18, with "
                    "demonstrable financial need; every field of study is eligible.",
                    lab_or_program="Tyler Center Fellowship",
                    opportunity_type="summer_program",
                    paid="stipend",
                    compensation="$5,000 summer stipend",
                    preferred_year=[],
                    international_friendly="yes",
                    deadline_note="2026 applications were open January 16 to February 12, 2026; 2027 dates are not posted yet.",
                    keywords=["global studies", "research abroad", "summer research", "faculty mentor"],
                ),
                program(
                    "ahmadian_fellowship",
                    "Maryam Ahmadian Memorial Summer Fellowship (UCSD)",
                    "https://drc.ucsd.edu/fellowship/index.html",
                    "Ten weeks of summer research on diabetes, obesity and metabolism in a UC San "
                    "Diego or Salk Institute lab of the Diabetes Research Center. Open to UC San "
                    "Diego undergraduates in good academic standing; prior lab experience and a "
                    "transcript are not required.",
                    department="UC San Diego Diabetes Research Center",
                    lab_or_program="Ahmadian Fellowship",
                    opportunity_type="summer_program",
                    paid="stipend",
                    compensation="Stipend for the ten weeks",
                    preferred_year=[],
                    international_friendly="yes",
                    deadline_note="Summer 2026 applications were due March 9, 2026; dates for the next cycle are not posted yet.",
                    keywords=["diabetes", "obesity", "metabolism", "summer research", "laboratory research"],
                ),
                program(
                    "underground_scholars",
                    "Triton Underground Scholars Research Program (UCSD)",
                    "https://oasis.ucsd.edu/programs/USI-folder/tus-scholarships.html",
                    "A fellowship for formerly incarcerated and system-impacted students to "
                    "research a question where higher education meets the criminal justice system, "
                    "with a faculty mentor and a report and presentation by the end of the "
                    "quarter. Applicants must be in junior standing with a GPA of at least 2.5.",
                    department="OASIS",
                    lab_or_program="Triton Underground Scholars",
                    opportunity_type="research",
                    preferred_year=["junior"],
                    keywords=["education", "criminal justice", "social justice", "faculty mentor"],
                ),
                program(
                    "academic_internships",
                    "Academic Internship Program (UCSD)",
                    "https://aip.ucsd.edu/",
                    "Students earn academic credit for an internship by enrolling in one of three "
                    "internship courses (AIP 97, 197 or 197P) and working with a faculty advisor. "
                    "The courses are open to undergraduates of all majors.",
                    department="Teaching + Learning Commons",
                    lab_or_program="Academic Internship Program",
                    opportunity_type="internship",
                    preferred_year=[],
                    deadline_note="Enrollment in an internship course is by request, with deadlines given by the program.",
                    keywords=["internship", "course credit", "career exploration"],
                ),
            ],
        },
        # ---- Department research programs ---------------------------------
        {
            "source_name": "ucsd_department_research",
            "source_type": DEPARTMENT,
            "emit": "campus",
            "seeds": [
                "https://biology.ucsd.edu/education/undergrad/research/index.html",
            ],
            "crawl": RECURSIVE,
            "crawl_depth": 1,
            "programs": [
                program(
                    "bio_undergrad_research",
                    "School of Biological Sciences — Undergraduate Research (UCSD)",
                    "https://biology.ucsd.edu/education/undergrad/research/index.html",
                    "The School of Biological Sciences' guide to getting started in "
                    "research: finding a faculty lab, research for course credit "
                    "(BISP 195/196/197/199), and presenting results — the school-level "
                    "entry point to bench research across UCSD biology labs.",
                    organization="School of Biological Sciences, UC San Diego",
                    department="Biological Sciences",
                    eligibility_majors=["Biology", "General Biology", "Molecular and Cell Biology",
                                        "Neurobiology", "Human Biology", "Microbiology"],
                    preferred_year=["freshman", "sophomore", "junior", "senior"],
                    international_friendly="yes",
                    keywords=["biology", "lab research", "course credit"],
                ),
            ],
        },
        # ---- Career / internship hub --------------------------------------
        {
            "source_name": "ucsd_career",
            "source_type": CAREER,
            "emit": "campus",
            "seeds": ["https://career.ucsd.edu/"],
            "crawl": STATIC,
            "programs": [
                program(
                    "career_center",
                    "UC San Diego Career Center — Internships & Research",
                    "https://career.ucsd.edu/",
                    "The UC San Diego Career Center connects undergraduates to "
                    "internships, research experiences, and jobs through Handshake, "
                    "advising, and employer events. Open to all class years and "
                    "majors.",
                    organization="UC San Diego Career Center",
                    lab_or_program="Career Center",
                    opportunity_type="internship",
                    preferred_year=["freshman", "sophomore", "junior", "senior"],
                    international_friendly="yes",
                    keywords=["internship", "career", "handshake"],
                ),
            ],
        },
        # ---- Research institutes / labs (cold-email targets) --------------
        {
            "source_name": "ucsd_institutes",
            "source_type": LAB,
            "emit": "lab",
            "seeds": [
                "https://www.sdsc.edu/education_and_training/",
            ],
            "crawl": RECURSIVE,
            "crawl_depth": 1,
            "programs": [
                program(
                    "sdsc",
                    "San Diego Supercomputer Center — Education, Training & Internships",
                    "https://www.sdsc.edu/education_and_training/",
                    "SDSC offers hands-on training in computational thinking, "
                    "high-performance computing, and big-data exploration, plus "
                    "internship opportunities open to undergraduate (as well as "
                    "graduate and high-school) students working with SDSC experts.",
                    department="San Diego Supercomputer Center",
                    lab_or_program="SDSC",
                    eligibility_majors=["Computer Science", "Data Science", "Computer Engineering",
                                        "Mathematics", "Cognitive Science"],
                    preferred_year=["sophomore", "junior", "senior"],
                    keywords=["supercomputing", "data science", "internship", "HPC"],
                ),
            ],
        },
    ],
}

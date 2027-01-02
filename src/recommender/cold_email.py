import re

from backend.lib.opportunity_detail import stated_pi_name
from src.evidence import (
    faculty_contact_claims_unverified,
    inferred_method,
    is_directory_discipline,
    is_professor_rank,
    is_research_clause_fragment,
    keywords_are_source_topics,
    record_kind,
)
from src.lab_context import lab_context_for, validate_public_lab_context
from src.matcher.ranker import _BROAD_FIELDS
from src.publication_trust import verified_recent_works

# Tokenizer for skill matching: a letter followed by letters/digits/+/#/. so
# "c++", "c#", "node.js" stay whole. Used to match a skill as a WHOLE token in a
# posting, not a raw substring — substring matching let single-letter skills
# ("R", "C") and short ones ("AI") match inside unrelated words ("Research").
_SKILL_TOKEN_RE = re.compile(r"[a-z][a-z0-9+#.]*")

# A stored coursework entry of the shape WORD + calendar-year is a venue or a
# date ("CVPR 2026", "NeurIPS 2025", "May 2027"), not a catalog number — the
# résumé parser's ACRONYM+NUMBER heuristic can't tell them apart, and citing
# one as "relevant coursework" is a false claim in the student's own voice.
# Genuine catalog numbers in the 1950–2049 band ("CS 2050") are sacrificed:
# losing one course from a sentence is cheap, a fabricated claim is not.
_DATELIKE_COURSE_RE = re.compile(r"^\S{2,12}\.?\s+(19[5-9]\d|20[0-4]\d)$")


def filter_course_entries(courses: list) -> list[str]:
    """Coursework entries safe to cite as courses — venue/date shapes dropped."""
    return [
        c for c in (str(x).strip() for x in courses or [])
        if c and not _DATELIKE_COURSE_RE.match(c)
    ]


from src.student_evidence import claimable_skill_levels, course_entries, course_sentences, nameable_skills


def _extract_skill_names(raw_skills: list) -> list[str]:
    """The names this email may use: a skill ``src.student_evidence`` holds back is never named."""
    result = []
    for s in nameable_skills(raw_skills):
        if isinstance(s, dict):
            result.append(s.get("name", ""))
        elif isinstance(s, str):
            result.append(s)
        else:
            result.append(getattr(s, "name", str(s)))
    return [n for n in result if n]


def _extract_skill_levels(raw_skills: list) -> dict[str, str]:
    """Levels as they may be CLAIMED, which is not always as they are stored.

    Delegates to ``src.student_evidence`` so this and the tailor prompt cannot
    reach opposite conclusions from the same skill — they did, which is how an
    unconfirmed import became "I have hands-on experience with X" here while
    the tailor prompt was separately told to emphasise it.
    """
    return claimable_skill_levels(raw_skills)


_EMAIL_GENERIC_KW = frozenset({
    "undergraduate", "research", "summer", "program", "internship",
    "opportunity", "assistant", "student", "uiuc", "illinois",
    "computer science", "artificial intelligence", "machine learning", "ai", "ml",
    "engineering", "science", "technology", "science & technology",
    "natural sciences", "social sciences & behavior", "department",
    # Current directory imports also use these bare taxonomy buckets as the
    # only keyword for some faculty rows.  They identify a school/discipline,
    # not the person's research, so they cannot authorize paid personalized
    # prose such as "your research on law".  Keep exact matching: short but
    # meaningful source terms such as HPC, CFD, AMO, HEP, CMT, tax, and Tap
    # remain valid evidence.
    "law", "art", "lit", "inc",
})


# Lab-type taxonomy. Cold-email tone, structure, and the skills a student
# should foreground all shift by lab type — wet labs care about bench
# technique + hours, dry labs care about a working GitHub link, humanities
# labs care about writing samples and IRB familiarity. Three buckets are
# what AcadeLink's contact-tips pages converge on, which matches what
# UIUC undergrads actually face. Default is "dry" because our user base
# skews STEM/Grainger, and a dry-lab template degrades the most gracefully
# when applied to an ambiguous CS-adjacent posting.
LabType = str  # "wet" | "dry" | "humanities"; None = no lab-type claim (business/economics)

_WET_LAB_KEYWORDS = frozenset({
    # disciplines
    "biology", "biological", "bio", "chemistry", "chemical", "biochem",
    "biochemistry", "microbiology", "molecular biology", "cell biology",
    "genetics", "neuroscience", "physiology", "pharmacology", "pharmacy",
    "biomedical", "biotechnology", "immunology", "virology", "ecology",
    "evolutionary biology", "medicine", "medical", "clinical", "nutrition",
    "food science", "plant biology", "animal science", "veterinary",
    # techniques
    "pcr", "rt-pcr", "western blot", "elisa", "cell culture", "microscopy",
    "fluorescence", "flow cytometry", "crispr", "sequencing", "rna-seq",
    "wet lab", "wet bench", "assay", "bench work", "protein purification",
    "gel electrophoresis", "pipetting", "sterile technique",
    # bench work that read wet only through "medical"/"medicine" beside it
    "drug delivery", "biomaterial", "nanomedicine", "regenerative medicine",
    # benches named for what they study. No entry named these fields, so 327
    # entomology, plant pathology and bacteriology records were Dry Lab (317,
    # nearly all by the no-signal default), Humanities or no claim (corpus of
    # 2026-10-02). The agent alone ("virus", "viral", "bacteria", "antibody",
    # "monoclonal", "insect") was measured and left out: it also names what
    # epidemiologists, clinicians, roboticists and marketers of "virality"
    # study, and moved them to Wet Lab.
    "entomology", "plant pathology", "bacteriology", "bacterial pathogenesis",
    "plant virus", "lentiviral",
})

_DRY_LAB_KEYWORDS = frozenset({
    # disciplines
    "computer science", "computing", "data science", "software",
    "machine learning", "deep learning", "artificial intelligence",
    "computer vision", "natural language processing", "nlp", "robotics",
    # "computer engineering" carries the ampersand department form
    # ("Electrical & Computer Engineering"), which contains neither
    # "electrical engineering" nor "ece" as a substring — without it the
    # highest-weight dry signal is mute and one application-domain word
    # ("medical technologies") can flip a chip lab to wet.
    "electrical engineering", "computer engineering", "ece",
    "mechanical engineering",
    "civil engineering", "aerospace", "materials science", "physics",
    "applied math", "statistics", "operations research", "bioinformatics",
    "computational biology", "computational neuroscience",
    "human-computer interaction", "hci",
    "medical imaging", "computational imaging", "image processing", "image analysis",
    "image reconstruction", "signal processing", "inverse problems", "compressed sensing",
    "image segmentation",
    # techniques / tools
    "python", "pytorch", "tensorflow", "jax", "scikit-learn", "pandas",
    "numpy", "kubernetes", "docker", "aws", "gcp", "azure",
    "javascript", "typescript", "react", "node", "rust", "golang",
    "c++", "cuda", "github", "git", "linux", "command-line", "shell",
    "algorithm", "data structure", "simulation", "modeling", "finite element",
})

# Where research is applied, not how it is done: "medical imaging" and "deep
# learning for clinical decision-making" name computational groups as often as
# bench ones. Two imaging professors in Bioengineering were told to lead with
# PCR and cell culture on the strength of these words (faculty-bioe-4156cbf9,
# faculty-bioe-b4e047a5, walked 2026-09-30). A department name keeps them, as
# whole words, as the prior it always was ("College of Medicine"); anywhere else
# they are not bench evidence, inside a longer word either ("telemedicine",
# "medicalization"). Bench work named after the field it serves is read before
# the field is set aside: setting "medicine" aside inside "Drug Delivery and
# Nanomedicine" and "Tissue Engineering and Regenerative Medicine" moved
# faculty-cornell-mae-89be0901 and faculty-uf-mse-637c113b to Dry Lab.
# "biomedical" stays: discounting it too moved 89 more records, and among them
# "biomedical research" summer programs and an mRNA-vaccine pharmaceutics group
# lost their only wet signal.
_APPLICATION_DOMAIN_WORDS = ("medicine", "medical", "clinical")
_FIELD_NAMED_BENCH_WORK = ("regenerative medicine", "nanomedicine")

# Departments this classifier has no category for. A business school is not
# a wet lab, not a dry lab and not the humanities, yet every one of its
# faculty was being handed one of those three — 4,784 "humanities", 6,572
# "dry", 49 "wet" across the 11,405 records whose department names business
# or economics (measured 2026-09-02). A strategy professor got the humanities
# panel (Zotero, IRB training); a corporate-finance professor got the dry-lab
# panel (link your GitHub, PyTorch). The honest answer is no claim: no badge,
# no lab-type advice, neutral tone. Scored on the DEPARTMENT only — "economic
# history" in a History professor's keywords is history, and "financial
# mathematics" under Mathematics is mathematics.
_BUSINESS_KEYWORDS = frozenset({
    "business", "finance", "financial", "accounting", "accountancy",
    "marketing", "economics", "economic", "econometrics", "entrepreneurship",
    "mba", "commerce", "school of management", "department of management",
    "management science", "strategic management", "operations management",
    "organizational behavior", "real estate", "banking", "actuarial",
    "supply chain", "insurance",
})

_HUMANITIES_KEYWORDS = frozenset({
    # disciplines
    "psychology", "behavioral", "cognitive science", "sociology",
    "anthropology", "economics", "political science", "public policy",
    "history", "english", "literature", "linguistics", "philosophy",
    "religion", "communication", "media", "journalism", "education",
    "social work", "labor", "industrial relations", "law", "legal",
    "art history", "music", "theater", "performing arts", "design",
    "urban planning", "geography", "gender studies", "ethnic studies",
    # methods
    "qualitative", "ethnography", "ethnographic", "interview",
    "focus group", "survey design", "archival", "content analysis",
    "discourse analysis", "literature review", "irb", "human subjects",
    "nvivo", "atlas.ti", "spss", "stata", "qualtrics",
    "transcription", "coding qualitative", "case study",
})


_SHORT_ENTRY_PATTERNS: dict[str, re.Pattern[str]] = {}

# Entries read by a pattern of their own. "bio" keeps prefix rights
# ("biophysics") but must not fire mid-word; "modeling" must not fire inside
# "remodeling", which is chromatin, bone or cardiac tissue biology.
_OWN_PATTERN_ENTRIES = {"bio": r"(?<!\w)bio", "modeling": r"(?<!re)modeling"}

# In a department that names one of these and no humanities field, the words
# below are engineering design, teaching and wireless communication, and
# "labor" was found in "laboratory". They made some 850 such professors
# humanities and gave them its advice (qualitative coding, surveys, archives),
# measured 2027-01-02. Any other humanities word there may be meant: a physics
# department lists a scholar of fiction, a computing school an ethnographer.
_STEM_DEPARTMENT = re.compile(
    r"\b(?:engineering|aeronautics|computer science|computing|physics|astronomy|mathematics|mathematical|statistics|"
    r"chemistry|materials)\b"
)
_ENGINEERING_SENSE = frozenset({"design", "education", "communication", "media", "labor"})
_EDUCATION_TOPIC = re.compile(
    r"educat|teach|pedagog|curricul|instruction|classroom|student learning|learning (?:scien|theor)", re.I)
# A posting names no department as often as not. There a "laboratory", a
# "collaborative research" award or a "multimedia" team is no humanities signal.
_INSIDE_A_LONGER_WORD = re.compile(r"(?<=\w)(?:labor|media)|(?:labor|media)(?=\w)")


def _entry_pattern(kw: str) -> re.Pattern[str]:
    if kw not in _SHORT_ENTRY_PATTERNS:
        _SHORT_ENTRY_PATTERNS[kw] = re.compile(
            _OWN_PATTERN_ENTRIES.get(kw) or r"(?<!\w)" + re.escape(kw) + r"(?!\w)"
        )
    return _SHORT_ENTRY_PATTERNS[kw]


def _detect_lab_type(opportunity: dict) -> LabType | None:
    """Classify an opportunity as wet / dry / humanities lab, or None.

    Signal weighting:
      department > title > keywords > description excerpt > required skills.

    Returns "dry" as the default for two reasons:
      1. Our user base skews STEM/Grainger so dry is the modal case.
      2. The dry-lab template's emphasis (skills + projects + GitHub
         link) degrades most gracefully for ambiguous postings — the
         worst case is a humanities student sees a slightly tech-forward
         draft, which is still recoverable. The reverse (a CS student
         getting a "highlight your IRB training" template) would feel
         badly off-target.
    """
    def _score(text: str, vocab: frozenset[str], ignore: tuple[str, ...] = (),
               whole_words: tuple[str, ...] = ()) -> int:
        if not text:
            return 0
        lower = text.lower()
        hits = 0
        if ignore:
            # Bench work named after a field set aside below is still bench work.
            hits += sum(work in lower for work in _FIELD_NAMED_BENCH_WORK)
        for word in ignore:
            lower = lower.replace(word, "\x00")
        # Longest entry first, blanking each match: nested entries must not
        # stack on one span — "mathematical biology" is ONE wet signal, not
        # two ("biology" + "bio"), and "microbiology" is one, not three.
        # The stacking systematically inflated wet scores (that vocabulary
        # is nesting-heavy) and routed theory groups to bench-technique
        # guidance (faculty-ece-817eb026, observed live 2026-08-07).
        for kw in sorted(vocab, key=lambda k: (-len(k), k)):
            if len(kw) <= 4 or kw in whole_words or kw in _OWN_PATTERN_ENTRIES:
                # Short entries only count as standalone words: bare
                # substrings turn person/school names into phantom signals —
                # "law" and "aws" both live inside "Lawson", "irb" inside
                # "Anirban", and every University of Delaware record carried
                # a humanities point. "bio" alone keeps prefix rights
                # ("biophysics", "bioengineering" are real wet signals not in
                # the vocabulary as words) but must not fire mid-word
                # ("autobiographical"). A field word in a department name is
                # read the same way: a telemedicine program is no medical school.
                pattern = _entry_pattern(kw)
                if pattern.search(lower):
                    hits += 1
                    lower = pattern.sub("\x00", lower)
            elif kw in lower:
                hits += 1
                lower = lower.replace(kw, "\x00")
        return hits

    # Compose signal corpora with descending weight.
    department = (opportunity.get("department") or "").lower()
    title = (opportunity.get("title") or "").lower()
    lab = (opportunity.get("lab_or_program") or "").lower()
    keywords_text = " ".join(opportunity.get("keywords", []) or []).lower()
    is_faculty = faculty_contact_claims_unverified(opportunity)
    desc = (
        _source_backed_faculty_research_text(opportunity)
        if is_faculty
        else (
            opportunity.get("description_clean")
            or opportunity.get("description_raw")
            or ""
        )
    ).lower()[:1500]
    required_text = "" if is_faculty else " ".join(
        opportunity.get("eligibility", {}).get("skills_required", []) or []
    ).lower()

    # Weighted scores. Department signal is worth 3x a description hit
    # because UIUC department names are the cleanest classifier we have
    # (e.g. "Molecular and Cellular Biology" is unambiguously wet).
    wet = (
        3 * _score(department, _WET_LAB_KEYWORDS, whole_words=_APPLICATION_DOMAIN_WORDS)
        + 2 * _score(title, _WET_LAB_KEYWORDS, _APPLICATION_DOMAIN_WORDS)
        + 2 * _score(lab, _WET_LAB_KEYWORDS, _APPLICATION_DOMAIN_WORDS)
        + 1 * _score(keywords_text, _WET_LAB_KEYWORDS, _APPLICATION_DOMAIN_WORDS)
        + 1 * _score(desc, _WET_LAB_KEYWORDS, _APPLICATION_DOMAIN_WORDS)
    )
    dry = (
        3 * _score(department, _DRY_LAB_KEYWORDS)
        + 2 * _score(title, _DRY_LAB_KEYWORDS)
        + 2 * _score(lab, _DRY_LAB_KEYWORDS)
        + 1 * _score(keywords_text, _DRY_LAB_KEYWORDS)
        + 1 * _score(desc, _DRY_LAB_KEYWORDS)
        + 2 * _score(required_text, _DRY_LAB_KEYWORDS)
    )
    def own(text: str) -> str:
        return text if is_faculty else _INSIDE_A_LONGER_WORD.sub("\x00", text)

    hum = (
        3 * _score(own(department), _HUMANITIES_KEYWORDS)
        + 2 * _score(own(title), _HUMANITIES_KEYWORDS)
        + 2 * _score(own(lab), _HUMANITIES_KEYWORDS)
        + 1 * _score(own(keywords_text), _HUMANITIES_KEYWORDS)
        + 1 * _score(own(desc), _HUMANITIES_KEYWORDS)
    )

    # A business or economics department gets no lab type at all (see
    # _BUSINESS_KEYWORDS). Wet still wins: a bench in an agricultural
    # economics department is still a bench.
    if wet == 0 and _score(department, _BUSINESS_KEYWORDS):
        return None

    # All-zero (no signal) -> default to dry. A record whose only signal was
    # the field its work serves ("Medical Ethics", "clinical trial
    # transparency") gets no claim instead: the dry default would tell a
    # theologian or a nurse to link a GitHub project. So does a faculty row
    # that names no department (a directory that lists a person another
    # department holds): nothing on it says what kind of work it is.
    if wet == 0 and dry == 0 and hum == 0:
        applied = any(word in text for word in _APPLICATION_DOMAIN_WORDS
                      for text in (title, lab, keywords_text, desc))
        return None if applied or (is_faculty and not department) else "dry"

    # Pick the leader. Ties resolve in order: wet > humanities > dry,
    # which prevents a wet-lab posting with one "machine learning"
    # buzzword from being misrouted to the dry-lab tone.
    if hum > wet and hum >= dry and _STEM_DEPARTMENT.search(department) and not _score(department, _HUMANITIES_KEYWORDS):
        topics = opportunity.get("keywords", []) or []
        teaching = sum(bool(_EDUCATION_TOPIC.search(topic)) for topic in topics)
        if 2 * teaching <= len(topics):
            # Not someone who mostly studies teaching, who does run surveys and
            # interviews. Dry or wet needs a sign of its own, and nothing that
            # may mean people or texts beside it; else the advice stays neutral.
            text = " | ".join((title, lab, keywords_text, desc))
            if (wet == dry == 0 or teaching or _score(own(text), _HUMANITIES_KEYWORDS - _ENGINEERING_SENSE)
                    or (not topics and _EDUCATION_TOPIC.search(desc))):
                return None
            hum = 0
    best = max(wet, dry, hum)
    if wet == best:
        return "wet"
    if hum == best:
        return "humanities"
    return "dry"


def _clean_research_interests(text: str) -> str:
    if not text:
        return ""
    text = re.sub(
        r"^(?:I am interested in|I'm interested in|my interest is in|interested in)\s*",
        "", text.strip(), flags=re.IGNORECASE,
    )
    return text.strip().rstrip(".")


_INTEREST_SENTENCE_START = re.compile(r"^(?:I\b|I['’]|My\b|我)", re.I)
_INTEREST_CONTINUATION = re.compile(
    r"^(?:and|or|but|not|especially|particularly|including|such as|e\.g\.|for example|in particular|"
    r"specifically|with|where|when|which|while|if|although|because|rather|instead|"
    r"except|without|mostly|mainly|I|my)(?:\s|$)", re.I,
)
# Words that close a list without naming anything, each standing as its own
# item with whatever ends it ("etc…", "and more!") and the separator before it
# ("/ etc.", "- etc."). The lookbehind keeps a long run of spaces from being
# rescanned.
_INTEREST_FILLER = re.compile(
    r"(?:(?:^|(?<!\s)(?:\s*[,，、;；/]\s*|\s+[-–—•*]\s+|\s+))(?:(?:and\s+)?etc|and\s+more|and\s+so\s+on|等等|等)[.…!?。！？]*)+"
    r"[\s,，、;；]*", re.I,
)


def _short_interest(interests: str) -> str:
    """Render a compact topic list, preserving the punctuation of student prose."""
    # The profile is free text. Later sentences can describe coursework rather
    # than interests; the opening only needs the student's first thought.
    text = (interests or "").strip().rstrip(".")
    text = re.split(r"(?<=[.!?。！？])\s+(?=I\b|I['’]|My\b|我)", text, maxsplit=1)[0].rstrip(".")
    # "etc." is not an interest, and "A, B, and etc." is not a list. A bracket
    # the filler sat inside still closes: "ML (NLP, vision, etc.)". One that
    # nothing opened goes with it: "robotics, optics, etc.)".
    closing = len(text.rstrip(")）"))
    listed = _INTEREST_FILLER.sub(lambda found: "" if found.end() == closing else found[0], text)
    if listed != text:
        body = listed.rstrip(")）")
        unclosed = body.count("(") + body.count("（") - body.count(")") - body.count("）")
        listed = body + listed[len(body):][:max(0, unclosed)]
    text = listed
    # Leave room for the conjunction. Cut a long field at a comma, never
    # inside a label, and keep the first label whole even when it alone is long.
    if len(text) > 156:
        boundary = text.rfind(",", 0, 157)
        text = text[:boundary] if boundary >= 0 else text.partition(",")[0]
    phrases = [part.strip() for part in text.split(",") if part.strip()]
    if len(phrases) < 2:
        return "".join(phrases)
    # A comma before a qualification, an alternative, or a clause is the
    # student's punctuation. Adding "and" could change what they meant.
    if (_INTEREST_SENTENCE_START.match(text) or re.search(r"[().;:!?。！？]|\d,\d", text)
            or any(_INTEREST_CONTINUATION.match(part) for part in phrases[1:])
            or re.search(r"\b(?:and|or)\b", phrases[-1], re.I)):
        return text
    if len(phrases) == 2:
        return " and ".join(phrases)
    return f"{', '.join(phrases[:-1])}, and {phrases[-1]}"


_TOPIC_WORD_RE = re.compile(r"[a-z0-9]+")

# The single-word terms above that a longer word may legitimately contain,
# because the longer words that contain them are the same field: "chemistry"
# reaches biochemistry and electrochemistry, "physics" reaches astrophysics and
# biophysics, "algorithm" reaches algorithms. Every other single-word term
# matches only as a whole word. Membership was decided term by term against the
# corpus's own occurrences: a term stays here only when the words containing it,
# weighted by how often they actually appear, belong to its field.
#
# The terms NOT here are why the rule exists. "git" occurs as a word once and
# inside other words 2,007 times, 1,859 of them "digital". "aws" never occurs as
# a word at all; all 58 of its hits are "laws", "draws", "outlaws", "lawsuits" —
# in the DRY-LAB list, it marked legal scholars as computational. "react" has 4
# word hits against 523 inside "reactions" and "reactors". "labor" reaches
# "collaboration" and "laboratory", stamping every collaborative science lab as
# humanities. And "communication" reaches "communications", of which 366 of 621
# corpus phrases are ECE — wireless, optical, signal-processing — against 57
# that are media studies, 6.4 to 1 against the list it sits in.
_TOPIC_STEM_TERMS = frozenset({
    "algorithm", "bio", "biology", "chemical", "chemistry", "design", "ecology",
    "economics", "education", "genetics", "linguistics", "literature", "medical",
    "medicine", "microbiology", "music", "nutrition", "pharmacology", "physics",
    "physiology", "religion", "robotics", "simulation", "software", "statistics",
})


def _topic_term_hit(term: str, lower: str, words: frozenset[str]) -> bool:
    """Whether one vocabulary term is present in text already tokenized to ``words``.

    Multi-word phrases and terms carrying punctuation ("molecular biology",
    "rna-seq", "c++") keep plain containment: they are too specific to collide.
    """
    if not term.isalnum():
        return term in lower
    if term in words:
        return True
    return term in _TOPIC_STEM_TERMS and any(term in w for w in words)


# Deliberately no bare-plural tolerance ("law" -> "laws"). Measured over 14,919
# faculty records it changes 55 of them, and 42 of the 55 are "communication"
# reaching "communications" — the one collision this change exists to close.
# The 13 records it would genuinely recover are not worth reopening it.


def _topic_domains(text: str) -> set[str]:
    lower = text.lower()
    words = frozenset(_TOPIC_WORD_RE.findall(lower))
    return {
        name
        for name, vocab in (
            ("wet", _WET_LAB_KEYWORDS),
            ("dry", _DRY_LAB_KEYWORDS),
            ("hum", _HUMANITIES_KEYWORDS),
        )
        if any(_topic_term_hit(kw, lower, words) for kw in vocab)
    }


def _source_backed_faculty_research_text(opportunity: dict) -> str:
    """Research text a faculty-contact draft is allowed to treat as evidence.

    Faculty ``description_*`` is a product-generated display summary after the
    public projection.  Keep it out of every personalization consumer.  The
    only substantive target-side inputs here are source keywords, the scraped
    ``research_areas_raw`` field, and works whose attribution was independently
    verified.
    """
    parts = [
        str(keyword).strip()
        for keyword in _stated_keywords(opportunity)
        if str(keyword).strip()
    ]
    metadata = opportunity.get("metadata") or {}
    if isinstance(metadata, dict):
        research_areas = metadata.get("research_areas_raw")
        if isinstance(research_areas, str) and research_areas.strip():
            parts.append(research_areas.strip())
    for work in verified_recent_works(opportunity):
        title = str(work.get("title") or "").strip()
        if title:
            parts.append(title)
    return " ".join(parts)


def _stated_keywords(opportunity: dict) -> list[str]:
    """The record's keywords, only when they are the source's own words.

    The detail page's rule (`src.evidence.keywords_are_source_topics`): a
    listing's keywords are ours unless it is an SRO row, stamped or not. A
    category map, a config tag or a keyword-bank hit is not what the program
    says it works on, and the opener and the brief would say it is. Its
    description is still offered as the description.

    A keyword stamped ``derived:openalex_topics`` came from an OpenAlex author
    record this pipeline MATCHED to the professor by surname and institution.
    That match is wrong often enough to matter — a common surname plus a
    department whose field family is too coarse to separate two people hands
    one person's topics to another — and the email would then assert those
    topics as this professor's work, in the student's voice, to the professor.

    They stay perfectly good ranking signal, where a wrong match costs a slot.
    They are not evidence of what this person studies, which is what the
    specific opener claims. Same rule this module already applies to department
    names and to our own generated summary.
    """
    if not keywords_are_source_topics(opportunity):
        return []
    return opportunity.get("keywords") or []


# Who and where a professor is, not what they study. faculty-bioe-b4e047a5
# lists "medical physicist", "carle cancer center" and "urbana" between her
# research areas, and the template told her "your work on ..., and medical
# physicist" (walked 2026-09-30). Only a whole keyword that is a role or a named
# institution (a few words, none of them of/for/and/the..., ending in the role
# or singular institution noun) or the record's own city is set aside:
# "technical communication for engineers" and "data centers" are still topics.
_NO_FUNCTION_WORD = r"(?!(?:of|for|in|on|at|to|with|and|the)\b)"
_ROLE_KEYWORD_RE = re.compile(
    rf"^(?:{_NO_FUNCTION_WORD}[\w-]+\s+){{0,2}}(?:physicists?|professors?|lecturers?|directors?|chairs?|"
    r"deans?|scientists?|researchers?|fellows?|postdocs?|physicians?|surgeons?|clinicians?|engineers?|"
    r"investigators?)$", re.I)
_WEBSITE_RE = re.compile(r"://|\bwww\.", re.IGNORECASE)
_INSTITUTION_KEYWORD_RE = re.compile(
    rf"^(?:{_NO_FUNCTION_WORD}[\w&.'-]+\s+){{0,3}}(?:center|centre|hospital|clinic|institute|university|"
    r"college|school|department|laboratory|lab)$", re.I)


def _topic_keywords(opportunity: dict) -> list[str]:
    """Stated keywords that can follow "your work on"."""
    places = {part.strip().casefold() for part in re.split(r"[-,/]", str(opportunity.get("location") or ""))
              if len(part.strip()) > 2}
    return [kw for kw in _stated_keywords(opportunity)
            if kw.lower() not in _EMAIL_GENERIC_KW
            and not _ROLE_KEYWORD_RE.match(kw.strip())
            and not _INSTITUTION_KEYWORD_RE.match(kw.strip())
            and kw.strip().casefold() not in places
            and not _WEBSITE_RE.search(kw)]


def _infer_research_topic(opportunity: dict) -> str:
    specific = _topic_keywords(opportunity)

    if specific:
        if len(specific) <= 2:
            return " and ".join(specific[:2])
        return ", ".join(specific[:2]) + f", and {specific[2]}"

    # A faculty row's description is OURS, not the source's:
    # neutralize_unverified_faculty_claims rewrites description_raw/clean from
    # identity fields on every faculty_research record the API serves. Mining
    # it would quote our own summary back to the professor as their research
    # AND satisfy the anchors/has_target_data/ungrounded-claim gates that exist
    # to catch that. The professor's own words are in research_areas_raw; with
    # neither that nor keywords there is no topic, and the caller degrades to a
    # neutral inquiry.
    if faculty_contact_claims_unverified(opportunity):
        # Same blob and same gate as _infer_research_area. This one feeds "your
        # research on {topic} closely aligns with my interest", so an unchecked
        # slice here produced "your research on Kelley School of Business
        # Indianapolis closely aligns with my interest in medical imaging" —
        # the exact false-alignment sentence the rest of this file exists to
        # prevent.
        metadata = opportunity.get("metadata") or {}
        return _usable_research_phrase(str(metadata.get("research_areas_raw") or "").strip())

    desc = opportunity.get("description_raw") or opportunity.get("description_clean") or ""
    if desc:
        noise = {"seeking", "looking for", "we are", "this position", "the lab",
                 "research opportunity with", "contact the professor"}
        for sentence in desc.split("."):
            s = sentence.strip()
            if len(s) < 20:
                continue
            if any(n in s.lower() for n in noise):
                continue
            if "$" in s:
                continue
            return s[:80]
    return ""


_RESEARCH_LABEL_RE = re.compile(
    r"^\s*(?:my|his|her|their|current|primary|main|general|broad|specific)?\s*"
    r"(?:research\s+)?(?:areas?\s+of\s+(?:research|interest|expertise|specialization)|"
    r"research\s+(?:areas?|interests?|focus|topics?)|interests?|areas?|"
    r"specializations?|expertise|keywords?)(?![a-z])\s*[:\-–—]?\s*", re.IGNORECASE)
_PROSE_MARKER_RE = re.compile(
    r"(?:\b(?:dr|prof|professor|phd)\b\.?|'s\b|’s\b|\b(?:i|we|my|our|he|she|they|his|her|their|the\s+\w+\s+lab)\b"
    r"|\b(?:is|are|was|were|has|have|had|studies|develops|focuses|focused|investigates|explores"
    r"|examines|teaches|taught|works|uses|seeks|aims|joined|received|earned|leads|directs"
    r"|includes?|remains?|lies|spans|involves|encompasses|creates?|specializ\w+|combines?"
    r"|analyz\w+|analys\w+|utiliz\w+|employs|applies|addresses|pursues|conducts|provides"
    r"|introduc\w+|building|developing|identifying)\b)", re.IGNORECASE)
_NOT_AN_AREA_RE = re.compile(
    r"^(?:\d+(?![a-z]|[A-Z]\b)|\(?\d+\)|[A-Z]{2,4}\s?\d{3}\b)"
    r"|\b(?:school|college|department|division|centers?|centres?|institutes?|programs?|office"
    r"|universit(?:y|ies)|building|hall|room|suite|director|chair|emeritus|adjunct"
    r"|instructors?|lecturers?|faculty|dean|concentration|award|website|phone|tel|fax|e-?mail"
    r"|teaching|lectures?|coursework|curriculum|syllabus|instruction|mentorship)\b"
    r"|\b(?:ph\.?\s?d|m\.?\s?d|b\.?\s?[as]|m\.?\s?[as]|dr\.?p\.?h|ed\.?d|j\.?d)\b\.?"
    r"|@|://|\bwww\.|[•·▪●♦*»§¶]|&(?:amp|nbsp|lt|gt|quot|apos)\b|\w&\w|\s[-–—]\s", re.IGNORECASE)
_NOT_A_HEAD_RE = re.compile(
    r"^(?:on|in|of|at|to|for|with|from|by|into|about|as|and|or|but"
    r"|how|why|what|when|where|whether|which"
    r"|lies?|focus|include|involve|span|concern|deal|revolve|welcome)\b"
    r"|\b(?:of|in|on|for|with|and|or|to|at|from|by|the|a|an|as|that|which)$", re.IGNORECASE)
_IMPERATIVE_RE = re.compile(
    r"^(?:probe|design|develop|investigate|explore|study|identify|create|build|understand"
    r"|determine|elucidate|apply|examine|characterize|discover|improve|advance)\s+"
    r"(?!(?:and|or|of|for|in)\b)", re.IGNORECASE)

_LIST_STOPWORDS = frozenset(
    "a an and as at by de for from in la of on or the to with &".split())
_ACRONYM_RE = re.compile(r"^\(?[A-Z0-9&/.-]{2,6}\)?[.,]?$")
_LEAD_PUNCT_RE = re.compile(r"^[^A-Za-z]+")
_RESEARCH_PHRASE_MAX_WORDS = 8
_RESEARCH_PHRASE_MAX_CHARS = 80
_RESEARCH_PHRASE_MIN_WORDS = 2
_COINED_TERM_RE = re.compile(r"[a-z][A-Z]")
_RUN_OF_CAPS = 4


def _is_upper(word):
    stem = _LEAD_PUNCT_RE.sub("", word)
    return bool(stem) and stem[0].isupper()


def _is_lower(word):
    stem = _LEAD_PUNCT_RE.sub("", word)
    return bool(stem) and stem[0].islower()


def _looks_like_a_glued_list(fragment):
    """A department page that lost its delimiters glues several areas into one
    string. Two shapes give that away: a new capitalised item starting right
    after a lowercase content word, and a long unbroken run of capitalised
    content words with no function word holding them together."""
    words = fragment.split()
    for i in range(1, len(words)):
        prev, word = words[i - 1], words[i]
        if not (_is_lower(prev) and prev.lower() not in _LIST_STOPWORDS
                and "-" not in prev and _is_upper(word)):
            continue
        before = words[i - 2] if i >= 2 else None
        after = words[i + 1] if i + 1 < len(words) else None
        if (before is not None and _is_upper(before)) or (
                after is not None and _is_lower(after)
                and after.lower() not in _LIST_STOPWORDS):
            return True
    run = 0
    for word in words:
        if word.endswith(":") or _ACRONYM_RE.match(word):
            run = 0
        elif _is_upper(word) and word.lower() not in _LIST_STOPWORDS:
            run += 1
            if run >= _RUN_OF_CAPS:
                return True
        else:
            run = 0
    return False


def _usable_research_phrase(raw: str) -> str:
    """First fragment of a scraped research blob, but only when it can follow
    "your work in" as a truthful, grammatical noun phrase.

    The blob is whatever the department page put under a research heading: real
    area lists, but also teaching statements, office addresses, degree lines and
    third-person bio prose. Anything that is not a bare topical phrase is
    rejected rather than repaired, and an over-long phrase is rejected rather
    than truncated — cutting "… characterization of Sustainable Fun" out of a
    longer sentence changes what the professor is told they work on.

    Ten reviewers read all 1,529 openers this feeds and judged each decision.
    The caps are deliberately the strict side of that: they reject some real
    nine-word areas, because a rejection costs only the lab-only opener while a
    wrong acceptance puts a false claim in a student's email.
    """
    fragment = re.split(r"[,;|\n]|(?<=[a-z])\.\s+(?=[A-Z])", raw, maxsplit=1)[0]
    fragment = _RESEARCH_LABEL_RE.sub("", fragment, count=1).strip().strip(".:;-–— ")
    if not fragment:
        return ""
    if len(fragment) > _RESEARCH_PHRASE_MAX_CHARS:
        return ""
    words = fragment.split()
    # Every single-word opener in the corpus was junk — law (83), Architecture
    # (37), Research (13), Art (6), three bare email addresses — because a lone
    # word off a department page is the department, not a topic. A coined term
    # ("GeoAI", "BioNLP") is the exception, and its internal capital is what
    # separates it from all 153 of them.
    if len(words) > _RESEARCH_PHRASE_MAX_WORDS:
        return ""
    if len(words) < _RESEARCH_PHRASE_MIN_WORDS and not _COINED_TERM_RE.search(fragment):
        return ""
    if fragment.count("(") != fragment.count(")") or fragment.count("[") != fragment.count("]"):
        return ""
    if _NOT_A_HEAD_RE.search(fragment) or _IMPERATIVE_RE.match(fragment):
        return ""
    if _PROSE_MARKER_RE.search(fragment) or _NOT_AN_AREA_RE.search(fragment):
        return ""
    if _looks_like_a_glued_list(fragment):
        return ""
    return fragment


def _infer_research_area(opportunity: dict) -> str:
    specific = _topic_keywords(opportunity)
    if specific:
        return specific[0]
    if faculty_contact_claims_unverified(opportunity):
        metadata = opportunity.get("metadata") or {}
        raw = str(metadata.get("research_areas_raw") or "").strip()
        phrase = _usable_research_phrase(raw)
        if phrase:
            return phrase
        # The faculty title and our display summary are identity/UI fields, not
        # evidence of a research area. Verified works remain available to the
        # AI brief as works rather than being relabelled as an area here.
        return ""
    # A department name ("Siebel School of Computing and Data Science") is not a
    # research area — claiming "your work in <department>, which aligns closely
    # with my interest" is the false-alignment outreach this email avoids (CE-2).
    # Fall through to a real topical area in the title, else return nothing so the
    # hook drops to a lab-only opener.
    title = opportunity.get("title", "")
    for area in ["machine learning", "data science", "computer vision",
                 "robotics", "biology", "chemistry", "physics",
                 "neuroscience", "ecology", "engineering"]:
        if area in title.lower():
            return area
    return ""


def _target_signal_is_specific(value: object) -> bool:
    """Whether a source research label says more than a generic field.

    This is an existence check, not a ranking threshold.  Short, meaningful
    source terms such as HPC, CFD, and AMO are valid evidence even though the
    scoring anchors intentionally prefer longer strings.  Conversely, a broad
    directory bucket such as ``Machine Learning`` or ``Computer Science`` is
    not enough to tell a provider that it knows this professor's actual work.
    """
    if not isinstance(value, str):
        return False
    normalized = re.sub(r"\s+", " ", value).strip().strip(".:- ").casefold()
    normalized = re.sub(r"^research (?:areas?|topics?)\s*:\s*", "", normalized)
    if not normalized:
        return False
    generic = _EMAIL_GENERIC_KW | _BROAD_FIELDS
    pieces = [
        piece.strip().strip(".:- ")
        for piece in re.split(r"\s*(?:[,;|/]|\band\b|&)\s*", normalized)
        if piece.strip().strip(".:- ")
    ]
    return any(piece not in generic for piece in pieces)


def has_source_backed_target_evidence(
    opportunity: dict,
    parts: dict | None = None,
) -> bool:
    """Single truth source for whether a cold-email brief may personalize.

    The provider may run only when at least one source-backed, non-generic
    target signal exists: a specific keyword/area/topic/raw research label or
    a work that passed attribution verification, or current verified website
    source text. ``_professor_anchors`` is a
    separate scoring aid and may keep length thresholds; it must never decide
    whether evidence exists.
    """
    # _stated_keywords, not the raw list: this gate decides whether the
    # provider runs, which body prompt it gets, whether the ungrounded-claim
    # backstop is armed, and what the UI says about grounding. Reading the raw
    # list made it disagree with the two helpers that already drop guessed
    # topics — it reported a specific signal while every field the professor
    # brief renders came back empty, which is an order to fabricate.
    signals: list[object] = list(_stated_keywords(opportunity))
    metadata = opportunity.get("metadata") or {}
    if isinstance(metadata, dict):
        signals.append(metadata.get("research_areas_raw"))
    for key in ("research_area", "research_topic", "research_areas_raw"):
        signals.append(opportunity.get(key))
        if parts is not None:
            signals.append(parts.get(key))
    if any(_target_signal_is_specific(signal) for signal in signals):
        return True
    if parts is not None and parts.get("recent_works"):
        # _common_parts populates this only through verified_recent_works.
        return True
    if verified_recent_works(opportunity):
        return True
    # Website-only faculty records have no legacy keywords or paper metadata.
    # Use the same validated source the professor brief receives; a malformed
    # public projection must never fall back to retained private source data.
    lab = opportunity.get("lab_context") if "lab_context" in opportunity else lab_context_for(opportunity)
    if not validate_public_lab_context(lab) or lab["status"] != "available":
        return False
    return any(_target_signal_is_specific(section["text"])
               for page in lab["snapshot"]["pages"] for section in page["sections"])


def _stated_required_skills(opportunity: dict) -> list[str]:
    """Do not upgrade inferred tags to a posting's stated requirements.

    The public projection marks inferred lists without removing them from the
    discovery UI. Email factual inputs need the same distinction. Unstamped
    legacy lists keep their existing admission policy; this is not a new crawl
    or verification of the source page.
    """
    if (faculty_contact_claims_unverified(opportunity)
            or opportunity.get("skills_attribution") == "inferred"
            or inferred_method(opportunity, "eligibility.skills_required")):
        return []
    return opportunity.get("eligibility", {}).get("skills_required", [])


def _match_skills_to_tasks(skills: list[str], opp: dict) -> list[str]:
    is_faculty = faculty_contact_claims_unverified(opp)
    desc = (
        _source_backed_faculty_research_text(opp)
        if is_faculty
        else (opp.get("description_raw") or opp.get("description_clean") or "")
    ).lower()
    required = [skill.lower() for skill in _stated_required_skills(opp)]
    desc_tokens = set(_SKILL_TOKEN_RE.findall(desc))
    req_tokens = set()
    for r in required:
        req_tokens.update(_SKILL_TOKEN_RE.findall(r))
    matched = []
    for s in skills:
        sl = s.lower()
        # Multi-word skills ("machine learning") are specific enough to match as a
        # substring; single-token skills must match a WHOLE token so "R"/"C"/"AI"
        # don't match inside "Research"/"Algorithms". Exact required entries count.
        # A one-character skill needs the posting to ask for it. findall is
        # unanchored, so it pulls 'c' out of "19c", "C-H" and "37 degrees C",
        # and 'r' out of "R&D" — an English professor's "transatlantic 19c
        # cultural history" was evidence that a student's C is relevant to her
        # research. No corpus record declares C or R as required, so gating on
        # the declared requirements costs nothing and removes every one.
        if len(sl) == 1:
            if sl in req_tokens or sl in required:
                matched.append(s)
            continue
        if (" " in sl and sl in desc) or sl in desc_tokens or sl in req_tokens or sl in required:
            matched.append(s)
    return matched


# Words our collectors put into a title. A configured program's title is typed
# into our config (campus_graph program(...), src/collectors/schools/*.py) with
# a tag naming the school ("(UW)", " — Purdue University") and, for an office's
# front page, a " — Hub" label; campus_graph.py and the fixed-title UIUC
# collectors append the status the page showed; nsf_reu.py replaces the
# award's "REU Site:" with "REU: ". The source's own words never match: a
# crawl-discovered row is titled by the page's link text and is left alone.
_FIXED_TITLE_SOURCES = frozenset({"uiuc_drp", "uiuc_other", "uiuc_ursa"})
_STATUS_SUFFIX_RE = re.compile(r"\s*\(\s*applications?\s+(?:open|closed)\s*\)\s*$", re.IGNORECASE)
_TAIL_PAREN_RE = re.compile(r"\s*\(([^()]+)\)$")
_TAIL_DASH_RE = re.compile(r"\s+[—–]\s+([^—–]+)$")
_HUB_RE = re.compile(r"\s+[—–]\s+Hub$")
_INITIALS_SKIP = frozenset({"of", "the", "at", "in", "and", "for"})


def _names_school(tag: str, opportunity: dict) -> bool:
    """Whether a configured title's tail names the row's own school: its slug
    (a national row's source still starts with it: "caltech_external_research"),
    its organization ("Purdue University"), or a part of that organization in
    full, by initials ("UW"), by its leading words ("Duke") or without
    "University of" ("Michigan")."""
    tag = " ".join(tag.split()).casefold()
    if not tag:
        return False
    slugs = (opportunity.get("school"), str(opportunity.get("source") or "").split("_", 1)[0])
    if tag in {str(slug or "").casefold() for slug in slugs}:
        return True
    org = re.sub(r"University of California,\s*", "UC ", str(opportunity.get("organization") or ""),
                 flags=re.IGNORECASE)
    for part in [org, *re.split(r"\s*[,/—–]\s*", org)]:
        part = re.sub(r"^the\s+", "", " ".join(part.split()).casefold())
        if not part:
            continue
        initials = "".join(w[0] for w in part.split() if w not in _INITIALS_SKIP)
        if tag in (part, initials, re.sub(r"^university of\s+", "", part)) or part.startswith(tag + " "):
            return True
    return False


def _posting_name(opportunity: dict) -> str:
    """The title the opener quotes: the title without the words we added to it.
    Empty when nothing of the source's naming is left."""
    title = " ".join(str(opportunity.get("title") or "").split())
    meta = opportunity.get("metadata") or {}
    if opportunity.get("source") == "nsf_reu":
        title = re.sub(r"^REU:\s*", "", title)
    elif (meta.get("collector_key") and not meta.get("discovered")) or \
            opportunity.get("source") in _FIXED_TITLE_SOURCES:
        title = _STATUS_SUFFIX_RE.sub("", title)
        for tail in (_TAIL_PAREN_RE, _TAIL_DASH_RE):
            match = tail.search(title)
            if match and _names_school(match.group(1), opportunity):
                title = title[:match.start()]
                break
        title = _HUB_RE.sub("", title)
    return title.strip() if re.search(r"\w", title) else ""


def _common_parts(
    profile: dict, opportunity: dict, resume_bullets: list[str] | None = None
) -> dict:
    # The offline app can pass a raw shard record without the API's load-time
    # cleanup. Keep these fields out of the draft inputs without changing that record.
    if faculty_contact_claims_unverified(opportunity):
        metadata = opportunity.get("metadata") or {}
        source, dept = opportunity.get("source"), opportunity.get("department")
        raw = metadata.get("research_areas_raw")
        affiliation = is_directory_discipline(source, dept, raw)
        keywords = opportunity.get("keywords") or []
        topics = [k for k in keywords if isinstance(k, str) and not is_research_clause_fragment(k)
                  and not ((affiliation or not raw) and is_directory_discipline(source, dept, k))]
        if affiliation or topics != keywords:
            opportunity = {**opportunity, "keywords": topics}
            if affiliation:
                opportunity["metadata"] = {**metadata, "research_areas_raw": ""}
    name = profile.get("name") or "Student"
    year = profile.get("year", "undergraduate")
    major = profile.get("major", "")
    school = profile.get("school", "UIUC")
    # Owner, 2026-11-06 (scored sample E2): a student writing inside their own
    # university need not say which one; the major is what matters there.
    # home_school is the profile's campus slug and a row's school its host
    # campus (None on a national row), so only a stated match counts.
    home_school = str(profile.get("home_school") or "").strip().casefold()
    recipient_at_own_school = bool(home_school) and home_school == str(opportunity.get("school") or "").strip().casefold()
    skills = _extract_skill_names(profile.get("hard_skills", []))
    skill_levels = _extract_skill_levels(profile.get("hard_skills", []))
    research_interests = _clean_research_interests(
        profile.get("research_interests_text", "")
    )
    linkedin_url = profile.get("linkedin_url", "")
    github_url = profile.get("github_url", "")
    scholar_url = profile.get("scholar_url", "")

    is_faculty = faculty_contact_claims_unverified(opportunity)
    pi_name = stated_pi_name(opportunity)
    lab = "" if inferred_method(opportunity, "lab_or_program") else opportunity.get("lab_or_program", "")
    title = opportunity.get("title", "")
    opp_type = opportunity.get("opportunity_type", "")
    research_area = _infer_research_area(opportunity)
    research_topic = _infer_research_topic(opportunity)
    # Faculty descriptions are constructed display prose after projection, so
    # they must never enter the provider brief or anti-fabrication corpus as if
    # they were source research evidence. The real signals are carried in the
    # dedicated keyword/raw-area/verified-work fields below.
    opp_desc = "" if is_faculty else (
        opportunity.get("description_raw") or opportunity.get("description_clean") or ""
    )
    opp_skills_required = _stated_required_skills(opportunity)
    matching_skills = _match_skills_to_tasks(skills, opportunity)

    meta = opportunity.get("metadata") or {}
    if not isinstance(meta, dict):
        meta = {}
    stated_rank = meta.get("faculty_title") or ""
    faculty_is_professor = is_faculty and is_professor_rank(stated_rank)

    # Truthfulness W11: "Professor <name>" is a rank claim made on the
    # student's behalf — earned only by a stated professor rank (legacy
    # records whose rank was never scraped carry the historical "Professor"
    # stamp and keep the convention). A stated non-professor rank (Lecturer,
    # Research Scientist) or an explicitly-unknown rank ("") gets the neutral
    # full-name greeting — never a wrong honorific.
    if pi_name:
        if pi_name.lower().startswith(("prof", "dr")):
            recipient = pi_name
        elif is_professor_rank(stated_rank):
            recipient = f"Professor {pi_name}"
        else:
            recipient = pi_name
    elif opp_type == "summer_program":
        recipient = "Program Coordinator"
    else:
        # A generic listing with no trustworthy contact name does not prove
        # the recipient is a professor. The blank value intentionally routes
        # deterministic drafts to the neutral greeting in ``_greeting``.
        recipient = "Faculty member" if is_faculty else ""

    # M13: each course with its status (src.student_evidence decides what each
    # status may say); a legacy coursework string is one of unknown status.
    courses = [entry for entry in course_entries(profile) if filter_course_entries([entry["name"]])]
    coursework = [entry["name"] for entry in courses]
    lab_type = _detect_lab_type(opportunity)

    # The professor's own free-text research areas (the substantive signal) and
    # academic title — real data, surfaced for the multi-stage AI pipeline's
    # professor brief. Both may be empty; callers must tolerate that.
    faculty_title = stated_rank
    research_areas_raw = meta.get("research_areas_raw") or ""

    return dict(
        name=name, year=year, major=major, school=school,
        recipient_at_own_school=recipient_at_own_school,
        # False is also the form/API default, not proof of domestic status.
        international_student=True if profile.get("international_student") is True else None,
        skills=skills, skill_levels=skill_levels,
        research_interests=research_interests,
        research_interests_verbatim=profile.get("research_interests_text", ""),
        linkedin_url=linkedin_url, github_url=github_url,
        scholar_url=scholar_url,
        pi_name=pi_name, lab=lab, title=title,
        research_area=research_area, research_topic=research_topic,
        broad_research_label=_broad_research_label(opportunity, research_area, research_topic),
        opp_desc=opp_desc, opp_skills_required=opp_skills_required,
        matching_skills=matching_skills, recipient=recipient,
        contact_method=(opportunity.get("application") or {}).get("contact_method"),
        application_url=(opportunity.get("application") or {}).get("application_url"),
        coursework=coursework, courses=courses, lab_type=lab_type,
        # Publication trust boundary: only works with explicitly verified
        # attribution may personalize output — name-matched/legacy/unknown
        # works never reach the template or the AI professor brief.
        recent_works=verified_recent_works(opportunity),
        faculty_title=faculty_title, research_areas_raw=research_areas_raw,
        is_faculty=is_faculty,
        # A career centre's page lists other employers' postings; it is not one.
        is_posted_internship=record_kind(opportunity) == "listing"
        and opportunity.get("source_type") not in {"campus_career", "ucb_career"}
        and (opp_type == "internship" or opportunity.get("source_type") == "internship"),
        faculty_is_professor=faculty_is_professor,
        # A listing whose source states no topics: the template opener names
        # it by its title (_p1_research_hook). research_topic is unchanged.
        opener_names_title=not is_faculty and not _topic_keywords(opportunity),
        posting_name=_posting_name(opportunity) if not is_faculty else "",
        # Internal callers supply already-admitted evidence. Public routes
        # populate this only after the structured confirmation/source gate.
        resume_bullets=[str(b) for b in (resume_bullets or []) if str(b).strip()],
    )


def generate_cold_email(
    profile: dict, opportunity: dict, resume_bullets: list[str] | None = None,
    *, parts_cache: dict | None = None,
) -> str:
    p = parts_cache if parts_cache is not None else _common_parts(profile, opportunity, resume_bullets=resume_bullets)
    return _contact_template(_build_balanced(p), p)


def generate_variants(
    profile: dict, opportunity: dict, resume_bullets: list[str] | None = None,
    *, parts_cache: dict | None = None,
) -> list[dict]:
    p = parts_cache if parts_cache is not None else _common_parts(profile, opportunity, resume_bullets=resume_bullets)
    lab_type = p["lab_type"]
    return [
        {"id": "balanced",  "label": "Balanced",       "text": _contact_template(_build_balanced(p), p),     "lab_type": lab_type},
        {"id": "skills",    "label": "Skills Focus",   "text": _contact_template(_build_skills_focus(p), p), "lab_type": lab_type},
        {"id": "concise",   "label": "Concise",        "text": _contact_template(_build_concise(p), p),      "lab_type": lab_type},
    ]


# Lower case only: a cut that ends on a surname ("An") or a state ("IN") keeps it.
_DANGLING_WORDS = frozenset("of in on for with and or to at from by the a an as that which such".split())
_STEM_JOINERS = frozenset({"and", "or", "to", "&"})


def _cap_subject(s: str, limit: int = 72) -> str:
    """Trim a subject line's visible text to a word boundary under `limit` so it
    isn't cut mid-word in inbox previews (the AI path enforces ~75), nor left on
    what needs the next word: "… diseases of the", "ground- and", "Particle /"."""
    prefix = "Subject: "
    body = s[len(prefix):] if s.startswith(prefix) else s
    if len(body) <= limit:
        return s
    following = body.split(" ")
    words = body[:limit].rsplit(" ", 1)[0].split(" ")
    while len(words) > 1:
        last = words[-1].rstrip(",;:")
        # "ground- and surface water": a stem waiting for the word after the
        # "and". "Imaging- Instrumentation" uses the hyphen as a dash.
        stem = last.endswith("-") and (words[-1].endswith("-,") or following[len(words)] in _STEM_JOINERS)
        if last not in _DANGLING_WORDS and not stem and any(c.isalnum() for c in last):
            break
        words.pop()
    return prefix + " ".join(words).rstrip(" ,—-:;(/")


def _contact_details(p: dict) -> str:
    """Keep admitted logistics before the request, never invent availability."""
    availability = p.get("contact_availability") or ""
    # A legacy contact_method may be inferred. Do not restate it as an
    # instruction from the posting; source rules are handled by the server.
    return f"\n\n{availability}" if availability else ""


def follow_up_subject(p: dict) -> str:
    """The follow-up template's subject line; the contact-claim guard reads it too."""
    # A faculty title is the professor's name, and an area or lab would read
    # as the topic of the earlier email, which only the student saw.
    topic = "research inquiry" if p.get("is_faculty") else p.get("title") or "research inquiry"
    return _cap_subject(f"Subject: Follow-up — {topic}")


def _contact_template(email: str, p: dict) -> str:
    """Use only route-admitted context; reading stays beside research interest."""
    opening = "\n\n".join(p.get(key) or "" for key in ("contact_opening", "contact_reply_line") if p.get(key))
    if p.get("contact_purpose") == "follow_up":
        subject = follow_up_subject(p)
        ask = p.get("target_conditions_template_request") or (
            "Could you let me know whether there are any current or upcoming research "
            "openings, and the best next step if so?"
            if p.get("is_faculty") else
            "Could you let me know the best next step for this opportunity?"
        )
        paragraphs = [_greeting(p), opening, p.get("contact_paper_reading"),
                      _contact_details(p).strip(), ask]
        return subject + "\n\n" + "\n\n".join(x for x in paragraphs if x) + _closing(p)
    subject, body = email.split("\n\n", 1)
    if opening:
        greeting, rest = body.split("\n\n", 1)
        body = f"{greeting}\n\n{opening}\n\n{rest}"
    return f"{subject}\n\n{body}"


def _subject(p: dict, style: str = "") -> str:
    if p.get("is_posted_internship"):
        title = p.get("posting_name")
        return _cap_subject(f"Subject: Internship inquiry — {title}") if title else "Subject: Internship inquiry"

    lab = p["lab"]
    area = p["research_area"]
    lab_type = p.get("lab_type", "dry")

    # _common_parts already excludes inferred areas and lab names. Do not
    # replace missing context with a person's name or a department label.
    if p.get("is_faculty") and not (area or lab):
        return "Subject: Research inquiry"

    # AcadeLink's contact-tips pages use distinct subject conventions per
    # lab type — wet labs say "Inquiry", dry labs say "Interest" (skills
    # framing), humanities say "Assistant Interest" (the role is RA, not
    # a lab seat). Mirroring that vocabulary signals lab literacy.
    intent = {
        "wet": "Research Inquiry",
        "dry": "Undergraduate Research Interest",
        "humanities": "Research Assistant Interest",
    }.get(lab_type, "Research Inquiry")

    # Lead with the differentiator (research area > lab > title) and drop the
    # verbose "<Year> <Major> student" clause — the body already says who they
    # are, and that clause pushed every subject past the 75-char inbox-preview
    # cap the AI path enforces. _cap_subject guards a long area/title.
    if style == "concise":
        ctx = area or lab or p["title"] or "research"
        return _cap_subject(f"Subject: Research Interest — {ctx}")
    if area:
        return _cap_subject(f"Subject: {intent} — {area}")
    ctx = lab or p["title"] or "your research"
    return _cap_subject(f"Subject: {intent} — {ctx}")


def _closing(p: dict) -> str:
    lines = [f"\n\nBest regards,\n{p['name']}"]
    if p.get("linkedin_url"):
        lines.append(f"LinkedIn: {p['linkedin_url']}")
    if p.get("github_url"):
        lines.append(f"GitHub: {p['github_url']}")
    if p.get("scholar_url"):
        lines.append(f"Google Scholar: {p['scholar_url']}")
    return "\n".join(lines)


def _greeting(p: dict) -> str:
    """Render a named/role recipient, or fail closed to a neutral greeting."""
    recipient = str(p.get("recipient") or "").strip()
    return f"Dear {recipient}," if recipient else "Hello,"


def _ask_for_lab_type(lab_type: LabType | None, is_faculty: bool = False) -> str:
    if is_faculty:
        return (
            "\n\nCould I ask whether you have any current or upcoming research"
            " openings for a student? If so, what preparation would be useful"
            " before a brief conversation?"
        )
    if lab_type == "wet":
        return (
            "\n\nCould we discuss the work and any preparation or safety training"
            " needed to get started?"
        )
    return (
        "\n\nWhat would be a useful first step for a student interested in this work?"
        " Would you be open to a brief conversation?"
    )


def _advice_ask(p: dict) -> str:
    """What to learn or do first, and whether to come back: no opening is asked about.

    Owner, 2026-11-06 (scored sample E6): a student with no experience to
    quote asks for advice, rather than hanging "what preparation would be
    useful" on an opening. A student who quotes one keeps the question about
    openings: shared words with the target cannot tell whether a project is in
    the professor's area, and on 140 UIUC rows they said "no" for 136 of one
    student's. The ask states nothing about
    the student or the professor. "This area" is the one the subject line
    names; a row that states none gets no such phrase. It says "contact", not
    "write": the attribution check reads "I write" as a claim of work done.
    """
    scope = " in this area" if p.get("research_area") else ""
    return (
        f"\n\nCould I ask what you would suggest I learn or do first to prepare for research{scope}?"
        " May I contact you again once I have done that?"
    )


def _template_ask(p: dict) -> str:
    if p.get("target_conditions_template_request"):
        return _contact_details(p) + "\n\n" + p["target_conditions_template_request"]
    if p.get("is_faculty") and not _pick_resume_bullets(p):
        return _contact_details(p) + _advice_ask(p)
    return _contact_details(p) + _ask_for_lab_type(
        p.get("lab_type"), is_faculty=bool(p.get("is_faculty"))
    )


def _at_school(p: dict) -> str:
    school = (p.get("school") or "").strip()
    return f" at {school}" if school and not p.get("recipient_at_own_school") else ""


def _student_self(p: dict, connector: str) -> str:
    """Grammatical self-description that omits any missing year/major/school
    without leaving double spaces or dangling words (CE-3). ``connector`` picks
    the voice: 'studying' -> 'a sophomore studying CS', 'major' -> 'a sophomore
    CS major', 'student' -> 'a sophomore CS student'."""
    year = (p.get("year") or "").strip()
    major = (p.get("major") or "").strip()
    at = _at_school(p)
    if not major:
        return (f"a {year} student" if year else "a student") + at
    if connector == "studying":
        return (f"a {year} studying {major}" if year else f"a student studying {major}") + at
    if connector == "major":
        return f"a {' '.join(filter(None, [year, major]))} major{at}"
    return f"a {' '.join(filter(None, [year, major]))} student{at}"


# A cold email has little room to earn a reply, so the bullets that go in it
# are ordered by overlap with the target rather than taken in resume order.
# Capped because a resume line can run long and the reader is skimming.
_BULLET_CAP = 220

# The owner found every scored template e-mail short of content (2026-11-06/07):
# with one bullet, and only one that shared two words with the target, an EE
# student's two signal-processing projects reached no e-mail. Two bullets go in
# whatever their overlap; overlap decides their order.
_TEMPLATE_BULLETS = 2

def _significant_terms(text: str) -> list[str]:
    """Content words from a target's own description of itself.

    Split on non-letters so "image segmentation" contributes both halves; the
    caller keeps words of at least four characters, which keeps "and" and
    "the" from matching every bullet.
    """
    return [w for w in re.split(r"[^a-z]+", text.lower()) if w]


# Suffixes stripped, longest first, before two words are compared. A résumé
# says what someone DID and a research page says what a field IS, so the same
# idea reaches the two sides in different forms — "reconstructed" against
# "reconstruction", "images" against "imaging". Comparing the surface forms
# scored those as unrelated. Over-stripping can only cost a slightly less apt
# bullet: the choice is between the student's own sentences, and whichever
# wins is still quoted verbatim.
_SUFFIXES = ("ations", "ation", "ions", "ing", "ion", "ers", "es", "ed", "er", "s")


def _stem(word: str) -> str:
    for suffix in _SUFFIXES:
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _target_match_terms(p: dict) -> set[str]:
    """Comparable stems from the target's stated research and requirements.

    Student interests may explain motivation, but cannot prove relevance to
    this target. ``matching_skills`` is also omitted: it is a student-derived
    subset, while the source requirements and research below stand on their
    own. Legacy fields pass the gates in _common_parts; source_research_text
    is populated by email routes only from validated available snapshots.
    """
    target_text = " ".join(
        [str(k) for k in (p.get("opp_skills_required") or [])]
        + [str(p.get(key) or "") for key in (
            "research_topic", "research_area", "research_areas_raw", "source_research_text",
        )]
    )
    return {_stem(t) for t in _significant_terms(target_text) if len(t) > 3}


def resume_bullet_relevance(p: dict, text: str) -> int:
    """Target-only lexical overlap, shared by raw and source-bound selectors."""
    words = {_stem(word) for word in _significant_terms(text) if len(word) > 3}
    return len(_target_match_terms(p) & words)


def select_resume_bullets(p: dict, *, limit: int) -> list[str]:
    """Select original experience strings by target-word overlap, then cap.

    Ties retain input order; no source is rewritten or removed from ``p``.
    The AI brief and the template both keep weak-match experiences: they are
    the student's facts whatever the target. This lexical score prioritizes
    evidence; it does not prove a research connection.
    """
    scored: list[tuple[str, int]] = []
    for bullet in p.get("resume_bullets") or []:
        if not isinstance(bullet, str) or not bullet.strip():
            continue
        # Equality, not substring containment: "learning center" must not
        # match a whole topic merely because it contains the stem "learn".
        scored.append((bullet, resume_bullet_relevance(p, bullet)))
    scored.sort(key=lambda item: item[1], reverse=True)
    return [bullet for bullet, _score in scored[:max(0, limit)]]


def _pick_resume_bullets(p: dict) -> list[str]:
    """The template's examples, strongest lexical match first, each quoted from the student's own source."""
    if "experience_template_excerpts" in p:
        return list(p["experience_template_excerpts"])
    return [bullet.strip()[:_BULLET_CAP].rstrip() for bullet in select_resume_bullets(p, limit=_TEMPLATE_BULLETS)]


def _p3_concrete_work(p: dict) -> str:
    # Overlap is a selection aid, not proof this is the work most relevant to
    # the recipient. Quote actual experiences without claiming that link, each
    # as its own paragraph so no sentence is read as part of another's.
    return "".join(
        f"\n\n{bullet}{'' if bullet.endswith(('.', '!', '?')) else '.'}"
        for bullet in _pick_resume_bullets(p)
    )


def _build_balanced(p: dict) -> str:
    subject = _subject(p)
    greeting = _greeting(p)

    intro = f"My name is {p['name']}, and I am {_student_self(p, 'studying')}."
    intro += _p1_research_hook(p)
    intro += _chosen_paper_sentence(p)

    skills_para = _p2_skills_applied(p)
    work_para = _p3_concrete_work(p)
    ask = _template_ask(p)
    closing = _closing(p)
    body = f"{greeting}\n\n{intro}{skills_para}{work_para}{ask}{closing}"
    return f"{subject}\n\n{body}"


def _build_skills_focus(p: dict) -> str:
    subject = _subject(p)
    greeting = _greeting(p)

    intro = f"My name is {p['name']}, and I am {_student_self(p, 'major')}."
    intro += _p1_research_hook(p)
    intro += _chosen_paper_sentence(p)

    skills_para = ""
    skills = p["skills"]
    levels = p["skill_levels"]

    if skills:
        expert_skills = [s for s in skills if levels.get(s) == "expert"]
        experienced_skills = [s for s in skills if levels.get(s) == "experienced"]

        if expert_skills:
            skills_para += f"\n\nI have strong proficiency in {', '.join(expert_skills[:3])}"
            if experienced_skills:
                skills_para += f" and working experience with {', '.join(experienced_skills[:3])}"
            skills_para += "."
        elif experienced_skills:
            skills_para += f"\n\nI have hands-on experience with {', '.join(experienced_skills[:4])}."
        else:
            # Beginner-only: the same standard the AI prompt's hard rules
            # impose — never presented as experience, at most exposure.
            skills_para += f"\n\nI have foundational exposure to {', '.join(skills[:4])}."

    if p.get("courses"):
        # Each course only as its status allows: "I plan to take", never
        # "Relevant coursework includes", for a course not yet taken.
        skills_para += f" {course_sentences(p['courses'])}"

    lab_type = p.get("lab_type", "dry")
    if lab_type == "dry" and p.get("github_url"):
        skills_para += f" My recent work is on GitHub at {p['github_url']}."

    ask = _template_ask(p)
    closing = _closing(p)
    body = f"{greeting}\n\n{intro}{skills_para}{_p3_concrete_work(p)}{ask}{closing}"
    return f"{subject}\n\n{body}"


def _skill_claims(names: list[str], levels: dict) -> str:
    """State the supplied level, never infer work performed from a tool name."""
    sentences = []
    for seasoned, verb in ((True, "experience with"), (False, "foundational exposure to")):
        group = [s for s in names if (levels.get(s) in ("experienced", "expert")) == seasoned]
        if group:
            joined = ", ".join(group[:-1]) + f" and {group[-1]}" if len(group) > 1 else group[0]
            sentences.append(f"I have {verb} {joined}.")
    return " ".join(sentences)


def _research_list_items(raw: str) -> list[str]:
    """research_areas_raw cut into list items on the collectors' separators."""
    items = (" ".join(re.sub(r"^(?:and|or|&)\s+", "", part.strip(), flags=re.I).strip(" .,:;-–—•*").split())
             for part in re.split(r"[,;|\n]|\s+/\s+", raw))
    return [item for item in items if item]


def _broad_research_label(opportunity: dict, research_area: str, research_topic: str) -> str:
    """The stored research list item that is the broad research area, or "".

    An unstamped keyword is not enough: it can be a keyword-bank hit on the
    rank title, a degree field or a department-wide tag, and the sentence tells
    the professor their profile lists it. A specific stated topic or list item
    anywhere keeps the existing sentences (M167).
    """
    metadata = opportunity.get("metadata") or {}
    raw = metadata.get("research_areas_raw") if isinstance(metadata, dict) else ""
    items = _research_list_items(raw if isinstance(raw, str) else "")
    topics = _topic_keywords(opportunity) or [research_topic]
    if not research_area or any(_target_signal_is_specific(value) for value in [*topics, *items]):
        return ""
    wanted = " ".join(research_area.split()).casefold()
    return next((item for item in items if item.casefold() == wanted), "")


def _broad_research_note(p: dict) -> str:
    """Quote a faculty row's stored research label when every topic is broad.

    "Your research in Biology" claims knowledge that a directory bucket does
    not give, and the final fact check replaces such a draft with the neutral
    inquiry; the list item itself is the source's word, quoted as stored.
    """
    label = p.get("broad_research_label") or ""
    if p.get("is_faculty") and label:
        return f"Your profile lists “{label}” as a research area."
    return ""


def _build_concise(p: dict) -> str:
    subject = _subject(p, style="concise")
    greeting = _greeting(p)

    core = f"I am {_student_self(p, 'student')}"
    broad_note = _broad_research_note(p)
    if p["research_area"] and not broad_note:
        core += (
            f", interested in your research in {p['research_area']}"
            if p.get("is_faculty")
            else f", interested in {p['research_area']}"
        )
    core += "."
    if broad_note:
        core += f" {broad_note}"

    skills = p["skills"]
    matching = p["matching_skills"]
    levels = p["skill_levels"]

    reading = p.get("contact_paper_reading") or ""
    if reading:
        core += f" {reading}"
    if matching or skills:
        core += f" {_skill_claims((matching or skills)[:3], levels)}"

    ask = _template_ask(p)

    closing = _closing(p)
    body = f"{greeting}\n\n{core}{_p3_concrete_work(p)}{ask}{closing}"
    return f"{subject}\n\n{body}"


def _p1_research_hook(p: dict) -> str:
    """Name the two interests separately; shared words do not establish fit."""
    topic = p["research_topic"]
    area = p["research_area"]
    if topic and topic.lower() in _BROAD_FIELDS:
        topic = ""
    if area and area.lower() in _BROAD_FIELDS:
        area = ""
    # A listing with no source-stated topics has only its description's first
    # sentence cut at 80 characters as a topic ("your work on SURF is an 8-week
    # on-campus summer program (typically starting in early June) wh"). Name
    # the posting by its own title instead; a title too long for the sentence
    # is left out whole, never cut, and the opener falls back to the lab line.
    # The area is a word picked out of that same title, so it is not used.
    # The title quoted is the source's naming, without words we added
    # (_posting_name); a title that was only ours falls back the same way.
    posting = ""
    if p.get("opener_names_title"):
        topic = area = ""
        title = p.get("posting_name") or ""
        posting = title if len(title) < 120 else ""
    target = topic if topic and len(topic) < 120 else area
    interest = _short_interest(p["research_interests"])
    lab = p["lab"]
    if lab and lab[0].isupper() and ("Prof" in lab or "'s" in lab):
        lab_ref = lab
    else:
        lab_ref = f"the {lab}" if lab else ""

    sentences = []
    if interest:
        # A complete user sentence cannot be inserted as the object of "in".
        # Quote it as an interest, not evidence that its contents happened.
        if _INTEREST_SENTENCE_START.match(interest):
            ending = "" if interest.endswith((".", "!", "?", "。", "！", "？")) else "."
            sentences.append(f'My research interest is: “{interest}{ending}”')
        else:
            sentences.append(f"I am interested in {interest}.")
    broad_note = _broad_research_note(p)
    if broad_note:
        sentences.append(broad_note)
    elif posting:
        sentences.append(f"I would like to learn more about “{posting}”.")
    elif target:
        where = f" in {lab_ref}" if lab_ref else ""
        sentences.append(f"I would like to learn more about your work on {target}{where}.")
    elif lab_ref:
        sentences.append(f"I would like to learn more about the work in {lab_ref}.")
    return " " + " ".join(sentences) if sentences else ""


def _chosen_paper_sentence(p: dict) -> str:
    """The student's own paper-reading sentence, or nothing.

    A paper is mentioned only when the student chose it (owner decision
    2026-10-12, checklist M33). The template used to fall back to the newest
    verified work — 'Your recent paper "<title>" (2026) caught my attention.'
    — which states a reaction the student never reported. With no paper
    chosen nothing is added: the opening ends on ``_p1_research_hook``'s
    research-direction sentence when the record has a usable topic, listing
    title, area or lab name, and otherwise on the student's interest or
    introduction."""
    reading = p.get("contact_paper_reading")
    return f" {reading}" if reading else ""


def _p2_skills_applied(p: dict) -> str:
    skills = p["skills"]
    if not skills:
        return ""

    matching = p["matching_skills"]

    top = (matching or skills)[:3]
    # The same standard the AI prompt's hard rules impose: a skill the student
    # marked BEGINNER is never presented as experience — at most foundational
    # exposure. This template is the fallback the fabrication gate degrades
    # to, so it cannot itself overstate. A tool name does not prove a
    # particular use; concrete actions come from _p3_concrete_work evidence.
    para = f"\n\n{_skill_claims(top, p['skill_levels'])}"

    if p.get("courses"):
        para += f" {course_sentences(p['courses'])}"

    return para

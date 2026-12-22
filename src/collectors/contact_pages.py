"""Page ownership for collectors that can only read a whole HTTP document."""

from src.normalizers.school_audience import SOURCE_DEFAULTS


def is_faculty_row(row: dict) -> bool:
    """Only school-specific faculty collectors may omit the legacy source type."""
    if "source_type" in row:
        return row["source_type"] == "faculty_research"
    return (row.get("source") or "").endswith("_faculty")


def uses_law_contact_block(row: dict) -> bool:
    """Only the Illinois Law reader distinguishes faculty from assistant links."""
    return row.get("source") == "uiuc_faculty" and (
        row.get("department") == "College of Law"
        or any((row.get(k) or "").startswith("https://law.illinois.edu/") for k in ("url", "source_url"))
    )


def contact_page(url: str) -> str:
    # A GET cannot select an anchor or a client-side hash route. Preserve
    # queries, which often identify a single person in a campus directory.
    return url.strip().partition("#")[0].rstrip("/")


def ambiguous_contact_pages(rows: list[dict]) -> set[str]:
    """Check both links before filtering by sample, activity or email.

    Shared appointments of one person can use one profile. Missing names
    and competing owners cannot be disambiguated by a page-level scan.
    """
    owners = {}
    ambiguous = set()
    for row in rows:
        if not is_faculty_row(row):
            continue
        school = row.get("school") or SOURCE_DEFAULTS.get(row.get("source"), (None, ""))[0]
        name = " ".join((row.get("pi_name") or "").casefold().split())
        person = (school, name)
        for url in {row.get("url"), row.get("source_url")}:
            if not url:
                continue
            page = contact_page(url)
            if not name or owners.setdefault(page, person) != person:
                ambiguous.add(page)
    return ambiguous

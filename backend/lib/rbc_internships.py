"""Narrow discovery-only grouping for parallel RBC Workday channels."""
import re
from collections import defaultdict
from collections.abc import Collection, Iterable

from src.evidence import target_truth

RBC = "Royal Bank of Canada"
# The employer's posting identifies a requisition as R-0000195404, for
# example. Its public boards can add different numeric URL suffixes.
_JOB = re.compile(
    r"https://rbc\.wd3\.myworkdayjobs\.com/(rbcglobal1|RBCEARLYTALENT1)/"
    r"(job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(R-[0-9]{10}))(?:-[1-9][0-9]*)?"
)
_BOOKKEEPING = {"simplify_id", "notes", "first_seen_at", "last_seen_at", "last_verified"}


def _facts(row: dict) -> tuple:
    """Any differences outside the channel links and import bookkeeping matter."""
    return (
        {k: v for k, v in row.items() if k not in {"id", "url", "source_url", "metadata", "application"}},
        {k: v for k, v in row["metadata"].items() if k not in _BOOKKEEPING},
        {k: v for k, v in row["application"].items() if k != "application_url"},
    )


def _channels(records: Iterable[dict], *, live_only: bool):
    groups = defaultdict(list)
    for row in records:
        if (row.get("organization") != RBC or row.get("source") != "simplify_internships"
                or row.get("source_type") != "internship"):
            continue
        url = row.get("url")
        match = _JOB.fullmatch(url) if isinstance(url, str) else None
        if not match or (live_only and not target_truth(row).actionable):
            continue
        channel, path, requisition = match.groups()
        groups[requisition].append((channel, path, row))

    return groups


def rbc_aliases(records: Iterable[dict]) -> dict[str, str]:
    """Map an alternate listing to its general-channel ID only while both are live."""
    aliases = {}
    for group in _channels(records, live_only=True).values():
        if len(group) != 2:
            continue
        channels = {channel: row for channel, _, row in group}
        if len(channels) != 2 or group[0][1] != group[1][1]:
            continue
        main, other = channels["rbcglobal1"], channels["RBCEARLYTALENT1"]
        if any(not _confirmed(row) for row in (main, other)):
            continue
        if main["id"] != other["id"] and _facts(main) == _facts(other):
            aliases[other["id"]] = main["id"]
    return aliases


def _confirmed(row: dict) -> bool:
    meta, form = row.get("metadata"), row.get("application")
    return (isinstance(meta, dict) and isinstance(form, dict) and meta.get("is_active") is True
            and bool(meta.get("simplify_id")) and row.get("id") == f"simplify-intern-{meta['simplify_id']}"
            and all(row.get(key) for key in ("title", "location", "posted_date"))
            and row["url"] == row.get("source_url") == form.get("application_url"))


def distinct_jobs(records: list[dict]) -> list[dict]:
    """Browse and public counts have no saved-channel preference."""
    aliases = rbc_aliases(records)
    return [r for r in records if r.get("id") not in aliases] if aliases else records


def redundant_channels(aliases: dict[str, str], matched: Collection[str], preferred: Collection[str] = ()) -> set[str]:
    """Retain a lone saved or surviving channel, preferring the main one on a tie."""
    return {
        alt if main in preferred or alt not in preferred else main
        for alt, main in aliases.items()
        if alt in matched and main in matched
    }


def distinct_alerts(ids: list[str], aliases: dict[str, str]) -> list[str]:
    """Keep the original pending link when only one channel was queued."""
    if not aliases:
        return ids
    redundant = redundant_channels(aliases, set(ids))
    return [oid for oid in ids if oid not in redundant]


# Reviewed against the 2026-12-21 national shard. Only used when one entire
# row is missing, so a pending ID can no longer be checked against its URL.
# Requisition -> general and early Simplify IDs, date, title, location, path.
_REVIEWED = {
    "R-0000194089": (
        "69ea662e-4cd6-4e0a-8d8b-86ff81b8b578", "67821960-0dd1-4ea2-825d-85372cdf51bd",
        "2026-12-14", "Business Intelligence Developer/Engineer Intern - Cdo", "Toronto, ON, Canada",
        "TORONTO-Ontario-Canada/XMLNAME-2027-Summer---CDO--Business-Intelligence-Developer-Engineer-Intern--4-Months-",
    ),
    "R-0000194133": (
        "16d15ac6-d225-49ab-ad07-9e26a2359023", "7e215df8-c691-4a45-a214-65da4cf33023",
        "2026-12-14", "Data Scientist Intern", "Toronto, ON, Canada",
        "TORONTO-Ontario-Canada/XMLNAME-2027-Summer---ECCO--Data-Scientist-Intern--4-Months-",
    ),
    "R-0000194627": (
        "06c97586-77a3-40fd-b95f-215037179d61", "a563bc15-fdbd-43db-8c8e-f016ebd45b55",
        "2026-12-14", "Technology & Operations Developer Co-op - Software Developer", "Montreal, QC, Canada, Toronto, ON, Canada (+3 more)",
        "TORONTO-Ontario-Canada/XMLNAME-2027-Summer-Student-Opportunities-Technology---Operations---Software-Developer--8-Months",
    ),
    "R-0000194759": (
        "47ce0804-1fc3-4a82-a128-e164f7a67789", "7bab0625-8fca-4747-abf8-c663fbc56b1a",
        "2026-12-14", "Wealth Management Data Analyst Intern", "Toronto, ON, Canada, Vancouver, BC, Canada",
        "TORONTO-Ontario-Canada/XMLNAME-2027-Wealth-Management-Summer-Data-Analyst--4-16-months-",
    ),
    "R-0000195042": (
        "87e84734-a277-44ae-9575-c848a06708a5", "de6331fa-0318-4b3d-a48e-de1cad7a8e3a",
        "2026-12-14", "Quantitative Technology Services Co-op - Software Developer", "Montreal, QC, Canada",
        "MONTRAL-Quebec-Canada/XMLNAME-2027-Summer-Capital-Markets-QTS--Software-Developer--Montreal---4-Months",
    ),
    "R-0000195404": (
        "709efec6-ce79-4ae2-92bf-2c32b329f6a4", "bf07495d-51af-4bfa-8cb9-e1a0b8ef439c",
        "2026-12-21", "Quantitative Risk Intern - Group Risk Management", "Toronto, ON, Canada",
        "TORONTO-Ontario-Canada/XMLNAME-2027-Summer---GRM--Quantitative-Risk-Intern--4-Months-",
    ),
}
_REVIEWED_IDS = {f"simplify-intern-{key}" for pair in _REVIEWED.values() for key in pair[:2]}


def alert_replacements(corpus: list[dict], hidden: set[str]) -> dict[str, str]:
    """Resolve a lost channel before both crons filter the queue.

    Each alert stays one ID for the app badge. Never revive the retired row.
    A present but conflicting row always takes precedence over historical IDs.
    """
    present = {row["id"] for row in corpus if row.get("id") in _REVIEWED_IDS}
    replacements = {}
    for req, group in _channels(corpus, live_only=False).items():
        live = [(channel, path, row) for channel, path, row in group
                if row.get("id") not in hidden and _confirmed(row)]
        if len(live) != 1:
            continue
        channel, path, current = live[0]
        if len(group) == 2:
            # The collector retains a closed row with its original job facts.
            other_channel, other_path, other = next(item for item in group if item[2] is not current)
            meta = other.get("metadata") or {}
            if (channel == other_channel or path != other_path or other.get("id") not in hidden
                    or not isinstance(meta, dict) or meta.get("is_active") is not False):
                continue
            prior = {**other, "metadata": dict(meta, is_active=True)}
            prior["metadata"].pop("deactivated_at", None)
            prior["metadata"].pop("deactivation_reason", None)
            if _confirmed(prior) and _facts(prior) == _facts(current):
                replacements[other["id"]] = current["id"]
        elif len(group) == 1 and req in _REVIEWED:
            general, early, posted, title, location, slug = _REVIEWED[req]
            expected, missing = (general, early) if channel == "rbcglobal1" else (early, general)
            old_id = f"simplify-intern-{missing}"
            if (old_id not in present and current["metadata"]["simplify_id"] == expected
                    and path == f"job/{slug}_{req}" and current.get("duration") == "Summer 2027"
                    and current["posted_date"] == posted and current["title"] == title and current["location"] == location):
                replacements[old_id] = current["id"]
    return replacements


def pending_links(ids: list[str], replacements: dict[str, str]) -> list[str]:
    """An older queue can include both links. Keep their first position only."""
    if not replacements:
        return ids
    return list(dict.fromkeys(replacements.get(key, key) for key in ids))

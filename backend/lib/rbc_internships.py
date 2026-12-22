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


def rbc_aliases(records: Iterable[dict]) -> dict[str, str]:
    """Map an alternate listing to its general-channel ID only while both are live."""
    groups = defaultdict(list)
    for row in records:
        if (row.get("organization") != RBC or row.get("source") != "simplify_internships"
                or row.get("source_type") != "internship"):
            continue
        url = row.get("url")
        match = _JOB.fullmatch(url) if isinstance(url, str) else None
        if not match or not target_truth(row).actionable:
            continue
        channel, path, requisition = match.groups()
        groups[requisition].append((channel, path, row))

    aliases = {}
    for group in groups.values():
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

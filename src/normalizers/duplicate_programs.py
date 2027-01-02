"""One row for a program that two lists hold.

A school's own list and UIUC's directory of outside programs often name the
same program, and so do two entries of one list. GIVES_WAY names the row that
leaves the listings and the row that stays: the one with a stated deadline,
else the one that tells a student more. Each pair was checked on the program's
own page on 2027-01-01, or on the two stored rows where the page refuses to be
read. A shared address proves nothing: Caltech's SURF and LIGO rows share a
page and are two programs.

A row gives way only while the other is listed, so a program does not leave
the listings when one list drops it. Of several rows that give way to one,
the first in the table then stays. A passed deadline is no drop: the other
row, which often states no date, stays off until that summer is over, or the
closed program would be listed as open and mailed to saved searches as new.

Usage:
    python3 -m src.normalizers.duplicate_programs          # the committed shards, dry run
    python3 -m src.normalizers.duplicate_programs --save
"""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from datetime import date
from pathlib import Path

from src.collectors.atomic_json import atomic_write_json

from .deactivate_past import DEFAULT_SHARDS_DIR, deactivate_past
from .deadlines import parse_to_date

REASON = "same_program_listed"

# The row that gives way: the row that stays.
GIVES_WAY = {
    # Buffalo's biological sciences REU.
    "buffalo-602b6cbd9f2a": "sro-856440de",
    # Stanford's summer research and Amgen Scholars program (SSRP). The
    # school's row adds housing, meals, travel and class years.
    "sro-8f6e9e3d": "stanford-1a20b2e045cf",
    # Boston University's SURF, which takes students of other schools.
    "sro-2ffeff84": "bu-40d4a1f981c6",
    # Two names of one Lurie Cancer Center application (LYRIC).
    "sro-f56894d8": "northwestern-3dc7e6576197",
    "sro-b5730efa": "northwestern-3dc7e6576197",
    # Carnegie Mellon's software engineering REU (REUSE).
    "ext-cmu-reuse": "sro-26a1762d",
    # Illinois Center for Digital Agriculture REU, twice in the directory.
    "sro-d70014c1": "sro-9f0df0a3",
    # Purdue's SURF, twice in the school's list.
    "purdue-89b8aa8ebe96": "sro-ecf4a6c1",
    "purdue-7dc8e5d17382": "sro-ecf4a6c1",
    # Virginia Tech's cardioSURF, twice in the directory.
    "sro-ef210189": "sro-03a3a507",
    # The IoT4Ag center's REU.
    "purdue-02b66a9be672": "sro-4658de3f",
    # Penn: SUMR, the LRSM REU and the MindCORE fellowship.
    "sro-f32d8455": "upenn-5ab51a79e4ca",
    "sro-473859d5": "upenn-3e0d8305b921",
    "sro-d9e44620": "upenn-7e77b542b96c",
    # Minnesota's life sciences program (LSSURP).
    "umn-ac2a3b9e3f6f": "sro-a944f14b",
    # Utah's SPUR.
    "utah-9771610f9acc": "sro-32c7b657",
    # NCSA's FoDOMMaT REU.
    "sro-ba8396f6": "ext-uiuc-ncsa-reu",
    # Amgen Scholars at UCLA, Caltech and Harvard. Caltech's page gives
    # another amount than the directory, here and for WAVE.
    "ucla-286b2c69f566": "sro-f218f6ee",
    "sro-f61e07ae": "caltech-48b045953ced",
    "harvard-93d80fddd135": "sro-6d12ad79",
    "sro-2dc0f649": "caltech-10a72fe6c812",
    # The Nebraska Summer Research Program.
    "unl-89ab46778cf6": "sro-41f70f26",
    # Texas A&M San Antonio's INSPIRE, twice in the directory.
    "sro-7840519b": "sro-ba9f844f",
    # The Triangle Universities Nuclear Laboratory REU.
    "sro-5c25b914": "duke-f4097301d93f",
    # Rutgers: RISE and the DIMACS REU.
    "rutgers-9992b0ada588": "sro-d1d96bb4",
    "sro-1efd184e": "rutgers-5083e6bec6c5",
    # Georgia Tech's SURE.
    "gatech-8601ced6d666": "sro-dd9ba875",
    # Johns Hopkins' AI-CARE REU.
    "jhu-1810000f4a08": "sro-0d155cd5",
    # Colorado State's molecular bioscience REU.
    "colostate-09e6d4698987": "sro-823b57f5",
    # Stanford Engineering's SURF.
    "ext-stanford-surf": "sro-8afbafc6",
}


# Rows that stay whose date is not the last day to apply. Purdue's page:
# "Priority Deadline January 15, 2027 (rolling after)".
OPEN_AFTER_THE_DATE = frozenset({"sro-ecf4a6c1"})


def _closed_this_season(row: dict, today: date) -> bool:
    """Whether ``row`` is off because its deadline passed, and the summer it was
    for is not over. A deadline from August on is for the next summer."""
    metadata = row.get("metadata") or {}
    # A campus collector keeps such a row off and drops the reason.
    if (row["id"] in OPEN_AFTER_THE_DATE or metadata.get("is_active") is not False
            or metadata.get("deactivation_reason") not in (None, "deadline_passed")):
        return False
    closed = parse_to_date(row.get("deadline"))
    return closed is not None and closed < today < date(closed.year + (closed.month >= 8), 8, 1)


def _states_no_date(row: dict) -> bool:
    return not row.get("deadline") or row.get("deadline_is_estimate") is True


def show_again(opps: list[dict]) -> dict[str, str]:
    """List every row ``hide`` took off, and return the day each left.

    A refresh starts with this, so its collectors and retirement passes treat
    these rows as they do any other. A pair taken out of the table is listed
    again for good.
    """
    since = {}
    for opp in opps:
        metadata = opp.get("metadata") or {}
        if metadata.get("deactivation_reason") == REASON:
            since[opp["id"]] = metadata.pop("deactivated_at")
            del metadata["deactivation_reason"], metadata["duplicate_of"]
            metadata["is_active"] = True
    return since


def hide(opps: list[dict], since: dict[str, str], today: date | None = None) -> int:
    """Take each listed row whose program stays listed in another row, or
    closed there this season, off the listings, under the day in ``since``
    when it left before. Returns how many."""
    today = today or date.today()
    programs: dict[str, list[str]] = {}
    for gives_way, stays in GIVES_WAY.items():
        programs.setdefault(stays, [stays]).append(gives_way)
    involved = {*GIVES_WAY, *programs}
    stored = {opp["id"]: opp for opp in opps if opp.get("id") in involved}
    hidden = 0
    for stays, program in programs.items():
        rows = [stored[oid] for oid in program
                if oid in stored and (stored[oid].get("metadata") or {}).get("is_active") is not False]
        if stays in stored and _closed_this_season(stored[stays], today):
            # A row with a date of its own is listed: that date is still ahead.
            rows.sort(key=_states_no_date)
            if all(map(_states_no_date, rows)):
                rows.insert(0, stored[stays])
        for row in rows[1:]:
            row["metadata"].update(
                is_active=False, deactivated_at=since.get(row["id"]) or today.isoformat(),
                deactivation_reason=REASON, duplicate_of=rows[0]["id"])
            hidden += 1
    return hidden


def left_their_list(opps: list[dict]) -> list[str]:
    """The ids of the table that no list holds any more.

    The directory makes an id from a page address that follows the title. A
    program it renames comes back under an id the table does not know, beside
    the row that gave way.
    """
    held = {opp.get("id") for opp in opps
            if (opp.get("metadata") or {}).get("deactivation_reason") != "no_longer_listed"}
    return sorted({*GIVES_WAY, *GIVES_WAY.values()} - held)


def settle_shards(shards_dir: Path | None = None, today: date | None = None, *, save: bool = False) -> list[str]:
    """Do both over the committed shards, and return the ids whose listing changed.

    The two rows of a pair are often in two files, and a refresh writes only
    its own. A row listed again past its own deadline is retired for that.
    """
    involved = {*GIVES_WAY, *GIVES_WAY.values()}
    files, rows = {}, []
    for path in sorted((shards_dir or DEFAULT_SHARDS_DIR).glob("*.json")):
        records = json.loads(path.read_text(encoding="utf-8"))
        here = [row for row in records if row.get("id") in involved
                or (row.get("metadata") or {}).get("deactivation_reason") == REASON]
        if here:
            files[path] = (records, here)
            rows += here
    before = {row["id"]: deepcopy(row["metadata"]) for row in rows}
    since = show_again(rows)
    deactivate_past([row for row in rows if row["id"] in since], today)
    hide(rows, since, today)
    changed = {row["id"] for row in rows if row["metadata"] != before[row["id"]]}
    for path, (records, here) in files.items() if save else ():
        if any(row["id"] in changed for row in here):
            atomic_write_json(path, records, indent=None, separators=(",", ":"))
    return sorted(changed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Write the changed shards")
    args = parser.parse_args()
    for record_id in settle_shards(save=args.save):
        print(record_id)

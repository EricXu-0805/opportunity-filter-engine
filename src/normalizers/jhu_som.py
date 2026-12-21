"""Repair social-link tails in the Johns Hopkins medical school seed."""

import re

# The frozen harvest sometimes ended in the next heading or part of its
# URL. Retain only the literal rank and department already in the seed.
_SEED_TITLE = re.compile(
    r"((?:Assistant|Associate) Professor of [A-Za-z][A-Za-z -]*) "
    r"(?:LinkedIn(?: https://www\.linkedin\.com/in/[\w-]+)?|X Profile https://x\.com/[\w-]+)"
)


def clean_som_seed_title(title: str) -> str:
    match = _SEED_TITLE.fullmatch(title)
    return match[1] if match else title


def normalize_som_seed_title(row: dict) -> None:
    """Use the same correction on new seed reads and already stored records."""
    if (row.get("source") != "jhu_faculty" or row.get("school") != "jhu"
            or row.get("source_type") != "faculty_research"
            or not str(row.get("id")).startswith("faculty-jhu-som-")
            or not str(row.get("url")).startswith("https://profiles.hopkinsmedicine.org/provider/")):
        return
    meta = row.get("metadata")
    if (not isinstance(meta, dict) or meta.get("verification_scope") != "curated"
            or not meta.get("curated") or meta.get("manually_reviewed") or meta.get("faculty_title_observation")):
        return
    title = meta.get("faculty_title")
    if not isinstance(title, str) or (clean := clean_som_seed_title(title)) == title:
        return
    meta["faculty_title"] = clean
    # Only change the collector's own introductory sentence. Leave source
    # quotes, research, contact evidence and observation dates alone.
    prefix = f"Faculty research profile for {title} {row.get('pi_name')} "
    for fields, key in ((row, "description_raw"), (row, "description_clean"),
                        (row.get("eligibility"), "eligibility_text_raw")):
        text = fields.get(key) if isinstance(fields, dict) else None
        if isinstance(text, str) and text.startswith(prefix):
            fields[key] = text.replace(title, clean, 1)

"""Reviewed active Vanderbilt assignments after the FRIT and THTR mergers."""

from __future__ import annotations

from typing import NamedTuple


class MergedProfile(NamedTuple):
    old_department: str
    old_name: str
    old_url: str
    name: str
    url: str
    directory_url: str
    department: str


class MergedUnit(NamedTuple):
    old_department: str
    previous: str
    current: str
    department: str
    container: str
    heading: str

    @property
    def directory_url(self) -> str:
        return f"https://as.vanderbilt.edu/{self.current}/people/faculty/"


MERGED_UNITS = {
    "FRIT": MergedUnit("Department of French & Italian", "french-italian", "romance-languages",
                        "Department of Romance Languages, Cultures, and Diasporas", "Faculty", "Faculty"),
    "THTR": MergedUnit("Department of Theatre", "theatre", "cinema-media-arts-theatre",
                        "Department of Cinema, Media Arts, and Theatre", "cma-theatre-faculty", "Primary Faculty"),
}


def _profile(short: str, name: str, slug: str, *, old_name: str = "", old_slug: str = "") -> MergedProfile:
    unit = MERGED_UNITS[short]
    return MergedProfile(
        unit.old_department, old_name or name, f"https://as.vanderbilt.edu/{unit.previous}/bio/{old_slug or slug}",
        name, f"https://as.vanderbilt.edu/{unit.current}/bio/{slug}/", unit.directory_url, unit.department,
    )


# Reviewed against the two primary directories on 2026-12-22. These are
# identity mappings, never fallback sightings, inferred ranks or mailboxes.
MERGED_DIRECTORY_PROFILES = {
    "faculty-vanderbilt-frit-c601201f": _profile(
        "FRIT", "Robert Franklin Barsky", "robert-barsky", old_name="Robert Barsky",
    ),
    "faculty-vanderbilt-frit-60ba05f3": _profile("FRIT", "Lisa Blomquist", "lisa-blomquist"),
    "faculty-vanderbilt-frit-e7199b52": _profile("FRIT", "Nathalie Debrauwere-Miller", "debrauwere-miller"),
    "faculty-vanderbilt-frit-70954a5f": _profile("FRIT", "Nathalie Dieu-Porter", "dieu-porter"),
    "faculty-vanderbilt-frit-c7e0d427": _profile("FRIT", "Alexis Finet", "alexis-finet"),
    "faculty-vanderbilt-frit-1f34620e": _profile("FRIT", "William Franke", "william-franke"),
    "faculty-vanderbilt-frit-78389805": _profile("FRIT", "Susan Kevra", "kevra-susan"),
    "faculty-vanderbilt-frit-dd116468": _profile("FRIT", "Anna Marra", "anna-marra"),
    "faculty-vanderbilt-frit-0fe98993": _profile("FRIT", "Andrea Mirabile", "andrea-mirabile"),
    "faculty-vanderbilt-frit-1b8a8729": _profile("FRIT", "Letizia Modena", "modena-letizia"),
    "faculty-vanderbilt-frit-3b105cac": _profile("FRIT", "Lynn Ramey", "lynn-ramey", old_slug="lynn-t-ramey"),
    "faculty-vanderbilt-frit-0551a846": _profile("FRIT", "Raisa Rexer", "raisa-rexer"),
    "faculty-vanderbilt-frit-9f9cd470": _profile("FRIT", "Honorine Rouiller", "honorine-rouiller"),
    "faculty-vanderbilt-frit-75ef3e04": _profile("FRIT", "Elena Sergio", "elena-sergio"),
    "faculty-vanderbilt-frit-2268415f": _profile("FRIT", "Holly Tucker", "holly-tucker", old_slug="tucker-holly"),
    "faculty-vanderbilt-thtr-3037e100": _profile("THTR", "Hannah Chalman", "hannah-chalman"),
    "faculty-vanderbilt-thtr-8ad69ecf": _profile("THTR", "Ibby Cizmar", "ibby-cizmar"),
    "faculty-vanderbilt-thtr-cc9ba129": _profile("THTR", "Christin Essin", "christin-essin"),
    "faculty-vanderbilt-thtr-15cda9fb": _profile("THTR", "Liz Haynes", "liz-haynes"),
    "faculty-vanderbilt-thtr-c50c8f2c": _profile("THTR", "Rosalind Isquith", "rosalind-isquith"),
    "faculty-vanderbilt-thtr-b87a9df6": _profile("THTR", "Claire Sisco King", "claire-king"),
    "faculty-vanderbilt-thtr-90cadc34": _profile("THTR", "Krista Knight", "krista-knight"),
    "faculty-vanderbilt-thtr-f85c54df": _profile("THTR", "Leah Lowe", "leah-lowe"),
    "faculty-vanderbilt-thtr-9d0cff54": _profile("THTR", "Kristyl Tift", "kristyl-tift"),
}

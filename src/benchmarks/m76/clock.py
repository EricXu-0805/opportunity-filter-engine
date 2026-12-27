"""Frozen evaluation date for reproducible rankings.

The ranker and the evidence layer read the calendar (deadline countdowns, passed
deadlines, listing closure, program start dates, seasonal lift). Two runs on
different days can therefore rank differently, so a benchmark pins ``as_of``.

``frozen_evaluation_date`` patches the module-level ``date`` name in the ranker,
``src.evidence._today``, and the module-level ``datetime`` name in the modules
that compare an exact instant (program cutoffs, URAP windows, contact stamps),
for the duration of a ``with`` block, and restores them on exit. ``datetime.now``
then returns the last microsecond of ``as_of`` in UTC: the ranker judges a
contact stamp at the end of the day, so a cutoff that falls during ``as_of``
counts as passed and a stamp dated after ``as_of`` is refused. It does not edit any production file, is not reachable from the
API, and refuses re-entry. It is NOT thread-safe: use it only in the benchmark
process.

``scan_clock_calls`` is the drift guard. It lists every calendar read in the
ranking path so a test can fail when someone adds one this module does not patch.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import importlib
import re
import threading
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# Modules whose module-level ``date`` name is replaced inside the block.
DATE_PATCH_MODULES = ("src.matcher.ranker",)
# Modules whose module-level ``datetime`` name is replaced inside the block.
DATETIME_PATCH_MODULES = (
    "src.evidence",
    "src.urap_windows",
    "src.contact_instructions",
    "backend.lib.contact_visibility",
)
# Functions replaced inside the block, as (module, attribute).
FUNCTION_PATCHES = (("src.evidence", "_today"),)

# Files the ranking path reads the calendar from. Kept explicit so that a new
# calendar read in any of them shows up in ``scan_clock_calls``.
RANKING_PATH_FILES = (
    "src/matcher/ranker.py",
    "src/matcher/config.py",
    "src/matcher/embeddings.py",
    "src/matcher/experience_fit.py",
    "src/evidence.py",
    "src/program_windows.py",
    "src/reviewed_program_pairs.py",
    "src/urap_windows.py",
    "src/contact_instructions.py",
    "backend/lib/contact_visibility.py",
    "backend/lib/rbc_internships.py",
    "backend/lib/target_actionability.py",
    "backend/lib/release_scope.py",
)

_CLOCK_RE = re.compile(r"\b(date\.today\(\)|datetime\.now\(|datetime\.utcnow\(|time\.time\(\)|_today\(\))")

_lock = threading.Lock()
_active = False


class ClockError(RuntimeError):
    pass


def _frozen_date_class(as_of: _dt.date) -> type:
    real_date = _dt.date

    class _Meta(type(real_date)):  # type: ignore[misc]
        def __instancecheck__(cls, obj):  # isinstance(real_date_obj, FrozenDate) stays True
            return isinstance(obj, real_date)

        def __subclasscheck__(cls, sub):
            return issubclass(sub, real_date)

    class FrozenDate(real_date, metaclass=_Meta):
        @classmethod
        def today(cls):
            return as_of

    return FrozenDate


def frozen_instant(as_of: _dt.date) -> _dt.datetime:
    """The moment ``datetime.now`` reports inside the block: the end of ``as_of``, UTC."""
    return _dt.datetime.combine(as_of, _dt.time.max, _dt.UTC)


def _frozen_datetime_class(as_of: _dt.date) -> type:
    real = _dt.datetime
    instant = frozen_instant(as_of)

    class _Meta(type(real)):  # type: ignore[misc]
        def __instancecheck__(cls, obj):
            return isinstance(obj, real)

        def __subclasscheck__(cls, sub):
            return issubclass(sub, real)

    class FrozenDatetime(real, metaclass=_Meta):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz is not None else instant.astimezone().replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return instant.replace(tzinfo=None)

    return FrozenDatetime


@contextlib.contextmanager
def frozen_evaluation_date(as_of: _dt.date) -> Iterator[_dt.date]:
    """Pin the calendar the ranking path reads to ``as_of`` for this block."""
    global _active
    if not isinstance(as_of, _dt.date) or isinstance(as_of, _dt.datetime):
        raise ClockError("as_of must be a datetime.date")
    with _lock:
        if _active:
            raise ClockError("frozen_evaluation_date is not re-entrant")
        _active = True
    saved: list[tuple[object, str, object]] = []
    try:
        frozen = _frozen_date_class(as_of)
        for name in DATE_PATCH_MODULES:
            module = importlib.import_module(name)
            if getattr(module, "date", None) is not _dt.date:
                raise ClockError(f"{name}.date is not datetime.date; the patch target moved")
            saved.append((module, "date", module.date))
            module.date = frozen
        frozen_datetime = _frozen_datetime_class(as_of)
        for name in DATETIME_PATCH_MODULES:
            module = importlib.import_module(name)
            if getattr(module, "datetime", None) is not _dt.datetime:
                raise ClockError(f"{name}.datetime is not datetime.datetime; the patch target moved")
            saved.append((module, "datetime", module.datetime))
            module.datetime = frozen_datetime
        for name, attr in FUNCTION_PATCHES:
            module = importlib.import_module(name)
            original = getattr(module, attr, None)
            if not callable(original):
                raise ClockError(f"{name}.{attr} is missing; the patch target moved")
            saved.append((module, attr, original))
            setattr(module, attr, lambda: as_of)
        yield as_of
    finally:
        for module, attr, original in reversed(saved):
            setattr(module, attr, original)
        with _lock:
            _active = False


def scan_clock_calls(repo_root: Path = REPO_ROOT) -> list[tuple[str, int, str]]:
    """Every calendar read in the ranking path: (relative file, line, text)."""
    found: list[tuple[str, int, str]] = []
    for rel in RANKING_PATH_FILES:
        path = repo_root / rel
        if not path.exists():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if _CLOCK_RE.search(line):
                found.append((rel, number, stripped))
    return found

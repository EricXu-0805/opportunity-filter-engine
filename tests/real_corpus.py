"""Read-only input shared by the integration and matcher tests."""

import json
from functools import cache
from pathlib import Path

import pytest


@cache
def real_corpus() -> list[dict]:
    # The assembled file exceeds 400 MB. Keep one parsed copy for both suites.
    # A test that needs to edit a record must copy it first.
    path = Path(__file__).resolve().parents[1] / "data" / "processed" / "opportunities.json"
    if not path.exists():
        pytest.skip("No processed data file")
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    return data["opportunities"] if isinstance(data, dict) and "opportunities" in data else data

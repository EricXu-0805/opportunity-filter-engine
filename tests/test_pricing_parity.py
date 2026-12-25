"""The prices a student is shown are the prices an order is written at.

frontend/src/lib/pricing.ts is what the pricing and order pages display.
backend/lib/payments.py PACKAGE_CATALOG is what POST /api/orders writes and
what the operator's confirm step checks. Nothing at run time compares the two,
so this does.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.lib import payments

PRICING_TS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib" / "pricing.ts"

_PACKAGE = re.compile(
    r"\{\s*id:\s*'(?P<id>[a-z_]+)',\s*amountCents:\s*(?P<amount>\d+),"
    r"\s*currency:\s*'(?P<currency>[a-z]+)',\s*labs:\s*(?P<labs>\d+)\s*\}"
)


def _shown() -> dict[str, dict[str, object]]:
    source = PRICING_TS.read_text(encoding="utf-8")
    listed = source.split("export const PACKAGES", 1)[1].split("];", 1)[0]
    return {
        m["id"]: {"amount_cents": int(m["amount"]), "currency": m["currency"]}
        for m in _PACKAGE.finditer(listed)
    }


def test_the_page_shows_every_package_at_the_price_the_server_writes():
    shown = _shown()
    assert shown, "no package read from pricing.ts: the list changed shape"
    assert shown == payments.PACKAGE_CATALOG


def test_every_package_in_the_list_is_read():
    # One entry per `id:` in the list, so an entry the pattern cannot read
    # fails here and is not silently left out of the comparison above.
    source = PRICING_TS.read_text(encoding="utf-8")
    listed = source.split("export const PACKAGES", 1)[1].split("];", 1)[0]
    assert listed.count("id:") == len(_shown())

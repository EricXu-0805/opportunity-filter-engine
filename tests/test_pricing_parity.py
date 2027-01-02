"""The prices a student is shown are the prices an order is written at.

frontend/src/lib/pricing.ts is what the pricing and order pages display.
backend/lib/payments.py PACKAGE_CATALOG is what POST /api/orders writes and
what the operator's confirm step checks. Nothing at run time compares the two,
so this does. The same goes for the note: the order page stops the student at
the length the server refuses, and takes out of a pasted note the characters
the server refuses. And for what an account gets free each month, which the
sign-in window states and backend/lib/ai_pricing.py decides.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.lib import ai_pricing, payments
from backend.routes import orders

FRONTEND = Path(__file__).resolve().parents[1] / "frontend" / "src"
PRICING_TS = FRONTEND / "lib" / "pricing.ts"
ORDER_CLIENT_TSX = FRONTEND / "app" / "order" / "OrderClient.tsx"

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


def test_the_order_page_stops_the_note_at_the_length_the_server_refuses():
    source = ORDER_CLIENT_TSX.read_text(encoding="utf-8")
    declared = re.findall(r"export const MAX_ORDER_NOTE_CHARACTERS = (\d+);", source)
    assert declared == [str(orders.MAX_ORDER_NOTE_CHARACTERS)]
    # The textarea counts UTF-16 units and the server counts code points, so
    # the page's limit is never the looser of the two.
    assert "maxLength={MAX_ORDER_NOTE_CHARACTERS}" in source


def _character_class(source: str, name: str) -> re.Pattern[str]:
    declared = re.findall(rf"const {name} = /(\[[^\]/]+\])/g;", source)
    assert len(declared) == 1, f"{name} is not one character class: {declared}"
    # `\uXXXX` and ranges mean the same in a Python pattern.
    return re.compile(declared[0])


def test_the_order_page_takes_out_of_a_note_exactly_what_the_server_refuses():
    # A note the page sends and the server refuses is "something went wrong,
    # try again" for a student who pasted from a word processor, every time.
    source = ORDER_CLIENT_TSX.read_text(encoding="utf-8")
    made_breaks = _character_class(source, "NOTE_BREAKS")
    dropped = _character_class(source, "NOTE_CONTROLS")
    for code_point in range(0x3000):
        character = chr(code_point)
        refused = bool(orders._NOTE_CONTROL_RE.search(character))
        handled = bool(made_breaks.search(character) or dropped.search(character))
        assert refused == handled, f"U+{code_point:04X}: server refuses={refused}, page handles={handled}"
    # What the page writes in their place is itself accepted.
    assert not orders._NOTE_CONTROL_RE.search("\n")
    assert "note.replace(NOTE_BREAKS, '\\n').replace(NOTE_CONTROLS, '')" in source


def test_the_sign_in_window_states_the_free_allowance_the_server_gives():
    emails, resumes, edits = ai_pricing.GIFT_EMAILS_PER_MONTH, ai_pricing.GIFT_RESUMES_PER_MONTH, ai_pricing.INCLUDED_EDITS
    stated = {
        "en": f"{emails} email drafts, each with {edits} AI edits, and {resumes} tailored résumé free every month.",
        "zh": f"每月免费写 {emails} 封邮件（每封可让 AI 修改 {edits} 次）和 {resumes} 份简历。",
    }
    for locale, allowance in stated.items():
        source = (FRONTEND / "i18n" / f"{locale}.ts").read_text(encoding="utf-8")
        line, = re.findall(r"sublineAi: '([^']+)'", source)
        assert line.endswith(allowance), locale

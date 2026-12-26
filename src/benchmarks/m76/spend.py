"""Spend control and cost estimation for the annotation instrument.

``SpendGuard`` is a CLIENT-SIDE hard stop: before every request it computes the
WORST-CASE cost (estimated input tokens plus the full ``max_tokens`` as output,
since thinking tokens are billed as output and bounded by ``max_tokens``) and
refuses the call if recorded spend plus that worst case would pass the limit.
After each call it records the ACTUAL usage. The ledger is an append-only file in
the private directory, so the limit holds across processes and restarts.

A client-side guard cannot stop a bug that bypasses it, so it is a second
control, not the only one: the runbook also requires a dedicated API key with a
provider-side spend limit (verify the exact setting in the Anthropic Console).

Prices are the first-party API rates from the API reference cached 2026-10-06.
They must be re-verified before any spending; ``PRICES_AS_OF`` is printed in every
estimate so a stale table is visible.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path

PRICES_AS_OF = "2026-10-06 (API reference cache; verify before spending)"
# model id -> (input $/1M tokens, output $/1M tokens). Cache-read discounts are ignored (conservative).
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-1": (10.00, 50.00),
}
CHARS_PER_TOKEN = 3.5  # conservative: real text is usually ~4 chars/token


class SpendError(RuntimeError):
    pass


def approx_tokens(text: str) -> int:
    """A conservative local estimate. Exact counts need the API's count_tokens endpoint."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def call_cost(model: str, input_tokens: int, output_tokens: int, prices: Mapping[str, tuple[float, float]] = PRICES) -> float:
    if model not in prices:
        raise SpendError(f"no price for model {model!r}; refusing to estimate or spend")
    price_in, price_out = prices[model]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


class SpendGuard:
    """Refuses a call whose worst case would exceed the limit; records actual usage."""

    def __init__(
        self,
        limit_usd: float,
        ledger_path: Path | str,
        prices: Mapping[str, tuple[float, float]] = PRICES,
    ) -> None:
        if not isinstance(limit_usd, int | float) or not math.isfinite(limit_usd) or limit_usd <= 0:
            raise SpendError("an explicit positive spending limit in USD is required")
        self.limit_usd = float(limit_usd)
        self.ledger_path = Path(ledger_path)
        self.prices = dict(prices)
        self.stop_marker = self.ledger_path.with_suffix(".STOP")

    def spent_usd(self) -> float:
        if not self.ledger_path.exists():
            return 0.0
        total = 0.0
        for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                total += float(json.loads(line)["actual_usd"])
        return total

    def worst_case_usd(self, model: str, est_input_tokens: int, max_output_tokens: int) -> float:
        return call_cost(model, est_input_tokens, max_output_tokens, self.prices)

    def authorize(self, model: str, est_input_tokens: int, max_output_tokens: int) -> float:
        """Raise unless ``spent + worst case <= limit``. Returns the worst case authorised."""
        if self.stop_marker.exists():
            raise SpendError(f"spend stop marker present ({self.stop_marker}); a previous call exceeded the limit")
        worst = self.worst_case_usd(model, est_input_tokens, max_output_tokens)
        spent = self.spent_usd()
        if spent + worst > self.limit_usd:
            raise SpendError(
                f"refused: spent ${spent:.4f} + worst case ${worst:.4f} would exceed the ${self.limit_usd:.2f} limit"
            )
        return worst

    def record(self, model: str, input_tokens: int, output_tokens: int, *, label: str = "") -> float:
        """Append actual usage. Writes the stop marker if the limit is now exceeded."""
        actual = call_cost(model, input_tokens, output_tokens, self.prices)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "model": model, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "actual_usd": round(actual, 6), "label": label,
        }
        with open(self.ledger_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        if self.spent_usd() > self.limit_usd:
            self.stop_marker.write_text("limit exceeded\n", encoding="utf-8")
        return actual


def estimate_run(
    *,
    model: str,
    calls: int,
    system_tokens: int,
    packet_tokens: int,
    output_tokens: int,
    prices: Mapping[str, tuple[float, float]] = PRICES,
) -> dict[str, float | int | str]:
    """Estimated cost of ``calls`` identical requests. Inputs are assumptions, shown with the result."""
    per_call = call_cost(model, system_tokens + packet_tokens, output_tokens, prices)
    return {
        "model": model, "calls": calls, "input_tokens_per_call": system_tokens + packet_tokens,
        "output_tokens_per_call": output_tokens, "usd_per_call": round(per_call, 4),
        "usd_total": round(per_call * calls, 2), "prices_as_of": PRICES_AS_OF,
    }

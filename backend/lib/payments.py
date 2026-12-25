"""Thin payment-channel adapter for the concierge flow.

Only ``manual`` is implemented: the user scans a static QR code, claims
payment in the app, and the operator confirms by hand (admin confirm
endpoint → :func:`confirm_order`). The other channels raise until their
real-world prerequisites are met:

- wechat: WeChat Pay merchant onboarding requires a registered business
  entity (LLC) and, for a mainland-hosted checkout page, ICP filing.
- alipay: Alipay open-platform merchant account likewise requires a
  business license (LLC; ICP considerations for mainland hosting).
- stripe: Stripe US account activation requires an SSN/ITIN — blocked
  until the fall LLC.
"""

from __future__ import annotations

from datetime import UTC, datetime

from backend.lib.release_scope import feature_enabled

CHANNELS = ("manual", "wechat", "alipay", "stripe")

# The authoritative price catalog. The browser mirrors these values for display
# (frontend/src/lib/pricing.ts; tests/test_pricing_parity.py holds the two
# together). The order route writes a pending row at these values, and the
# operator confirm step checks the row against them again, so no client and no
# row from before migration 026 can carry its own price or currency.
PACKAGE_CATALOG: dict[str, dict[str, object]] = {
    "single_email": {"amount_cents": 990, "currency": "usd"},
    "full_package": {"amount_cents": 4900, "currency": "usd"},
}

_UNIMPLEMENTED = "channel '{0}' is not integrated yet — see module docstring for prerequisites"


def _require_manual(channel: str) -> None:
    if channel not in CHANNELS:
        raise ValueError(f"unknown payment channel: {channel}")
    if channel != "manual":
        raise NotImplementedError(_UNIMPLEMENTED.format(channel))
    # The manual channel IS the QR: the student pays by scanning a static code.
    # That code names a receiving account, so this stays gated separately from
    # `payments` — switching payments on first must not start minting orders
    # against an account nobody has confirmed.
    if not feature_enabled("concierge_pay_qr"):
        raise NotImplementedError(
            "the manual channel is the scan-a-QR flow, and concierge_pay_qr is "
            "not accepted for this release"
        )


def create_order(
    channel: str,
    *,
    device_id: str,
    package: str,
    amount_cents: int,
    currency: str = "usd",
    note: str | None = None,
) -> dict:
    """Row values for a new pending order on the given channel."""
    _require_manual(channel)
    if amount_cents <= 0:
        raise ValueError("amount_cents must be positive")
    return {
        "device_id": device_id,
        "package": package,
        "amount_cents": amount_cents,
        "currency": currency,
        "channel": channel,
        "status": "pending",
        "note": note,
    }


def order_matches_catalog(order: dict) -> bool:
    """True only for a manual order whose immutable offer is canonical."""
    package = order.get("package")
    offer = PACKAGE_CATALOG.get(package) if isinstance(package, str) else None
    return bool(
        offer
        and order.get("channel") == "manual"
        and order.get("amount_cents") == offer["amount_cents"]
        and order.get("currency") == offer["currency"]
    )


def confirm_order(channel: str, order: dict) -> dict:
    """Fields to persist when the operator confirms payment was received."""
    _require_manual(channel)
    if not order_matches_catalog(order):
        raise ValueError("order does not match the authoritative package catalog")
    return {"status": "paid", "paid_at": datetime.now(UTC).isoformat()}


def handle_webhook(channel: str, payload: dict) -> dict:
    """Manual has no webhook; real channels get one when integrated."""
    if channel == "manual":
        raise NotImplementedError("manual channel has no webhook")
    _require_manual(channel)
    raise AssertionError("unreachable")

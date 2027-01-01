"""GET /ai-usage: what is left of the caller's AI allowance, and their latest actions."""

from __future__ import annotations

from fastapi import APIRouter, Header, Response

from backend.lib import ai_ledger

router = APIRouter()


@router.get("/ai-usage")
async def ai_usage(response: Response, authorization: str | None = Header(default=None)):
    """``{"enabled": false}`` for anyone while the ledger is off; signed-in accounts only once it is on."""
    response.headers["Cache-Control"] = "private, no-store"
    return await ai_ledger.summary(authorization)

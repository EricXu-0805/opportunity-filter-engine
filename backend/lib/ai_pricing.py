"""What an account gets and what a writing action costs: every number of the AI ledger.

``backend/lib/ai_ledger.py`` passes these to the database functions, which hold
none of their own. Money is integer US cents.
"""

from __future__ import annotations

from typing import Literal

# email, resume and edit are paid for from the account's allowance. The two
# free classes never touch the ledger; free_signed_in also needs an account.
AIClass = Literal["email", "resume", "edit", "free_signed_in", "free_no_signin"]

# Every task a caller can name to llm.model_for.
TASK_CLASSES: dict[str, AIClass] = {
    "cold_email": "email",
    "cold_email_review": "email",
    "tailor": "resume",
    "tailor_review": "resume",
    "extract": "resume",
    "interest_topics": "free_no_signin",
    "match_order": "free_no_signin",
}

# Every route that can reach a model.
ROUTE_CLASSES: dict[str, AIClass] = {
    "/api/cold-email": "email",
    "/api/cold-email/stream": "email",
    "/api/cold-email/refine": "edit",
    "/api/tailor": "resume",
    "/api/tailor/extract-bullets": "resume",
    "/api/tailor/structure": "resume",
    "/api/tailor/renovate": "resume",
    "/api/tailor/full-target/suggestions": "resume",
    "/api/tailor/full-target/selection-plan": "resume",
    "/api/tailor/bullet": "edit",
    "/api/import-url": "free_no_signin",
    "/api/import-text": "free_no_signin",
    "/api/opportunities/{opportunity_id}/chat": "free_no_signin",
    "/api/matches": "free_no_signin",
    "/api/matches/view": "free_no_signin",
    "/api/matches/{opportunity_id}/explain": "free_no_signin",
}

# The kind of charged action an edit route works on.
EDIT_PARENTS: dict[str, AIClass] = {
    "/api/cold-email/refine": "email",
    "/api/tailor/bullet": "resume",
}

GIFT_EMAILS_PER_MONTH = 3
GIFT_RESUMES_PER_MONTH = 1
INCLUDED_EDITS = 3
PRICE_CENTS: dict[AIClass, int] = {"email": 80, "resume": 80, "edit": 10}

# Well past the longest request (MULTI_LLM_TIMEOUT_SECONDS, 180 by default).
HOLD_SECONDS = 600

# Requests an action still serves free once it is charged. An email or an edit
# is re-run twice, for an answer that was lost on the way and a re-run that
# fails: a re-run is spent whatever comes of it. A résumé's remaining
# steps and batches share its one action: free for 24 hours after the charge,
# with 40 requests in all, those before the charge included.
FREE_RUNS: dict[AIClass, int | None] = {"email": 2, "resume": None, "edit": 2}
RESUME_FREE_HOURS = 24
RESUME_RUNS = 40
# Résumé actions an account may open in one UTC day and never be charged for.
UNCHARGED_RESUMES_PER_DAY = 10

# A shorter text is not a draft to edit: the "edit" would write a whole email.
# Low on purpose: "shorter" can leave under 30 words of a real one.
MIN_EDIT_WORDS = 15

RECENT_ACTIONS_SHOWN = 50

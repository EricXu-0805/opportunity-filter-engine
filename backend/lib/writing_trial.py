"""Cold-email settings one operated account can ask for, to compare drafts blind.

A request that names an arm in ``X-Writing-Trial`` gets it only when GoTrue
says the caller is the trial account; for everyone else the header is ignored
and the answer is the ordinary one. The account is named by the SHA-256 of its
uid, a random UUID. ``OFE_AI_LEDGER=trial`` uses the same account; once the
comparison is settled the arms go and ``is_trial_account`` stays for that.
"""

from __future__ import annotations

import hashlib
import hmac
from contextvars import ContextVar
from dataclasses import dataclass

_TRIAL_UID_SHA256 = "71b982a33074ecbd4dd43a6bd2d179491451dc307df131be946bc5de8e0acf20"


@dataclass(frozen=True)
class WritingArm:
    drafts: int | None = None
    review_model: str | None = None


WRITING_ARMS: dict[str, WritingArm] = {
    # Production settings, with the usage header.
    "current": WritingArm(),
    "one_draft": WritingArm(drafts=1),
    "light_review": WritingArm(review_model="anthropic/claude-haiku-5.5"),
}

ACTIVE_ARM: ContextVar[WritingArm | None] = ContextVar("ofe_writing_arm", default=None)


def is_trial_account(uid: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(uid.encode()).hexdigest(), _TRIAL_UID_SHA256)


def trial_arm(name: str | None, uid: str | None) -> WritingArm | None:
    return WRITING_ARMS.get(name) if name and uid and is_trial_account(uid) else None

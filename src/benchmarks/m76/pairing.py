"""Opaque pair ids.

``pair_id`` is an HMAC of (profile id, opportunity id) under a private secret, so
an id carries no profile, opportunity, stratum or rank information and cannot be
recomputed without the secret. The secret lives in the private directory and is
never committed.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from .private_guard import PrivateDir, PrivateDirError, private_path

SECRET_FILE = "pair_id_secret.key"


def make_pair_id(secret: bytes, profile_id: str, opportunity_id: str) -> str:
    if len(secret) < 16:
        raise ValueError("pair-id secret must be at least 16 bytes")
    message = f"{profile_id}\x1f{opportunity_id}".encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()[:16]


def ensure_pair_secret(private_dir: PrivateDir) -> bytes:
    """Read the private pair-id secret, creating it (mode 0600) on first use."""
    path = private_path(SECRET_FILE, private_dir)
    if path.exists():
        data = path.read_bytes()
        if len(data) < 16:
            raise PrivateDirError(f"{path} is too short to be a secret")
        return data
    data = secrets.token_bytes(32)
    path.write_bytes(data)
    path.chmod(0o600)
    return data

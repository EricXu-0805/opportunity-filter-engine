"""Filesystem helpers.

macOS can evict a file to a "dataless" placeholder when a folder is synced to
iCloud (for example ~/Desktop with "Optimize Mac Storage"). Reading one blocks
while the OS downloads it, and hangs indefinitely when offline. The benchmark
must read every corpus shard to digest it, so it detects evicted files up front
and fails or skips with a clear message instead of hanging.
"""
from __future__ import annotations

import os
from pathlib import Path

SF_DATALESS = 0x40000000  # macOS st_flags bit: file content is not local


def is_dataless(path: Path | str) -> bool:
    try:
        return bool(getattr(os.stat(path), "st_flags", 0) & SF_DATALESS)
    except OSError:
        return False

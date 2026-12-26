"""Annotator prompts: versioned files, hashed, and the user-message builder.

The prompt files are public (they carry the rubric, not labels). Their SHA-256 is
recorded on every annotation, so the exact prompt behind any label is known and a
silent edit cannot go unnoticed. A prompt is frozen (``p1.0``) before the formal
run; any change is a new version and a new instrument.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .packets import ReaPacket, SourcePacket, scan_payload

DATA_DIR = Path(__file__).resolve().parent / "data"
PROMPT_VERSION = "p0.1"
_FILES = {"rea": DATA_DIR / f"rea_prompt_{PROMPT_VERSION}.md", "source": DATA_DIR / f"source_prompt_{PROMPT_VERSION}.md"}


@dataclass(frozen=True)
class Prompt:
    pass_name: str
    version: str
    text: str
    sha256: str


def load_prompt(pass_name: str) -> Prompt:
    path = _FILES[pass_name]
    text = path.read_text(encoding="utf-8")
    return Prompt(pass_name, PROMPT_VERSION, text, hashlib.sha256(text.encode("utf-8")).hexdigest())


def build_user_message(packet: ReaPacket | SourcePacket) -> str:
    """The user turn: structured packet JSON, then the page text in its own untrusted block.

    The page text is moved out of the JSON so it cannot be mistaken for an
    instruction field, and is delimited and labelled as untrusted data.
    """
    body = packet.model_dump()
    page = body["page"]
    text = page.pop("text")
    page["text"] = "[see the untrusted_page_text block below]"
    header = json.dumps(body, indent=2, ensure_ascii=False, sort_keys=True)
    return (
        f"<packet>\n{header}\n</packet>\n\n"
        f'<untrusted_page_text url="{packet.page.url}" status="{packet.page.status}">\n{text}\n</untrusted_page_text>'
    )


def prompt_problems(prompt: Prompt) -> list[str]:
    """The prompt itself must not mention matcher outputs."""
    return scan_payload(prompt.text)

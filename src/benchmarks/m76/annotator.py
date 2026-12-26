"""The annotation instrument interface, a dry-run implementation, and the request builder.

Nothing here makes a network call or imports the Anthropic SDK.

* ``DryRunAnnotator`` serves canned responses for SYNTHETIC FIXTURE pairs only
  (ids starting ``fixture-``). It refuses every other pair id, so it cannot be
  used to fabricate a label for a real pair, and its records are never official.
* ``ClaudeApiAnnotator`` builds the exact Messages API request and enforces the
  spend guard, but has no transport: ``annotate`` raises ``ApiDisabledError``
  until a transport is injected. No transport exists in this milestone.
* ``annotate_packet`` is the pipeline: clean packet -> instrument -> schema parse
  -> evidence validators -> label state -> ``AnnotationRecord``.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from pydantic import ValidationError

from . import RUBRIC_VERSION, SCHEMA_VERSION
from .annotation_schema import AnnotationRecord, Problem, ReaResponse, SourceResponse, to_structured_output_schema
from .packets import ReaPacket, SourcePacket, assert_packet_clean, input_hash, scan_payload
from .prompts import Prompt, build_user_message, load_prompt, prompt_problems
from .spend import SpendGuard, approx_tokens
from .validators import assign_state, validate_rea, validate_source

EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Request keys the primary annotator must never send: sampling controls and forced tool use are rejected by
# the current models, and a prefilled assistant turn is rejected too.
FORBIDDEN_REQUEST_KEYS = frozenset({"temperature", "top_p", "top_k", "tool_choice", "tools", "prefill"})
RESPONSE_MODELS = {"rea": ReaResponse, "source": SourceResponse}


class FixtureOnlyError(RuntimeError):
    pass


class ApiDisabledError(RuntimeError):
    pass


class AnnotationFailure(RuntimeError):
    """The instrument returned something that is not a usable response (refusal, truncation, bad JSON)."""


@dataclass
class AnnotatorResult:
    raw: dict[str, Any]
    input_tokens: int
    output_tokens: int
    latency_s: float
    model_id: str
    effort: str | None
    instrument: str


class Annotator(Protocol):
    instrument: str

    def annotate(self, packet: ReaPacket | SourcePacket, prompt: Prompt, repeat_index: int) -> AnnotatorResult: ...


class DryRunAnnotator:
    """Canned responses for synthetic fixture pairs. Never produces a label for a real pair."""

    instrument = "dry_run_fixture"
    model_id = "dry-run-fixture"

    def __init__(self, responses: Mapping[tuple[str, str], list[dict[str, Any]]]) -> None:
        # (pair_id, pass_name) -> responses by repeat_index
        self._responses = {k: list(v) for k, v in responses.items()}

    def annotate(self, packet: ReaPacket | SourcePacket, prompt: Prompt, repeat_index: int) -> AnnotatorResult:
        if not packet.pair_id.startswith("fixture-"):
            raise FixtureOnlyError(f"the dry-run annotator only serves fixture pairs, not {packet.pair_id!r}")
        canned = self._responses.get((packet.pair_id, prompt.pass_name))
        if not canned:
            raise FixtureOnlyError(f"no fixture response for {packet.pair_id!r} / {prompt.pass_name!r}")
        raw = json.loads(json.dumps(canned[min(repeat_index, len(canned) - 1)]))
        message = build_user_message(packet)
        return AnnotatorResult(
            raw=raw,
            input_tokens=approx_tokens(prompt.text + message),
            output_tokens=approx_tokens(json.dumps(raw)),
            latency_s=0.0,
            model_id=self.model_id,
            effort=None,
            instrument=self.instrument,
        )


Transport = Callable[[dict[str, Any]], dict[str, Any]]


class ClaudeApiAnnotator:
    """Builds the Messages API request and enforces the spend guard. No transport, no calls."""

    instrument = "claude_api"

    def __init__(
        self,
        *,
        model_id: str,
        effort: str,
        max_tokens: int,
        guard: SpendGuard,
        transport: Transport | None = None,
    ) -> None:
        if effort not in EFFORTS:
            raise ValueError(f"effort must be set explicitly to one of {EFFORTS}")
        if not (1024 <= max_tokens <= 64_000):
            raise ValueError("max_tokens must be between 1024 and 64000")
        self.model_id = model_id
        self.effort = effort
        self.max_tokens = max_tokens
        self.guard = guard
        self.transport = transport

    def build_request(self, packet: ReaPacket | SourcePacket, prompt: Prompt) -> dict[str, Any]:
        """The request body. No sampling parameters, no forced tool use, structured JSON output."""
        schema = to_structured_output_schema(RESPONSE_MODELS[prompt.pass_name])
        request = {
            "model": self.model_id,
            "max_tokens": self.max_tokens,
            "system": prompt.text,
            "messages": [{"role": "user", "content": build_user_message(packet)}],
            "output_config": {"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        }
        problems = request_problems(request)
        if problems:
            raise AnnotationFailure("; ".join(problems))
        return request

    def annotate(self, packet: ReaPacket | SourcePacket, prompt: Prompt, repeat_index: int) -> AnnotatorResult:
        request = self.build_request(packet, prompt)
        estimated_in = approx_tokens(request["system"] + request["messages"][0]["content"])
        self.guard.authorize(self.model_id, estimated_in, self.max_tokens)
        if self.transport is None:
            raise ApiDisabledError("no transport is configured: API calls are disabled in this milestone")
        started = time.monotonic()
        reply = self.transport(request)
        latency = time.monotonic() - started
        usage = reply.get("usage") or {}
        self.guard.record(
            self.model_id, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)),
            label=f"{prompt.pass_name}:{packet.pair_id}:{repeat_index}",
        )
        if reply.get("stop_reason") != "end_turn":
            raise AnnotationFailure(f"stop_reason={reply.get('stop_reason')!r}; the output may be incomplete or refused")
        try:
            raw = json.loads(reply["text"])
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise AnnotationFailure(f"response is not valid JSON: {exc}") from exc
        return AnnotatorResult(
            raw=raw, input_tokens=int(usage.get("input_tokens", 0)), output_tokens=int(usage.get("output_tokens", 0)),
            latency_s=latency, model_id=str(reply.get("model") or self.model_id), effort=self.effort,
            instrument=self.instrument,
        )


def request_problems(request: Mapping[str, Any]) -> list[str]:
    """Reasons a request body must not be sent."""
    problems = [f"forbidden request key {k!r}" for k in request if k in FORBIDDEN_REQUEST_KEYS]
    effort = (request.get("output_config") or {}).get("effort")
    if effort not in EFFORTS:
        problems.append("output_config.effort must be set explicitly")
    if (request.get("output_config") or {}).get("format", {}).get("type") != "json_schema":
        problems.append("output_config.format must be a json_schema")
    messages = request.get("messages") or []
    if not messages or messages[-1].get("role") != "user":
        problems.append("the last message must be a user turn (no prefill)")
    problems.extend(f"request: {p}" for p in scan_payload({"system": request.get("system"), "messages": messages}))
    return problems


def annotate_packet(
    annotator: Annotator,
    packet: ReaPacket | SourcePacket,
    *,
    pass_name: str,
    as_of: date,
    repeat_index: int = 0,
    run_id: str | None = None,
    official: bool = False,
) -> AnnotationRecord:
    """Packet -> instrument -> schema -> evidence validators -> state. Never raises on a bad LABEL."""
    assert_packet_clean(packet)
    prompt = load_prompt(pass_name)
    leaks = prompt_problems(prompt)
    if leaks:
        raise AnnotationFailure(f"prompt mentions matcher outputs: {leaks}")
    result = annotator.annotate(packet, prompt, repeat_index)
    problems: list[Problem] = []
    response_dict: dict[str, Any] = result.raw
    try:
        model = RESPONSE_MODELS[pass_name].model_validate(result.raw)
        response_dict = model.model_dump()
        if isinstance(model, ReaResponse):
            problems = validate_rea(model, packet, as_of=as_of)  # type: ignore[arg-type]
        else:
            problems = validate_source(model, packet, as_of=as_of)  # type: ignore[arg-type]
    except ValidationError as exc:
        problems = [Problem(code="schema_invalid", field="response", message=str(exc).splitlines()[0][:200])]
    state = assign_state(problems)
    return AnnotationRecord(
        pair_id=packet.pair_id,
        pass_name=pass_name,  # type: ignore[arg-type]
        instrument=result.instrument,  # type: ignore[arg-type]
        official=bool(official and result.instrument == "claude_api"),
        model_id=result.model_id,
        effort=result.effort,
        prompt_version=prompt.version,
        prompt_sha256=prompt.sha256,
        rubric_version=RUBRIC_VERSION,
        schema_version=SCHEMA_VERSION,
        run_id=run_id or uuid.uuid4().hex[:12],
        repeat_index=repeat_index,
        input_hash=input_hash(packet),
        fetch_hash=packet.page.sha256,
        accessed_at=packet.page.fetched_at,
        state=state,  # type: ignore[arg-type]
        problems=problems,
        response=response_dict,
    )


def reject_non_official(records: list[AnnotationRecord]) -> None:
    """Any scorer or report builder calls this first: fixtures and unofficial runs never count."""
    bad = [r.pair_id for r in records if r.instrument == "dry_run_fixture" or not r.official]
    if bad:
        raise FixtureOnlyError(f"non-official annotation records cannot enter metrics: {bad[:5]}")

"""Shared LLM provider chain for backend routes.

Two route handlers (``backend/routes/matches.py::_llm_explanation`` and
``backend/routes/opportunities.py::_llm_chat_call``) used to maintain
near-identical copies of the provider-selection + chat-completion logic.
This module consolidates them so adding a fourth provider, changing the
default model, or wiring up retry/observability happens in one place.

Provider chain (same as the historical inline copies):
  1. ``OPENAI_API_KEY``     → ``gpt-4o-mini`` against api.openai.com
  2. ``GEMINI_API_KEY``     → ``gemini-3.5-flash-lite`` via Google's
                              OpenAI-compatible v1beta endpoint
  3. ``OPENROUTER_API_KEY`` → ``google/gemini-2.5-flash-lite``
                              via openrouter.ai

Gemini models need an explicit ``reasoning_effort`` in ``extra_body`` or they
think at their own default and blow past ``max_tokens`` with reasoning tokens
that never reach the user. We attach the lowest one the model takes (keyed on
the effective model, so an overridden strong model still gets it).

Quality-sensitive features (resume tailoring, cold email) can opt into a
stronger model than the cheap default via the ``OFE_STRONG_MODEL`` env var —
see ``strong_model()``. It must name a model the *active* provider serves (a
Gemini id when GEMINI_API_KEY is resolved, a GPT id when OPENAI_API_KEY, etc.);
when unset, those features use the provider's default model unchanged.

The Ask-AI chat, by contrast, can let the user pick among a few OpenRouter
models (``chat_model_options`` / ``chat_model_slug`` + ``OFE_CHAT_MODELS``);
``chat_completion(provider_id="openrouter", model=slug)`` routes one call to a
specific provider instead of the chain's first.

All public functions return ``None`` on any failure (no provider configured,
SDK missing, network error, model refusal). Callers should fall back to a
local template — never raise from a chat-completion attempt. The one
deliberate exception: ``chat_completion_stream`` propagates mid-iteration
errors once tokens have been yielded, so the caller can tell partial output
from total failure (an all-up-front failure still yields nothing, no raise).
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional

from backend.lib import llm_budget

logger = logging.getLogger("ofe.llm")

_PRIVATE_PROVIDER_LOGGING = ContextVar("ofe_private_provider_logging", default=False)

# A caller that wants to know what its completions used sets this to a list and
# gets one entry per issued request: model, token counts, and the charge in
# dollars when the provider states one (OpenRouter does). A request that raised
# has an error type and no numbers, though the provider may still bill it.
USAGE_LOG: ContextVar[Optional[list]] = ContextVar("ofe_llm_usage_log", default=None)


def _log_usage(model: str, resp: object, error: Optional[Exception] = None) -> None:
    log = USAGE_LOG.get()
    if log is None:
        return
    if error is not None:
        log.append({"model": model, "error": type(error).__name__})
        return
    usage = getattr(resp, "usage", None)
    log.append({
        "model": model,
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
        "cost": getattr(usage, "cost", None),
    })


class _PrivateProviderLogFilter(logging.Filter):
    def filter(self, record):
        return not _PRIVATE_PROVIDER_LOGGING.get()


_PRIVATE_PROVIDER_LOG_FILTER = _PrivateProviderLogFilter()


@contextmanager
def _provider_log_scope(private: bool):
    # The installed SDK logs complete RequestOptions at DEBUG and exception
    # bodies in response parsing. Suppress only this call's SDK diagnostics;
    # concurrent/legacy calls keep their existing logging configuration.
    if private:
        for name in ("openai._base_client", "openai._response", "openai._legacy_response"):
            logging.getLogger(name).addFilter(_PRIVATE_PROVIDER_LOG_FILTER)
    token = _PRIVATE_PROVIDER_LOGGING.set(private)
    try:
        yield
    finally:
        _PRIVATE_PROVIDER_LOGGING.reset(token)

_MAX_ATTEMPTS = 2
_RETRY_BASE_DELAY_SECONDS = 0.5
_REQUEST_TIMEOUT_SECONDS = 20.0
# A second attempt that starts with less than this before the caller's
# deadline cannot finish, but it is still billed.
_MIN_RETRY_SECONDS = 10.0

# (id, env_var, base_url, default_model). The id lets a caller target a
# specific provider (e.g. the Ask-AI chat picker routes through "openrouter").
_PROVIDERS: tuple[tuple[str, str, str, str], ...] = (
    ("openai", "OPENAI_API_KEY", "", "gpt-4o-mini"),
    (
        "gemini",
        "GEMINI_API_KEY",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-3.5-flash-lite",
    ),
    (
        "openrouter",
        "OPENROUTER_API_KEY",
        "https://openrouter.ai/api/v1",
        "google/gemini-2.5-flash-lite",
    ),
)

# Ask-AI chat exposes intent-labeled tiers, not vendor model names (the formal
# flows — résumé tailoring, cold email — route via model_for()). Students don't
# know model SKUs, and a vendor generation bump (5.1→5.6) shouldn't require a
# UI change — only this table (or OFE_CHAT_MODELS) moves. The set is
# deliberately restricted to vetted, US-operated providers (OpenAI, Google,
# Anthropic) that the privacy policy names as subprocessors — the chat prompt
# embeds profile PII incl. the international-student flag, so we do NOT
# default-route F-1 users' data to undisclosed / non-US operators (e.g. DeepSeek
# was dropped for this reason). Still env-overridable via OFE_CHAT_MODELS
# ("id|label|slug,...") so a stale slug is fixable without a deploy; if you add a
# model from a new provider here or via env, disclose it in the privacy policy.
# Surfaced ONLY when OPENROUTER_API_KEY is set; otherwise the picker stays hidden
# and chat uses the default provider chain.
_DEFAULT_CHAT_MODELS: tuple[tuple[str, str, str], ...] = (
    ("auto", "Auto", "anthropic/claude-sonnet-5.6"),
    ("thinking", "Thinking", "openai/gpt-6.2-sol-pro"),
)


@dataclass(frozen=True)
class _ResolvedProvider:
    pid: str
    api_key: str
    base_url: str
    model: str


def _resolve(provider_id: Optional[str] = None) -> Optional[_ResolvedProvider]:
    """First configured provider, or — when ``provider_id`` is given — that
    specific provider only if its key is set (else ``None``)."""
    for pid, env_var, base_url, model in _PROVIDERS:
        if provider_id is not None and pid != provider_id:
            continue
        api_key = os.environ.get(env_var)
        if api_key:
            return _ResolvedProvider(pid=pid, api_key=api_key, base_url=base_url, model=model)
    return None


def _chat_models() -> tuple[tuple[str, str, str], ...]:
    """The (id, label, slug) chat-model table, from OFE_CHAT_MODELS or the
    built-in default. Malformed env entries are skipped; an all-malformed env
    falls back to the default rather than emptying the picker."""
    raw = os.environ.get("OFE_CHAT_MODELS", "").strip()
    if not raw:
        return _DEFAULT_CHAT_MODELS
    parsed: list[tuple[str, str, str]] = []
    for entry in raw.split(","):
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) == 3 and all(parts):
            parsed.append((parts[0], parts[1], parts[2]))
    return tuple(parsed) or _DEFAULT_CHAT_MODELS


def chat_model_options() -> list[dict]:
    """Public chat-model list for the Ask-AI picker: ``[{"id","label"}]``.
    Empty when OPENROUTER_API_KEY is unset, so the UI hides the picker and
    chat stays on the default provider chain."""
    if not os.environ.get("OPENROUTER_API_KEY"):
        return []
    return [{"id": mid, "label": label} for mid, label, _slug in _chat_models()]


def chat_model_slug(model_id: str) -> Optional[str]:
    """Resolve a picker model id → its OpenRouter slug, or ``None`` when the id
    is unknown or OpenRouter isn't configured (caller falls back to default)."""
    if not os.environ.get("OPENROUTER_API_KEY"):
        return None
    for mid, _label, slug in _chat_models():
        if mid == model_id:
            return slug
    return None


def strong_model() -> Optional[str]:
    """The model id quality-sensitive features (resume tailor, cold email)
    should use, from ``OFE_STRONG_MODEL``. ``None`` -> use the active provider's
    default model. Must be a model that provider serves (e.g. a Gemini id when
    GEMINI_API_KEY is the resolved provider, a GPT id when OPENAI_API_KEY)."""
    return os.environ.get("OFE_STRONG_MODEL", "").strip() or None


# Best-fit model per quality-sensitive task ("right tool for each job"). The
# prose tasks moved from Sonnet 5 to Sonnet 5.5 on 2026-09-30 after a run of
# the real pipeline (3 student profiles x 3 targets, same grounding gates):
# same AI-draft rate as Sonnet 5 and GPT-6.1 Sol, same $2/$10 price, 10.6 s vs
# 14.6 s per email, and the résumé rewrite endpoint answered in 3 s vs 24 s.
# Nine emails is a small sample, so this is a latency-and-currency move, not a
# measured quality gain. Opus 4.8 stays the judge/critique lens: Opus 5.5 in
# that seat was slower (18 s per email) and rescued no more drafts.
# The cold-email draft then moved to Opus 5.5 after a blind review of 65 real
# emails (6 student profiles x 6 targets; a professor-reader judge and a
# fact-checker per email, flagged claims re-checked): would-reply 3.31 vs 2.86
# for Sonnet 5.5, 2.89 GPT-6.1 Sol, 2.33 Sonnet 5; best mean rank; no
# fabricated claims for any model. It costs about twice Sonnet 5.5 and runs
# about 7 s slower at the median.
# The shared defects in that review were prompt-level (pasted keyword lists,
# missing best experience, stacked asks), fixed by the reader rules in
# cold_email.py. A second blind round with those rules (9 profile x target
# items, 4 drafts each, skeptic-checked flags) moved the draft back to Sonnet
# 5.5: would-reply 3.56 vs 3.44 Opus 5.5, 3.00 GPT-6.1 Sol, 2.44 for Sonnet
# 5.5 without the rules; ranked first in 6 of 9; no confirmed overstatement
# (Opus 5.5 had two, e.g. "I work regularly in Python and R"); p95 19 s vs
# 33 s. Nine items is small, so read this as parity at half the latency.
# On 2026-12-31 every seat moved to the current release of its own tier at the
# owner's request: Sonnet 5.5 to 5.6 (same price) and Opus 4.8 to 5.6 ($4/$20,
# was $5/$25). The numbers above were measured on the earlier releases and were
# not repeated for these.
#   * cold_email — highest-stakes personalized writing (draft + revise).
#   * cold_email_review — the critique rubric + N-draft judge (judgment, not
#     prose: which email would a professor answer, what reads templated).
#   * tailor — constrained, anti-fabrication-validated bullet rewriting.
#   * tailor_review — judges whether a tailored bullet the finite claim locks
#     cannot prove (a reworded team clause, a moved setting) states only what
#     its original says. Judgment, like cold_email_review; one call per action.
#   * extract — background structured parsing (tailor's bullet extraction).
#   * interest_topics, match_order — the results page's two small jobs
#     (match_ai.py), run for every visitor and free to them, so they sit on the
#     cheapest tier. Sonnet ordered the same professors no better in a blind
#     count: 15.2 of the first 20 rows on topic against Haiku's 14.9.
# Each is env-overridable (OFE_MODEL_<TASK>) so a model retunes without a deploy
# — e.g. OFE_MODEL_COLD_EMAIL=openai/gpt-5.6-terra or google/gemini-3.1-pro.
_TASK_MODEL_DEFAULTS: dict[str, str] = {
    "cold_email": "anthropic/claude-sonnet-5.6",
    # NB: OpenRouter's catalog lists the dotted slug ("5.6"), not the
    # hyphenated id of Anthropic's own API. A slug it does not serve fails the
    # call and silently degrades the review tier.
    "cold_email_review": "anthropic/claude-opus-5.6",
    "tailor": "anthropic/claude-sonnet-5.6",
    "tailor_review": "anthropic/claude-opus-5.6",
    "extract": "anthropic/claude-sonnet-5.6",
    "interest_topics": "anthropic/claude-haiku-5.5",
    "match_order": "anthropic/claude-haiku-5.5",
}


def model_for(task: str) -> dict:
    """Routing kwargs for a quality-sensitive task, splat into ``chat_completion``.

    When ``OPENROUTER_API_KEY`` is set, route to the best-fit model per task via
    OpenRouter (overridable per task with ``OFE_MODEL_<TASK>``). Otherwise fall
    back to ``strong_model()`` against the default-provider chain, so the feature
    still works without OpenRouter configured.
    """
    slug = (
        os.environ.get(f"OFE_MODEL_{task.upper()}", "").strip()
        or _TASK_MODEL_DEFAULTS.get(task, "")
    )
    if slug and os.environ.get("OPENROUTER_API_KEY"):
        return {"provider_id": "openrouter", "model": slug}
    return {"model": strong_model()}


# Reasoning tokens count against max_tokens on OpenRouter. Callers size
# max_tokens for the visible answer, so a thinking model needs room on top of
# it: Sonnet 5 thinks by default at 'high' and spent an entire 1,500-token
# draft budget on thinking, returning an empty length-truncated body. The
# newer Claude, GPT and Gemini generations cannot turn thinking off at all,
# so "none" is sent as the lowest effort they accept.
_REASONING_HEADROOM = {"low": 3072, "medium": 6144, "high": 12288, "xhigh": 16384, "max": 24576}
# Gemini 2.5 maps an effort to a fixed thinking budget (page below). The page
# does not say whether that budget shares max_tokens with the answer; local
# runs that stopped at finish_reason=length suggest it does, so it goes on top
# of the caller's visible allowance.
# https://aistudio.google.com/docs/openai
_GEMINI_25_THINKING_TOKENS = {"minimal": 1024, "low": 1024, "medium": 8192, "high": 24576}
# Google shut gemini-2.5-flash down on 2026-12-01 and routes its requests to
# gemini-3.5-flash-lite. Only the 2.5 models can turn thinking off. The later
# ones listed here take "minimal"; any other is sent "low", which they all take.
# Their thinking has no fixed budget and does count against max_tokens, so they
# get the same headroom as the other thinking models.
# https://aistudio.google.com/docs/deprecations
# https://aistudio.google.com/docs/thinking
_GEMINI_TAKES_MINIMAL = frozenset({
    "gemini-3-flash-preview", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite",
    "gemini-3.6-flash", "gemini-helium",
})
_GEMINI_MINIMAL_HEADROOM = 1024


def _provider_request_options(
    provider_pid: str, effective_model: str, reasoning_effort: str, max_tokens: int,
) -> tuple[dict | None, int]:
    """(extra_body, max_tokens) for one request."""
    if effective_model.startswith("gemini-") or effective_model.startswith("google/gemini"):
        family = effective_model.removeprefix("google/")
        if family.startswith("gemini-2.5-"):
            return ({"reasoning_effort": reasoning_effort},
                    max_tokens + _GEMINI_25_THINKING_TOKENS.get(reasoning_effort, 0))
        effort = reasoning_effort
        if effort not in _REASONING_HEADROOM:
            effort = "minimal" if family in _GEMINI_TAKES_MINIMAL else "low"
        return ({"reasoning_effort": effort},
                max_tokens + _REASONING_HEADROOM.get(effort, _GEMINI_MINIMAL_HEADROOM))
    if provider_pid != "openrouter":
        return None, max_tokens
    effort = reasoning_effort if reasoning_effort in _REASONING_HEADROOM else "low"
    return ({"reasoning": {"effort": effort, "exclude": True}},
            max_tokens + _REASONING_HEADROOM[effort])


def chat_completion(
    messages: list[dict],
    *,
    max_tokens: int = 400,
    temperature: float = 0.4,
    reasoning_effort: str = "none",
    model: Optional[str] = None,
    provider_id: Optional[str] = None,
    safe_error_logging: bool = False,
    require_complete: bool = False,
    request_timeout: Optional[float] = None,
    deadline: Optional[float] = None,
    spend: Optional[Callable[[], None]] = None,
) -> Optional[str]:
    """Single-turn chat completion against the first configured provider.

    ``request_timeout`` replaces the default per-attempt HTTP timeout.
    ``deadline`` is an absolute ``time.monotonic()`` value owned by the caller:
    each attempt's timeout is cut to what is left of it, no attempt starts after
    it, and a second attempt is not started with under 10 s left. ``spend`` is
    called before each request in place of ``llm_budget.spend``, by a caller
    that keeps a day ceiling of its own.

    ``model`` overrides the provider's default model (used by quality-sensitive
    callers via :func:`strong_model`); it must be a model the resolved provider
    serves. ``provider_id`` targets a specific provider (e.g. ``"openrouter"``
    for the chat model picker) instead of the chain's first — returns ``None``
    if that provider isn't configured. Returns the assistant text, or ``None``
    when:
      * no (matching) provider env var is set,
      * the ``openai`` SDK isn't importable,
      * the upstream call raises for any reason,
      * ``require_complete`` is true and the provider does not report ``stop``.

    The opt-in completion check discards truncated/filtered/tool responses
    immediately, without a second billed request. ``stop`` is a transport
    completion signal, not evidence of factual or semantic correctness.

    Callers should treat ``None`` as "fall back to local template" — never
    surface as a 5xx to the user. The provider chain is order-dependent;
    see ``_PROVIDERS`` for the canonical priority.
    """
    provider = _resolve(provider_id)
    if provider is None:
        return None

    try:
        import openai
    except ImportError:
        return None

    effective_model = model or provider.model
    client_kwargs: dict = {
        "api_key": provider.api_key,
        "timeout": _REQUEST_TIMEOUT_SECONDS,
        # The SDK retries timeouts and 429/5xx twice by default, inside one
        # call. The budget is spent once per outer attempt, so a single
        # chat_completion could issue six billed round-trips while the counter
        # recorded two — and a draft that times out is generated and billed by
        # the provider each time, then discarded. This module has its own
        # retry loop (_MAX_ATTEMPTS); one attempt is one request is one spend.
        "max_retries": 0,
    }
    if provider.base_url:
        client_kwargs["base_url"] = provider.base_url

    extra_body, request_max_tokens = _provider_request_options(
        provider.pid, effective_model, reasoning_effort, max_tokens)
    call_kwargs: dict = {
        "model": effective_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": request_max_tokens,
    }
    # Gemini needs reasoning_effort in extra_body whether it's reached directly
    # or via OpenRouter; other OpenRouter models get an explicit reasoning
    # effort and thinking headroom (see _provider_request_options).
    if extra_body is not None:
        call_kwargs["extra_body"] = extra_body

    last_error: Optional[Exception] = None
    per_attempt = _REQUEST_TIMEOUT_SECONDS if request_timeout is None else request_timeout
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (attempt > 1 and remaining < _MIN_RETRY_SECONDS):
                break
            client_kwargs["timeout"] = min(per_attempt, remaining)
        else:
            client_kwargs["timeout"] = per_attempt
        try:
            with _provider_log_scope(safe_error_logging):
                client = openai.OpenAI(**client_kwargs)
                # Count per issued attempt, including failed/retried requests.
                (spend or llm_budget.spend)()
                resp = client.chat.completions.create(**call_kwargs)
                _log_usage(effective_model, resp)
                if require_complete:
                    choices = getattr(resp, "choices", None)
                    if not choices or getattr(choices[0], "finish_reason", None) != "stop":
                        return None
                text = (resp.choices[0].message.content or "").strip()
                return text or None
        except Exception as exc:
            last_error = exc
            _log_usage(effective_model, None, exc)
            if attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_BASE_DELAY_SECONDS * attempt)

    if last_error is None:
        logger.warning("LLM chat_completion not attempted: the caller's deadline had passed")
        return None
    if safe_error_logging:
        status = getattr(last_error, "status_code", None)
        logger.warning(
            "LLM chat_completion failed attempts=%d error_type=%s status=%s",
            _MAX_ATTEMPTS, type(last_error).__name__,
            status if type(status) is int and 100 <= status <= 599 else None,
        )
    else:
        logger.warning(
            "LLM chat_completion failed after %d attempt(s) (model=%s): %s",
            _MAX_ATTEMPTS, effective_model, last_error,
        )
    return None


def chat_completion_stream(
    messages: list[dict],
    *,
    max_tokens: int = 400,
    temperature: float = 0.4,
    reasoning_effort: str = "none",
    model: Optional[str] = None,
    provider_id: Optional[str] = None,
) -> Iterator[str]:
    """Streaming variant of :func:`chat_completion` — yields content deltas.

    Yields NOTHING (and never raises) when no matching provider is configured,
    the SDK is missing, or stream creation fails after all retry attempts —
    callers treat an empty stream as "fall back to local template". Gemini's
    OpenAI-compat endpoint isn't streamed: the full non-streaming reply is
    yielded as a single delta. Once the stream is open, a mid-iteration error
    PROPAGATES — the caller must distinguish partial output (don't restart,
    don't duplicate) from total failure.
    """
    provider = _resolve(provider_id)
    if provider is None:
        return

    if provider.pid == "gemini":
        text = chat_completion(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            model=model,
            provider_id="gemini",
        )
        if text is not None:
            yield text
        return

    try:
        import openai
    except ImportError:
        return

    effective_model = model or provider.model
    client_kwargs: dict = {
        "api_key": provider.api_key,
        "timeout": _REQUEST_TIMEOUT_SECONDS,
        # The SDK retries timeouts and 429/5xx twice by default, inside one
        # call. The budget is spent once per outer attempt, so a single
        # chat_completion could issue six billed round-trips while the counter
        # recorded two — and a draft that times out is generated and billed by
        # the provider each time, then discarded. This module has its own
        # retry loop (_MAX_ATTEMPTS); one attempt is one request is one spend.
        "max_retries": 0,
    }
    if provider.base_url:
        client_kwargs["base_url"] = provider.base_url

    extra_body, request_max_tokens = _provider_request_options(
        provider.pid, effective_model, reasoning_effort, max_tokens)
    call_kwargs: dict = {
        "model": effective_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": request_max_tokens,
        "stream": True,
    }
    if extra_body is not None:
        call_kwargs["extra_body"] = extra_body

    stream = None
    last_error: Optional[Exception] = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            client = openai.OpenAI(**client_kwargs)
            llm_budget.spend()
            stream = client.chat.completions.create(**call_kwargs)
            break
        except Exception as exc:
            last_error = exc
            if attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_BASE_DELAY_SECONDS * attempt)
    if stream is None:
        logger.warning(
            "LLM chat_completion_stream failed to open after %d attempt(s) (model=%s): %s",
            _MAX_ATTEMPTS,
            effective_model,
            last_error,
        )
        return

    for chunk in stream:
        # OpenRouter emits keep-alive/usage frames with empty choices, and the
        # first frame's delta carries only the role (content=None) — skip both.
        if not chunk.choices:
            continue
        content = chunk.choices[0].delta.content
        if content:
            yield content


def is_configured() -> bool:
    """True iff at least one supported LLM provider env var is set.

    Cheap synchronous check — does not contact the network. Useful for
    health endpoints and feature-flag UI that wants to hide an "Ask AI"
    button when nothing is wired.
    """
    return _resolve() is not None

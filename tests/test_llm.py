"""Tests for the shared LLM provider chain — focused on the OFE_STRONG_MODEL
knob and the per-call model override added so quality-sensitive features
(resume tailor, cold email) can run on a stronger model than chat."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import backend.lib.llm as llm

_CAPTURED: dict = {}


class _Msg:
    def __init__(self, content: str):
        self.content = content


class _Choice:
    def __init__(self, content: str):
        self.message = _Msg(content)


class _FakeResp:
    def __init__(self, content: str):
        self.choices = [_Choice(content)]


class _FakeCompletions:
    @staticmethod
    def create(**kwargs):
        _CAPTURED.clear()
        _CAPTURED.update(kwargs)
        return _FakeResp("ok")


class _FakeChat:
    completions = _FakeCompletions()


class _FakeOpenAI:
    def __init__(self, **kwargs):
        self.chat = _FakeChat()


def _use_provider(monkeypatch, env_var: str, value: str = "test-key"):
    for v in ("OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv(env_var, value)
    import openai
    monkeypatch.setattr(openai, "OpenAI", _FakeOpenAI)
    _CAPTURED.clear()


class TestStrongModel:
    def test_none_when_unset(self, monkeypatch):
        monkeypatch.delenv("OFE_STRONG_MODEL", raising=False)
        assert llm.strong_model() is None

    def test_returns_value(self, monkeypatch):
        monkeypatch.setenv("OFE_STRONG_MODEL", "gemini-3.1-pro")
        assert llm.strong_model() == "gemini-3.1-pro"

    def test_blank_is_none(self, monkeypatch):
        monkeypatch.setenv("OFE_STRONG_MODEL", "   ")
        assert llm.strong_model() is None


class TestModelOverride:
    def test_override_is_passed_to_the_provider(self, monkeypatch):
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        out = llm.chat_completion([{"role": "user", "content": "hi"}], model="gemini-3.1-pro")
        assert out == "ok"
        assert _CAPTURED["model"] == "gemini-3.1-pro"

    def test_default_model_when_no_override(self, monkeypatch):
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}])
        assert _CAPTURED["model"] == "gemini-3.5-flash-lite"

    def test_none_override_falls_back_to_default(self, monkeypatch):
        # strong_model() returns None when unset; that must mean "default", not
        # a literal model named None.
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], model=None)
        assert _CAPTURED["model"] == "gemini-3.5-flash-lite"

    def test_gemini_reasoning_effort_keys_off_effective_model(self, monkeypatch):
        # a strong GEMINI override still needs the lowest effort it takes or it
        # burns max_tokens on hidden extended thinking.
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], model="gemini-3.1-pro")
        assert _CAPTURED.get("extra_body", {}).get("reasoning_effort") == "low"

    def test_openrouter_gemini_slug_also_sends_reasoning_effort(self, monkeypatch):
        # An OpenRouter-routed Gemini ("google/gemini-…", incl. the Ask-AI
        # picker default + the chain's OpenRouter default) is still Gemini and
        # must get reasoning_effort:none — the "gemini-" prefix alone missed it.
        _use_provider(monkeypatch, "OPENROUTER_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}],
                            model="google/gemini-2.5-flash-lite")
        assert _CAPTURED.get("extra_body", {}).get("reasoning_effort") == "none"

    def test_non_gemini_override_sends_no_extra_body(self, monkeypatch):
        _use_provider(monkeypatch, "OPENAI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], model="gpt-5.5")
        assert _CAPTURED["model"] == "gpt-5.5"
        assert "extra_body" not in _CAPTURED


class TestOpenRouterReasoningBudget:
    """Reasoning tokens count against max_tokens on OpenRouter. A caller's
    max_tokens is sized for the visible answer; without an explicit effort and
    headroom, a model that thinks by default (Sonnet 5 at 'high') spent the
    whole 1,500-token draft budget on thinking and returned an empty, length-
    truncated body — the draft was then discarded as unavailable."""

    def test_caller_effort_reaches_openrouter_with_headroom_for_thinking(self, monkeypatch):
        _use_provider(monkeypatch, "OPENROUTER_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], max_tokens=1500,
                            reasoning_effort="low", model="anthropic/claude-sonnet-5",
                            provider_id="openrouter")
        assert _CAPTURED["extra_body"] == {"reasoning": {"effort": "low", "exclude": True}}
        assert _CAPTURED["max_tokens"] == 1500 + llm._REASONING_HEADROOM["low"]

    def test_none_is_sent_as_low_because_new_models_cannot_disable_thinking(self, monkeypatch):
        _use_provider(monkeypatch, "OPENROUTER_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], max_tokens=100,
                            model="anthropic/claude-opus-5.5", provider_id="openrouter")
        assert _CAPTURED["extra_body"]["reasoning"]["effort"] == "low"
        assert _CAPTURED["max_tokens"] == 100 + llm._REASONING_HEADROOM["low"]

    def test_stream_path_gets_the_same_budget(self, monkeypatch):
        _use_provider(monkeypatch, "OPENROUTER_API_KEY")
        with pytest.raises(TypeError):  # the fake response is not a stream; only the request matters
            list(llm.chat_completion_stream([{"role": "user", "content": "hi"}], max_tokens=400,
                                            reasoning_effort="medium", model="anthropic/claude-sonnet-5.5",
                                            provider_id="openrouter"))
        assert _CAPTURED["extra_body"] == {"reasoning": {"effort": "medium", "exclude": True}}
        assert _CAPTURED["max_tokens"] == 400 + llm._REASONING_HEADROOM["medium"]

    def test_a_direct_provider_is_unchanged(self, monkeypatch):
        _use_provider(monkeypatch, "OPENAI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], max_tokens=300, model="gpt-5.5")
        assert "extra_body" not in _CAPTURED and _CAPTURED["max_tokens"] == 300


class TestGeminiThinkingBudget:
    """Gemini 2.5 turns each effort into a fixed thinking budget. If that comes
    out of max_tokens, a short answer allowance ends at finish_reason=length
    and require_complete discards the response."""

    @pytest.mark.parametrize("provider,model", [
        ("GEMINI_API_KEY", "gemini-2.5-flash"),
        ("OPENROUTER_API_KEY", "google/gemini-2.5-flash"),
        ("OPENROUTER_API_KEY", "google/gemini-2.5-flash-lite"),
    ])
    @pytest.mark.parametrize("effort,thinking", [
        ("none", 0), ("minimal", 1024), ("low", 1024), ("medium", 8192), ("high", 24576),
    ])
    def test_thinking_budget_is_added_to_the_visible_allowance(self, monkeypatch, provider, model, effort, thinking):
        _use_provider(monkeypatch, provider)
        llm.chat_completion([{"role": "user", "content": "hi"}], model=model, max_tokens=790,
                            reasoning_effort=effort, require_complete=True)
        assert _CAPTURED["extra_body"] == {"reasoning_effort": effort}
        assert _CAPTURED["max_tokens"] == 790 + thinking

    def test_stream_path_gets_the_same_budget(self, monkeypatch):
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        assert list(llm.chat_completion_stream([{"role": "user", "content": "hi"}], model="gemini-2.5-flash",
                                               max_tokens=790, reasoning_effort="low")) == ["ok"]
        assert _CAPTURED["max_tokens"] == 790 + 1024

    def test_2_5_pro_gets_the_same_budget(self, monkeypatch):
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], model="gemini-2.5-pro", max_tokens=790,
                            reasoning_effort="medium")
        assert _CAPTURED["max_tokens"] == 790 + 8192

    def test_the_default_model_is_asked_for_minimal_thinking_with_room_for_it(self, monkeypatch):
        # The chain's Gemini default cannot turn thinking off, and its thinking
        # counts against max_tokens: a 200-token explanation sent as "none"
        # with no headroom can come back cut short or empty.
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], max_tokens=200)
        assert _CAPTURED["model"] == "gemini-3.5-flash-lite"
        assert _CAPTURED["extra_body"] == {"reasoning_effort": "minimal"}
        assert _CAPTURED["max_tokens"] == 200 + 1024

    @pytest.mark.parametrize("model", [
        "gemini-3-flash-preview", "gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-helium",
    ])
    def test_each_later_model_that_takes_minimal_is_sent_it(self, monkeypatch, model):
        _use_provider(monkeypatch, "GEMINI_API_KEY")
        llm.chat_completion([{"role": "user", "content": "hi"}], model=model, max_tokens=200)
        assert _CAPTURED["extra_body"] == {"reasoning_effort": "minimal"}
        assert _CAPTURED["max_tokens"] == 200 + 1024

    @pytest.mark.parametrize("provider,model,asked,sent", [
        ("GEMINI_API_KEY", "gemini-3.5-flash-lite", "low", "low"),
        ("GEMINI_API_KEY", "gemini-3.8-flash", "none", "low"),
        ("GEMINI_API_KEY", "gemini-3.8-flash", "minimal", "low"),
        ("GEMINI_API_KEY", "gemini-4-neon", "medium", "medium"),
        ("OPENROUTER_API_KEY", "google/gemini-3.8-flash", "none", "low"),
    ])
    def test_later_gemini_generations_get_an_effort_they_take_and_its_headroom(
            self, monkeypatch, provider, model, asked, sent):
        _use_provider(monkeypatch, provider)
        llm.chat_completion([{"role": "user", "content": "hi"}], model=model, max_tokens=790,
                            reasoning_effort=asked)
        assert _CAPTURED["extra_body"] == {"reasoning_effort": sent}
        assert _CAPTURED["max_tokens"] == 790 + llm._REASONING_HEADROOM[sent]


class TestProviderTargeting:
    def test_provider_id_targets_openrouter(self, monkeypatch):
        # GEMINI is first in the chain, but provider_id="openrouter" must route
        # to OpenRouter (its key is also set here).
        for v in ("OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
            monkeypatch.setenv(v, "test-key")
        import openai
        monkeypatch.setattr(openai, "OpenAI", _FakeOpenAI)
        _CAPTURED.clear()
        out = llm.chat_completion(
            [{"role": "user", "content": "hi"}],
            model="meta-llama/llama-3.3-70b-instruct",
            provider_id="openrouter",
        )
        assert out == "ok"
        assert _CAPTURED["model"] == "meta-llama/llama-3.3-70b-instruct"

    def test_provider_id_unconfigured_returns_none(self, monkeypatch):
        # Only GEMINI set; asking for openrouter must not silently use gemini.
        for v in ("OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
            monkeypatch.delenv(v, raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        out = llm.chat_completion(
            [{"role": "user", "content": "hi"}],
            model="google/gemini-2.0-flash-001", provider_id="openrouter",
        )
        assert out is None


class TestChatModelOptions:
    def test_empty_without_openrouter(self, monkeypatch):
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        assert llm.chat_model_options() == []
        assert llm.chat_model_slug("gemini-flash") is None

    def test_default_list_when_openrouter_set(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.delenv("OFE_CHAT_MODELS", raising=False)
        opts = llm.chat_model_options()
        # Intent-labeled tiers, Auto first (the UI defaults to the first entry).
        assert [o["id"] for o in opts] == ["auto", "thinking"]
        assert all("label" in o and "id" in o for o in opts)
        # slug is resolvable server-side but never leaked in the public list.
        assert all("slug" not in o for o in opts)
        assert llm.chat_model_slug("auto") == "anthropic/claude-sonnet-5.6"
        assert llm.chat_model_slug("thinking") == "openai/gpt-6.2-sol-pro"

    def test_unknown_id_has_no_slug(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        assert llm.chat_model_slug("not-a-real-id") is None

    def test_env_override_parses_pipe_format(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.setenv("OFE_CHAT_MODELS", "x|X Model|vendor/x-1, bad-entry, y|Y|vendor/y-2")
        opts = llm.chat_model_options()
        assert [o["id"] for o in opts] == ["x", "y"]
        assert llm.chat_model_slug("x") == "vendor/x-1"

    def test_all_malformed_env_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.setenv("OFE_CHAT_MODELS", "garbage,more-garbage")
        ids = {o["id"] for o in llm.chat_model_options()}
        assert "auto" in ids  # default table

    def test_default_models_are_only_disclosed_us_providers(self, monkeypatch):
        # Privacy invariant: the default Ask-AI picker must route only to the
        # vetted, US-operated providers named in the privacy policy (OpenAI,
        # Google, Anthropic). The chat prompt carries profile PII incl. the F-1
        # flag, so a China-based / undisclosed provider must never slip into the
        # default set.
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.delenv("OFE_CHAT_MODELS", raising=False)
        slugs = [llm.chat_model_slug(o["id"]) for o in llm.chat_model_options()]
        assert slugs and all(
            s.startswith(("openai/", "google/", "anthropic/")) for s in slugs
        ), slugs


class TestModelFor:
    def _clear(self, monkeypatch):
        for v in ("OPENROUTER_API_KEY", "OFE_STRONG_MODEL",
                  "OFE_MODEL_COLD_EMAIL", "OFE_MODEL_TAILOR"):
            monkeypatch.delenv(v, raising=False)

    def test_routes_to_openrouter_best_fit_when_configured(self, monkeypatch):
        self._clear(monkeypatch)
        monkeypatch.setenv("OPENROUTER_API_KEY", "k")
        assert llm.model_for("cold_email") == {
            "provider_id": "openrouter",
            "model": "anthropic/claude-sonnet-5.6",
        }

    def test_resume_tasks_default_to_the_current_sonnet(self, monkeypatch):
        self._clear(monkeypatch)
        monkeypatch.setenv("OPENROUTER_API_KEY", "k")
        for task in ("tailor", "extract"):
            assert llm.model_for(task) == {
                "provider_id": "openrouter",
                "model": "anthropic/claude-sonnet-5.6",
            }

    def test_per_task_env_override(self, monkeypatch):
        self._clear(monkeypatch)
        monkeypatch.setenv("OPENROUTER_API_KEY", "k")
        monkeypatch.setenv("OFE_MODEL_COLD_EMAIL", "anthropic/claude-opus-4.8")
        out = llm.model_for("cold_email")
        assert out["provider_id"] == "openrouter"
        assert out["model"] == "anthropic/claude-opus-4.8"

    def test_falls_back_to_strong_model_without_openrouter(self, monkeypatch):
        self._clear(monkeypatch)
        monkeypatch.setenv("OFE_STRONG_MODEL", "gemini-2.5-pro")
        out = llm.model_for("cold_email")
        assert out == {"model": "gemini-2.5-pro"}
        assert "provider_id" not in out

    def test_unknown_task_without_openrouter_uses_strong_model(self, monkeypatch):
        self._clear(monkeypatch)
        assert llm.model_for("nonsense") == {"model": None}


class TestOneAttemptIsOneBilledRequest:
    """The SDK retries timeouts and 429/5xx twice by default, inside one call,
    while llm_budget.spend() is called once per outer attempt. A single
    chat_completion could therefore issue six billed round-trips while the
    counter recorded two — and a draft that times out is generated and billed
    each time, then discarded."""

    def test_the_client_is_built_with_retries_off(self, monkeypatch):
        import openai

        seen: list[dict] = []

        class _Recording(_FakeOpenAI):
            def __init__(self, **kwargs):
                seen.append(kwargs)
                super().__init__(**kwargs)

        _use_provider(monkeypatch, "OPENAI_API_KEY")
        monkeypatch.setattr(openai, "OpenAI", _Recording)

        llm.chat_completion([{"role": "user", "content": "hi"}])

        assert seen, "the client was never constructed"
        assert seen[0]["max_retries"] == 0


class TestCompleteTextRequirement:
    @pytest.mark.parametrize("reason", ["length", "content_filter", "tool_calls", "function_call", "unknown", None, "missing"])
    def test_incomplete_text_is_discarded_without_a_second_paid_request(self, monkeypatch, reason):
        _use_provider(monkeypatch, "OPENAI_API_KEY")
        calls, spends = [], []
        choice = SimpleNamespace(message=_Msg("A plausible but incomplete draft"))
        if reason != "missing":
            choice.finish_reason = reason

        def create(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[choice])

        monkeypatch.setattr(_FakeCompletions, "create", staticmethod(create))
        monkeypatch.setattr(llm.llm_budget, "spend", lambda: spends.append(True))
        monkeypatch.setattr(llm.time, "sleep", lambda *_: pytest.fail("Incomplete output must not retry"))
        assert llm.chat_completion([{"role": "user", "content": "edit"}], require_complete=True) is None
        assert len(calls) == len(spends) == 1
        assert "require_complete" not in calls[0]

    @pytest.mark.parametrize("reason", ["stop", "length", "missing"])
    def test_default_contract_keeps_returning_existing_provider_text(self, monkeypatch, reason):
        _use_provider(monkeypatch, "OPENAI_API_KEY")
        choice = SimpleNamespace(message=_Msg(" retained "))
        if reason != "missing":
            choice.finish_reason = reason
        monkeypatch.setattr(_FakeCompletions, "create", staticmethod(lambda **_: SimpleNamespace(choices=[choice])))
        assert llm.chat_completion([{"role": "user", "content": "edit"}]) == "retained"

    def test_confirmed_stop_returns_the_text(self, monkeypatch):
        _use_provider(monkeypatch, "OPENAI_API_KEY")
        choice = SimpleNamespace(message=_Msg(" complete "), finish_reason="stop")
        monkeypatch.setattr(_FakeCompletions, "create", staticmethod(lambda **_: SimpleNamespace(choices=[choice])))
        assert llm.chat_completion([{"role": "user", "content": "edit"}], require_complete=True) == "complete"

    def test_empty_choices_do_not_trigger_a_second_paid_request(self, monkeypatch):
        _use_provider(monkeypatch, "OPENAI_API_KEY")
        calls = []
        def create(**_kwargs):
            calls.append(True)
            return SimpleNamespace(choices=[])
        monkeypatch.setattr(_FakeCompletions, "create", staticmethod(create))
        monkeypatch.setattr(llm.time, "sleep", lambda *_: pytest.fail("Empty output must not retry"))
        assert llm.chat_completion([{"role": "user", "content": "edit"}], require_complete=True) is None
        assert len(calls) == 1


class TestDeadlineAwareCompletion:
    """A route that owns a wall-clock budget passes it down. Each attempt's HTTP
    timeout is cut to what is left, and a second (billed) attempt is not started
    with under 10 s left: run_blocking cannot stop a running thread, so a late
    retry would only spend money into the next stage's time."""

    def _clocked(self, monkeypatch, now=100.0):
        clock = {"now": now}
        monkeypatch.setattr(llm.time, "monotonic", lambda: clock["now"])
        monkeypatch.setattr(llm.time, "sleep", lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
        return clock

    def _recording(self, monkeypatch, create):
        import openai

        timeouts: list[float] = []

        class _Recording(_FakeOpenAI):
            def __init__(self, **kwargs):
                timeouts.append(kwargs["timeout"])
                super().__init__(**kwargs)

        _use_provider(monkeypatch, "OPENAI_API_KEY")
        monkeypatch.setattr(openai, "OpenAI", _Recording)
        monkeypatch.setattr(_FakeCompletions, "create", staticmethod(create))
        return timeouts

    def test_request_timeout_replaces_the_default_per_attempt_timeout(self, monkeypatch):
        timeouts = self._recording(monkeypatch, lambda **_: _FakeResp("ok"))
        assert llm.chat_completion([{"role": "user", "content": "hi"}], request_timeout=33.0) == "ok"
        assert timeouts == [33.0]

    def test_an_attempt_never_outlives_the_deadline(self, monkeypatch):
        clock = self._clocked(monkeypatch)
        timeouts = self._recording(monkeypatch, lambda **_: _FakeResp("ok"))
        assert llm.chat_completion([{"role": "user", "content": "hi"}], request_timeout=40.0,
                                   deadline=clock["now"] + 12.5) == "ok"
        assert timeouts == [pytest.approx(12.5)]

    def test_no_second_attempt_with_under_ten_seconds_left(self, monkeypatch):
        clock = self._clocked(monkeypatch)
        spends = []
        monkeypatch.setattr(llm.llm_budget, "spend", lambda: spends.append(True))

        def create(**_kwargs):
            clock["now"] += 15.0
            raise TimeoutError("provider timed out")

        timeouts = self._recording(monkeypatch, create)
        assert llm.chat_completion([{"role": "user", "content": "hi"}], request_timeout=40.0,
                                   deadline=clock["now"] + 24.0) is None
        assert timeouts == [pytest.approx(24.0)] and len(spends) == 1

    def test_a_retry_still_happens_with_time_to_spare(self, monkeypatch):
        clock = self._clocked(monkeypatch)
        attempts = []

        def create(**_kwargs):
            attempts.append(clock["now"])
            clock["now"] += 5.0
            if len(attempts) == 1:
                raise TimeoutError("provider timed out")
            return _FakeResp("second")

        timeouts = self._recording(monkeypatch, create)
        assert llm.chat_completion([{"role": "user", "content": "hi"}], request_timeout=20.0,
                                   deadline=clock["now"] + 40.0) == "second"
        assert timeouts == [pytest.approx(20.0), pytest.approx(20.0)]

    def test_a_passed_deadline_spends_nothing(self, monkeypatch):
        clock = self._clocked(monkeypatch)
        spends = []
        monkeypatch.setattr(llm.llm_budget, "spend", lambda: spends.append(True))
        timeouts = self._recording(monkeypatch, lambda **_: pytest.fail("no attempt after the deadline"))
        assert llm.chat_completion([{"role": "user", "content": "hi"}], deadline=clock["now"] - 0.1) is None
        assert timeouts == [] and spends == []

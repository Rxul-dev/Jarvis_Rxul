"""Unit tests for :mod:`backend.core.intent_router`."""

from __future__ import annotations

import pytest

from backend.core.intent_router import IntentDecision, IntentRouter
from backend.core.schemas import ChatMessage


def test_regex_classify_timer(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify("Set a timer for 5 minutes")
    assert decision is not None
    assert decision.intent == "tool"
    assert decision.tool_hint == "timer"
    assert decision.source == "regex"


def test_regex_classify_small_talk(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify("hello there")
    assert decision is not None
    assert decision.intent == "small_talk"
    # Small talk must route to the *primary* model — the judge model is
    # JSON-tuned and returns empty content for conversation.
    assert decision.model == settings.primary_model


def test_regex_classify_recall(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify("do you remember what I said yesterday?")
    assert decision is not None
    assert decision.intent == "recall"


def test_regex_classify_reasoning_long_query(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    long_query = " ".join(["explain"] * 40)
    decision = router.regex_classify(long_query)
    assert decision is not None
    assert decision.intent == "reasoning"
    assert decision.model == settings.smart_model


def test_regex_classify_uncertain_returns_none(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    assert router.regex_classify("Tell me a joke about a duck.") is None


@pytest.mark.asyncio
async def test_llm_classify_uses_judge(settings, monkeypatch) -> None:
    class StubLLM:
        async def complete(self, messages: list[ChatMessage], **kwargs):
            assert kwargs["model"] == settings.judge_model
            return '{"intent": "reasoning", "tool": null, "confidence": 0.9}'

    router = IntentRouter(llm=StubLLM(), cfg=settings)
    decision = await router.llm_classify("Plan a refactor of my repo")
    assert isinstance(decision, IntentDecision)
    assert decision.intent == "reasoning"
    assert decision.model == settings.smart_model
    assert decision.source == "llm"


@pytest.mark.parametrize(
    "phrase,expected_tool",
    [
        ("ponme un temporizador de 5 minutos", "timer"),
        ("recuérdame regar las plantas", "reminder"),
        ("abre Safari", "app_launch"),
        ("copia esto al portapapeles", "clipboard"),
        ("busca archivos PDF", "file_search"),
        ("cómo está la batería?", "system_stats"),
        ("ejecuta python para sumar 2+2", "code_runner"),
        ("busca en la web noticias de hoy", "web_search"),
    ],
)
def test_regex_classify_spanish_tool_patterns(
    phrase: str, expected_tool: str, settings
) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify(phrase)
    assert decision is not None, f"no match for: {phrase!r}"
    assert decision.intent == "tool"
    assert decision.tool_hint == expected_tool


@pytest.mark.parametrize(
    "phrase",
    [
        "hola",
        "buenos días",
        "qué tal",
        "cómo estás",
        "gracias",
        "adiós",
        "quién eres",
        "cómo te llamas",
    ],
)
def test_regex_classify_spanish_small_talk(phrase: str, settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify(phrase)
    assert decision is not None
    assert decision.intent == "small_talk"


def test_regex_classify_spanish_recall(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify("¿te acuerdas de lo que te dije ayer?")
    assert decision is not None
    assert decision.intent == "recall"


def test_regex_classify_spanish_reasoning(settings) -> None:
    router = IntentRouter(llm=None, cfg=settings)
    decision = router.regex_classify("explica en detalle cómo funciona el quicksort")
    assert decision is not None
    assert decision.intent == "reasoning"
    assert decision.model == settings.smart_model


@pytest.mark.asyncio
async def test_classify_falls_back_when_judge_fails(settings) -> None:
    class BrokenLLM:
        async def complete(self, *_a, **_kw):
            raise RuntimeError("boom")

    router = IntentRouter(llm=BrokenLLM(), cfg=settings)
    decision = await router.classify("Tell me a joke about a duck.")
    assert decision.source == "fallback"
    assert decision.intent == "reasoning"
    assert decision.confidence == 0.0

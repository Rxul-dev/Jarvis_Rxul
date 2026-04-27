"""Unit tests for :mod:`backend.core.hardware`."""

from __future__ import annotations

import pytest

from backend.core import hardware


@pytest.mark.parametrize(
    "ram_gb,expected_tier,expected_smart",
    [
        (4.0, "tiny", "llama3.2:3b"),
        (8.0, "compact", "llama3.2:3b"),
        (10.0, "lite", "llama3.1:8b"),
        (16.0, "balanced", "qwen2.5:7b"),
        (24.0, "pro", "qwen2.5:14b"),
        (64.0, "max", "qwen2.5:32b"),
        (128.0, "ultra", "llama3.3:70b"),
    ],
)
def test_recommend_picks_expected_tier(
    ram_gb: float, expected_tier: str, expected_smart: str, monkeypatch
) -> None:
    monkeypatch.setattr(hardware, "_total_ram_gb", lambda: ram_gb)
    profile = hardware.recommend(env={})
    assert profile.tier == expected_tier
    assert profile.smart == expected_smart
    assert profile.judge == "gemma3:1b"  # judge is constant across tiers
    assert profile.embed == "nomic-embed-text"


def test_recommend_honours_env_overrides() -> None:
    profile = hardware.recommend(
        ram_gb_override=16.0,
        env={
            "JARVIS_PRIMARY_MODEL": "custom-primary",
            "JARVIS_SMART_MODEL": "custom-smart",
            "JARVIS_JUDGE_MODEL": "custom-judge",
            "JARVIS_EMBED_MODEL": "custom-embed",
        },
    )
    assert profile.primary == "custom-primary"
    assert profile.smart == "custom-smart"
    assert profile.judge == "custom-judge"
    assert profile.embed == "custom-embed"
    # Tier is still derived from RAM, not from overrides.
    assert profile.tier == "balanced"


def test_models_property_dedupes() -> None:
    """Tiers where primary == smart shouldn't pull the same handle twice."""

    profile = hardware.recommend(ram_gb_override=8.0, env={})  # compact tier
    assert profile.primary == profile.smart  # both 3b on this tier
    assert profile.models.count(profile.primary) == 1


def test_zero_ram_falls_through_to_tiny(monkeypatch) -> None:
    """If RAM probing totally fails we should still produce a usable plan."""

    monkeypatch.setattr(hardware, "_total_ram_gb", lambda: 0.0)
    profile = hardware.recommend(env={})
    assert profile.tier == "tiny"
    assert profile.primary == "llama3.2:1b"


def test_to_dict_is_json_safe() -> None:
    import json

    profile = hardware.recommend(ram_gb_override=16.0, env={})
    payload = json.dumps(profile.to_dict())
    assert "balanced" in payload
    assert "qwen2.5:7b" in payload

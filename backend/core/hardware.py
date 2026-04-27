"""Hardware probe + automatic Ollama-model tier selection.

Apple Silicon Macs share a single pool of unified memory between the CPU
and the GPU, so total physical RAM is the dominant constraint when picking
a local LLM. On Intel Macs Ollama falls back to CPU-only inference, which
is even more sensitive to model size. Either way, we use system RAM as the
main lever.

The :func:`recommend` function returns a :class:`HardwareProfile` with the
three model handles the rest of the backend cares about (``primary``,
``smart``, ``judge``) plus a human-readable ``tier`` label. The mapping
is intentionally conservative: we leave roughly 4 GB of headroom for the
OS, the HUD, ChromaDB and the user's other apps, so loading the *smart*
model never thrashes swap.

Run this module directly to print the JSON the install script consumes::

    python -m backend.core.hardware

Override the auto-selection with ``JARVIS_PRIMARY_MODEL`` /
``JARVIS_SMART_MODEL`` / ``JARVIS_JUDGE_MODEL`` environment variables —
the recommendation only fills *unset* fields.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass
from typing import Iterable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tier table
# ---------------------------------------------------------------------------
#
# Approximate RAM footprint (Q4_K_M quantization, Ollama defaults):
#
#   llama3.2:1b   ~0.9 GB     gemma3:1b   ~0.9 GB
#   llama3.2:3b   ~2.0 GB     qwen2.5:7b  ~4.7 GB
#   llama3.1:8b   ~4.9 GB     qwen2.5:14b ~9.0 GB
#   qwen2.5:32b  ~20.0 GB     llama3.3:70b ~42 GB
#
# We require `smart_model_size + 4 GB` ≤ total RAM so that the heavyweight
# brain can load without forcing the OS into swap. The "primary" model is
# always at least one tier smaller so day-to-day chat stays snappy.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HardwareProfile:
    tier: str
    total_ram_gb: float
    cpu_count: int
    arch: str
    chip: str  # e.g. "Apple M2 Pro" or "Intel Core i7"
    primary: str
    smart: str
    judge: str
    embed: str
    rationale: str

    @property
    def models(self) -> tuple[str, ...]:
        # de-duplicated, preserving order — used by setup.sh to pull
        seen: list[str] = []
        for m in (self.primary, self.smart, self.judge, self.embed):
            if m and m not in seen:
                seen.append(m)
        return tuple(seen)

    def to_dict(self) -> dict[str, object]:
        d = asdict(self)
        d["models"] = list(self.models)
        return d


# Tier rows are evaluated top-down; the first row whose `min_gb` is met by
# the host's RAM wins. Keep this ordered from largest to smallest.
_TIERS: tuple[dict[str, object], ...] = (
    {
        "name": "ultra",
        "min_gb": 96,
        "primary": "qwen2.5:14b",
        "smart": "llama3.3:70b",
        "judge": "gemma3:1b",
        "rationale": "≥96 GB unified memory: 70B reasoning model fits comfortably.",
    },
    {
        "name": "max",
        "min_gb": 48,
        "primary": "qwen2.5:14b",
        "smart": "qwen2.5:32b",
        "judge": "gemma3:1b",
        "rationale": "≥48 GB: 32B smart model with 14B as fast primary.",
    },
    {
        "name": "pro",
        "min_gb": 24,
        "primary": "qwen2.5:7b",
        "smart": "qwen2.5:14b",
        "judge": "gemma3:1b",
        "rationale": "≥24 GB: 14B reasoning, 7B day-to-day.",
    },
    {
        "name": "balanced",
        "min_gb": 14,
        "primary": "llama3.2:3b",
        "smart": "qwen2.5:7b",
        "judge": "gemma3:1b",
        "rationale": "≥14 GB: 7B reasoning, 3B fast primary (default M1/M2 16 GB).",
    },
    {
        "name": "lite",
        "min_gb": 9,
        "primary": "llama3.2:3b",
        "smart": "llama3.1:8b",
        "judge": "gemma3:1b",
        "rationale": "9–14 GB: 8B reasoning, 3B fast primary.",
    },
    {
        "name": "compact",
        "min_gb": 7,
        "primary": "llama3.2:3b",
        "smart": "llama3.2:3b",
        "judge": "gemma3:1b",
        "rationale": "7–9 GB: stays on 3B for both roles to avoid swap.",
    },
    {
        "name": "tiny",
        "min_gb": 0,
        "primary": "llama3.2:1b",
        "smart": "llama3.2:3b",
        "judge": "gemma3:1b",
        "rationale": "<7 GB: 1B everywhere, 3B only for explicit reasoning.",
    },
)

_DEFAULT_EMBED = "nomic-embed-text"


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------


def _total_ram_gb() -> float:
    """Best-effort total physical RAM in GB.

    Tries :mod:`psutil` first, then ``sysctl hw.memsize`` (macOS) and finally
    ``/proc/meminfo`` (Linux). Returns ``0.0`` if all probes fail so callers
    fall through to the most conservative tier.
    """

    try:
        import psutil

        return round(psutil.virtual_memory().total / (1024**3), 2)
    except Exception:  # pragma: no cover - psutil is in requirements
        pass

    if shutil.which("sysctl"):
        try:
            out = subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"], text=True, timeout=2
            ).strip()
            return round(int(out) / (1024**3), 2)
        except Exception:
            pass

    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return round(kb / (1024**2), 2)
    except Exception:
        pass
    return 0.0


def _chip_name() -> str:
    """Try to identify the SoC / CPU. Falls back to ``platform.processor``."""

    if platform.system() == "Darwin" and shutil.which("sysctl"):
        try:
            out = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=2
            ).strip()
            if out:
                return out
        except Exception:
            pass
    return platform.processor() or platform.machine() or "unknown"


def _cpu_count() -> int:
    return os.cpu_count() or 1


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def detect() -> dict[str, object]:
    """Return raw hardware facts (cheap, side-effect free)."""

    return {
        "total_ram_gb": _total_ram_gb(),
        "cpu_count": _cpu_count(),
        "arch": platform.machine(),
        "chip": _chip_name(),
        "system": platform.system(),
        "release": platform.release(),
    }


def _select_tier(ram_gb: float) -> dict[str, object]:
    for row in _TIERS:
        if ram_gb >= float(row["min_gb"]):  # type: ignore[arg-type]
            return row
    return _TIERS[-1]  # tiny


def recommend(
    *,
    ram_gb_override: float | None = None,
    env: dict[str, str] | None = None,
) -> HardwareProfile:
    """Pick the best Ollama tier this machine can serve.

    Honors ``JARVIS_PRIMARY_MODEL`` / ``JARVIS_SMART_MODEL`` /
    ``JARVIS_JUDGE_MODEL`` / ``JARVIS_EMBED_MODEL`` overrides — those
    always win, even if the auto-selector would have chosen something
    smaller.
    """

    facts = detect()
    ram = ram_gb_override if ram_gb_override is not None else float(facts["total_ram_gb"])
    row = _select_tier(ram)
    e = env if env is not None else os.environ

    return HardwareProfile(
        tier=str(row["name"]),
        total_ram_gb=ram,
        cpu_count=int(facts["cpu_count"]),
        arch=str(facts["arch"]),
        chip=str(facts["chip"]),
        primary=e.get("JARVIS_PRIMARY_MODEL") or str(row["primary"]),
        smart=e.get("JARVIS_SMART_MODEL") or str(row["smart"]),
        judge=e.get("JARVIS_JUDGE_MODEL") or str(row["judge"]),
        embed=e.get("JARVIS_EMBED_MODEL") or _DEFAULT_EMBED,
        rationale=str(row["rationale"]),
    )


def _print_human(profile: HardwareProfile) -> None:
    bar = "─" * 60
    print(bar)
    print(f"  Hardware     {profile.chip} ({profile.arch}, {profile.cpu_count} cores)")
    print(f"  RAM          {profile.total_ram_gb:.1f} GB")
    print(f"  Tier         {profile.tier}")
    print(f"               {profile.rationale}")
    print(f"  Primary      {profile.primary}")
    print(f"  Smart        {profile.smart}")
    print(f"  Judge        {profile.judge}")
    print(f"  Embeddings   {profile.embed}")
    print(bar)


def _emit_for_shell(profile: HardwareProfile) -> str:
    """Return a string of ``KEY=value`` pairs that ``setup.sh`` can ``eval``."""

    return (
        f"JARVIS_PRIMARY_MODEL={profile.primary}\n"
        f"JARVIS_SMART_MODEL={profile.smart}\n"
        f"JARVIS_JUDGE_MODEL={profile.judge}\n"
        f"JARVIS_EMBED_MODEL={profile.embed}\n"
        f"JARVIS_TIER={profile.tier}\n"
        f"JARVIS_TOTAL_RAM_GB={profile.total_ram_gb}\n"
    )


def main(argv: Iterable[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m backend.core.hardware",
        description="Detect host hardware and recommend Ollama models.",
    )
    parser.add_argument(
        "--format",
        choices=("json", "shell", "human"),
        default="human",
        help="Output format (default: human).",
    )
    parser.add_argument(
        "--ram-gb",
        type=float,
        default=None,
        help="Override detected RAM (useful for testing).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    profile = recommend(ram_gb_override=args.ram_gb)

    if args.format == "json":
        print(json.dumps(profile.to_dict(), indent=2))
    elif args.format == "shell":
        print(_emit_for_shell(profile), end="")
    else:
        _print_human(profile)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

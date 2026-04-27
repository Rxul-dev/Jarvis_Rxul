"""Two-stage intent classification.

Stage 1 — fast regex rules: catches obvious patterns ("set a 5 minute
timer", "open Safari", "what time is it") with zero LLM cost.

Stage 2 — small LLM judge (default ``gemma3:2b``): only consulted when the
regex stage is uncertain. The judge classifies the request into one of:

* ``small_talk``  — chitchat, identity questions, etc.
* ``reasoning``   — long-form thinking, multi-step plans, code review.
* ``tool``        — must invoke a registered tool.
* ``recall``      — answer requires searching long-term memory.

The output also dictates *which* model the chat route loads, so a
short greeting never wakes the 14B-parameter brain.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Iterable

from ..config import Settings, settings
from .llm_client import LLMClient
from .schemas import ChatMessage

logger = logging.getLogger(__name__)


Intent = str  # one of: small_talk | reasoning | tool | recall


@dataclass(frozen=True, slots=True)
class IntentDecision:
    intent: Intent
    model: str
    tool_hint: str | None = None
    confidence: float = 1.0
    source: str = "regex"  # "regex" | "llm" | "fallback"


# ----------------------------------------------------------------------
# Regex rules
# ----------------------------------------------------------------------


# All regexes are bilingual (EN + ES). Spanish accented characters are
# matched with their bare equivalents too (`día|dia`, `cómo|como`, …) so
# users who type without diacritics still trigger the fast path.
_TOOL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(set|start)\s+(a\s+)?timer\b"
            # Spanish nouns are unambiguous on their own; verb stems (pon-,
            # inicia-, arranca-) absorb any clitic/conjugation suffix via \w*
            # so "pon", "ponme", "pongan", "iniciá" all match.
            r"|\b(temporizador|cron(o|ó)metro)\b"
            r"|\b(pon|pongo|pone|inicia|arranca|crea)\w*\s+(un\s+)?"
            r"(temporizador|timer|cron(o|ó)metro)\b",
            re.I,
        ),
        "timer",
    ),
    (
        re.compile(
            r"\b(remind|reminder)\b"
            # Spanish imperative "recuérdame" / "recuerda" / infinitive
            # "recordarme" / noun "recordatorio" / "avísame".
            r"|\b(recu(e|é)rd[aeáé]\w*|record[aá]r\w*|recordatorio|av(i|í)sa\w*)\b",
            re.I,
        ),
        "reminder",
    ),
    (
        re.compile(
            r"\bopen\s+([A-Z][\w\s]+|safari|chrome|finder|terminal)\b"
            r"|\b(abre|abrir|lanza|inicia)\s+([A-Z][\w\s]+|safari|chrome|finder|terminal)\b",
            re.I,
        ),
        "app_launch",
    ),
    (
        re.compile(
            r"\b(copy|paste|clipboard)\b"
            r"|\b(copia|copiar|pega|pegar|portapapeles)\b",
            re.I,
        ),
        "clipboard",
    ),
    (
        re.compile(
            r"\b(find|search)\s+(file|files|document|documents)\b"
            r"|\b(busca|buscar|encuentra|encontrar)\s+(archivo|archivos|documento|documentos)\b",
            re.I,
        ),
        "file_search",
    ),
    (
        re.compile(
            r"\b(cpu|ram|memory|battery|disk)\b"
            r"|\b(memoria|bater(i|í)a|disco|procesador|temperatura)\b",
            re.I,
        ),
        "system_stats",
    ),
    (
        re.compile(
            r"\b(run|exec(ute)?)\s+python\b"
            r"|\b(ejecuta|corre|corré)\s+(c(o|ó)digo|python)\b",
            re.I,
        ),
        "code_runner",
    ),
    (
        re.compile(
            r"\b(google|search the web|look up online)\b"
            r"|\b(busca\s+en\s+(la\s+)?(web|internet|google)|googlea)\b",
            re.I,
        ),
        "web_search",
    ),
    (
        re.compile(
            r"\b(next(\s+song)?|previous(\s+song)?|play|pause|resume|skip)\b"
            r"|\b(siguiente(\s+canci(o|ó)n)?|anterior(\s+canci(o|ó)n)?|"
            r"pausa|reanuda|continuar|reproducir|cambia(r)?\s+de\s+canci(o|ó)n)\b",
            re.I,
        ),
        "media_control",
    ),
)

_SMALL_TALK = re.compile(
    # English greetings + identity questions
    r"^\s*(hi|hello|hey|yo|good (morning|afternoon|evening)|how are you|"
    r"thanks|thank you|bye|goodbye|who are you|what'?s your name"
    # Spanish greetings + identity questions
    r"|hola|buen[ao]s?\s*(d(i|í)as|tardes|noches)|qu(e|é)\s*tal|"
    r"c(o|ó)mo\s*est(a|á)s|gracias|adi(o|ó)s|chao|chau|"
    r"qui(e|é)n\s*eres|c(o|ó)mo\s*te\s*llamas)\b",
    re.I,
)

_RECALL = re.compile(
    r"\b(remember|do you recall|earlier|last time|previously|what did i (say|tell))\b"
    r"|\b(recuerdas|te\s*acuerdas|antes|anteriormente|"
    r"la\s*(u|ú)ltima\s*vez|qu(e|é)\s*te\s*(dije|cont(e|é)))\b",
    re.I,
)

_REASONING_HINTS = re.compile(
    r"\b(why|how does|design|architect(ure)?|prove|explain in detail|"
    r"refactor|debug|optimi[sz]e|trade[- ]?off)\b"
    r"|\b(por\s*qu(e|é)|c(o|ó)mo\s*funciona|dise(n|ñ)a(r)?|arquitectura|"
    r"demuestra|explica\s*(en\s*)?detalle|refactoriza(r)?|depura(r)?|"
    r"optimiza(r)?|compromiso)\b",
    re.I,
)


# ----------------------------------------------------------------------
# Router
# ----------------------------------------------------------------------


class IntentRouter:
    def __init__(
        self,
        llm: LLMClient | None = None,
        cfg: Settings | None = None,
    ) -> None:
        self.cfg = cfg or settings
        self.llm = llm

    # -- Stage 1 ----------------------------------------------------------

    def regex_classify(self, text: str) -> IntentDecision | None:
        s = text.strip()
        if not s:
            return IntentDecision(
                intent="small_talk",
                model=self.cfg.judge_model,
                source="regex",
                confidence=1.0,
            )

        for pattern, hint in _TOOL_PATTERNS:
            if pattern.search(s):
                return IntentDecision(
                    intent="tool",
                    model=self.cfg.primary_model,
                    tool_hint=hint,
                    source="regex",
                )

        if _SMALL_TALK.search(s):
            # Small talk goes to the *primary* chat model, not the judge.
            # The judge (gemma3:1b) is fine-tuned for JSON classification and
            # produces empty / malformed completions for free-form
            # conversation through Ollama's /v1/chat/completions endpoint.
            return IntentDecision(
                intent="small_talk",
                model=self.cfg.primary_model,
                source="regex",
            )

        if _RECALL.search(s):
            return IntentDecision(
                intent="recall",
                model=self.cfg.primary_model,
                source="regex",
            )

        if _REASONING_HINTS.search(s) or len(s.split()) >= 32:
            return IntentDecision(
                intent="reasoning",
                model=self.cfg.smart_model,
                source="regex",
            )
        return None  # uncertain — escalate

    # -- Stage 2 ----------------------------------------------------------

    async def llm_classify(self, text: str) -> IntentDecision:
        if self.llm is None:
            return IntentDecision(
                intent="reasoning",
                model=self.cfg.primary_model,
                source="fallback",
                confidence=0.0,
            )
        prompt = (
            "Classify the user's request (English or Spanish) into exactly "
            "one JSON object: "
            '{"intent": "small_talk|reasoning|tool|recall", '
            '"tool": "<name|null>", "confidence": 0.0-1.0}. '
            "Respond with JSON only, no prose.\n\nUser: " + text.strip()
        )
        try:
            raw = await self.llm.complete(
                [ChatMessage(role="user", content=prompt)],
                model=self.cfg.judge_model,
                temperature=0.0,
                max_tokens=80,
            )
            data = _extract_json(raw)
            intent = data.get("intent", "reasoning")
            tool = data.get("tool")
            conf = float(data.get("confidence", 0.6))
        except Exception as exc:
            logger.info("LLM judge fell back to default: %s", exc)
            return IntentDecision(
                intent="reasoning",
                model=self.cfg.primary_model,
                source="fallback",
                confidence=0.0,
            )

        # Same reasoning as the regex stage: never serve user-facing chat
        # from the judge model. The judge stays exclusively in
        # :meth:`llm_classify` (JSON-only prompt above).
        model = {
            "small_talk": self.cfg.primary_model,
            "tool": self.cfg.primary_model,
            "recall": self.cfg.primary_model,
            "reasoning": self.cfg.smart_model,
        }.get(intent, self.cfg.primary_model)

        return IntentDecision(
            intent=intent,
            model=model,
            tool_hint=tool if isinstance(tool, str) else None,
            confidence=conf,
            source="llm",
        )

    # -- Public ----------------------------------------------------------

    async def classify(self, text: str) -> IntentDecision:
        fast = self.regex_classify(text)
        if fast is not None:
            return fast
        return await self.llm_classify(text)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _extract_json(raw: str) -> dict:
    """Tolerant JSON extractor for tiny judge models that wrap output in prose."""

    raw = raw.strip()
    if raw.startswith("{"):
        return json.loads(raw)
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValueError(f"no json in: {raw!r}")
    return json.loads(match.group(0))


__all__ = ["IntentRouter", "IntentDecision", "Intent"]

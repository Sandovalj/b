from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import ollama
from jinja2 import Environment, FileSystemLoader

import config as cfg
from core.workspace import Workspace
from models.schema import (
    Assumption, AssumptionCategory, Confidence,
    CulturalSignal, CulturalSignalType,
    Evidence, Tension, TensionType, Severity,
)

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


@dataclass
class QueryResult:
    question: str
    answer: str
    confidence: str          # "strong" | "inferred" | "speculative"
    basis: list[str]
    gaps: str | None
    assumptions_used: list[Assumption]
    signals_used: list[CulturalSignal]
    tensions_used: list[Tension]


class QueryEngine:
    def __init__(self, workspace: Workspace, conf: dict | None = None) -> None:
        self._ws   = workspace
        self._conf = conf or cfg.load()
        self._model = self._conf["models"]["query"]

        self._jinja = Environment(
            loader=FileSystemLoader(str(_PROMPTS_DIR)),
            keep_trailing_newline=True,
        )
        self._template = self._jinja.get_template("query.md")

    def ask(
        self,
        question: str,
        system: str | None = None,
        n_retrieve: int = 15,
    ) -> QueryResult:
        """Semantic search → context assembly → LLM synthesis → QueryResult."""
        hits = self._ws.search_semantic(question, n=n_retrieve)

        # Fetch full records; optionally filter by system
        assumptions:     list[Assumption]     = []
        cultural_signals: list[CulturalSignal] = []
        tensions:        list[Tension]        = []

        seen_ids: set[str] = set()

        for hit in hits:
            if hit["id"] in seen_ids:
                continue
            seen_ids.add(hit["id"])

            meta = hit.get("metadata", {})
            hit_system = meta.get("system") or meta.get("system_a", "")
            if system and hit_system and hit_system != system:
                # Also allow cross-system tensions even when filtering
                if hit["kind"] != "tension":
                    continue

            if hit["kind"] == "assumption":
                a = self._ws.get_assumption_by_id(hit["id"])
                if a:
                    assumptions.append(a)
            elif hit["kind"] == "cultural_signal":
                cs = _hit_to_cultural_signal(hit)
                if cs:
                    cultural_signals.append(cs)
            elif hit["kind"] == "tension":
                t = _hit_to_tension(hit)
                if t:
                    tensions.append(t)

        # Render prompt
        prompt = self._template.render(
            question=question,
            system_name=system,
            assumptions=[_assumption_ctx(a) for a in assumptions],
            cultural_signals=[_signal_ctx(cs) for cs in cultural_signals],
            tensions=[_tension_ctx(t) for t in tensions],
        )

        # Call LLM
        raw = _llm_json(self._model, prompt)

        return QueryResult(
            question=question,
            answer=str(raw.get("answer", "(no answer returned)")),
            confidence=str(raw.get("confidence", "speculative")),
            basis=[str(b) for b in raw.get("basis", []) if b],
            gaps=raw.get("gaps") or None,
            assumptions_used=assumptions,
            signals_used=cultural_signals,
            tensions_used=tensions,
        )


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------

def _llm_json(model: str, prompt: str) -> dict:
    try:
        resp = ollama.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            format="json",
        )
        return _extract_json(resp["message"]["content"])
    except json.JSONDecodeError as e:
        return {"answer": f"(malformed response from LLM: {e})", "confidence": "speculative", "basis": [], "gaps": None}
    except Exception as e:
        return {"answer": f"(LLM error: {e})", "confidence": "speculative", "basis": [], "gaps": None}


def _extract_json(content: str) -> dict:
    """Parse JSON from LLM output, handling markdown code fences and stray prose."""
    import re

    # Strategy 1: direct parse
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass

    # Strategy 2: strip markdown code fences (```json ... ``` or ``` ... ```)
    stripped = re.sub(r"^```(?:json)?\s*", "", content.strip(), flags=re.MULTILINE)
    stripped = re.sub(r"\s*```\s*$", "", stripped.strip(), flags=re.MULTILINE)
    try:
        return json.loads(stripped.strip())
    except json.JSONDecodeError:
        pass

    # Strategy 3: find the first complete {...} block in the output
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        return json.loads(match.group(0))

    raise json.JSONDecodeError("No valid JSON found in LLM output", content, 0)


# ---------------------------------------------------------------------------
# Context helpers — lightweight dicts for the Jinja template
# ---------------------------------------------------------------------------

def _assumption_ctx(a: Assumption) -> dict:
    return {
        "statement":   a.statement,
        "category":    a.category.value,
        "confidence":  a.confidence.value,
        "demands_from": a.demands_from,
    }


def _signal_ctx(cs: CulturalSignal) -> dict:
    return {
        "statement":   cs.statement,
        "signal_type": cs.signal_type.value,
        "confidence":  cs.confidence.value,
    }


def _tension_ctx(t: Tension) -> dict:
    return {
        "statement": t.statement,
        "severity":  t.severity.value,
        "type":      t.tension_type.value,
    }


# ---------------------------------------------------------------------------
# Reconstruct lightweight model objects from ChromaDB hit metadata
# (full records for assumptions come from SQLite; signals/tensions are
#  reconstructed from the document + metadata stored in ChromaDB)
# ---------------------------------------------------------------------------

def _hit_to_cultural_signal(hit: dict) -> CulturalSignal | None:
    meta = hit.get("metadata", {})
    try:
        signal_type = CulturalSignalType(meta.get("signal_type", "ownership"))
        confidence  = Confidence(meta.get("confidence", "speculative"))
    except ValueError:
        return None
    return CulturalSignal(
        id=hit["id"],
        system=meta.get("system", ""),
        signal_type=signal_type,
        statement=hit["document"],
        confidence=confidence,
        evidence=[Evidence(file="", line_range=None, pattern="chromadb hit", quote=None)],
    )


def _hit_to_tension(hit: dict) -> Tension | None:
    meta = hit.get("metadata", {})
    try:
        tension_type = TensionType(meta.get("tension_type", "conflict"))
        severity     = Severity(meta.get("severity", "medium"))
    except ValueError:
        return None
    return Tension(
        id=hit["id"],
        tension_type=tension_type,
        assumption_a="",
        assumption_b="",
        system_a=meta.get("system_a", ""),
        system_b=meta.get("system_b", ""),
        statement=hit["document"],
        severity=severity,
        detected_at=__import__("datetime").datetime.utcnow(),
    )

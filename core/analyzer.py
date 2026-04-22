from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import ollama
from jinja2 import Environment, FileSystemLoader

import config as cfg
from core.ingestor import Chunk, ScoredFile
from core.workspace import Workspace
from models.schema import (
    Assumption, AssumptionCategory, Confidence,
    CulturalSignal, CulturalSignalType,
    Evidence, Severity, SystemProfile, Tension, TensionType,
)

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"

_VALID_CATEGORIES   = {e.value for e in AssumptionCategory}
_VALID_CONFIDENCES  = {e.value for e in Confidence}
_VALID_SIGNAL_TYPES = {e.value for e in CulturalSignalType}

# ---------------------------------------------------------------------------
# Synthesis prompt (inline — not a separate file)
# ---------------------------------------------------------------------------

_SYNTHESIS_PROMPT = """\
You are consolidating chunk-level analysis findings for a single file.

Below are structured findings extracted from {chunk_count} chunks of `{file_path}`.
Your task: merge duplicates, resolve contradictions, and return a single coherent
set of assumptions and cultural signals. Do NOT re-read source code. Work only
from the provided records.

Findings:
{findings_json}

Return ONLY a JSON object with the same schema:
{{
  "assumptions": [...],
  "cultural_signals": [...]
}}
"""


class Analyzer:
    def __init__(self, workspace: Workspace, conf: dict | None = None) -> None:
        self._ws   = workspace
        self._conf = conf or cfg.load()
        self._ingestion_model = self._conf["models"]["ingestion"]
        self._tension_threshold = self._conf["tensions"]["similarity_threshold"]

        self._jinja = Environment(
            loader=FileSystemLoader(str(_PROMPTS_DIR)),
            keep_trailing_newline=True,
        )
        self._analyze_template = self._jinja.get_template("analyze.md")

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def analyze_file(
        self,
        chunks: list[Chunk],
        system_name: str,
    ) -> tuple[list[Assumption], list[CulturalSignal]]:
        """Run LLM analysis on all chunks of one file. Return parsed records."""
        if not chunks:
            return [], []

        file_path = str(chunks[0].file_path)
        chunk_results: list[dict] = []

        for chunk in chunks:
            raw = self._analyze_chunk(chunk, system_name)
            chunk_results.append(raw)

        if len(chunk_results) == 1:
            merged = chunk_results[0]
        else:
            merged = self._synthesize_file(chunk_results, file_path)

        return self._parse(merged, system_name, file_path)

    # ------------------------------------------------------------------
    # Human-in-the-loop refinement
    # ------------------------------------------------------------------

    def refine(
        self,
        assumption: Assumption,
        annotation: str,
        root: Path,
    ) -> tuple[Assumption | None, Tension | None]:
        """Re-analyze a specific assumption with architect-supplied context.

        Re-reads the evidence source files, renders the refine.md prompt, calls
        the LLM, and returns a corrected Assumption + optional Tension.
        The caller is responsible for writing results + the annotation to the workspace.
        """
        template = self._jinja.get_template("refine.md")

        # Re-read source files named in the assumption's evidence
        source_files: list[tuple[str, str]] = []
        seen: set[str] = set()
        for ev in assumption.evidence:
            if ev.file in seen:
                continue
            seen.add(ev.file)
            candidate = Path(ev.file)
            if not candidate.is_absolute():
                candidate = root / ev.file
            if candidate.is_file():
                try:
                    source_files.append((ev.file, candidate.read_text(encoding="utf-8", errors="ignore")))
                except OSError:
                    pass

        if not source_files:
            # Fallback: include raw_signal as inline pseudo-file
            source_files = [("<raw signal>", assumption.raw_signal or "(no source available)")]

        prompt = template.render(
            system_name=assumption.system,
            original_statement=assumption.statement,
            original_category=assumption.category.value,
            original_confidence=assumption.confidence.value,
            human_annotation=annotation,
            source_files=source_files,
        )

        raw = _llm_json(self._ingestion_model, prompt)

        refined_assumption = _parse_assumption(
            raw.get("refined_assumption"), assumption.system, assumption.evidence[0].file if assumption.evidence else ""
        )

        tension: Tension | None = None
        raw_tension = raw.get("tension")
        if raw_tension and isinstance(raw_tension, dict) and raw_tension.get("statement"):
            tension = self._parse_refined_tension(raw_tension, assumption, refined_assumption)

        return refined_assumption, tension

    def _parse_refined_tension(
        self,
        raw: dict,
        original: Assumption,
        refined: Assumption | None,
    ) -> Tension | None:
        tension_type_raw = str(raw.get("tension_type", "conflict")).lower()
        valid_types = {e.value for e in TensionType}
        tension_type = TensionType(tension_type_raw) if tension_type_raw in valid_types else TensionType.CONFLICT

        severity_raw = str(raw.get("severity", "medium")).lower()
        valid_sevs = {e.value for e in Severity}
        severity = Severity(severity_raw) if severity_raw in valid_sevs else Severity.MEDIUM

        b_id = refined.id if refined else original.id
        return Tension(
            id=str(uuid.uuid4()),
            tension_type=tension_type,
            assumption_a=original.id,
            assumption_b=b_id,
            system_a=original.system,
            system_b=original.system,  # intra-system tension
            statement=str(raw.get("statement", ""))[:500],
            severity=severity,
            detected_at=datetime.utcnow(),
        )

    # ------------------------------------------------------------------
    # Tension scanner
    # ------------------------------------------------------------------

    def scan_tensions(self, new_assumptions: list[Assumption]) -> list[Tension]:
        """Compare new assumptions against existing workspace, return Tension records."""
        if not new_assumptions:
            return []

        # ChromaDB distance is L2 by default.
        # Lower distance = more similar.  We use a converted threshold:
        # distance_cutoff ≈ 2 * (1 - cosine_similarity_threshold) for unit vectors.
        # This is a calibration approximation — refined at Stage 6.
        distance_cutoff = 2.0 * (1.0 - self._tension_threshold)

        tensions: list[Tension] = []
        seen_pairs: set[frozenset] = set()

        for a in new_assumptions:
            hits = self._ws.search_semantic(a.statement, n=10)
            for hit in hits:
                if hit["kind"] != "assumption":
                    continue
                if hit["distance"] > distance_cutoff:
                    continue
                existing_system = hit["metadata"].get("system", "")
                if existing_system == a.system:
                    continue  # same system — skip intra-system for now

                pair = frozenset([a.id, hit["id"]])
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)

                tension_type, severity = _classify_tension(a, hit)
                statement = _tension_statement(a, hit, tension_type)

                tensions.append(Tension(
                    id=str(uuid.uuid4()),
                    tension_type=tension_type,
                    assumption_a=a.id,
                    assumption_b=hit["id"],
                    system_a=a.system,
                    system_b=existing_system,
                    statement=statement,
                    severity=severity,
                    detected_at=datetime.utcnow(),
                ))

        return tensions

    # ------------------------------------------------------------------
    # LLM calls
    # ------------------------------------------------------------------

    def _analyze_chunk(self, chunk: Chunk, system_name: str) -> dict:
        """Send one chunk to the ingestion model. Return raw parsed dict."""
        prompt = self._analyze_template.render(
            system_name=system_name,
            file_path=str(chunk.file_path),
            chunk_index=chunk.index + 1,
            chunk_total=chunk.total,
            overlap_prefix=chunk.overlap_prefix,
            content=chunk.content,
        )
        return _llm_json(self._ingestion_model, prompt)

    def _synthesize_file(self, chunk_results: list[dict], file_path: str) -> dict:
        """Merge chunk-level findings into a single coherent record set."""
        findings_json = json.dumps(chunk_results, indent=2)
        prompt = _SYNTHESIS_PROMPT.format(
            chunk_count=len(chunk_results),
            file_path=file_path,
            findings_json=findings_json,
        )
        return _llm_json(self._ingestion_model, prompt)

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    def _parse(
        self,
        raw: dict,
        system_name: str,
        file_path: str,
    ) -> tuple[list[Assumption], list[CulturalSignal]]:
        assumptions: list[Assumption] = []
        cultural_signals: list[CulturalSignal] = []

        for item in raw.get("assumptions", []):
            a = _parse_assumption(item, system_name, file_path)
            if a:
                assumptions.append(a)

        for item in raw.get("cultural_signals", []):
            cs = _parse_cultural_signal(item, system_name, file_path)
            if cs:
                cultural_signals.append(cs)

        return assumptions, cultural_signals


# ---------------------------------------------------------------------------
# Helpers — LLM
# ---------------------------------------------------------------------------

def _llm_json(model: str, prompt: str) -> dict:
    """Call Ollama, request JSON output. Returns parsed dict (best-effort)."""
    import re
    try:
        resp = ollama.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            format="json",
        )
        content = resp["message"]["content"]
        return _extract_json(content)
    except json.JSONDecodeError as e:
        return {"assumptions": [], "cultural_signals": [], "_parse_error": str(e)}
    except Exception as e:
        return {"assumptions": [], "cultural_signals": [], "_llm_error": str(e)}


def _extract_json(content: str) -> dict:
    """Parse JSON from LLM output, handling markdown code fences and stray prose."""
    import re

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass

    stripped = re.sub(r"^```(?:json)?\s*", "", content.strip(), flags=re.MULTILINE)
    stripped = re.sub(r"\s*```\s*$", "", stripped.strip(), flags=re.MULTILINE)
    try:
        return json.loads(stripped.strip())
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        return json.loads(match.group(0))

    raise json.JSONDecodeError("No valid JSON found in LLM output", content, 0)


# ---------------------------------------------------------------------------
# Helpers — Parsing
# ---------------------------------------------------------------------------

def _coerce_confidence(value: Any) -> Confidence:
    if isinstance(value, str) and value.lower() in _VALID_CONFIDENCES:
        return Confidence(value.lower())
    return Confidence.SPECULATIVE


def _coerce_category(value: Any) -> AssumptionCategory:
    if isinstance(value, str) and value.lower() in _VALID_CATEGORIES:
        return AssumptionCategory(value.lower())
    return AssumptionCategory.DEPENDENCY  # safe fallback


def _coerce_signal_type(value: Any) -> CulturalSignalType:
    if isinstance(value, str) and value.lower() in _VALID_SIGNAL_TYPES:
        return CulturalSignalType(value.lower())
    return CulturalSignalType.OWNERSHIP  # safe fallback


def _parse_evidence(items: Any, file_path: str) -> list[Evidence]:
    if not isinstance(items, list):
        return [Evidence(file=file_path, line_range=None, pattern="llm extraction", quote=None)]
    result = []
    for e in items:
        if not isinstance(e, dict):
            continue
        lr = e.get("line_range")
        line_range = tuple(lr[:2]) if isinstance(lr, list) and len(lr) >= 2 else None
        result.append(Evidence(
            file=str(e.get("file", file_path)),
            line_range=line_range,
            pattern=str(e.get("pattern", "llm extraction")),
            quote=e.get("quote") if e.get("quote") else None,
        ))
    return result or [Evidence(file=file_path, line_range=None, pattern="llm extraction", quote=None)]


def _parse_assumption(item: Any, system: str, file_path: str) -> Assumption | None:
    if not isinstance(item, dict):
        return None
    statement = str(item.get("statement", "")).strip()
    if not statement:
        return None
    demands_from = item.get("demands_from", [])
    if not isinstance(demands_from, list):
        demands_from = [str(demands_from)] if demands_from else []
    return Assumption(
        id=str(uuid.uuid4()),
        system=system,
        statement=statement,
        category=_coerce_category(item.get("category")),
        confidence=_coerce_confidence(item.get("confidence")),
        demands_from=[str(d) for d in demands_from],
        raw_signal=str(item.get("raw_signal", ""))[:2000],
        evidence=_parse_evidence(item.get("evidence"), file_path),
    )


def _parse_cultural_signal(item: Any, system: str, file_path: str) -> CulturalSignal | None:
    if not isinstance(item, dict):
        return None
    statement = str(item.get("statement", "")).strip()
    if not statement:
        return None
    return CulturalSignal(
        id=str(uuid.uuid4()),
        system=system,
        signal_type=_coerce_signal_type(item.get("signal_type")),
        statement=statement,
        confidence=_coerce_confidence(item.get("confidence")),
        evidence=_parse_evidence(item.get("evidence"), file_path),
    )


# ---------------------------------------------------------------------------
# Helpers — Tension classification
# ---------------------------------------------------------------------------

def _classify_tension(
    a: Assumption,
    hit: dict,
) -> tuple[TensionType, Severity]:
    """Heuristic tension type + severity from two semantically close assumptions."""
    hit_meta = hit.get("metadata", {})
    hit_cat  = hit_meta.get("category", "")
    a_cat    = a.category.value

    # Same category, different systems → likely conflict or orphan
    if a_cat == hit_cat:
        tension_type = TensionType.CONFLICT
        severity     = Severity.HIGH
    else:
        # Different category — one may depend on the other
        tension_type = TensionType.DEPENDENCY
        severity     = Severity.MEDIUM

    # Downgrade to LOW if either side is speculative
    hit_conf = hit_meta.get("confidence", "")
    if a.confidence == Confidence.SPECULATIVE or hit_conf == "speculative":
        severity = Severity.LOW

    return tension_type, severity


def _tension_statement(a: Assumption, hit: dict, tension_type: TensionType) -> str:
    hit_sys = hit["metadata"].get("system", "unknown")
    hit_doc = hit["document"][:120]
    if tension_type == TensionType.CONFLICT:
        return (
            f"{a.system} assumes: \"{a.statement[:100]}\" — "
            f"conflicts with {hit_sys} assumption: \"{hit_doc}\""
        )
    return (
        f"{a.system} assumption \"{a.statement[:100]}\" "
        f"depends on {hit_sys} honoring: \"{hit_doc}\""
    )

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class AssumptionCategory(str, Enum):
    NETWORK    = "network"
    DATA       = "data"
    IDENTITY   = "identity"
    SCALE      = "scale"
    BOUNDARY   = "boundary"
    DEPENDENCY = "dependency"
    DEPLOYMENT = "deployment"
    CULTURE    = "culture"


class Confidence(str, Enum):
    STRONG      = "strong"
    INFERRED    = "inferred"
    SPECULATIVE = "speculative"


class CulturalSignalType(str, Enum):
    OWNERSHIP   = "ownership"
    TRUST       = "trust"
    URGENCY     = "urgency"
    CONSENSUS   = "consensus"
    PROTECTION  = "protection"
    ABANDONMENT = "abandonment"
    METABOLISM  = "metabolism"


class TensionType(str, Enum):
    CONFLICT    = "conflict"
    DEPENDENCY  = "dependency"
    ORPHAN      = "orphan"
    REINFORCING = "reinforcing"


class Severity(str, Enum):
    HIGH   = "high"
    MEDIUM = "medium"
    LOW    = "low"


@dataclass
class Evidence:
    file: str
    line_range: tuple[int, int] | None
    pattern: str
    quote: str | None


@dataclass
class Assumption:
    id: str
    system: str
    statement: str
    category: AssumptionCategory
    evidence: list[Evidence]
    confidence: Confidence
    demands_from: list[str]
    raw_signal: str


@dataclass
class CulturalSignal:
    id: str
    system: str
    signal_type: CulturalSignalType
    statement: str
    evidence: list[Evidence]
    confidence: Confidence


@dataclass
class Tension:
    id: str
    tension_type: TensionType
    assumption_a: str
    assumption_b: str
    system_a: str
    system_b: str
    statement: str
    severity: Severity
    detected_at: datetime


@dataclass
class SystemProfile:
    id: str
    name: str
    path: str
    ingested_at: datetime
    file_count: int
    languages: list[str]
    assumptions: list[str]
    cultural_signals: list[str]
    summary: str

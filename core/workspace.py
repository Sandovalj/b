from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import chromadb
from chromadb import EmbeddingFunction, Documents, Embeddings

import config as cfg
from models.schema import (
    Assumption, AssumptionCategory, Confidence,
    CulturalSignal, CulturalSignalType,
    Evidence, Severity, SystemProfile, Tension, TensionType,
)


class _OllamaEmbedFn(EmbeddingFunction):
    """ChromaDB embedding function backed by Ollama."""

    def __init__(self, model: str) -> None:
        self._model = model

    def __call__(self, input: Documents) -> Embeddings:
        import ollama
        return [ollama.embeddings(model=self._model, prompt=text)["embedding"] for text in input]


class Workspace:
    def __init__(self, conf: dict | None = None) -> None:
        if conf is None:
            conf = cfg.load()

        ws_path = Path(conf["workspace"]["path"]).expanduser()
        ws_path.mkdir(parents=True, exist_ok=True)

        embed_fn = _OllamaEmbedFn(conf["models"]["embedding"])

        # SQLite (stdlib — no install required)
        self._db = sqlite3.connect(str(ws_path / "workspace.db"), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._init_schema()

        # ChromaDB
        chroma_path = ws_path / "chroma"
        chroma_path.mkdir(exist_ok=True)
        client = chromadb.PersistentClient(path=str(chroma_path))

        self._col_assumptions     = client.get_or_create_collection("b_assumptions",     embedding_function=embed_fn)
        self._col_cultural_signals = client.get_or_create_collection("b_cultural_signals", embedding_function=embed_fn)
        self._col_tensions        = client.get_or_create_collection("b_tensions",        embedding_function=embed_fn)
        self._col_system_profiles = client.get_or_create_collection("b_system_profiles", embedding_function=embed_fn)

    # ------------------------------------------------------------------
    # Schema init
    # ------------------------------------------------------------------

    def _init_schema(self) -> None:
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS systems (
                id          TEXT PRIMARY KEY,
                name        TEXT,
                path        TEXT,
                ingested_at TEXT,
                file_count  INTEGER,
                languages   TEXT,
                summary     TEXT
            );

            CREATE TABLE IF NOT EXISTS assumptions (
                id          TEXT PRIMARY KEY,
                system_id   TEXT REFERENCES systems(id),
                statement   TEXT,
                category    TEXT,
                confidence  TEXT,
                demands_from TEXT,
                raw_signal  TEXT,
                evidence    TEXT
            );

            CREATE TABLE IF NOT EXISTS cultural_signals (
                id          TEXT PRIMARY KEY,
                system_id   TEXT REFERENCES systems(id),
                signal_type TEXT,
                statement   TEXT,
                confidence  TEXT,
                evidence    TEXT
            );

            CREATE TABLE IF NOT EXISTS tensions (
                id               TEXT PRIMARY KEY,
                tension_type     TEXT,
                assumption_a_id  TEXT REFERENCES assumptions(id),
                assumption_b_id  TEXT REFERENCES assumptions(id),
                system_a         TEXT,
                system_b         TEXT,
                statement        TEXT,
                severity         TEXT,
                detected_at      TEXT
            );

            CREATE TABLE IF NOT EXISTS annotations (
                id          TEXT PRIMARY KEY,
                target_id   TEXT,
                target_type TEXT,
                note        TEXT,
                created_at  TEXT
            );

            CREATE TABLE IF NOT EXISTS ingested_files (
                system_id   TEXT,
                file_path   TEXT,
                ingested_at TEXT,
                PRIMARY KEY (system_id, file_path)
            );
        """)
        self._db.commit()

    # ------------------------------------------------------------------
    # Write methods
    # ------------------------------------------------------------------

    def write_system(self, profile: SystemProfile) -> None:
        existing = self._db.execute(
            "SELECT * FROM systems WHERE id=?", (profile.id,)
        ).fetchone()

        if existing:
            merged_file_count = existing["file_count"] + profile.file_count
            merged_langs = sorted(set(json.loads(existing["languages"])) | set(profile.languages))
            primary_path = existing["path"]
        else:
            merged_file_count = profile.file_count
            merged_langs = profile.languages
            primary_path = profile.path

        self._db.execute(
            """INSERT OR REPLACE INTO systems
               (id, name, path, ingested_at, file_count, languages, summary)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                profile.id, profile.name, primary_path,
                datetime.utcnow().isoformat(),
                merged_file_count,
                json.dumps(merged_langs),
                profile.summary,
            ),
        )
        self._db.commit()
        self._col_system_profiles.upsert(
            ids=[profile.id],
            documents=[profile.summary or profile.name],
            metadatas=[{"name": profile.name, "path": primary_path, "file_count": merged_file_count}],
        )

    def write_assumption(self, a: Assumption) -> None:
        self._db.execute(
            """INSERT OR REPLACE INTO assumptions
               (id, system_id, statement, category, confidence, demands_from, raw_signal, evidence)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                a.id, a.system, a.statement,
                a.category.value, a.confidence.value,
                json.dumps(a.demands_from),
                a.raw_signal,
                json.dumps([_evidence_to_dict(e) for e in a.evidence]),
            ),
        )
        self._db.commit()
        self._col_assumptions.upsert(
            ids=[a.id],
            documents=[a.statement],
            metadatas=[{"system": a.system, "category": a.category.value, "confidence": a.confidence.value}],
        )

    def write_cultural_signal(self, s: CulturalSignal) -> None:
        self._db.execute(
            """INSERT OR REPLACE INTO cultural_signals
               (id, system_id, signal_type, statement, confidence, evidence)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                s.id, s.system, s.signal_type.value, s.statement,
                s.confidence.value,
                json.dumps([_evidence_to_dict(e) for e in s.evidence]),
            ),
        )
        self._db.commit()
        self._col_cultural_signals.upsert(
            ids=[s.id],
            documents=[s.statement],
            metadatas=[{"system": s.system, "signal_type": s.signal_type.value, "confidence": s.confidence.value}],
        )

    def write_tension(self, t: Tension) -> None:
        self._db.execute(
            """INSERT OR REPLACE INTO tensions
               (id, tension_type, assumption_a_id, assumption_b_id,
                system_a, system_b, statement, severity, detected_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                t.id, t.tension_type.value,
                t.assumption_a, t.assumption_b,
                t.system_a, t.system_b,
                t.statement, t.severity.value,
                t.detected_at.isoformat(),
            ),
        )
        self._db.commit()
        self._col_tensions.upsert(
            ids=[t.id],
            documents=[t.statement],
            metadatas=[{
                "system_a": t.system_a, "system_b": t.system_b,
                "tension_type": t.tension_type.value, "severity": t.severity.value,
            }],
        )

    def write_annotation(self, target_id: str, note: str, target_type: str = "assumption") -> None:
        self._db.execute(
            "INSERT INTO annotations (id, target_id, target_type, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), target_id, target_type, note, datetime.utcnow().isoformat()),
        )
        self._db.commit()

    def delete_system(self, system_id: str) -> None:
        """Remove a system and all its records from both SQLite and ChromaDB."""
        # Collect IDs before deleting so we can purge ChromaDB too
        a_ids  = [r[0] for r in self._db.execute("SELECT id FROM assumptions      WHERE system_id=?", (system_id,)).fetchall()]
        cs_ids = [r[0] for r in self._db.execute("SELECT id FROM cultural_signals WHERE system_id=?", (system_id,)).fetchall()]
        t_ids  = [r[0] for r in self._db.execute(
            "SELECT id FROM tensions WHERE system_a=? OR system_b=?", (system_id, system_id)
        ).fetchall()]

        self._db.executescript(f"""
            DELETE FROM ingested_files   WHERE system_id = '{system_id}';
            DELETE FROM annotations      WHERE target_id IN (
                SELECT id FROM assumptions WHERE system_id = '{system_id}'
            );
            DELETE FROM assumptions      WHERE system_id = '{system_id}';
            DELETE FROM cultural_signals WHERE system_id = '{system_id}';
            DELETE FROM tensions         WHERE system_a  = '{system_id}' OR system_b = '{system_id}';
            DELETE FROM systems          WHERE id        = '{system_id}';
        """)
        self._db.commit()

        if a_ids:
            self._col_assumptions.delete(ids=a_ids)
        if cs_ids:
            self._col_cultural_signals.delete(ids=cs_ids)
        if t_ids:
            self._col_tensions.delete(ids=t_ids)
        try:
            self._col_system_profiles.delete(ids=[system_id])
        except Exception:
            pass

    def mark_file_ingested(self, system_id: str, file_path: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO ingested_files (system_id, file_path, ingested_at) VALUES (?, ?, ?)",
            (system_id, file_path, datetime.utcnow().isoformat()),
        )
        self._db.commit()

    # ------------------------------------------------------------------
    # Read methods
    # ------------------------------------------------------------------

    def get_ingested_file_paths(self, system_id: str) -> set[str]:
        rows = self._db.execute(
            "SELECT file_path FROM ingested_files WHERE system_id=?", (system_id,)
        ).fetchall()
        return {row[0] for row in rows}

    def search_semantic(self, query: str, n: int = 10) -> list[dict]:
        results: list[dict] = []
        for col, kind in (
            (self._col_assumptions,      "assumption"),
            (self._col_cultural_signals, "cultural_signal"),
            (self._col_tensions,         "tension"),
        ):
            count = col.count()
            if count == 0:
                continue
            r = col.query(query_texts=[query], n_results=min(n, count))
            for i, doc_id in enumerate(r["ids"][0]):
                results.append({
                    "kind":     kind,
                    "id":       doc_id,
                    "document": r["documents"][0][i],
                    "metadata": r["metadatas"][0][i],
                    "distance": r["distances"][0][i],
                })
        results.sort(key=lambda x: x["distance"])
        return results[:n]

    def get_systems(self) -> list[SystemProfile]:
        rows = self._db.execute("SELECT * FROM systems ORDER BY ingested_at DESC").fetchall()
        profiles = []
        for row in rows:
            a_ids  = [r[0] for r in self._db.execute("SELECT id FROM assumptions     WHERE system_id=?", (row["id"],)).fetchall()]
            cs_ids = [r[0] for r in self._db.execute("SELECT id FROM cultural_signals WHERE system_id=?", (row["id"],)).fetchall()]
            profiles.append(SystemProfile(
                id=row["id"], name=row["name"], path=row["path"],
                ingested_at=datetime.fromisoformat(row["ingested_at"]),
                file_count=row["file_count"],
                languages=json.loads(row["languages"]),
                assumptions=a_ids, cultural_signals=cs_ids,
                summary=row["summary"],
            ))
        return profiles

    def get_assumption_by_id(self, assumption_id: str) -> Assumption | None:
        row = self._db.execute(
            "SELECT * FROM assumptions WHERE id=?", (assumption_id,)
        ).fetchone()
        return _row_to_assumption(row) if row else None

    def get_assumptions(
        self,
        system: str | None = None,
        category: AssumptionCategory | None = None,
        confidence: Confidence | None = None,
    ) -> list[Assumption]:
        sql, params = "SELECT * FROM assumptions WHERE 1=1", []
        if system:     sql += " AND system_id=?";   params.append(system)
        if category:   sql += " AND category=?";    params.append(category.value)
        if confidence: sql += " AND confidence=?";  params.append(confidence.value)
        return [_row_to_assumption(row) for row in self._db.execute(sql, params).fetchall()]

    def get_cultural_signals(
        self,
        system: str | None = None,
        signal_type: CulturalSignalType | None = None,
    ) -> list[CulturalSignal]:
        sql, params = "SELECT * FROM cultural_signals WHERE 1=1", []
        if system:      sql += " AND system_id=?";    params.append(system)
        if signal_type: sql += " AND signal_type=?";  params.append(signal_type.value)
        return [_row_to_cultural_signal(row) for row in self._db.execute(sql, params).fetchall()]

    def get_tensions(
        self,
        system: str | None = None,
        severity: Severity | None = None,
    ) -> list[Tension]:
        sql, params = "SELECT * FROM tensions WHERE 1=1", []
        if system:   sql += " AND (system_a=? OR system_b=?)"; params.extend([system, system])
        if severity: sql += " AND severity=?";                 params.append(severity.value)
        return [
            Tension(
                id=row["id"],
                tension_type=TensionType(row["tension_type"]),
                assumption_a=row["assumption_a_id"],
                assumption_b=row["assumption_b_id"],
                system_a=row["system_a"], system_b=row["system_b"],
                statement=row["statement"],
                severity=Severity(row["severity"]),
                detected_at=datetime.fromisoformat(row["detected_at"]),
            )
            for row in self._db.execute(sql, params).fetchall()
        ]

    def close(self) -> None:
        self._db.close()


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _evidence_to_dict(e: Evidence) -> dict:
    return {
        "file": e.file,
        "line_range": list(e.line_range) if e.line_range else None,
        "pattern": e.pattern,
        "quote": e.quote,
    }


def _row_to_assumption(row: sqlite3.Row) -> Assumption:
    return Assumption(
        id=row["id"], system=row["system_id"],
        statement=row["statement"],
        category=AssumptionCategory(row["category"]),
        confidence=Confidence(row["confidence"]),
        demands_from=json.loads(row["demands_from"]),
        raw_signal=row["raw_signal"],
        evidence=[_dict_to_evidence(e) for e in json.loads(row["evidence"])],
    )


def _row_to_cultural_signal(row: sqlite3.Row) -> CulturalSignal:
    return CulturalSignal(
        id=row["id"], system=row["system_id"],
        signal_type=CulturalSignalType(row["signal_type"]),
        statement=row["statement"],
        confidence=Confidence(row["confidence"]),
        evidence=[_dict_to_evidence(e) for e in json.loads(row["evidence"])],
    )


def _dict_to_evidence(d: dict) -> Evidence:
    lr = d.get("line_range")
    return Evidence(
        file=d["file"],
        line_range=tuple(lr) if lr else None,
        pattern=d["pattern"],
        quote=d.get("quote"),
    )

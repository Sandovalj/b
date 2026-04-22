from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import config as cfg


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _est_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars per token."""
    return max(1, len(text) // 4)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class ScoredFile:
    path: Path
    score: int
    signals: list[str]      # signal category names that matched


@dataclass
class Chunk:
    file_path: Path
    content: str
    index: int              # 0-based chunk index within the file
    total: int              # total chunks for this file
    overlap_prefix: str     # tail lines of preceding chunk (empty for index 0)

    @property
    def est_tokens(self) -> int:
        return _est_tokens(self.overlap_prefix + self.content)


# ---------------------------------------------------------------------------
# Signal detection
# ---------------------------------------------------------------------------

# Patterns that indicate each signal category.  Applied to file content.
_CONTENT_SIGNALS: dict[str, re.Pattern] = {
    "error_handling": re.compile(
        r"\btry\b|\bcatch\b|\bexcept\b|\bfinally\b|\bthrow\b|\braise\b"
        r"|Exception\b|\brescue\b",
        re.IGNORECASE,
    ),
    "external_calls": re.compile(
        r"\bhttp\b|\bhttps\b|\bcurl\b|\bfetch\b"
        r"|requests\.|axios\.|GuzzleHttp|guzzle"
        r"|\bApiClient\b|\bRestClient\b|\burllib\b",
        re.IGNORECASE,
    ),
    "auth_identity": re.compile(
        r"\bauth\b|\blogin\b|\btoken\b|\bjwt\b|\bpassword\b"
        r"|\boauth\b|\bcredential|\bsession\b|\bpermission\b"
        r"|\bAuthorization\b|\bBearer\b|\brole\b",
        re.IGNORECASE,
    ),
    "config_env": re.compile(
        r"\benv\b|ENV\b|getenv\b|os\.environ"
        r"|\bconfig\b|\bdotenv\b|\.toml\b|\.yaml\b|\.ini\b",
        re.IGNORECASE,
    ),
    "db_schema_migrations": re.compile(
        r"\bmigrat|\bschema\b"
        r"|\bSELECT\b|\bINSERT\b|\bUPDATE\b|\bDELETE\b|\bCREATE TABLE\b"
        r"|\beloquent\b|->table\(|->column\(",
        re.IGNORECASE,
    ),
    "dead_code": re.compile(
        r"#\s*TODO|#\s*FIXME|#\s*HACK|#\s*XXX"
        r"|//\s*TODO|//\s*FIXME|//\s*HACK"
        r"|\bDEPRECATED\b|@deprecated",
        re.IGNORECASE,
    ),
    "dependency_injection": re.compile(
        r"\bcontainer\b|\bbind\b|\binject|\bprovider\b"
        r"|\bsingleton\b|\bfacade\b|\bServiceProvider\b"
        r"|\bIoC\b|\bDI\b|\bregister\b",
        re.IGNORECASE,
    ),
}

# Filename-based signals
_TEST_RE  = re.compile(r"(test_|_test\.|\.test\.|\.spec\.|_spec\.|[/\\]tests?[/\\]|[/\\]specs?[/\\])", re.IGNORECASE)
_UTIL_RE  = re.compile(r"(util|helper|common|shared|support|[/\\]lib[/\\])", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Boundary detection — language-aware
# ---------------------------------------------------------------------------

# Patterns anchored to the START of a line (re.MULTILINE).
_BOUNDARY_PATTERNS: dict[str, re.Pattern] = {
    "php": re.compile(
        r"^(?:abstract |final )?(?:class |interface |trait |function )",
        re.MULTILINE,
    ),
    "python": re.compile(
        r"^(?:class |def |async def )",
        re.MULTILINE,
    ),
    "javascript": re.compile(
        r"^(?:class |function |async function |const \w+ = |export (?:default )?(?:class |function ))",
        re.MULTILINE,
    ),
    "typescript": re.compile(
        r"^(?:class |function |async function |const \w+ = |interface |type \w+ = |export (?:default )?(?:class |function |interface ))",
        re.MULTILINE,
    ),
    "generic": re.compile(r"^\s*$", re.MULTILINE),   # blank-line separation
}

_EXT_LANG: dict[str, str] = {
    ".php":  "php",
    ".py":   "python",
    ".js":   "javascript",
    ".jsx":  "javascript",
    ".ts":   "typescript",
    ".tsx":  "typescript",
}


def _boundary_line_indices(content: str, lang: str) -> list[int]:
    """Return sorted list of line indices where semantic boundaries start."""
    pattern = _BOUNDARY_PATTERNS[lang]
    indices = {0}  # always start from the top
    for m in pattern.finditer(content):
        ln = content[: m.start()].count("\n")
        if ln > 0:
            indices.add(ln)
    return sorted(indices)


# ---------------------------------------------------------------------------
# .bignore support
# ---------------------------------------------------------------------------

def _load_bignore(root: Path) -> tuple[set[str], list[str]]:
    """Read <root>/.bignore and return (extra_skip_dirs, extra_skip_globs).

    File format (same conventions as .gitignore):
      - One entry per line
      - Lines starting with # are comments
      - Blank lines are ignored
      - Lines containing *, ?, or / are treated as glob patterns (matched
        against the filename via fnmatch)
      - All other lines are treated as directory names to skip entirely
    """
    bignore = root / ".bignore"
    if not bignore.exists():
        return set(), []

    extra_dirs: set[str] = set()
    extra_globs: list[str] = []

    for raw in bignore.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if any(c in line for c in ("*", "?", "/")):
            extra_globs.append(line)
        else:
            extra_dirs.add(line)

    return extra_dirs, extra_globs


# ---------------------------------------------------------------------------
# Ingestor
# ---------------------------------------------------------------------------

class Ingestor:
    def __init__(self, conf: dict | None = None) -> None:
        c = conf or cfg.load()
        excl = c["exclusions"]
        self._skip_dirs  = set(excl["dirs"])
        self._skip_exts  = set(excl["extensions"])
        self._skip_globs = excl["patterns"]
        self._min_bytes  = c["ingestion"]["min_file_bytes"]
        self._large_kb   = c["ingestion"]["large_file_threshold_kb"]
        self._target_tok = c["chunking"]["target_chunk_tokens"]
        self._overlap_ln = c["chunking"]["chunk_overlap_lines"]
        self._weights    = c["priorities"]

    # ------------------------------------------------------------------
    # Walk
    # ------------------------------------------------------------------

    def walk(self, root: Path) -> Iterator[Path]:
        """Yield every eligible file under root, respecting exclusions."""
        local_dirs, local_globs = _load_bignore(root)
        skip_dirs  = self._skip_dirs  | local_dirs
        skip_globs = self._skip_globs + local_globs

        for item in sorted(root.rglob("*")):
            if not item.is_file():
                continue
            # Excluded directory anywhere in the path
            if any(part in skip_dirs for part in item.parts):
                continue
            # Excluded extension
            if item.suffix.lower() in self._skip_exts:
                continue
            # Excluded filename glob
            if any(fnmatch.fnmatch(item.name, pat) for pat in skip_globs):
                continue
            # Near-empty file
            try:
                if item.stat().st_size < self._min_bytes:
                    continue
            except OSError:
                continue
            yield item

    # ------------------------------------------------------------------
    # Score
    # ------------------------------------------------------------------

    def score(self, path: Path) -> ScoredFile:
        """Score a single file by its signal density."""
        matched: list[str] = []
        total = 0
        path_str = str(path)

        # Filename-convention signals (no content read needed)
        if _TEST_RE.search(path_str):
            matched.append("test_files")
            total += self._weights["test_files"]
        if _UTIL_RE.search(path_str):
            matched.append("utility_helper")
            total += self._weights["utility_helper"]

        # Content-based signals
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ScoredFile(path=path, score=total, signals=matched)

        for signal, pattern in _CONTENT_SIGNALS.items():
            if pattern.search(content):
                matched.append(signal)
                total += self._weights[signal]

        # Deduplicate while preserving order
        seen: set[str] = set()
        deduped = []
        for s in matched:
            if s not in seen:
                seen.add(s)
                deduped.append(s)

        return ScoredFile(path=path, score=total, signals=deduped)

    # ------------------------------------------------------------------
    # Chunk
    # ------------------------------------------------------------------

    def chunk(self, path: Path) -> list[Chunk]:
        """Split a file into semantic chunks at structural boundaries."""
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []

        if not content.strip():
            return []

        # Small files that fit in one window — no splitting
        size_kb = len(content.encode("utf-8", errors="ignore")) / 1024
        if size_kb < self._large_kb and _est_tokens(content) <= self._target_tok:
            return [Chunk(file_path=path, content=content, index=0, total=1, overlap_prefix="")]

        lang = _EXT_LANG.get(path.suffix.lower(), "generic")
        boundary_indices = _boundary_line_indices(content, lang)
        lines = content.splitlines(keepends=True)

        # Build segments: list of (start_line, end_line) slices
        segments: list[tuple[int, int]] = []
        for i, start in enumerate(boundary_indices):
            end = boundary_indices[i + 1] if i + 1 < len(boundary_indices) else len(lines)
            segments.append((start, end))

        # Accumulate segments into chunks respecting target_chunk_tokens
        chunks_text: list[str] = []
        buf: list[str] = []
        buf_tokens = 0

        for start, end in segments:
            block = lines[start:end]
            block_tokens = _est_tokens("".join(block))

            if buf and buf_tokens + block_tokens > self._target_tok:
                chunks_text.append("".join(buf))
                buf = []
                buf_tokens = 0

            buf.extend(block)
            buf_tokens += block_tokens

        if buf:
            chunks_text.append("".join(buf))

        if not chunks_text:
            return [Chunk(file_path=path, content=content, index=0, total=1, overlap_prefix="")]

        total = len(chunks_text)
        result: list[Chunk] = []
        for idx, text in enumerate(chunks_text):
            if idx == 0:
                overlap = ""
            else:
                prev_lines = chunks_text[idx - 1].splitlines()
                tail = prev_lines[-self._overlap_ln:]
                overlap = "\n".join(tail) + "\n" if tail else ""
            result.append(Chunk(
                file_path=path,
                content=text,
                index=idx,
                total=total,
                overlap_prefix=overlap,
            ))

        return result

    # ------------------------------------------------------------------
    # Orchestrate
    # ------------------------------------------------------------------

    def prepare(self, root: Path) -> list[ScoredFile]:
        """Walk root, score every file, return sorted by score descending."""
        scored = [self.score(f) for f in self.walk(root)]
        scored.sort(key=lambda f: (-f.score, str(f.path)))
        return scored

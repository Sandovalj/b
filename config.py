from __future__ import annotations

import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib  # type: ignore[no-redef]

WORKSPACE_DIR = Path.home() / ".b"

DEFAULT_CONFIG_TOML = """\
[models]
ingestion = "qwen3:14b"
query     = "gemma4:26b"
embedding = "nomic-embed-text"

[workspace]
path = "~/.b"

[ingestion]
# Maximum number of files to process per ingestion (0 = no limit)
max_files = 0

# Minimum file size in bytes to process (skip near-empty files)
min_file_bytes = 64

# Files larger than this are chunked rather than skipped.
# There is no upper size limit — large files are always processed.
large_file_threshold_kb = 100

# Number of files to analyze concurrently.
# Each worker sends its own LLM requests to Ollama in parallel.
# Raise if your machine / Ollama instance handles concurrent requests well.
# Set to 1 to restore the original sequential behaviour.
parallel_workers = 3

[chunking]
# Target token count per chunk. Never split mid-function or mid-class.
target_chunk_tokens = 3500

# Number of lines of overlap passed as anchor context between chunks of the same file.
chunk_overlap_lines = 20

[priorities]
# Signal scoring weights. Higher = processed first.
# When token budget is tight, lower-scored files are deferred, never skipped.
error_handling       = 10
external_calls       = 10
auth_identity        = 10
config_env           = 10
db_schema_migrations = 10
dead_code            = 6
dependency_injection = 6
test_files           = 6
utility_helper       = 2

[tensions]
# Cosine similarity threshold for flagging a potential tension (0.0–1.0)
similarity_threshold = 0.75

[exclusions]
# Directories always skipped during file walk
dirs = [
  "node_modules", "vendor", ".git", "dist", "build",
  "__pycache__", ".next", "coverage", "tmp", "storage/logs"
]

# File extensions always skipped
extensions = [
  ".lock", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico",
  ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3",
  ".zip", ".tar", ".gz", ".pdf", ".map", ".log", ".md"
]

# Filename patterns always skipped (glob-style)
patterns = [
  "*.min.js", "*.min.css", "*.generated.*", "*.pb.go"
]
"""

_DEFAULT: dict = {}


def _parse_defaults() -> dict:
    global _DEFAULT
    if not _DEFAULT:
        _DEFAULT = tomllib.loads(DEFAULT_CONFIG_TOML)
    return _DEFAULT


def load() -> dict:
    """Load config from ~/.b/config.toml, writing defaults if absent."""
    config_path = WORKSPACE_DIR / "config.toml"

    if not config_path.exists():
        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        config_path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
        return _parse_defaults()

    with config_path.open("rb") as f:
        return tomllib.load(f)

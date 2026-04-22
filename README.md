# B

**Architectural intelligence beneath the surface.**

A local LLM-powered tool for enterprise architects. B reads codebases as archaeological
evidence — not as a developer, but as someone asking what the code *assumes* about the world
around it. It runs entirely on your machine via Ollama. No API costs, no data leaving your network.

---

## Why B exists

Every system encodes a worldview.

Not in its documentation, not in its architecture diagrams, but in the quiet decisions baked
into the code itself: the absence of a retry loop that says *we trust the network*; the raw
SQL query where an ORM was expected; the auth check that happens once at the edge and never
again inside. These aren't bugs. They're assumptions — and most of them were never written
down because they felt obvious at the time.

They stop feeling obvious when you're integrating two systems built by two teams who never
spoke to each other. Or when a service written for fifty users is suddenly asked to handle
fifty thousand. Or when someone new joins and inherits a codebase that assumes institutional
knowledge they don't have.

The problem isn't that developers make assumptions. Every system must. The problem is that
assumptions accumulate silently. They fossilize into the code and become invisible — to new
engineers, to architects, to the systems that depend on them. The gaps between what a system
assumes and what the world actually provides are where incidents happen, where integrations
fail, where six-month projects become two-year projects.

B is an attempt to make those gaps visible before they become crises.

It reads your code the way a geologist reads rock strata: not asking *what does this do*,
but *what does this tell us about the conditions when it was written?* What did this team
trust? What did they leave unguarded? What did they expect never to change? A missing
pagination call is a statement about expected data volume. A hardcoded timeout is a
statement about network reliability. An unvalidated external response is a statement about
trust. B reads all of it.

The output isn't a report. It's a workspace — a growing body of structured knowledge about
what your systems assume, where those assumptions conflict, and what questions are worth
asking before you build the next thing on top of them.

---

## Stack

- **Python 3.9+** with [prompt_toolkit](https://python-prompt-toolkit.readthedocs.io/) and [Rich](https://rich.readthedocs.io/)
- **[Ollama](https://ollama.com/)** — all LLM calls are local
  - Ingestion model: `qwen3:14b`
  - Query model: `gemma4:26b`
  - Embeddings: `nomic-embed-text`
- **SQLite** (stdlib) — structured record storage
- **ChromaDB** — semantic vector search for tension detection
- **Jinja2** — prompt templates

---

## Installation

```bash
# Clone and install
git clone <repo>
cd b
pip install -e .

# Pull required Ollama models
ollama pull qwen3:14b
ollama pull gemma4:26b
ollama pull nomic-embed-text

# Launch
b
```

On first run, B creates `~/.b/config.toml` with commented defaults. The workspace lives at
`~/.b/` regardless of where you launch B from.

---

## Usage

```
b> help
```

### Ingest a codebase

```bash
# Ingest an entire project
b> ingest ./my_api --system my_api

# Ingest incrementally — add more paths to the same system
b> ingest ./my_api/app/Models --system my_api
b> ingest ./my_api/app/Controllers --system my_api

# Single file
b> ingest ./my_api/config/database.php --system my_api
```

Already-ingested files are skipped automatically. Run `ingest` on the same path twice
and nothing changes.

### Explore what was found

```bash
# List all ingested systems
b> systems

# Browse assumptions
b> assumptions --system my_api
b> assumptions --system my_api --confidence strong
b> assumptions --system my_api --category network

# Browse tensions between systems
b> tensions
b> tensions --summary          # high-level count per system pair
b> tensions --severity high
```

### Ask questions

```bash
# B auto-detects the system scope from the question
b> ask what does my_api assume about the network?
b> ask what does this code reveal about the team that wrote it?
b> ask where are the ownership boundaries unclear in my_api?

# Or scope explicitly
b> ask --system my_api where is auth validated?
```

### Refine with domain knowledge

```bash
# When B gets something wrong or partially right, annotate it
b> annotate --system my_api
# → pick an assumption by number
# → enter what you know that B missed
# → B re-reads the source through that lens and produces a corrected assumption
# → if your annotation reveals a conflict, a tension is recorded
```

### Manage systems

```bash
# Remove a system and all its records
b> forget my_api
```

---

## Project exclusions — `.bignore`

Place a `.bignore` file in any project root to exclude paths during ingestion:

```
# Directories (exact name match anywhere in the tree)
legacy_backup
old_api

# Glob patterns
*.generated.php
tests/fixtures/**
```

Global exclusions (node_modules, vendor, .git, build artifacts, binary files) are applied
automatically from `~/.b/config.toml`.

---

## Configuration

`~/.b/config.toml` is created on first run with inline comments. Key settings:

```toml
[models]
ingestion = "qwen3:14b"   # model used to extract assumptions
query     = "gemma4:26b"  # model used to answer questions
embedding = "nomic-embed-text"

[ingestion]
parallel_workers = 3      # files analyzed concurrently (see below)

[tensions]
# Raise toward 0.85 to reduce noise. Lower toward 0.65 to catch more conflicts.
similarity_threshold = 0.75

[chunking]
target_chunk_tokens = 3500   # never splits mid-function or mid-class
chunk_overlap_lines = 20
```

### Parallel ingestion

B analyzes multiple files concurrently using a thread pool. The dominant cost during
ingestion is LLM inference — each file sends one or more requests to Ollama, and those
requests previously had to queue behind each other. With parallel workers, files are
dispatched simultaneously and results are written as they complete.

```toml
[ingestion]
parallel_workers = 3   # default
```

**Tuning guidance:**

| Scenario | Recommended value |
|---|---|
| Ollama on CPU only | `1` — concurrency adds overhead without GPU batching |
| Ollama on GPU, single model loaded | `2–3` — Ollama queues requests; workers overlap I/O and chunking |
| Ollama with `OLLAMA_NUM_PARALLEL` set | Match `parallel_workers` to that value |
| Debugging / tracing a single file | `1` — restores sequential, deterministic order |

Set `parallel_workers = 1` to restore the original sequential behaviour exactly.

The progress bar shows completions in the order files finish, not the order they were
submitted — faster files surface first.

---

## How it works

```
ingest <path>
    │
    ├── Walk files → score by signal density (auth, DB, network calls, error handling…)
    ├── Skip already-ingested files (incremental by default)
    ├── Dispatch to thread pool (parallel_workers, default 3)
    │       ├── worker: chunk semantically → never splits mid-function or mid-class
    │       └── worker: analyze chunks with ingestion LLM → assumptions + cultural signals
    ├── Write results to SQLite + ChromaDB as each file completes
    └── Scan new assumptions against existing workspace → tensions

ask <question>
    │
    ├── Semantic search across all assumptions, signals, tensions
    ├── Auto-detect system scope from question text
    ├── Assemble context (top-N retrieved records)
    ├── Synthesize with query LLM → grounded answer with confidence + gaps
    └── Render with evidence counts and basis citations

annotate <assumption>
    │
    ├── Store annotation immediately (persists even if LLM fails)
    ├── Re-read source files with annotation as interpretive lens
    ├── Produce corrected assumption (often upgrades speculative → strong)
    └── Detect and record any tension revealed by the correction
```

---

## Record types

| Type | What it captures |
|---|---|
| **Assumption** | What a system silently needs to be true — network, data, identity, scale, boundary, dependency, deployment, culture |
| **Cultural signal** | What the code reveals about the team — ownership, trust, urgency, consensus, protection, abandonment, metabolism |
| **Tension** | Where two systems make conflicting or dependent assumptions |
| **Annotation** | Architect-supplied domain knowledge that corrects or deepens an extraction |

Every record carries a **confidence level**: `strong` (explicit in code), `inferred` (pattern-based), or `speculative` (absence of signal, reading between lines).

---

## Workspace layout

```
~/.b/
├── config.toml        # editable configuration
├── workspace.db       # SQLite — all structured records
├── history            # REPL command history
└── chroma/            # ChromaDB — vector embeddings for semantic search
```

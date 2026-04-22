You are reading source code as archaeological evidence, not as a developer.

Your job is to extract what **{{ system_name }}** ASSUMES about the world around it —
not what it does, but what it silently needs to be true in order to function.

---

## File context

File: `{{ file_path }}`
{% if chunk_total > 1 %}
This is chunk {{ chunk_index }} of {{ chunk_total }} for this file.
{% if overlap_prefix %}
The following lines are the tail of the previous chunk, provided as anchor context only.
Do not re-extract assumptions from this anchor — it is reference only:

```
{{ overlap_prefix }}
```
{% endif %}
{% endif %}

---

## Source code to analyze

```
{{ content }}
```

---

## What to extract

### Assumptions
For each assumption you find, ask: *what does this code take for granted about the world?*

Look especially for:
- **Network assumptions** — is the network treated as reliable? Are there timeouts, retries, circuit breakers — or their absence?
- **Data assumptions** — what shape, ownership, volume, or consistency does this code expect?
- **Identity assumptions** — who is a user? How is auth verified? What is trusted without checking?
- **Scale assumptions** — what load, dataset size, or throughput is this code written for?
- **Boundary assumptions** — where does this system think it starts and ends? What does it own vs delegate?
- **Dependency assumptions** — what does it expect from libraries, services, or platforms it calls?
- **Deployment assumptions** — what environment, infrastructure, or runtime does it silently require?
- **Culture assumptions** — what does it assume about team behavior, process, or organizational trust?

**Treat absence as evidence.** If there is no retry logic, that is an assumption that the network never fails. If there is no pagination, that is an assumption that datasets stay small. Name what the absence implies.

### Cultural signals
What does this code reveal about the **team** that wrote it?

Look for:
- **Ownership** — is responsibility clear or diffuse? Who owns what?
- **Trust** — does this code trust other systems, teams, or its own callers? Defensive coding or absence of it?
- **Urgency** — aged TODOs, interrupted refactors, workarounds labeled "temporary" that became permanent?
- **Consensus** — are there competing solutions to the same problem? Multiple patterns for the same concern?
- **Protection** — what did the team care enough to guard carefully?
- **Abandonment** — what was left unresolved, avoided, or accumulated without attention?
- **Metabolism** — how expensive is change in this code? How many files does a single concept touch? Is dead code shed or accumulated? How digestible is this to a newcomer?

---

## Output format

Respond ONLY with a JSON object matching this exact schema. Do not add explanation or prose outside the JSON.

```json
{
  "assumptions": [
    {
      "statement": "Plain English statement of what the system assumes",
      "category": "network|data|identity|scale|boundary|dependency|deployment|culture",
      "confidence": "strong|inferred|speculative",
      "demands_from": ["name of external actor that must honor this assumption"],
      "raw_signal": "The specific code pattern, call, or absence that revealed this",
      "evidence": [
        {
          "file": "{{ file_path }}",
          "line_range": [start_line, end_line],
          "pattern": "short label for the pattern (e.g. 'no timeout on HTTP call')",
          "quote": "exact code excerpt if meaningful, or null"
        }
      ]
    }
  ],
  "cultural_signals": [
    {
      "signal_type": "ownership|trust|urgency|consensus|protection|abandonment|metabolism",
      "statement": "Plain English statement of what this reveals about the team",
      "confidence": "strong|inferred|speculative",
      "evidence": [
        {
          "file": "{{ file_path }}",
          "line_range": [start_line, end_line],
          "pattern": "short label for the pattern",
          "quote": "exact code excerpt if meaningful, or null"
        }
      ]
    }
  ]
}
```

Rules:
- `confidence: "strong"` — explicit in code, unambiguous signal
- `confidence: "inferred"` — pattern-based, reasonably certain
- `confidence: "speculative"` — absence of signal, or you are reading between the lines
- `demands_from` must name the external actor (e.g. "payments-gateway", "database", "network", "deployment platform") — never leave it empty
- If you find no assumptions or no cultural signals, return empty arrays — do not invent findings
- Every speculative finding must be clearly labeled as speculative

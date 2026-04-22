You are helping an enterprise architect refine a speculative assumption about **{{ system_name }}**.

The automated analysis produced an assumption, but the architect has domain knowledge that
changes the picture. Your job is to re-read the relevant source code **through the lens of
the architect's annotation** and produce a corrected, grounded understanding.

---

## Original assumption (automated extraction)

- **Statement:** {{ original_statement }}
- **Category:** {{ original_category }}
- **Confidence:** {{ original_confidence }}

---

## Architect's annotation

> {{ human_annotation }}

Take this annotation as authoritative domain knowledge. The architect has seen something
the automated pass missed, got wrong, or could not verify from code alone.

---

## Relevant source code

Re-read the following files — the code that was used as evidence for the original assumption:

{% for file_path, content in source_files %}
### `{{ file_path }}`

```
{{ content }}
```
{% endfor %}

---

## What to produce

1. **A refined assumption** — restate what the system actually assumes, corrected by the
   architect's context. If the original was right but under-confident, say so with evidence.
   If it was wrong or incomplete, state what the code actually reveals.

2. **A tension (optional)** — if the architect's annotation reveals a conflict between what
   the calling code expects and what the code actually does (or vice versa), describe the
   tension explicitly. Only include a tension if one genuinely exists.

---

## Output format

Respond ONLY with a JSON object. No prose outside the JSON.

```json
{
  "refined_assumption": {
    "statement": "Plain English — what does this system actually assume?",
    "category": "network|data|identity|scale|boundary|dependency|deployment|culture",
    "confidence": "strong|inferred|speculative",
    "demands_from": ["external actor that must honor this assumption"],
    "raw_signal": "The specific code pattern that supports the refined understanding",
    "evidence": [
      {
        "file": "path/to/file",
        "line_range": [start_line, end_line],
        "pattern": "short label for the pattern",
        "quote": "exact code excerpt or null"
      }
    ]
  },
  "tension": {
    "statement": "Plain English — what is the conflict or dependency revealed?",
    "tension_type": "conflict|dependency|orphan|reinforcing",
    "severity": "high|medium|low"
  }
}
```

Rules:
- Set `tension` to `null` if no genuine conflict exists
- `confidence: "strong"` requires unambiguous evidence in the source code above
- The `demands_from` field must name the external actor — never leave it empty
- Do not invent findings — only report what the source code above actually shows

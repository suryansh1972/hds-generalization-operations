# Debugging a run: where each "why" is answered

Every answer is already in the run files (`semgen construct --out DIR`); the logs repeat it for one patient.

```bash
# stage summaries (counts and runtime only: safe for shared logs)
semgen -v construct --out runs/x
# the patient trace: no ids or clinical wording are logged without -vv
semgen -vv construct --patient MIMIC-00002 --trace-patient MIMIC-00002 --out runs/one
```

Log levels (`semgen.reporting.trace`): WARNING (default) a source is not configured, records could not be resolved;
INFO (`-v`) one `stage=… patients=… in=… out=… seconds=…` line per stage; DEBUG (`-vv`) the per-patient trace.

| Question | Where | Field |
|---|---|---|
| Why did a disease produce no motif? | `candidates.jsonl` | `status` (`qualified` / `contextual_only` / `isolated`), `relations_by_status`, `anchor_of`, `related_in` (a disease can be held by another motif) |
| Why did a relation not qualify? | `relations.jsonl` | `status`, `reason`, `temporal`, `order`, `evidence_class`, `source`, `source_ids` |
| Which source supports a relation? | `relations.jsonl` | `source`, `source_ids`, `evidence`, `match`, `direction` |
| Why was a disease mapped (or not) to a KG node? | `mappings.jsonl`, `diagnoses.jsonl` | `accepted`, `reason`, `relation`, `evidence`; `outcome`, `reason` |
| Why was a measurement not bucketed? | `patients.jsonl` → `observations_by_bucket_status`; `report.json` | `reference_source_unavailable`, `missing_laboratory_range`, `ineligible_observation_type`, `unsupported_measurement` |
| Why was a procedure / drug / finding left out of a motif? | `relations.jsonl` (`qualifies`, `membership`, `reason`); `references.jsonl`; `context_patterns.jsonl` | a recorded attribute is a member only through a relation record |
| Why were diseases grouped? | `motifs.jsonl` → `diseases[].role`, `dependencies[]` (category, source, relation ids); `possible_links[]` for links that did not group | grouping needs a qualifying disease–disease relation (`semgen.identification.grouping`) |
| Why was an attribute removed? | `motifs.jsonl` → `members[]` | `attribute_retained`, `retention_reason`, `retention_kind`, `retention_evidence`, `merged_into`; `reduced_motifs.jsonl` |
| Why was a candidate proposed by the (experimental) grouping assessment? | `grouping_assessment.jsonl` (experiments harness) | outcome, `evidence_units`, temporal class |
| Which clinical records could not be used? | `patients.jsonl` → `unresolved`; `report.json` | `diagnosis_facts_in_unresolved_records` |
| Which inputs / policy produced this run? | `run_header.json` | `input_digest`, `coded_build`, `optimuskg`, policy version and sha256, source digests |

Reproducibility check: two runs from the same inputs must be byte-identical (`cmp -s A/x.jsonl B/x.jsonl` for every file).

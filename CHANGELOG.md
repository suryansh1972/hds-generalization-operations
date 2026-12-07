# Changelog

## 0.3.0

**Breaking:** the HDS coded FHIR build (`--fhir-coded`, directory or `.zip`) is the only patient input; `--fhir-raw`,
`fhir_raw=` and `SEMGEN_FHIR_RAW_DIR` are removed.

- The build is verified against `SHA256SUMS.txt`; original codes are recovered from its extensions.
- `derived/` is read: every statement gets a status and support, and verified ones annotate their motif members
  (new output `derived_facts.jsonl`).
- HDS SNOMED CT codes are related to the record's codes and used accordingly; HDS lab findings are checked against the
  normative buckets; a broader KG node no longer merges different diagnoses.
- Motif members list their `codings` (record and HDS) and `longitudinal` statements (policy `motif-policy-4`).

## 0.2.0

The generalization-operator stack (concept lifting, aggregation, deletion, lattice search) is removed. semgen is now one
six-stage pipeline from FHIR patient records to knowledge-enriched patient motifs, followed by attribute removal.

- **Pipeline**: patient graph, normative bucketing, terminology reconciliation, motif identification, knowledge-enriched
  construction, attribute removal (`semgen.pipeline.run_construct`).
- **Disease grouping**: SNOMED CT subtype (any ancestor), equivalence, due-to / after / associated-with over the patient's whole
  history; the specific disease anchors; episodes are never claimed identical.
- **Enrichment**: OptimusKG rows from every disease, medication and phenotype member, conditioned on the patient's record; drug
  interactions kept by recorded administration overlap; shared-gene intersection; the rest is reference knowledge.
- **Attribute removal**: semantic redundancy (with a stand-in) and contextual relevance (no stand-in) kept apart.
- **Library API**: `semgen.find_motifs`, `MotifSet`, `load_run`; CLI `semgen construct | umls-index | serve`; HTTP API
  (`semgen[api]`); explorer UI in `demo-ui/`.

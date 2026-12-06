# Changelog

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

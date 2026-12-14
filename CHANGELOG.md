# Changelog

## Unreleased

- `semgen annotate RUN --out DIR` (`semgen.annotate`): annotated export of a construct run. Every motif item is marked
  with its source (patient record, derived reading, OptimusKG / UMLS identity, OptimusKG enrichment), whether it is an
  addition to the record and which stage added it, why it is in the motif (each link with its source), and its retain
  flag before attribute removal (`RETAIN`, `REMOVE`, `UNDECIDED`, `NOT_SUBJECT_TO_REMOVAL`). Reads only the run files;
  the pipeline and its outputs are unchanged.
- New run file `patient_records.jsonl` (`semgen.record_view`): each patient's original record as stated, before any motif
  (stays, diagnoses, procedures, grouped medications and measurements). The explorer opens a patient on it.
- **Recorded encounter context** (stage 5, `semgen.encounter_context`): every motif names the encounters of its
  diagnoses (each diagnosis encounter and the encounters below it, `Encounter.partOf`) and counts what they hold by kind
  and attribution class (`motif_diagnosis`, `supported`, `compatible`, `unresolved`, `encounter_membership`). It is
  membership, not a clinical relationship: no context event becomes a member, an edge or an enrichment seed, and
  qualification, grouping, enrichment and attribute removal are unchanged. New run files `encounter_context.jsonl` (each
  patient's events by stay and encounter, once each) and `context_patterns.jsonl` (context-only disease patterns for
  recorded diseases no supported motif holds, with why qualification was unavailable, and unresolved clinical records).
  `reduced_motifs.jsonl` keeps each motif's context references.
- Disease resolution (A2): when a diagnosis's record codes name several UMLS concepts, the record's own SNOMED CT codes
  are read alone (one concept, one disease node, same contradiction check; `kg_broader` when UMLS states the node broader).
- MED-RT (C2): read with the concepts of the disease's reasoning SNOMED CT codes and, for an accepted ingredient, of its
  KG drug node's DrugBank cross-references; direction unchanged. The contraindication check reads the same concepts.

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

# Changelog

## Unreleased

- **Patient-grounded edges.** Knowledge decides membership; the patient's FHIR references decide the edges. Ingestion keeps
  every FHIR `Reference` element of a fact's resource (`Fact.references`: element path, resolved target; references inside
  HDS extensions are not the record's; an unresolvable target is listed in `references.jsonl`); `Record.patient_ref` names
  the bundle's Patient. Construction no longer draws membership statements as `knowledge_relation` edges and no longer
  projects knowledge between members (`member_relations`, `MemberConcepts` and `OptimusKG.edges_between` removed).
  **Edge schema**: patient edges (`has_*`) keep their names and orientation and now carry `records` with the FHIR `subject`
  path; a reference between two members' resources is a `fhir_reference` edge (`prov = asserted`), one per pair, its
  `records` grouped by path and direction, `{source: "FHIR", path, subject, object, assertions}`, `relation_types` = paths;
  references within one member are `MotifMember.internal_references`; structural edges are unchanged and have no records.
  `relation_ids` on edges is always empty. `MOTIF_DEFINITION_VERSION` unchanged. Demo cohort: motif ids, members (every
  existing field), `supporting`, relation records, candidates, diagnoses, mappings and the report identical; 976 knowledge
  edges removed; 90 `fhir_reference` edges in 68 motifs (662 assertions: `MedicationAdministration.request`,
  `MedicationDispense.authorizingPrescription` between ingredient sets); 5,307 within-member references on 317 members; every
  assertion found in the original bundles. `annotate` builds `why_in_motif` from `supporting`.
- **One edge per vertex pair; knowledge statements between members.** A motif keeps one edge per vertex pair: every knowledge
  statement on a pair is one record of that edge (`relation_type`, `subject` -> `object`, source, evidence), so two sources or
  predicates no longer make parallel edges. MED-RT inverse rows of one statement are marked `reciprocal_of` (also on relation
  records). After membership is fixed, direct statements between two attribute members are projected onto edges, read by
  endpoints from OptimusKG (`OptimusKG.edges_between`), SNOMED CT and MED-RT with their native predicates; membership, anchors,
  motif ids and relation records are unchanged. Demo cohort: anchor knowledge edges 600 -> 559 (626 statements kept), 417 new
  edges between members in 112 motifs (326 DrugBank interaction, 96 SNOMED CT is modification of, 2 MED-RT), no new vertex.
- **Projection includes the anchor.** `member_relations` now reads every clinical member pair, the disease anchor (by its
  verified identities) included. A statement that established membership is in its attribute's `supporting`; any other
  record is projected knowledge about the concepts. A statement identification already evaluated for a pair is never
  projected again: it stays the membership record when matched, or in `relations` with the policy's reason when not (so a
  rejected indication, off-label use or non-applicable phenotype row never reappears on the drug-disease edge). OptimusKG
  member statements are named by the row's native `relation` (`SYNERGISTIC_INTERACTION`, as membership records name
  `INDICATION`), no longer `<label>_<relation>`. Demo cohort: motif ids, members, `supporting`, relation records and every
  membership record unchanged; 47 SNOMED CT `is_a` statements added to existing anchor edges (disease is a lab finding), no
  new edge or vertex.
- **Phenotype applicability (`motif-policy-8`).** Only `applicable` DIS-PHE rows (a disease record the row cites is a
  cross-reference of the KG disease itself) can establish phenotype membership. `source_mapped` rows (literature only: the
  curation unit cannot be verified) are kept as an annotation outcome and reported as unsupported
  (`row applicability source_mapped`), no longer matched. Configuration change only (`phenotype_relation.qualifying_applicability`);
  `semgen.annotation` is unchanged. Demo cohort: 3 phenotype relations no longer matched, 2 motif members removed, motif
  count unchanged (`semgen_final_methodology_validation.md`).
- **Disease-centred motif construction (four stages).** The pipeline is patient graph preparation, concept resolution, motif
  identification by eligible-relationship matching, and motif construction (policy `motif-policy-7`, motif definition
  `patient-disease-centred-1`). One motif per anchor disease with at least one matched attribute; an unmatched anchor is
  reported with its coverage reason. Each relation record is `matched` (true/false) with its native predicate, direction,
  source, knowledge ids, mapping evidence and, if unsupported, a reason. Relationship families: disease-phenotype
  (`PHENOTYPE_PRESENT`, aspect P, exact or HPO descendant), disease-medication (OptimusKG `INDICATION`, MED-RT
  `may_treat` / `may_prevent` and inverses; trial phase alone is not enough; contraindication, conflict and combination
  checks kept), disease-measurement (`Interprets` + `Has interpretation` in one group; a same-concept reading),
  disease-procedure (`Has focus`), and disease-disease references (`is a`, `due to`, `associated with`, `DIS-DIS PARENT`; never
  merged, never members). Only `exact` and `equivalent` disease mappings are identities; a broader KG node is not.
  **Removed:** qualification status, disease grouping, enrichment, drug-drug interactions, recorded encounter context,
  context-only patterns, attribute retention and the reduced projection, broader-parent support, established-use and
  off-label admission, drug-phenotype membership, site/morphology, finding-condition, causative-agent and hierarchy
  attributes, `--retention-reviews`, the experimental grouping assessment. Normative bucketing is unchanged. The explorer
  UI shows the new shape (matched relationships with native evidence, anchors without a motif, disease references).
  Reports: `semgen_methodology.md`, `semgen_implementation_changes.md`, `semgen_validation_report.md`.

- **Normative bucketing is numerical abstraction only** (below / within / above the applicable reference interval,
  original observation preserved). Its behaviour is unchanged. The validation of the data provider's findings against the
  bucket (`reconcile_findings`) moved from `semgen.ingestion.derived` to `semgen.terminology.finding_check`, so
  `bucketing` and `ingestion` no longer depend on terminology types. Descriptions that suggested bucketing produces
  phenotypes were corrected, including two text fields of `semgen annotate` (`source_detail`, `added_by_stage` of a
  measurement phenotype: now "3 terminology (provider reading, bucket checked)"). A 100-patient run is byte-identical.

- **Repository cleanup (no change to any output).** Modules are grouped by pipeline stage: `ingestion`, `bucketing`,
  `terminology`, `knowledge`, `identification`, `construction`, `reporting` (`retention` stays a module). Import paths
  changed (for example `semgen.fhir` -> `semgen.ingestion.fhir`, `semgen.grouping` -> `semgen.identification.grouping`);
  `semgen.pipeline`, `semgen.motifs`, `semgen.cli`, `semgen.api`, `semgen.settings`, `semgen.model` are unchanged. The
  experimental grouping assessment moved from `grouping` to `semgen.experimental.grouping_assessment`. Parsed SNOMED CT
  caches written by earlier versions are rebuilt once. A 100-patient run is byte-identical to the one before the change.
- **Logging.** `semgen -v` logs one line per stage (counts and runtime), `-vv` the per-patient trace, `--trace-patient ID`
  limits it (`semgen.reporting.trace`; `docs/debugging.md`). Default output is unchanged.
- `SEMGEN_OPTIMUSKG_DIR` is the only location the experiments read; no machine path remains in the source.

- `semgen annotate RUN --out DIR` (`semgen.annotate`): annotated export of a construct run. Every motif item is marked
  with its source (patient record, derived reading, OptimusKG / UMLS identity, OptimusKG enrichment), whether it is an
  addition to the record and which stage added it, why it is in the motif (each link with its source), and its retain
  flag before attribute removal (`RETAIN`, `REMOVE`, `UNDECIDED`, `NOT_SUBJECT_TO_REMOVAL`). Reads only the run files;
  the pipeline and its outputs are unchanged.
- **Broader relationship discovery and membership** (stages 4–5, policy `motif-policy-6`): `RelationRecord.membership`
  separates admission from qualification. New qualifying relations: `SNOMED_reading` (an out-of-range reading whose SNOMED
  CT concept is, or is-a related to, the disease), symptom and finding Conditions related by a SNOMED CT definition
  (due to, associated with, after, definitional manifestation, is-a), and procedure site + morphology agreement
  (`SNOMED_site_and_morphology`). Membership-only relations (`established_use`): an Open Targets indication at the approved
  phase without a label reference, and off-label use. One non-recursive hop (`related_to_member`) admits a recorded
  medication or non-disease phenotype joined to a member by an OptimusKG indication or off-label row. `MotifMember` gains
  `related`, `membership_basis` and `related_members`; `supporting` holds qualifying ids only. Stages 1–3, 6 and stay
  handling unchanged.
- **Disease grouping through an accepted broader node** (stage 4, `identification._broader_by_node`): an HDS SNOMED CT
  code UMLS could not compare with the record (`unconfirmed`) but that names the concept of the diagnosis's accepted
  `kg_broader` node is used upward only (the diagnosis is a kind of it) in SNOMED CT subtype links. Full cohort: 219
  diagnosis records; +18 qualifying subtype links, +3 qualified diseases, 12 motifs gain a related disease (e.g. CKD
  stage III with CKD, emphysema with COPD), 419 → 413 motifs, no source fact lost. Stage 3 outputs unchanged.
- **Why a related recorded concept is not a member**: every relationship to a concept recorded outside the motif carries
  `membership` (`contextual`, `other_pattern`, `inapplicable_or_unresolved`, with a reason); construction now checks that
  every qualifying relation of a motif disease has its attribute in the motif.
- **Patient-constrained motifs** (stage 5, policy `motif-policy-5`): every motif node is the patient, a recorded or
  derived fact, or the concept of a recorded diagnosis. OptimusKG supplies only edges between recorded concepts: a row
  between two members is an edge `kg:<relation>`; a row to a concept recorded outside the motif is an annotation
  (`relationships_to_recorded_concepts`), never a node; a row to a concept the patient has no record of is counted
  (`enrichment.not_recorded`) and nothing else. Removed: external disease, drug, phenotype, gene and exposure nodes,
  `kg_phenotype` path nodes, shared genes, shared-by-members / informative-single-member / broader-indication context and
  the reference collection. Gene rows are read only for a patient-grounded gene. Interaction partners outside the motif are
  kept only on recorded exposure overlap. Full cohort: unrecorded KG nodes 10,308 → 0; knowledge rows between members
  unchanged (1,727); source facts, qualification and grouping unchanged.
- **Attribute removal** (stage 6) is semantic redundancy only: a derived label entailed by the recorded disease's
  definition, or a derived phenotype equivalent to a recorded Condition. Recorded attributes are never removed; frequency
  is informational; contextual-relevance decisions and the hierarchical-context rule are removed.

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

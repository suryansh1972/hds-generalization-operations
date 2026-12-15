# Patient motif pipeline: implemented behaviour (2026-12-14, policy motif-policy-5, grouping `patient-disease-group-1`)

Research POC. Motifs are research candidates built from recorded concepts and related by knowledge and terminology, not
clinically validated findings. This document describes the code; `README.md` has the relation, retrieval and removal tables. Concept lifting,
aggregation, deletion and lattice enumeration of earlier versions were removed.

## Definitions

- **Candidate**: one patient × one resolved recorded disease concept (every diagnosis fact that resolves to it, across
  all stays). Every recorded disease is a candidate. Key: `KG:<node>` when a disease node is accepted, else
  `UMLS:<cui>` (one record concept), else `CODE:<recorded codes>` (none or several concepts: the recorded code is kept).
- **Status**: `qualified` (≥ 1 qualifying relation), `contextual_only` (contextual relations only), `isolated`
  (neither). Rejected and unresolved relation records are kept with their reasons. Only qualified candidates are
  constructed; contextual-only candidates are never counted as motifs.
- **Disease group / plan** (`grouping`): the anchor, the recorded diseases linked to it and the links among them:
  equivalence (one SNOMED CT concept under two keys), subtype (any ancestor in the inferred is-a hierarchy; the more specific
  disease anchors), dependency (due to; the cause anchors), temporal (after) and association (no causal roles), over the whole
  longitudinal history; each link records whether its diagnoses share a stay and never claims one episode. A due-to / after
  recorded before its cause is contextual (a possible link).
  A disease that anchors a link or has support of its own is an anchor; a related disease whose whole group lies in another motif
  has no motif of its own. Overlap is allowed; no transitive closure; shared drugs / phenotypes / genes / encounters / ancestors
  never group.
- **Motif**: the patient-grounded core (patient, diagnoses, one `disease_concept` per group disease with
  `disease_role` anchor / related, dependency edges, every attribute with a qualifying relation to any group disease,
  their observations and buckets, the relation edges) plus the typed OptimusKG rows between those members (`enrichment`). Members carry
  `prov`: `asserted` (recorded), `derived` (bucket, HDS reading), `context` (a recorded diagnosis's concept). No member
  is a concept the patient has no record of. Knowledge edges are named `kg:<relation>` and are always `context`.

## Stages (`semgen.pipeline.run_construct`; the CLI and `POST /v1/construct` both call it)

1. **Patient graph** (`coded_build`, `fhir`, `derived`): the HDS coded build is the only patient input, verified against
   `SHA256SUMS.txt`. Original codings come from the `replaced-codings` extension (or the codings HDS did not add); HDS codings
   and derived findings stay separate; every `derived/` statement is read and given a status with its supporting events.
2. **Normative bucketing** (`bucketing` over the unchanged `refrange`): the laboratory's own range; a unitless value
   and a unitless range compare with the same empty unit; a fallback Mayo source only when configured and only through a
   reviewed test map (none exists for MIMIC). Statuses: `bucketed`, `ineligible_observation_type` (not a laboratory
   result and no own range), `reference_source_unavailable` (laboratory result, no own range, no fallback),
   `missing_laboratory_range` (the fallback could not supply one), `unsupported_measurement`.
3. **Terminology** (`terminology`): every HDS-added SNOMED CT code is related to the record's codes and given an eligibility
   (README table); a broader KG node never merges different diagnoses. HDS proposal first; if it is not accepted, independent resolution (one record
   concept → exactly one disease-typed KG node with that concept). A cross-reference to a descendant of that node is a
   narrower association; to any other disease node, a contradiction. Only nodes of the same kind are compared. A
   salt / ester may use its SNOMED base substance unless the graph distinguishes forms of that base.
4. **Identification** (`relations`, `identification`): medications grouped by canonical ingredient set; R1–R8 plus
   the contextual-only relations; each record has `status`, `reason` and `definitional`.
5. **Patient-constrained construction** (`construction`, `enrichment`, `knowledge`, `encounter_context`): the core as
   above; one hop of typed rows from every disease, medication and phenotype member (and a gene only if recorded; rows carry
   `seed_type`, `class`, sources, timing). The far end decides: a member (a disease node counts when it states the same
   verified UMLS concept) → an edge between members; a concept recorded outside the motif → an annotation
   (`relationships_to_recorded_concepts`); otherwise counted in `not_recorded` only. Interaction partners outside the motif
   need recorded overlapping administrations. Knowledge never adds a node or changes a candidate's status.
6. **Attribute removal** (`retention`): semantic redundancy only: a derived label entailed by the recorded disease's
   definition (its observations stay) and a derived phenotype equivalent to a recorded Condition; each removal names its
   stand-in and the reduced projection transfers edges and relation records there. Recorded attributes are never removed;
   frequency informs review only. No source record is lost.

## Not done, by design

No primary motif, ranking or maximum; no concept lifting, merging, motif aggregation or deletion; no multi-hop paths,
co-occurrence evidence, unrecorded KG nodes, embeddings or LLM inference; no hardcoded disease-specific rules.

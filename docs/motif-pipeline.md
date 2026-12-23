# Disease-centred motif pipeline (policy motif-policy-8, motif definition `patient-disease-centred-1`)

Research POC. Motifs are research candidates, not clinically validated findings. *Patient records determine the clinical nodes.
Biomedical knowledge determines membership; the patient's own FHIR references determine the edges.* This document describes the code; `README.md` §8 has the
relationship table.

## Definitions

- **Anchor**: one patient × one resolved recorded disease concept (every diagnosis fact that resolves to it, across all stays).
  Key: `KG:<node>` when an `exact` / `equivalent` disease node is accepted, else `UMLS:<cui>`, else `CODE:<recorded codes>`.
  A `kg_broader` mapping keeps its node as metadata only; it is not an identity and no KG relation matches it.
- **Relation record** (`RelationRecord`): anchor × recorded attribute × native relationship, `matched` true/false, with predicate,
  direction, source, knowledge ids, mapping evidence, evidence, frequency (as stated) and, if unsupported, a `reason`.
- **Motif**: one per anchor with at least one matched attribute: patient, diagnoses, the anchor's `disease_concept`, the matched
  attributes (with observations and buckets), edges and `disease_links`. The matched relation records that made an attribute a
  member are its `supporting` (and stay in `relations.jsonl`); they are never edges. **One edge per vertex pair**, of two
  origins: *recorded* (`prov = asserted`: the patient edges `has_diagnosis`, `has_observation`, `has_medication_record`, ... and
  `fhir_reference` between two members), whose `records` are FHIR reference paths of the original resources the members hold
  (`{source: "FHIR", path, subject, object, assertions: [[source resource, target resource], ...]}`, native direction, every
  assertion kept; `relation_types` lists the paths); and *structural* (`resolves_to`, `bucketed_as`, `interpreted_as`: SemGen's
  own representations, no records). References between resources of one member are its `internal_references`, never a
  self-loop. `motif_id = H(patient, anchor key, "patient-disease-centred-1")`. Anchors without a match are reported with
  a coverage reason; no motif is forced.

## Stages (`semgen.pipeline.run_construct`; the CLI and `POST /v1/construct` both call it)

1. **Patient graph preparation** (`ingestion`, `bucketing`): HDS coded build verified against `SHA256SUMS.txt`; original, HDS and
   derived codings stay separate. Every FHIR `Reference` element of a fact's resource is kept as `Fact.references`
   (element path, resolved target); a reference inside an HDS extension is the build's, not the record's, and is not kept; a
   target not in the bundle is listed as unresolved (`references.jsonl`), never guessed. Normative bucketing (unchanged): below / within / above the applicable reference interval,
   original observation preserved; it creates no concept, phenotype or disease.
2. **Concept resolution** (`terminology`): condition class; HDS proposal first, independent verification otherwise; ingredient and
   phenotype resolution; the provider's findings validated against the bucket (`finding_check`). Independent mapping verification is
   unchanged. Clinical findings come only from the record and from the HDS build's interpretations of Observations. SemGen never
   derives a finding or category from a bucket, and a finding is never an anchor. It joins a motif only through an eligible
   relationship (the measurement and phenotype rows of the README table).
3. **Motif identification** (`identification.identify`, `identification.relations`): every recorded disease is an anchor;
   extractors produce relation records for the families in the README table; anchor `status` is `matched` / `unmatched`.
4. **Motif construction** (`construction.construct`): builds one motif per matched anchor and checks it is connected and that every
   matched endpoint is a recorded member. No unrecorded concept is a node. Knowledge decides membership only (`supporting`);
   no knowledge statement is an edge. The edges are the record's: each resource a recorded member holds (`source_fact_ids`;
   the patient by the bundle's Patient) is mapped to that member, and every `Fact.references` entry whose target another
   member holds joins the two members' one edge (the patient's existing edge, else a `fhir_reference` edge) with its path and
   direction. A reference to a resource no member holds (an Encounter, a Specimen, a resource outside the motif) adds nothing:
   no vertex, no shortcut through it. Shared encounters, times or codes are never edges. A vertex with no resource identity
   (the disease concept, a measurement finding) is reached only through SemGen's structural links. In a bundle whose
   resources state a reason (`reasonReference` to a Condition), that reference joins the attribute and the **diagnosis**
   member, never the disease concept.

## Not done, by design

No qualification status, grouping, enrichment, retention, reduced projection, primary motif, ranking or maximum; no concept lifting,
merging or deletion; no broader-disease support, established-use or off-label admission, drug–phenotype membership (a statement
between members, or a knowledge statement as an edge), exposure-overlap analysis or encounter context; no multi-hop paths, co-occurrence evidence, unrecorded KG nodes, embeddings or LLM inference; no
disease-specific rules.

# Disease-centred motif pipeline (policy motif-policy-8, motif definition `patient-disease-centred-1`)

Research POC. Motifs are research candidates, not clinically validated findings. *Patient records determine the clinical nodes.
Biomedical knowledge determines the eligible knowledge relationships.* This document describes the code; `README.md` §8 has the
relationship table.

## Definitions

- **Anchor**: one patient × one resolved recorded disease concept (every diagnosis fact that resolves to it, across all stays).
  Key: `KG:<node>` when an `exact` / `equivalent` disease node is accepted, else `UMLS:<cui>`, else `CODE:<recorded codes>`.
  A `kg_broader` mapping keeps its node as metadata only; it is not an identity and no KG relation matches it.
- **Relation record** (`RelationRecord`): anchor × recorded attribute × native relationship, `matched` true/false, with predicate,
  direction, source, knowledge ids, mapping evidence, evidence, frequency (as stated) and, if unsupported, a `reason`.
- **Motif**: one per anchor with at least one matched attribute: patient, diagnoses, the anchor's `disease_concept`, the matched
  attributes (with observations and buckets), edges and `disease_links`. **One edge per vertex pair**: a knowledge edge
  (`rel = knowledge_relation`) holds every statement on the pair in `records`, each with its native predicate (`relation_type`),
  `subject` -> `object` direction, source, knowledge ids, evidence and `reciprocal_of` (the source's inverse row of the same
  statement, not a second fact); `relation_types` lists the distinct predicates. `motif_id = H(patient, anchor key, "patient-disease-centred-1")`. Anchors without a match are reported with
  a coverage reason; no motif is forced.

## Stages (`semgen.pipeline.run_construct`; the CLI and `POST /v1/construct` both call it)

1. **Patient graph preparation** (`ingestion`, `bucketing`): HDS coded build verified against `SHA256SUMS.txt`; original, HDS and
   derived codings stay separate. Normative bucketing (unchanged): below / within / above the applicable reference interval,
   original observation preserved; it creates no concept, phenotype or disease.
2. **Concept resolution** (`terminology`): condition class; HDS proposal first, independent verification otherwise; ingredient and
   phenotype resolution; the provider's findings validated against the bucket (`finding_check`). Independent mapping verification is
   unchanged. Clinical findings come only from the record and from the HDS build's interpretations of Observations. SemGen never
   derives a finding or category from a bucket, and a finding is never an anchor. It joins a motif only through an eligible
   relationship (the measurement and phenotype rows of the README table).
3. **Motif identification** (`identification.identify`, `identification.relations`): every recorded disease is an anchor;
   extractors produce relation records for the families in the README table; anchor `status` is `matched` / `unmatched`.
4. **Motif construction** (`construction.construct`): builds one motif per matched anchor and checks it is connected and that every
   matched endpoint is a recorded member. No unrecorded concept is a node. Once membership is fixed, direct knowledge statements
   between any two clinical members, the anchor (by its verified identities) included, are projected onto edges (`identification.relations.member_relations`): read by endpoints, not
   by relation type, from every OptimusKG `edges.parquet` row (`OptimusKG.edges_between`), every SNOMED CT inferred defining
   relationship and is-a, and every MED-RT relationship whose subject and object are concepts of two different members. Native
   predicate and direction are kept; a conflicting or negated row states nothing. Edges only: no vertex, anchor or membership
   changes. Membership statements are listed in each attribute's `supporting`; every other record is projected knowledge.
   A statement identification already evaluated for a pair is never projected again (matched: the membership record;
   unmatched: in `relations` with the policy's reason), so a rejected indication never reappears as an edge statement. A statement is concept-level knowledge, never a claim
   that it happened to the patient (an interaction is not an adverse event). Predicates are standardized downstream (the
   canonicalization component's `relation_vocabulary.yaml`, unknown relations to review), not in SemGen.

## Not done, by design

No qualification status, grouping, enrichment, retention, reduced projection, primary motif, ranking or maximum; no concept lifting,
merging or deletion; no broader-disease support, established-use or off-label admission, drug–phenotype membership (a statement
between members is an edge, never membership), exposure-overlap analysis or encounter context; no multi-hop paths, co-occurrence evidence, unrecorded KG nodes, embeddings or LLM inference; no
disease-specific rules.

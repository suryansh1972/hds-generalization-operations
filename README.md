# semgen

Knowledge-enriched clinical patient motifs from MIMIC-IV FHIR, followed by attribute removal. Research POC: motifs are
research candidates supported by external knowledge and terminology, not clinically validated findings.

A **motif** is one patient's connected clinical subgraph anchored by a recorded disease, or by a small **disease group**:
the anchor disease, the recorded diseases that SNOMED CT relates to it (subtype of / the same concept as / due to / after /
associated with, across the patient's whole history; each with every recorded occurrence), the recorded attributes linked to any of them by a qualifying typed
relation (the patient-grounded core), and typed OptimusKG knowledge about **every** mapped member (external context, never
a patient finding). A patient has zero, one or many motifs, which may overlap; there is no primary motif, no ranking and no
limit.

## The pipeline (one production path: `semgen.pipeline.run_construct`)

| # | Stage | Module | What it does |
|---|---|---|---|
| 1 | Longitudinal patient graph | `fhir` | Raw FHIR bundle (source of truth) + HDS coded overlay → one longitudinal `Record` per patient: Conditions, Observations, medications, procedures, encounters/stays, times, codes, values, units, ranges, provenance. HDS codings and derived findings stay a separate derived layer. |
| 2 | Normative bucketing | `bucketing` (over `refrange`) | Below / within / above the laboratory's own reference interval; unitless value + unitless range allowed; nothing guessed or converted. Every numeric Observation gets a status: `bucketed`, `ineligible_observation_type`, `reference_source_unavailable`, `missing_laboratory_range`, `unsupported_measurement`. |
| 3 | Terminology reconciliation | `terminology`, `umls` | Condition class from the record's own codes; disease, phenotype and ingredient resolution. Cross-reference conflicts compare nodes of the same kind only. A disease the HDS reading does not resolve is resolved independently: one unambiguous UMLS concept, exactly one disease-typed KG node stating it; a cross-reference to a **descendant** of that node is a narrower association, any other is a contradiction. A salt / ester without a drug node may use its SNOMED `Is modification of` base, unless the graph distinguishes forms of that base. |
| 4 | Motif identification | `relations`, `grouping`, `identification` | Every recorded disease is a candidate. Typed relations to the patient's other attributes, each `qualifying`, `contextual`, `rejected` or `unresolved` with its reason. Candidate status: `qualified`, `contextual_only` or `isolated`. Qualifying disease-disease records give directed dependencies; `grouping.plan` makes the motifs. |
| 5 | Knowledge-enriched construction | `construction`, `enrichment`, `knowledge` | One motif per plan: the patient-grounded core plus one hop of typed OptimusKG context from every mapped member (diseases, medications, phenotypes), connecting members the motif already has. |
| 6 | Attribute removal | `retention` | `attribute_retained` true / false / null with a reason for every attribute (grounded and context); the complete motif is kept and a reduced projection excludes `false`. |

Then `report.summary` (every count names its unit) and `export` (deterministic files).

### Qualifying and contextual relations (`src/semgen/resources/motif_policy.json`, sha256 in every run header)

| | Relation | Qualifies when | Otherwise |
|---|---|---|---|
| R1 | OptimusKG `PHENOTYPE_PRESENT` | row `applicable` / `source_mapped`, not negated; observed phenotype equals the row's or is an HPO descendant; measurement phenotypes need an outside-range bucket | contextual / unresolved rows, rejected (negated) |
| R2 | OptimusKG `INDICATION` | DrugCentral's own indication, or Open Targets phase 4 citing a regulatory label | contextual (trial phase, off-label), rejected (contraindication, other combination's label) |
| R3 | UMLS MED-RT `may_treat` / `may_prevent` | per ingredient concept (or its permitted base) | |
| R4 | SNOMED CT `due to` / `associated with` / `after` | between two recorded diseases, exact concept | contextual when the value only subsumes the other disease |
| R5 | SNOMED CT `has focus` | a recorded procedure focused on the disease or an ancestor | |
| R6 | SNOMED CT `interprets` + `has interpretation` | same observable, same relationship group, interpretation agreeing with the bucket | contextual for a descendant observable |
| R7 | **broader support**: approved indication or MED-RT of a SNOMED CT **direct is-a parent** (labelled `*_broader_parent`, evidence class `broader_external`) | no ingredient contraindicated for the disease itself; the parent is not a pure anatomical grouping; the disease names no causative organism the parent lacks. Indications additionally need the parent to be the KG parent of the disease's node | contextual or rejected, with the reason |
| R8 | HPO reading naming the disease's own concept | one unambiguous concept; a SNOMED definition states a direction agreeing with the bucket, none the opposite | contextual (unverifiable) / rejected |
| — | indication of a SNOMED parent's node, for a disease with **no node of its own** | never | contextual |
| — | SNOMED CT `causative agent` to a recorded drug | never | contextual |

ICD classification hierarchies are never read as is-a. No multi-hop paths, no co-occurrence evidence, no ranking.

### Disease grouping (`semgen.grouping`)

Evidence is only a relation between two **recorded** diseases of the patient's **whole longitudinal history** that a qualifying
record states. The grouping is semantic, not an episode statement: every diagnosis keeps its own stays, times and codes, and each
link records whether its two diagnoses share a stay (`temporal`: `same_stay` / `different_stays` / `unknown`); different admissions
are never claimed to be one episode.

| Category | Record | Anchor / roles | Qualifies when |
|---|---|---|---|
| equivalence | `SNOMED_same_concept`: one concept under two keys | KG key first; no roles | both recorded |
| subtype | `SNOMED_is_a`: any ancestor of the inferred hierarchy | the **more specific** disease | both recorded |
| dependency | `SNOMED_due_to` (causal) | the cause | the dependent is not recorded only before its cause |
| temporal | `SNOMED_after` (not read as causation) | the earlier-defined value | the dependent is not recorded only before it |
| association | `SNOMED_associated_with` | no causal roles; structural order only | both recorded (order assigns nothing) |

Records that do not qualify (due-to / after recorded in the wrong order, a value that only subsumes the other disease) stay
**contextual** with their reason and appear as `possible_links` (shown, never merged). A subtype / equivalence group with no
patient-grounded support in any member and no explicit dependency is not a pattern (the records are demoted). Audited and **not**
used: OptimusKG has no disease-disease clinical relation (`DIS-DIS` is only `PARENT`, a hierarchy); UMLS offers classification /
mapping relations and undirected associations; MIMIC FHIR has no Condition-to-Condition reference. A shared drug, phenotype, gene,
encounter or common ancestor never groups diseases; no transitive closure.

1. every recorded disease is a candidate; a related disease need not qualify on its own;
2. a candidate is a **pattern anchor** when it anchors a link, or has qualifying patient-grounded support of its own;
3. an anchor's motif holds the anchor, the diseases linked to it with it as anchor, and the attributes that qualify for any of
   them, each still attached to the disease its relation names (a broader diagnosis's drug or phenotype is never transferred to a
   more specific one);
4. a disease that is a related member of a motif that already holds its whole group has no motif of its own; otherwise membership
   may overlap. Every diagnosis fact and code of every group disease is kept.

### Medication normalization

One medication attribute per **canonical ingredient set** (UMLS concept of each SNOMED substance, else the code). Salts,
esters, diluent mixtures and combinations are different sets. Every product representation (codes, text) and every
event (order / administration / dispense / statement, dose, route, dosage wording, status, time) is kept under it.

### Enrichment (stage 5, `semgen.enrichment`)

Direct, typed OptimusKG rows, one hop, never expanded further, never linked to the patient, never changing qualification. Seeds are
**all** mapped members: each disease of the group, each recorded medication's drug node, each recorded phenotype. Every row is
retrieved, then **conditioned on the patient's record**; a row is an active edge / node, or **reference knowledge** (kept with its
reason, class and seed). A concept the motif already has is connected, not duplicated.

| Priority | A retrieved row is active when | `basis` |
|---|---|---|
| 1 | its far end is a member of the motif, or a concept recorded anywhere in the patient's graph (other motif, other stay). A disease node counts as recorded when it is the recorded disease's node **or states the same verified UMLS concept**. Interactions: see below | `member`, `recorded_elsewhere`, `member_interaction`, `recorded_interaction_overlapping_exposure` |
| 2 | the far end x is reached by ≥ 2 distinct clinical members `S(x)` (ingredient sets, phenotypes, diseases; duplicate rows and product variants do not count) | `shared_by_members` |
| 3 | informative single-member context: applicable disease-phenotype rows, hierarchy parents, an approved indication of a broader (ancestor) disease of a recorded disease | `informative_single_member`, `broader_indication_of_a_recorded_disease` |

Everything else is reference with a reason (`indicated_drug_not_recorded`, `alternative_indication_without_patient_relevance`,
`phenotype_association_not_shared`, `phenotype_not_recorded`, `drug_not_recorded`, `exposure_without_specific_patient_evidence`,
`exposure_overlap_not_established`, `exposure_known_not_to_overlap`, `interaction_partner_not_recorded`, investigational /
contraindicated rows touching nothing recorded ...). Rows touching a recorded concept carry its timing (`temporal`). A recorded medication's other indication does not say why
it was given; a recorded interaction does not say that an adverse event occurred. **Shared genes** are unchanged:
`G(d) ∩ (G(m) ∪ G(p))` over every seed. No recursion, no top-k, no threshold. External context never qualifies a motif and never asserts a
patient fact.

**Drug-drug interactions** (`DRG-DRG`, DrugBank text and source kept, undirected as released; never an observed event):
(A) both drugs members of the motif: kept as knowledge, with the recorded exposure state; (B) one member, the other recorded
elsewhere: active only when recorded **administrations** overlap, else reference; (C) a partner the patient has no record of:
reference (counted per seed drug). Exposure (`semgen.exposure`) is read from `MedicationAdministration` only (orders, dispenses and
statements are not exposure): `overlap` when a recorded administration coincides with, or lies inside the recorded period of, one of
the other drug; `non_overlapping` when every pair is known apart (different admissions, or disjoint periods); `unknown` otherwise
(no administration, an undated record, or points in one admission whose duration is not recorded). No duration, washout or window is
assumed.

### Attribute removal (stage 6)

The complete motif is never changed; `attribute_retained` is `true`, `false` or `null`, every decision with a reason, and the reduced
projection excludes `false`. Two kinds of exclusion are kept apart (`retention_kind`):

- **semantic redundancy** (needs a retained stand-in, `merged_into`; its edges, relation records and knowledge rows move there):
  definitional categorical labels, exact duplicates of a grounded member or of the disease, a broader context concept of a retained
  specific one (HPO, or a parent disease SNOMED CT confirms), review decisions. Recorded patient findings are never removed for being
  frequent.
- **contextual relevance** (no stand-in; it stays in the complete motif and the reference knowledge), read from what enrichment stored:
  retained when it touches a recorded concept (`relationship_with_recorded_concept`, `applicable_recorded_interaction`), is shared by
  ≥ 2 members (`shared_external_evidence`), is a shared gene (`shared_biological_evidence`), is a disease phenotype with an obligate /
  very frequent / frequent frequency (`informative_disease_phenotype`), hierarchy of a recorded concept, or an applicable alternative
  indication; excluded as `unrecorded_interaction_partner`, `insufficient_patient_relevance` (occasional / very rare phenotype) or
  `generic_external_knowledge`; pending (`null`) as `sources_conflict`, `investigational_use_only` or
  `insufficient_evidence_for_decision`.

An external concept is never excluded merely for being absent from the record; every group disease is kept; the reduced motif
stays connected and qualifies through a remaining attribute or a link between retained diseases. No reduction target is applied.

## Install

```bash
pip install semgen                 # core library + CLI (Python >= 3.12; pydantic, polars)
pip install 'semgen[api]'          # + the HTTP API (Litestar, uvicorn)
# from a checkout:  uv sync   (or  pip install -e '.[api]')
```

## What you need

| Input | Required | Used for |
|---|---|---|
| raw FHIR bundles `<patient>.json.gz` (`--fhir-raw`) | yes | the patient graph (source of truth) |
| HDS coded build (`--fhir-coded`) | recommended | coded terminology overlay (a separate derived layer) |
| OptimusKG release (`--optimuskg`) | for relations and enrichment | typed phenotype / drug / disease / gene knowledge |
| UMLS index (`--umls-index`, built once) | for drug relations | terminology and MED-RT |
| SNOMED CT RF2 release (`--rf2`, licensed) | for grouping and definitions | hierarchy, due-to / is-a / measurement definitions |

A source that is not configured makes its relations or enrichment *unavailable* and says so in the run header; it is never read as
"no relation". Locations come from flags, the `SEMGEN_*` variables (see `.env.example`) or `Settings(...)`.

## Quick start: get the motifs

**Python** (`semgen.find_motifs` runs the whole pipeline):

```python
import semgen

motifs = semgen.find_motifs(fhir_raw="raw/", fhir_coded="coded/", optimuskg="optimuskg/3.2",
                            umls_index="umls-index/", rf2="SnomedCT_InternationalRF2_.../",
                            patients=["MIMIC-00017"])          # default: every bundle; unset sources read SEMGEN_*
for motif in motifs.motifs():                                  # one per qualified disease group, never ranked
    print(motif.patient_id, [d["label"] for d in motif.diseases], len(motif.members), "members")
    reduced = motifs.reduced(motif)                            # the attribute-removal projection (a dict)
motifs.report["motifs"]                                        # coverage counts, every one with its unit
motifs.write("out/")                                           # the files below
run = semgen.load_run("out/")                                  # read them back as plain dicts, no knowledge sources needed
```

**Command line**

```bash
semgen umls-index --umls-dir DIR_WITH_NLM_FILES --optimuskg OPTIMUSKG_DIR --out UMLS_INDEX     # once (~90 s)
semgen construct --fhir-raw RAW --fhir-coded CODED --optimuskg OPTIMUSKG_DIR --umls-index UMLS_INDEX \
                 --rf2 SNOMED_RF2 --out OUT [--patient ID]... [--retention-reviews FILE]
```

**HTTP API** (`pip install 'semgen[api]'`): `semgen serve [--host 127.0.0.1] [--port 8000]`; `GET /health`, `GET /ready`,
`GET /v1/config`, `POST /v1/construct` (body `{"patients": [...] | null, "retention_reviews": [...] | null}`, loopback only),
`GET /v1/jobs/{id}`, `GET /v1/jobs/{id}/result`.

**Explorer UI**: `demo-ui/` (`npm install && npm run dev`) draws a run's motifs as graphs; see `demo-ui/README.md`.

### Output files (deterministic, all-or-nothing)

`run_header.json` (versions, policy sha256, sources, input digests), `patients.jsonl`, `candidates.jsonl` (every recorded disease
with its qualification status), `diagnoses.jsonl`, `motifs.jsonl` (complete enriched motifs), `reduced_motifs.jsonl`,
`relations.jsonl` (every typed relation record with its status and reason), `mappings.jsonl`, `references.jsonl`, `report.json`.
A motif member's `prov` is `asserted` (recorded), `derived` (bucket, reading) or `context` (external knowledge or terminology).

## Project layout

| Layer | Modules | Role |
|---|---|---|
| facade | `semgen.motifs`, `semgen/__init__` | `find_motifs`, `MotifSet`, `load_run` |
| pipeline | `pipeline`, `fhir`, `bucketing` (+ `refrange`), `terminology`, `identification`, `relations`, `grouping`, `construction`, `enrichment`, `exposure`, `retention` | the six stages |
| knowledge | `knowledge` (OptimusKG), `umls`, `snomed`, `concept_model`, `annotation` | read-only access to the resources |
| policy | `resources/motif_policy.json` | every threshold-free rule and class, hashed into each run |
| interfaces | `cli`, `api/`, `export`, `report`, `settings` | command line, HTTP, files, counts, configuration |
| explorer | `demo-ui/` | React + Vite graph explorer (separate; reads the run files) |

## Tests

```bash
uv sync && .venv/bin/python -m pytest -q && .venv/bin/ruff check src tests && .venv/bin/mypy
```

Real-data tests run when `SEMGEN_FHIR_RAW_DIR`, `SEMGEN_FHIR_CODED_DIR`, `SEMGEN_OPTIMUSKG_DIR`, `SEMGEN_UMLS_INDEX` (and optionally
`SEMGEN_RF2_DIR`, `SEMGEN_MAYO_DB`) are set; otherwise they are skipped. Never commit restricted data (patient records, SNOMED CT
release, UMLS): `.gitignore` excludes them.

## Known limitations

- No relation is patient-documented: MIMIC FHIR has no `reasonReference`, `Encounter.diagnosis` or
  `Condition.evidence`; every relation is concept-level knowledge.
- OptimusKG disease–phenotype rows cover mostly rare diseases; UMLS and OptimusKG give no disease–laboratory-test or
  disease–procedure relations for this cohort beyond SNOMED CT definitions.
- Charted vitals, scores and output volumes have no laboratory reference source; laboratory results without their own
  range need a reviewed Mayo test map, which does not exist for MIMIC.
- Source statements are used as stated; some are clinically doubtful (e.g. an approved latanoprost indication filed
  under "hypertension", DrugCentral's levothyroxine for hyperlipidaemia) and need clinical review.
- Broader (parent-level) support does not say a drug was given for the diagnosis.
- Disease groups come only from SNOMED CT relations between two recorded diseases. A group across admissions says the diagnoses are
  semantically related, not that they are one clinical episode. Most MIMIC administrations are points in time without a recorded
  duration, so interaction overlap is established only for the minority with a recorded period; the rest is `unknown` (reference).
- No phenotype-to-disease row is active on this cohort: OptimusKG phenotype annotations cover mostly rare diseases: of 5 587 phenotype-to-disease
  rows examined, 3 326 reach diseases unrelated to anything recorded and 203 reach more specific descendants of a recorded disease
  (kept as reference, never read as a diagnosis).

`docs/motif-pipeline.md` describes the code as implemented; `CHANGELOG.md` lists what changed between versions.

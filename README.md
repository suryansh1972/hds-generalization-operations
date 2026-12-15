# semgen

**semgen turns patient records into clinical motifs: each patient's connected clinical patterns, built only from what the
record holds, with published knowledge used to relate the recorded concepts to each other.**

You give it patients as FHIR bundles. For every patient it finds the recorded diseases that form a clinical pattern, links each to
the drugs, findings, measurements and procedures that support it, relates those recorded concepts to each other with typed
knowledge from OptimusKG, SNOMED CT and UMLS (never adding a concept the patient has no record of), and then reduces semantic
redundancy without losing any patient information, keeping a reason and the original evidence for every decision.

```
patient FHIR bundle ──► motifs (one per qualified disease group, never ranked)
                          ├─ patient-grounded core : diagnoses, drugs, measurements (bucketed against the lab's own range), procedures
                          ├─ related diseases      : subtype / same concept / due to / after / associated with (SNOMED CT)
                          ├─ knowledge relations   : typed OptimusKG rows between recorded concepts (edges, never nodes)
                          ├─ recorded context      : what the diagnoses' encounters hold (membership, not a relation)
                          └─ reduced projection    : redundant representations merged, every occurrence kept
```

Use it as a **Python library**, a **command-line tool** or an **HTTP API**; explore the results as graphs in the **UI**. The same
input always gives byte-identical output.

> Research prototype. Motifs are research candidates built from recorded concepts and related by terminology and
> knowledge. They are **not** clinically validated, and a knowledge row never says why a drug was given or that an event
> happened.

---

## Contents

1. [Install](#1-install)
2. [What you need](#2-what-you-need)
3. [Quick start](#3-quick-start-get-the-motifs)
4. [Python library](#4-python-library)
5. [Command line and HTTP API](#5-command-line-and-http-api)
6. [Settings reference](#6-settings-reference)
7. [Output files and the explorer UI](#7-output-files-and-the-explorer-ui)
8. [How it works](#8-how-it-works-one-production-path-semgenpipelinerun_construct)
9. [Project layout](#9-project-layout)
10. [Tests](#10-tests)
11. [Troubleshooting](#11-troubleshooting)
12. [Known limitations](#12-known-limitations)

---

## 1. Install

```bash
git clone https://github.com/suryansh1972/hds-generalization-operations.git
cd hds-generalization-operations
uv sync                          # recommended: creates .venv with the library, CLI, API and test tools
# or, without uv:
python -m venv .venv && . .venv/bin/activate && pip install -e '.[api]'
```

Python 3.12 or newer. `pip install -e .` installs the library and CLI only; the `api` extra adds the HTTP API (Litestar, uvicorn).

## 2. What you need

| Input | Required | Used for |
|---|---|---|
| **HDS coded FHIR build** (`--fhir-coded`, a directory or `.zip`: `bundles/`, `derived/`, `SHA256SUMS.txt`) | yes | the only patient data: the record, its original codes, HDS codes and derived statements |
| OptimusKG release (`--optimuskg`) | for relations and enrichment | typed phenotype / drug / disease / gene knowledge |
| UMLS index (`--umls-index`, built once from your UMLS files) | for drug relations and code verification | terminology and MED-RT |
| SNOMED CT RF2 release (`--rf2`, licensed) | for grouping, definitions and code verification | hierarchy, due-to / is-a / measurement definitions |

No separate raw FHIR dataset is needed: the build keeps every original code in its `replaced-codings` extension.

A source that is not configured makes its relations or enrichment *unavailable* and says so in the run header; it is never read
as "no relation". The licensed and patient-level data stay on your machine: `.gitignore` excludes them.

## 3. Quick start: get the motifs

```bash
# once: index the UMLS files against your OptimusKG release (about 90 s)
semgen umls-index --umls-dir DIR_WITH_NLM_FILES --optimuskg OPTIMUSKG_DIR --out UMLS_INDEX

# every patient (or select some with --patient ID, repeatable)
semgen construct --fhir-coded HDS_coded_fhir.zip --optimuskg OPTIMUSKG_DIR --umls-index UMLS_INDEX \
                 --rf2 SNOMED_RF2 --out OUT --patient MIMIC-00017
```

It prints a one-line summary (patients, candidates, motifs, knowledge rows, unrecorded KG nodes: always 0) and writes the files described in
[section 7](#7-output-files-and-the-explorer-ui). The same in Python:

```python
import semgen

motifs = semgen.find_motifs(fhir_coded="HDS_coded_fhir.zip", optimuskg="optimuskg/3.2",
                            umls_index="umls-index/", rf2="SnomedCT_InternationalRF2_.../", patients=["MIMIC-00017"])
for m in motifs.motifs():
    print(m.patient_id, [d["label"] for d in m.diseases], len(m.members), "members")
motifs.write("out/")
```

## 4. Python library

`semgen.find_motifs(...)` runs the whole pipeline and returns a `MotifSet`. Arguments you leave out are read from the
[`SEMGEN_*` variables](#6-settings-reference); `fhir_coded` is required.

| Call | Returns |
|---|---|
| `semgen.find_motifs(fhir_coded=, optimuskg=, umls_index=, rf2=, patients=None, retention_reviews=None)` | a `MotifSet` |
| `motifs.patients` | every processed patient id (including patients without a motif) |
| `motifs.motifs(patient=None)` | every motif (of one patient, or all), a `PatientMotif`: `diseases`, `dependencies`, `possible_links`, `members`, `edges`, `enrichment`, `relationships_to_recorded_concepts`, `reduced_member_ids` |
| `motifs.reduced(motif)` | the attribute-removal projection as a dict |
| `motifs.candidates(patient=None, status=None)` | recorded diseases with `qualified` / `contextual_only` / `isolated` |
| `motifs.patient(id)` | one patient's whole result: graph summary, relations, diagnoses, mappings |
| `motifs.report`, `motifs.summary()` | coverage counts (each names its unit), the headline counts |
| `motifs.documents()`, `motifs.write(dir)` | the run as JSON-ready sections, or written as files |
| `semgen.load_run(dir)` | a written run read back as plain dicts (needs none of the sources) |

Lower layers stay importable: `semgen.pipeline.open_sources` / `run_construct`, `semgen.export`, `semgen.settings.Settings`.

## 5. Command line and HTTP API

```
semgen construct   run the pipeline and write the run files        (--retention-reviews FILE for reviewed removals)
semgen umls-index  build the UMLS index the pipeline reads
semgen annotate    annotated export of a run: source, addition and retain flag of every motif item   RUN --out DIR
semgen serve       run the HTTP API (needs the api extra)          [--host 127.0.0.1] [--port 8000]
```

HTTP: `GET /health`, `GET /ready`, `GET /v1/config`, `POST /v1/construct` (body
`{"patients": ["MIMIC-00017"] | null, "retention_reviews": [...] | null}`; served on loopback only because it reads patient data),
`GET /v1/jobs/{id}`, `GET /v1/jobs/{id}/result`; OpenAPI at `/schema/openapi.json`.

## 6. Settings reference

Flags win over `Settings(...)` arguments, which win over exported variables, which win over the `.env` file. semgen reads
`./.env` itself (copy `.env.example`); `SEMGEN_ENV_FILE` or `--env-file` names another file, and an empty `SEMGEN_ENV_FILE`
reads none. Nothing in the source tree points at a data location.

| Variable | Meaning |
|---|---|
| `SEMGEN_FHIR_CODED_DIR` | the HDS coded build: a directory or `.zip` |
| `SEMGEN_OPTIMUSKG_DIR` | OptimusKG release directory |
| `SEMGEN_UMLS_DIR` | the UMLS release directory (three `.nlm` files): input of `semgen umls-index` |
| `SEMGEN_UMLS_INDEX` | the index built by `semgen umls-index` |
| `SEMGEN_RF2_DIR` | SNOMED CT RF2 release root (or its `Snapshot` directory) |
| `SEMGEN_CACHE_DIR` | cache of the parsed SNOMED CT release (default `~/.cache/semgen`) |
| `SEMGEN_MAYO_DB`, `SEMGEN_MAYO_TEST_MAP` | optional fallback reference source for laboratory ranges (pinned by sha256) |

## 7. Output files and the explorer UI

Deterministic and all-or-nothing: `run_header.json` (versions, policy sha256, sources, input digests), `patients.jsonl`,
`candidates.jsonl` (every recorded disease with its qualification status), `diagnoses.jsonl`, `motifs.jsonl` (complete
patient-constrained motifs), `reduced_motifs.jsonl`, `relations.jsonl` (every typed relation record with its status and reason), `mappings.jsonl`,
`derived_facts.jsonl` (every derived statement with its status), `references.jsonl`, `report.json`. Every clinical member
lists its `codings` (record and HDS) and its `longitudinal` derived statements. A motif member's `prov` is `asserted` (recorded), `derived` (bucket, reading) or `context`
(the concept of a recorded diagnosis); every member is the patient, a recorded or derived fact, or a recorded diagnosis's
concept.

**Annotated export** (`semgen annotate RUN --out DIR`, `semgen.annotate`): reads a run's `motifs.jsonl`,
`reduced_motifs.jsonl` and `relations.jsonl` and marks every motif item with
- `source`: `patient_record` (a FHIR resource), `derived_from_patient_record` (bucket, measurement read as a phenotype),
  `optimuskg_identity` / `umls_identity` (the concept a recorded diagnosis resolves to) or `optimuskg_enrichment` (external
  knowledge, never a patient finding, with its OptimusKG rows and original sources);
- `is_addition`, `addition_type` and `added_by_stage` (1 record, 2 bucketing, 3 terminology, 5 enrichment);
- `why_in_motif`: the links that tie it to the motif, each with its source (relation records, OptimusKG rows, FHIR references);
- `retain_flag`, decided on the full motif before attribute removal: `RETAIN`, `REMOVE` (with `retention_reason` and
  `merged_into`), `UNDECIDED` (kept until reviewed) or `NOT_SUBJECT_TO_REMOVAL` (patient, diagnoses, observations, buckets,
  disease identities), and `kept_in_reduced_motif`.

It writes `motifs_annotated.jsonl` (one line per motif with items, links and recorded context), `motif_items.tsv`,
`motif_links.tsv`, `summary.json` (items by source and retain flag) and `readable/<patient>.md`. The output holds patient
data: keep it under the data use agreement.

**Explorer UI** (`demo-ui/`, React + Vite, no extra dependencies): draws patients, disease groups, the recorded concepts /
knowledge relationships / recorded context / reduced views, typed relations with their evidence, drug-interaction exposure and possible links between motifs.

```bash
cd demo-ui && npm install
mkdir -p public/run && cp OUT/{run_header.json,report.json,patients.jsonl,candidates.jsonl,motifs.jsonl,reduced_motifs.jsonl,relations.jsonl,derived_facts.jsonl} public/run/
npm run dev          # http://127.0.0.1:5173   (public/run is git-ignored: patient data is never committed)
```

---

## 8. How it works (one production path: `semgen.pipeline.run_construct`)

| # | Stage | Module | What it does |
|---|---|---|---|
| 1 | Longitudinal patient graph | `coded_build`, `fhir`, `derived` | The HDS coded build (verified against `SHA256SUMS.txt`) → one longitudinal `Record` per patient: one fact per resource with the original codes, the HDS codes and the derived findings kept apart; every `derived/` statement read and resolved against the patient's resources. |
| 2 | Normative bucketing | `bucketing` (over `refrange`) | Below / within / above the laboratory's own reference interval; unitless value + unitless range allowed; nothing guessed or converted. Every numeric Observation gets a status: `bucketed`, `ineligible_observation_type`, `reference_source_unavailable`, `missing_laboratory_range`, `unsupported_measurement`. |
| 3 | Terminology reconciliation | `terminology`, `umls` | Condition class from the record's own codes; disease, phenotype and ingredient resolution. Cross-reference conflicts compare nodes of the same kind only. A disease the HDS reading does not resolve is resolved independently: one unambiguous UMLS concept, exactly one disease-typed KG node stating it; a cross-reference to a **descendant** of that node is a narrower association, any other is a contradiction. A salt / ester without a drug node may use its SNOMED `Is modification of` base, unless the graph distinguishes forms of that base. |
| 4 | Motif identification | `relations`, `grouping`, `identification` | Every recorded disease is a candidate. Typed relations to the patient's other attributes, each `qualifying`, `contextual`, `rejected` or `unresolved` with its reason. Candidate status: `qualified`, `contextual_only` or `isolated`. Qualifying disease-disease records give directed dependencies; `grouping.plan` makes the motifs. |
| 5 | Patient-constrained construction | `construction`, `enrichment`, `knowledge`, `encounter_context` | One motif per plan: the patient-grounded members, the typed OptimusKG rows between them, annotations to concepts recorded outside the motif, and the recorded encounter context. No unrecorded concept is ever a node. |
| 6 | Attribute removal | `retention` | Semantic redundancy only: `attribute_retained` with a reason for every attribute; a redundant derived representation names its stand-in; the complete motif is kept and the reduced projection loses no source fact. |

Then `report.summary` (every count names its unit) and `export` (deterministic files).

### HDS codes (`semgen.terminology`)

The record's own codes keep each diagnosis's identity. Every HDS-added SNOMED CT code on a Condition or Procedure is compared
with them:

| relation | when | used for |
|---|---|---|
| `original` | the record's own SNOMED CT code | reasoning |
| `equivalent` / `equivalent_by_xref` / `equivalent_by_term` | one UMLS concept names both / the record's accepted disease node cross-references it / its fully specified name is the record's wording | reasoning |
| `broader` | UMLS's SNOMED CT for the record is a descendant of it | only "the diagnosis is a kind of it" (upward subtype grouping) |
| `narrower`, `unconfirmed` | ... an ancestor of it / UMLS has nothing to compare with | exposed; exploratory reference knowledge |
| `conflicting`, `status_mismatch`, `inactive` | unrelated to UMLS's codes / a history or status record code read as a condition / not an active concept | kept for review only |

An `unconfirmed` code that names the concept of the diagnosis's accepted `kg_broader` node (UMLS states that node broader
than the record's concept) is verified broader by that same evidence and used like a `broader` code, upward only, in disease
grouping (`identification._broader_by_node`); its recorded assessment stays `unconfirmed`. Two diagnoses are never the same because HDS gave them one code, and a broader knowledge-graph node never merges two different
diagnoses (each keeps its own identity under the node). Medication ingredient resolution is unchanged.

### Derived information

An HDS lab finding is compared with the Observation's own normative bucket (`agrees`, `agrees_direction_not_stated`,
`conflicts_value_within_range`, `conflicts_direction`, `not_verifiable_no_bucket`); a contradicting one supports nothing, and
bucketing is unchanged. A `derived/` statement ("given on more than one day", "dose raised", "abnormal on more than one day" ...)
names no resource, so its events are found by exact HDS identity (code or `stage1-id`, else the same record wording) in its stay:
`verified`, `summary_unverified`, `conflicting` or `source_unavailable`. Statements are attached to the attribute whose own events
support them; they never create a relation or a motif, and a dose change says nothing about why or about any response.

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

### Attribute membership (stage 5, `construction`)

Eligibility of a node, eligibility of a relation and membership in a motif are separate. An attribute joins a motif on one
of three bases (`membership_basis`); only the first supports or qualifies a disease (`supporting` holds qualifying relation
ids only, `related` holds the rest):

| Basis | Relations | Qualifies |
|---|---|---|
| `qualifying_relation` | approved indication, MED-RT, phenotype (DIS-PHE), SNOMED CT definitions: has_focus, site + morphology (procedure), interprets, an out-of-range reading of the same or an is-a related concept (`SNOMED_reading`), symptom/finding Condition due to / associated with / after / manifestation of / is-a the disease | yes |
| `established_use` | a recorded medication with an Open Targets indication at the approved phase but no label reference, or an off-label use, for a motif disease | no |
| `related_to_member` | one hop, not recursive: a recorded medication and a recorded non-disease phenotype (out-of-range reading, symptom or finding Condition) joined by an OptimusKG indication or off-label row, one of them already a member (`related_members`) | no |

Interactions and contraindications never admit an attribute; investigational indications stay contextual. A recorded
disease is never drawn into another disease's motif by an attribute. Every admitted attribute passes through the unchanged
stage 6 retention.

### Medication normalization

One medication attribute per **canonical ingredient set** (UMLS concept of each SNOMED substance, else the code). Salts,
esters, diluent mixtures and combinations are different sets. Every product representation (codes, text) and every
event (order / administration / dispense / statement, dose, route, dosage wording, status, time) is kept under it.

### Relationship retrieval (stage 5, `semgen.enrichment`)

The patient record determines the nodes; knowledge only determines the edges. Direct, typed OptimusKG rows, one hop, never
expanded, never linked to the patient, never changing qualification, are read from every patient-grounded member: each
disease of the group, each recorded medication's drug node, each recorded phenotype, any recorded gene. Where a row's other
end lies decides what happens to it:

| Other end of the row | Result | `basis` |
|---|---|---|
| a member of the motif (a disease node counts when it is the recorded disease's node **or states the same verified UMLS concept**) | an edge between the two members (`kg:<RELATION>`), or one more evidence row on the qualifying relation that already joins them | `member`, `member_interaction` |
| a concept recorded for the patient outside this motif (another motif, another stay) | an annotation of the member, `relationships_to_recorded_concepts`, never a node: membership does not change | `recorded_outside_motif` |
| a concept the patient has no record of | not used; counted per category (`enrichment.not_recorded`), never listed | |

Every row keeps its relation, direction, class (approved / investigational indication, contraindication, off-label use,
adverse effect ...), sources, references, frequency, applicability and timing (`temporal`: same stay, different stays,
unknown). Non-applicable disease-phenotype rows are counted apart. A row never qualifies anything: a recorded medication's
other indication does not say why it was given; a recorded interaction does not say that an adverse event occurred. Ontology
ancestors and mappings are used to verify relations (the HPO path of a descendant phenotype is in its relation record's
`match`) and never become nodes. Gene and genetic rows are read only when a gene is itself patient-grounded (the HDS build
records none).

**Drug-drug interactions** (`DRG-DRG`, DrugBank text and source kept, undirected as released; never an observed event):
(A) both drugs members of the motif (or two ingredients of one combination): kept as knowledge, with the recorded exposure
state; (B) one member, the other recorded outside the motif: an annotation only when recorded **administrations** overlap,
else counted (`interactions_without_established_overlap`); (C) a partner the patient has no record of: counted per seed drug. Exposure (`semgen.exposure`) is read from `MedicationAdministration` only (orders, dispenses and
statements are not exposure): `overlap` when a recorded administration coincides with, or lies inside the recorded period of, one of
the other drug; `non_overlapping` when every pair is known apart (different admissions, or disjoint periods); `unknown` otherwise
(no administration, an undated record, or points in one admission whose duration is not recorded). No duration, washout or window is
assumed.

### Attribute removal (stage 6)

Semantic redundancy reduction that loses no patient information. The complete motif is never changed;
`attribute_retained` is `true`, `false` or `null` (a review record), every decision with a reason, and the reduced
projection excludes `false`. A removed member names its stand-in (`merged_into`); its edges, relation records, codes,
occurrences and longitudinal statements move there (`transferred_evidence`).

- **definitional redundancy**: a categorical label *derived* from measurements that the recorded disease's own SNOMED CT
  definition entails; only the label goes, its Observations (values, times, ranges, provenance) stay and point at the disease;
- **equivalent representation**: a derived phenotype label that is the same concept as a recorded Condition of the motif;
- otherwise retained (`unique_patient_information`).

Recorded measurements, medications, procedures, findings and diagnoses are never removed: not for being definitional, not
for being hierarchically related to another recorded concept, not for a knowledge frequency or relevance, and not because
knowledge is missing. A stated phenotype frequency is reported as self-information (`information`) for review only. Every
group disease is kept; the reduced motif stays connected and qualifies through a remaining attribute or a link between
retained diseases. No reduction target is applied.


## 9. Project layout

| Layer | Modules | Role |
|---|---|---|
| facade | `semgen.motifs`, `semgen/__init__` | `find_motifs`, `MotifSet`, `load_run` |
| pipeline | `pipeline`, `fhir`, `bucketing` (+ `refrange`), `terminology`, `identification`, `relations`, `grouping`, `construction`, `enrichment`, `exposure`, `retention` | the six stages |
| knowledge | `knowledge` (OptimusKG), `umls`, `snomed`, `concept_model`, `annotation` | read-only access to the resources |
| policy | `resources/motif_policy.json` | every threshold-free rule and class, hashed into each run |
| interfaces | `cli`, `api/`, `export`, `report`, `settings` | command line, HTTP, files, counts, configuration |
| explorer | `demo-ui/` | React + Vite graph explorer (separate; reads the run files) |


## 10. Tests

```bash
uv sync && .venv/bin/python -m pytest -q && .venv/bin/ruff check src tests && .venv/bin/mypy
(cd demo-ui && npm ci && npx tsc --noEmit && npx vitest run && npm run build)
```

The suite runs on synthetic data. Real-data tests run when `SEMGEN_FHIR_CODED_DIR`, `SEMGEN_OPTIMUSKG_DIR`,
`SEMGEN_UMLS_INDEX` (and optionally `SEMGEN_RF2_DIR`, `SEMGEN_MAYO_DB`) are set; otherwise they are skipped.

## 11. Troubleshooting

| Message / symptom | Cause and fix |
|---|---|
| `no coded FHIR build configured` | pass `fhir_coded=` / `--fhir-coded` or set `SEMGEN_FHIR_CODED_DIR` |
| `patient(s) without a bundle in the coded build` | the id is not a `bundles/<id>.json.gz` of the build |
| `integrity failure: ...` | a file does not match `SHA256SUMS.txt`, is missing or is not listed: use an intact copy of the build |
| `<dir> exists and is not an empty directory` | `semgen construct --out` needs a new or empty directory |
| fewer relations than expected, `not_configured` in `run_header.json` | a source (OptimusKG, UMLS index, RF2) was not given: that part is *unavailable*, not empty |
| `the HTTP API needs the 'api' extra` | `pip install 'semgen[api]'` |
| `POST /v1/construct` is not served | it is loopback only: use `--host 127.0.0.1` |
| UI shows "Open a run" | copy the run files into `demo-ui/public/run/` or choose them in the page |

## 12. Known limitations

- Most HDS diagnosis codes that the record did not state itself cannot be verified (UMLS lists no SNOMED CT code for the ICD
  concept); they are exposed but not used for qualifying reasoning.
- Diagnoses that map only to a broader knowledge-graph node keep separate identities, which can also separate one disease
  coded once in ICD-9 and once in ICD-10.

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

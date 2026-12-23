# semgen

**semgen turns patient records into disease-centred motifs: for each recorded disease, the patient's own recorded
medications, measurements, phenotypes and procedures that published knowledge relates to that disease.**

*Patient records determine the clinical nodes. Biomedical knowledge determines the eligible knowledge relationships.*

You give it patients as FHIR bundles. For every recorded disease that resolves to a disease concept, semgen looks for the
patient's other recorded concepts that OptimusKG, MED-RT or SNOMED CT relate to that disease with a native, eligible
relationship. One motif per anchor disease with at least one matched attribute; an anchor with none is reported as coverage,
never forced into a motif. No concept the patient has no record of is ever added.

```
patient FHIR bundle ──► one motif per anchor disease with a matched attribute (never ranked, never merged across diseases)
                          ├─ anchor                : the recorded diagnosis and its disease concept
                          ├─ matched attributes    : recorded drugs / measurements / phenotypes / procedures, each tied to the
                          │                          anchor by a native relationship (predicate, direction, source, ids, mapping evidence)
                          └─ disease links         : lightweight references to other recorded diseases (never merged, never members)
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
| OptimusKG release (`--optimuskg`) | for relations | typed phenotype / drug / disease / gene knowledge |
| UMLS index (`--umls-index`, built once from your UMLS files) | for drug relations and code verification | terminology and MED-RT |
| SNOMED CT RF2 release (`--rf2`, licensed) | for definitions and code verification | hierarchy, due-to / is-a / measurement definitions |

No separate raw FHIR dataset is needed: the build keeps every original code in its `replaced-codings` extension.

A source that is not configured makes its relations *unavailable* and says so in the run header; it is never read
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
| `semgen.find_motifs(fhir_coded=, optimuskg=, umls_index=, rf2=, patients=None)` | a `MotifSet` |
| `motifs.patients` | every processed patient id (including patients without a motif) |
| `motifs.motifs(patient=None)` | every motif (of one patient, or all), a `PatientMotif`: `disease_links`, `members`, `edges` (each with the native-relation `records`) |
| `motifs.candidates(patient=None, status=None)` | every anchor, `matched` (has a motif) or `unmatched` (with its coverage reason) |
| `motifs.patient(id)` | one patient's whole result: graph summary, relations, diagnoses, mappings |
| `motifs.report`, `motifs.summary()` | coverage counts (each names its unit), the headline counts |
| `motifs.documents()`, `motifs.write(dir)` | the run as JSON-ready sections, or written as files |
| `semgen.load_run(dir)` | a written run read back as plain dicts (needs none of the sources) |

Lower layers stay importable: `semgen.pipeline.open_sources` / `run_construct`, `semgen.reporting.export`, `semgen.settings.Settings`.

## 5. Command line and HTTP API

```
semgen construct   run the pipeline and write the run files
semgen umls-index  build the UMLS index the pipeline reads
semgen annotate    annotated export of a run: source and addition of every motif item   RUN --out DIR
semgen serve       run the HTTP API (needs the api extra)          [--host 127.0.0.1] [--port 8000]
```

HTTP: `GET /health`, `GET /ready`, `GET /v1/config`, `POST /v1/construct` (body
`{"patients": ["MIMIC-00017"] | null}`; served on loopback only because it reads patient data),
`GET /v1/jobs/{id}`, `GET /v1/jobs/{id}/result`; OpenAPI at `/schema/openapi.json`.

### Logging and debugging a run

`semgen -v construct ...` logs one line per stage (patients, input and output counts, seconds) and the sources in use;
no patient id and no clinical wording. `semgen -vv construct --patient ID --trace-patient ID ...` adds the patient trace:
why each recorded disease did or did not become a motif, which relations were rejected and why, why an observation was
not bucketed, which attributes were removed and what stands for them. Logs go to stderr and never change the output.
Which output file answers which question: [`docs/debugging.md`](docs/debugging.md).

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
`candidates.jsonl` (every anchor: `matched` or `unmatched` with its coverage reason), `diagnoses.jsonl`, `motifs.jsonl`,
`relations.jsonl` (every relation record: `matched` true/false with its native predicate, direction, source, ids, mapping evidence
and, if unsupported, the reason), `mappings.jsonl`, `derived_facts.jsonl`, `references.jsonl`, `report.json`. Every clinical member
lists its `codings` (record and HDS) and its `longitudinal` derived statements. A motif member's `prov` is `asserted` (recorded), `derived` (bucket, reading) or `context`
(the concept of a recorded diagnosis).

**Annotated export** (`semgen annotate RUN --out DIR`, `semgen.reporting.annotate`): reads a run's `motifs.jsonl` and
`relations.jsonl` and marks every motif item with
- `source`: `patient_record` (a FHIR resource), `derived_from_patient_record` (a normative bucket, or the data provider's reading of a measurement resolved to a phenotype),
  or `optimuskg_identity` / `umls_identity` (the concept a recorded diagnosis resolves to);
- `is_addition`, `addition_type` and `added_by_stage` (1 record, 2 bucketing, 3 terminology);
- `why_in_motif`: the links that tie it to the motif, each with its source (relation records, FHIR references).

It writes `motifs_annotated.jsonl` (one line per motif with items, links and recorded context), `motif_items.tsv`,
`motif_links.tsv`, `summary.json` (items by source and retain flag) and `readable/<patient>.md`. The output holds patient
data: keep it under the data use agreement.

**Explorer UI** (`demo-ui/`, React + Vite, no extra dependencies): draws patients, disease groups, the recorded concepts /
matched knowledge relationships with their native predicate, direction, source and evidence, the anchors without a motif with their coverage reason, and disease references between motifs.

```bash
cd demo-ui && npm install
mkdir -p public/run && cp OUT/{run_header.json,report.json,patients.jsonl,candidates.jsonl,motifs.jsonl,relations.jsonl,derived_facts.jsonl,patient_records.jsonl} public/run/
npm run dev          # http://127.0.0.1:5173   (public/run is git-ignored: patient data is never committed)
```

---

## 8. How it works (one production path: `semgen.pipeline.run_construct`)

Four stages; the full method is in [`docs/motif-pipeline.md`](docs/motif-pipeline.md).

| # | Stage | Package | What it does |
|---|---|---|---|
| 1 | Patient graph preparation | `ingestion`, `bucketing` | The HDS coded build (verified against `SHA256SUMS.txt`) → one longitudinal `Record` per patient: original, HDS and derived codes kept apart. Normative bucketing is a numerical abstraction only: below / within / above the applicable reference interval, original observation preserved; it creates no concept. |
| 2 | Concept resolution | `terminology` | Condition class, disease / phenotype / ingredient resolution with independent mapping verification. Only `exact` and `equivalent` disease mappings are identities; a broader knowledge-graph node is kept as metadata and never matched. |
| 3 | Motif identification | `identification` | Every recorded disease is an anchor. For each anchor, the patient's other recorded concepts are matched through eligible relationships (table below); each relation record is `matched` or unsupported with a reason. |
| 4 | Motif construction | `construction` | One motif per anchor with at least one matched attribute: patient, diagnoses, anchor concept, matched attributes with their observations and buckets. Membership evidence (`supporting`, `relations.jsonl`) is never an edge: edges are the patient's own FHIR references between the members' resources (path, direction, every assertion; one edge per pair) and SemGen's structural links (`resolves_to`, `bucketed_as`, `interpreted_as`). `motif_id` = hash(patient, anchor key, definition version). |

Eligible relationships (`src/semgen/resources/motif_policy.json`, sha256 in every run header):

| Family | Source and relation | Matched when | Not matched |
|---|---|---|---|
| Disease–phenotype | OptimusKG `DIS-PHE` `PHENOTYPE_PRESENT` | applicable, not negated, aspect P; the recorded phenotype is the row's HPO term or a descendant | source_mapped / contextual / unresolved applicability, negated or zero frequency |
| Disease–medication | OptimusKG `INDICATION`; MED-RT `may_treat` / `may_prevent` and their inverses | an indication (not off-label, not contraindicated), trial phase alone is not enough; combination, conflict and contraindication checks kept | trial phase without a label reference, off-label, contraindication, source conflict |
| Disease–measurement | SNOMED CT `Interprets` + `Has interpretation` in one relationship group; or the provider's reading naming the disease's own concept | the recorded observable equals the disease's, and the interpretation agrees with the bucket | a descendant observable; no finding is generated from a bucket |
| Disease–procedure | SNOMED CT `Has focus` | the procedure's concept is the disease's focus | |
| Disease–disease | SNOMED CT `is a` / `due to` / `associated with`; OptimusKG `DIS-DIS` `PARENT` | between two recorded diseases | never merged and never a member: a lightweight `disease_links` reference |

Not part of the method: qualification, grouping, enrichment, retention or reduced projection, broader-parent support,
established-use and off-label admission, drug–phenotype membership, knowledge statements as edges (drug–drug interactions,
inferred relationships between members), shared-encounter or temporal links, encounter context.

Then `reporting.report.summary` (every count names its unit) and `reporting.export` (deterministic files). Execution flow and module responsibilities, with diagrams: [`docs/architecture.md`](docs/architecture.md).


## 9. Project layout

One package per pipeline stage under `src/semgen/`; a stage's modules are the files of its package.

| Stage | Package | Modules |
|---|---|---|
| 1 patient graph | `ingestion`, `bucketing` | `coded_build` (HDS build, checksums), `fhir` (longitudinal `Record`), `derived`, `record_view`; `normative` (below / within / above only), `refrange` (preserved algorithm, excluded from mypy) |
| 2 concept resolution | `terminology` | `reconciliation` (code → concept → node), `finding_check` (HDS finding vs bucket), `snomed`, `concept_model`, `umls` |
| 3 identification | `identification` | `identify` (anchors), `relations` (eligible-relationship matching), `motif_id` |
| 4 construction | `construction` | `construct`, `provenance` |
| shared | `model`, `settings`, `knowledge` (OptimusKG adapter, annotation rule), `resources/motif_policy.json` | frozen value types, configuration, read-only knowledge access, the policy (hashed into every run) |
| outputs | `reporting` | `report` (counts), `export` (deterministic files), `annotate`, `trace` (logging) |
| interfaces | `pipeline`, `motifs`, `cli`, `api/` | the one pipeline, the library facade, command line, HTTP |
| explorer | `demo-ui/` | React + Vite graph explorer (reads the run files) |

## 10. Tests

```bash
uv sync && .venv/bin/python -m pytest tests experiments -q && .venv/bin/ruff check . && .venv/bin/mypy
(cd demo-ui && npm ci && npx tsc --noEmit && npx vitest run && npm run build)
```

`ruff format` is deliberately not enforced (the code uses aligned continuation lines); the lint gate is `ruff check`.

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
  concept); they are exposed but not used for matching.
- Diagnoses that map only to a broader knowledge-graph node keep their recorded-code identity and are not matched through
  that node (`mapped only to a broader disease node, which is not an identity`); this loses relations a broader node would
  have supported, by design.
- No relation is patient-documented: MIMIC FHIR has no `reasonReference`, `Encounter.diagnosis` or
  `Condition.evidence`; every relation is concept-level knowledge.
- OptimusKG disease–phenotype rows cover mostly rare diseases; UMLS and OptimusKG give no disease–laboratory-test or
  disease–procedure relations for this cohort beyond SNOMED CT definitions.
- Charted vitals, scores and output volumes have no laboratory reference source; laboratory results without their own
  range need a reviewed Mayo test map, which does not exist for MIMIC.
- Source statements are used as stated; some are clinically doubtful (e.g. an approved latanoprost indication filed
  under "hypertension", DrugCentral's levothyroxine for hyperlipidaemia) and need clinical review.
- A knowledge relationship is concept-level: it does not say a drug was given for the diagnosis, or that a finding was caused by it.
- Disease–disease references come only from SNOMED CT and OptimusKG `PARENT` rows between two recorded diseases; they say the
  diagnoses are related, not that they are one episode.
- Disease–phenotype matches are rare on this cohort (OptimusKG phenotype annotations cover mostly rare diseases).

`docs/motif-pipeline.md` describes the code as implemented; `CHANGELOG.md` lists what changed between versions.

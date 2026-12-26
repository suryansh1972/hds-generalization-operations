# SemGen 2.0

SemGen 2.0 builds clinical patient motifs from FHIR patient records. It runs as a pipeline of ten stages, from coded FHIR bundles to motifs with physiological profiles. Each stage reads the run directories of earlier stages without changing them, writes its own directory, and records a validation report.

```
FHIR bundles ─► 1 observations ─► 2 vertical ─► 3 temporal ─► 4 anchors ─► 4.1 anchor_correction
             ─► 5 evidence ─► 5f evidence_final ─► 6 motifs ─► 7 physio ─► 7.1 anchor_profiles ─► UI
```

| # | Stage name | What it produces | Package |
|---|---|---|---|
| 1 | `observations` | Observations, series and encounters from coded FHIR | `semgen2.observations` |
| 2 | `vertical` | Normative state (below/within/above) and magnitude bucket per measurement | `semgen2.vertical` |
| 3 | `temporal` | Knowledge-based temporal abstractions (state, trend, change, extremes) | `semgen2.temporal` |
| 4 | `anchors` | Clinical anchor candidates (conditions, medications, procedures) | `semgen2.anchors` |
| 4.1 | `anchor_correction` | Semantic eligibility, clinical-term dictionary, OptimusKG mappings | `semgen2.anchors` |
| 5 | `evidence` | Typed OptimusKG evidence paths (baseline) | `semgen2.evidence` |
| 5f | `evidence_final` | Empirical and KG relevance, selected anchors (`evidence_config_v3`) | `semgen2.evidence` |
| 6 | `motifs` | Patient motifs, configuration F (`motif_config_v2`) | `semgen2.motifs` |
| 7 | `physio` | Evidence-guided physiological features attached to motifs | `semgen2.physio` |
| 7.1 | `anchor_profiles` | Anchor-level physiological profiles for anchors without a motif | `semgen2.physio` |

## Install

```bash
uv sync                 # or: python -m venv .venv && .venv/bin/pip install -e . pytest
cp .env.example .env    # then set the data paths
```

## Data (local, never committed)

| Variable | What |
|---|---|
| `SEMGEN_FHIR_CODED_DIR` | HDS-coded FHIR build (`bundles/`): the pipeline input |
| `SEMGEN_FHIR_ORIGINAL_DIR` | Original FHIR export, used only for the Stage 1 cross-check |
| `SEMGEN_RF2_DIR` | SNOMED CT International RF2 (licensed) |
| `SEMGEN_OPTIMUSKG_DIR` | OptimusKG (`nodes.parquet`, `edges.parquet`) |
| `SEMGEN_UMLS_DIR`, `SEMGEN_UMLS_INDEX` | UMLS release and the index built from it |
| `SEMGEN_RXNORM_INDEX` | RxNorm index (`python -m semgen2.terminology.rxnorm_index`) |
| `SEMGEN_MIMIC_DICT_DIR`, `SEMGEN_REFRANGE_DB` | Source dictionaries and reference-range database |
| `SEMGEN_UMLS_ZIP` (optional) | Full UMLS zip, only to extract review strings in Stage 5 |

`runs/`, `.env`, licensed releases and every patient-level file are git-ignored.

## Run the pipeline end to end

```bash
semgen2 stages                              # list the registered stages and where each one writes
semgen2 run --root runs/pipeline            # Stage 1 -> 7.1, one sub-directory per stage
semgen2 run --root runs/pipeline --from motifs              # resume or re-run from a stage
semgen2 run --root runs/pipeline --only physio --force      # re-run a single stage
semgen2 run --root runs/dev --link observations=runs/stage1 vertical=runs/stage2 temporal=runs/stage3
semgen2 run --set motifs.motif_config=/path/my_motif_config.json evidence.umls_zip=/path/umls.zip
```

- **Resume.** A stage whose directory already holds a passing `_stage.json` is skipped, so you can rerun an interrupted run with the same command.
- **Failure.** A failing stage stops the run.
- **Manifest.** `pipeline_manifest.json` records what ran, how long each stage took, and any failed checks.
- **Configuration.** Stage order, directories and parameters are set in [`resources/pipeline_default.json`](src/semgen2/resources/pipeline_default.json). Pass your own file with `--config`.

## Add a stage (plug-ins)

```python
from semgen2.pipeline import Stage, register

def my_stage(ctx):                       # ctx.inputs[<upstream>] -> Path, ctx.out -> Path, ctx.params -> dict
    ...
    return {"all_checks_pass": True, "checks": [{"check": "rows > 0", "pass": True}]}

register(Stage("my_stage", "My analysis", my_stage, requires=("motifs", "physio"), defaults={"k": 5}))
```

There are three ways to load a stage:

- `"plugins": ["my_pkg.stages"]` in a pipeline config.
- An installed package with an entry point:
  ```toml
  [project.entry-points."semgen2.stages"]
  my_stage = "my_pkg.stages:STAGES"
  ```
- Registering a built-in name again, which replaces that built-in stage.

Then add the stage to the `stages` list in a config. See [docs/architecture.md](docs/architecture.md).

## Explore the results

```bash
cd ui && npm install
npm run export          # or: ../.venv/bin/python export_data.py --pipeline-root ../runs/pipeline
npm run dev             # http://localhost:5173
```

Command-line inspectors: `series`, `observation`, `buckets`, `timeline`, `patient-anchors`, `motif`, `motif-profile`. Run `semgen2 <cmd> -h` for options. You can still run each stage on its own (`prepare-observations`, `bucket`, `temporal`, `anchors`, `anchors-correct`, `evidence`, `evidence-correct`, `motifs`, `physio`, `physio-anchors`).

## Tests

```bash
pytest                          # unit tests on synthetic fixtures
SEMGEN2_REAL_DATA=1 pytest      # adds the integration tests over the local data
```

## Layout

```
src/semgen2/
  pipeline/      stage contract, registry, plug-in loading, end-to-end runner
  fhir/          generic FHIR bundle access
  observations/  Stage 1
  vertical/      Stage 2
  temporal/      Stage 3
  anchors/       Stage 4, 4.1
  evidence/      Stage 5, 5 final
  motifs/        Stage 6
  physio/        Stage 7, 7.1
  terminology/   SNOMED / UMLS / RxNorm indexes
  resources/     versioned configs and registries (pipeline_default.json, *_config_v*.json)
  cli.py         semgen2 command
tests/           unit and integration tests
ui/              Vite motif explorer
docs/            architecture
```

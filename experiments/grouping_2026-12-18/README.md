# Experiment: clinical grouping assessment (2026-12-18)

Reproduces the evaluation of `semgen.experimental.grouping_assessment`. It never changes production grouping; outputs go
under `runs/` (not in this directory).

Needs the same sources as `semgen construct` (`SEMGEN_FHIR_CODED_DIR`, `SEMGEN_OPTIMUSKG_DIR`, `SEMGEN_UMLS_INDEX`,
`SEMGEN_RF2_DIR`, from the environment or `.env`; see `.env.example`).

```bash
python experiments/grouping_2026-12-18/run_assessment.py runs/x/assess.jsonl [PATIENT_ID ...]   # assess patients
python experiments/grouping_2026-12-18/evaluate.py                                                # proxy metrics
python experiments/grouping_2026-12-18/limitations.py                                             # measured limitations
python -m pytest experiments -q                                                                   # metric tests
```

Reference results of this experiment: `runs/grouping_2026-12-18/` (`assess_all.jsonl`, `eval/`, `limitations.json`).
Metrics are proxies, not clinical validation.

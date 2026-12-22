"""Run the experimental grouping assessment over patients; write one JSON line per patient plus timing / memory.

usage: python run_assessment.py OUT.jsonl [PATIENT_ID ...]
"""
import json
import sys
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from collections import Counter  # noqa: E402

from load import identifications, open_all  # noqa: E402

from semgen.experimental.grouping_assessment import (  # noqa: E402
    KgSpecificity,
    assess_patient,
    evidence_units,
    inputs_from,
    supported_elements,
)


def feasibility(ident, inp, spec) -> dict:
    """What the patient data and knowledge resources can support (counts only)."""
    facts = ident.record.facts
    cond = [f for f in facts if f.kind == "condition"]
    els, _opp = supported_elements(inp.relations)
    units = evidence_units(els, inp.moieties)
    kinds, tiers, ic = Counter(), Counter(), Counter()
    for d, by in els.items():
        for ref, el in by.items():
            kinds[el.kind] += 1
            tiers[el.tier] += 1
            v, basis = spec.nic(el.kind, el.key, inp.drug_nodes.get(el.key, ()) if el.kind == "medication" else ())
            ic[(el.kind, basis if v is not None else "unavailable:" + basis)] += 1
    elem_total = sum(len(b) for b in els.values())
    rel_status = Counter((r.attribute_kind, r.status, bool(r.membership)) for r in inp.relations)
    return {
        "condition_facts": len(cond), "condition_facts_with_time": sum(1 for f in cond if f.time),
        "condition_facts_with_end_time": sum(1 for f in cond if f.end_time),
        "condition_facts_with_stay": sum(1 for f in cond if f.stay_id),
        "medication_facts": sum(1 for f in facts if f.kind == "medication"),
        "medication_facts_with_end_time": sum(1 for f in facts if f.kind == "medication" and f.end_time),
        "observation_facts": sum(1 for f in facts if f.kind == "observation"),
        "attribute_facts_without_stay": sum(1 for f in facts if f.kind != "condition" and not f.stay_id),
        "explicit_disease_attribute_references": 0,   # audited: no reasonReference / Encounter.diagnosis / Condition.evidence
        "documented_links": len(inp.documented),
        "diseases_with_support": len(els), "supported_elements": elem_total,
        "evidence_units": len(set(units.values())),
        "elements_by_kind": dict(kinds), "elements_by_tier": dict(tiers),
        "elements_ic": {f"{k}|{b}": n for (k, b), n in ic.items()},
        "relation_records": {f"{k}|{s}|{m}": n for (k, s, m), n in rel_status.items()},
    }


out = Path(sys.argv[1])
patients = sys.argv[2:] or None
srcs, terms, src = open_all()
spec = KgSpecificity(srcs.kg, srcs.policy)
t0 = time.perf_counter()
spec._drug_corpus(); spec._phe_corpus()
corpus_s = time.perf_counter() - t0
print(f"corpora built in {corpus_s:.1f}s; drug corpus N={spec._drug[1]} drugs={len(spec._drug[0])}; "
      f"hpo corpus N={spec._phe[1]} terms={len(spec._phe[0])}", flush=True)
rows = []
with out.open("w") as fh:
    for ident in identifications(srcs, terms, src, patients):
        t = time.perf_counter()
        inp = inputs_from(ident, srcs.hierarchy)
        res = assess_patient(inp, spec)
        dt = time.perf_counter() - t                       # time without tracing overhead
        tracemalloc.start()
        assess_patient(inputs_from(ident, srcs.hierarchy), spec)           # again, traced, for the peak allocation
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        res["feasibility"] = feasibility(ident, inp, spec)
        res["assessment_seconds"] = dt
        res["assessment_peak_bytes"] = peak
        fh.write(json.dumps(res, sort_keys=True) + "\n")
        fh.flush()
        rows.append((dt, peak))
        print(ident.patient_id, f"diseases={res['diseases']} pairs_listed={len(res['pairs'])} {dt*1000:.0f}ms", flush=True)
print(f"total assessment {sum(r[0] for r in rows):.2f}s; max per-patient peak {max(r[1] for r in rows)/1e6:.1f} MB; corpus {corpus_s:.1f}s")

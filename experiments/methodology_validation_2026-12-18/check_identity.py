"""Read-only check of disease identity resolution on the MIMIC cohort.

For every anchor without a KG identity it asks, outside the resolver, what the knowledge sources hold:
  (a) the record codes' single UMLS concept (as the resolver reads it) and how many KG disease nodes state that concept;
  (b) how many KG disease nodes list a record code as their own cross-reference.
A defect candidate is an anchor whose record codes name ONE concept stated by exactly ONE disease-typed node and no
cross-reference names another node: the stated rule would accept it, so its absence needs explaining.

usage: .venv/bin/python experiments/methodology_validation_2026-12-18/check_identity.py OUT.json
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "grouping_2026-12-18"))
from load import identifications, open_all  # noqa: E402

from semgen.knowledge.optimuskg import XREF_SYSTEMS  # noqa: E402

srcs, terms, src = open_all()
kg = srcs.kg
rows, outcome = [], Counter()
for ident in identifications(srcs, terms, src):
    for an in ident.anchors:
        if an.kg_id:
            outcome["has_identity"] += 1
            continue
        f = an.facts[0]
        codes = terms.record_codes(f)
        one = terms.concept(codes)
        by_cui = sorted(n for n in kg.nodes_by_cui(one)) if one else []
        dis_cui = [n for n in by_cui if terms.disease_type(n)[0] == "disease"]
        xref = sorted({n for s, c in codes for n in kg.nodes_by_xref(XREF_SYSTEMS.get(s, s), c)})
        if one is None:
            cls = "record codes name no single UMLS concept"
        elif not by_cui:
            cls = "no KG node states the record concept"
        elif not dis_cui:
            cls = "concept held only by non-disease nodes"
        elif len(dis_cui) > 1:
            cls = "several disease nodes state the concept"
        elif xref and set(xref) - set(dis_cui):
            cls = "unique node, but a cross-reference names another node"
        else:
            cls = "DEFECT CANDIDATE: unique disease node states the concept"
        outcome[cls] += 1
        rows.append({"patient": ident.patient_id, "anchor": an.key, "codes": codes, "concept": one,
                     "disease_nodes": dis_cui, "xref_nodes": xref, "class": cls,
                     "label": terms.fact_label(f)})
Path(sys.argv[1]).write_text(json.dumps({"summary": dict(outcome), "anchors": rows}, indent=1, default=list))
print(json.dumps(dict(outcome), indent=1))
for r in rows:
    if r["class"].startswith("DEFECT"):
        print(r["patient"], r["anchor"], r["label"], r["disease_nodes"], r["xref_nodes"])

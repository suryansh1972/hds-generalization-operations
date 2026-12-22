"""Counts that describe the exact limits of production grouping on this cohort (read-only)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from load import identifications, open_all  # noqa: E402

srcs, terms, src = open_all()
tot = dict(anchors=0, anchors_no_snomed=0, anchors_kg=0, pairs=0, pairs_both_snomed=0, pairs_both_snomed_no_link=0,
           anchors_with_support=0, anchors_with_motif=0, links=0, links_cross_stay_only=0, patients=0)
for ident in identifications(srcs, terms, src):
    tot["patients"] += 1
    A = ident.anchors
    tot["anchors"] += len(A)
    tot["anchors_no_snomed"] += sum(1 for a in A if not a.snomed)
    tot["anchors_kg"] += sum(1 for a in A if a.key.startswith("KG:"))
    sup = {r.disease_key for r in ident.relations if r.qualifies and r.attribute_kind != "disease"}
    tot["anchors_with_support"] += len(sup)
    tot["anchors_with_motif"] += len({k for p in ident.plans for k in p.diseases})
    linked = {frozenset((d.dependent, d.cause)) for d in ident.dependencies}
    tot["links"] += len(linked)
    for i, a in enumerate(A):
        for b in A[i + 1:]:
            tot["pairs"] += 1
            if a.snomed and b.snomed:
                tot["pairs_both_snomed"] += 1
                tot["pairs_both_snomed_no_link"] += frozenset((a.key, b.key)) not in linked
print(json.dumps(tot, indent=1))

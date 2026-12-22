"""Aggregate the cohort assessment into the experimental results (JSON + candidate-pair TSV).

usage: python evaluate.py ASSESS.jsonl BASELINE_RUN_DIR OUT_DIR
Reads only outputs; the knowledge graph is opened read-only for the therapeutic-area proxy.
"""
import json
import random
import statistics as st
import sys
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from load import kg_dir  # noqa: E402
from metrics import auc, bcubed_overlap, omega_index  # noqa: E402

from semgen.experimental.grouping_assessment import CANDIDATE, DOCUMENTED, ESTABLISHED, INSUFFICIENT, VARIANTS  # noqa: E402
from semgen.knowledge.optimuskg import OptimusKG  # noqa: E402

assess_path, base, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
out.mkdir(parents=True, exist_ok=True)
P = [json.loads(line) for line in assess_path.open()]
motifs = [json.loads(line) for line in (base / "motifs.jsonl").open()]
cands = [json.loads(line) for line in (base / "candidates.jsonl").open()]
res: dict = {"patients": len(P)}

# ---- B0: production motifs ------------------------------------------------------------------------------------------
b0_groups: dict[str, list[set]] = defaultdict(list)
for m in motifs:
    b0_groups[m["patient_id"]].append({d["key"] for d in m["diseases"]})
sizes0 = Counter(len(g) for gs in b0_groups.values() for g in gs)
res["B0_motifs"] = {"motifs": sum(sizes0.values()), "by_size": dict(sorted(sizes0.items()))}
all_diseases = {p["patient_id"]: sorted({c["disease_key"] for c in cands if c["patient_id"] == p["patient_id"]}) for p in P}
label_of = {(c["patient_id"], c["disease_key"]): c["disease_label"] for c in cands}

# ---- outcomes per variant -------------------------------------------------------------------------------------------
total_pairs = sum(p["pairs_total"] for p in P)
listed = sum(len(p["pairs"]) for p in P)
res["pairs"] = {"disease_pairs_total": total_pairs, "pairs_with_any_link_or_evidence": listed}
by_variant = {}
for v in VARIANTS:
    c = Counter(pr["outcomes"][v] for p in P for pr in p["pairs"])
    c[INSUFFICIENT] += total_pairs - listed          # pairs with nothing at all
    by_variant[v] = {k: c.get(k, 0) for k in (ESTABLISHED, DOCUMENTED, CANDIDATE, INSUFFICIENT)}
res["outcomes_by_variant"] = by_variant

# ---- groups ---------------------------------------------------------------------------------------------------------
gv = {}
for v in VARIANTS:
    sizes = Counter(g["size"] for p in P for g in p["groups"][v])
    comp = Counter(g["size"] for p in P for g in p["groups"][v + ":components"])
    gv[v] = {"clique_groups": sum(sizes.values()), "clique_sizes": dict(sorted(sizes.items())),
             "component_groups": sum(comp.values()), "component_sizes": dict(sorted(comp.items())),
             "patients_with_groups": sum(1 for p in P if p["groups"][v])}
res["groups_by_variant"] = gv

# ---- membership overlap (B3 candidate groups added beside production motifs) ----------------------------------------
def membership_change(variant: str):
    changed = delta = 0
    rows = []
    for p in P:
        pid = p["patient_id"]
        cnt0, cnt1 = Counter(), Counter()
        for g in b0_groups.get(pid, []):
            for d in g:
                cnt0[d] += 1
                cnt1[d] += 1
        for g in p["groups"][variant]:
            for d in g["diseases"]:
                cnt1[d] += 1
        for d in cnt1:
            if cnt1[d] != cnt0[d]:
                changed += 1
                delta += cnt1[d] - cnt0[d]
        rows.append(sum(cnt1.values()) - sum(cnt0.values()))
    return {"diseases_with_changed_membership": changed, "added_memberships": delta}
res["membership_change"] = {v: membership_change(v) for v in ("B1", "B2", "B3", "B4")}
mem0 = Counter(len([1 for g in gs if d in g]) for gs in b0_groups.values() for g0 in gs for d in g0)
res["B0_memberships_per_motif_disease"] = dict(sorted(mem0.items()))

kg = OptimusKG.open(kg_dir())


def attr_label(a):
    if a.get("label"):
        return a["label"]
    n = kg.node(a["key"]) if a["key"].startswith(("HP_", "EFO_", "MONDO_")) else None
    return n.name if n and n.name else a["key"]


# ---- candidate-pair evidence and risk flags (B3 / B4) ---------------------------------------------------------------
rows, flags = [], Counter()
for p in P:
    for pr in p["pairs"]:
        if pr["outcomes"]["B3"] != CANDIDATE:
            continue
        sh = [s for s in pr["shared_evidence"] if s["unit_nic"] is not None and s["unit_nic"] > 0]
        kinds = sorted({a["kind"] for s in sh for a in s["attributes"]})
        broader = all(any(a["tier_a"] == "broader" or a["tier_b"] == "broader" for a in s["attributes"]) for s in sh)
        f = {"single_unit": len(sh) == 1, "broader_tier_only": broader,
             "not_concurrent": pr["outcomes"]["B4"] != CANDIDATE, "off_label_or_prevention_only": all(
                 a["family"] != "therapeutic_use" and a["kind"] == "medication" for s in sh for a in s["attributes"]),
             "discordant_attribute_present": bool(pr["discordant_attributes"])}
        for k, x in f.items():
            flags[k] += int(x)
        rows.append((p["patient_id"], f'{label_of.get((p["patient_id"], pr["a"]))} [{pr["a"]}]',
                     f'{label_of.get((p["patient_id"], pr["b"]))} [{pr["b"]}]', pr["same_motif"], len(sh), ",".join(kinds),
                     round(pr["jaccard_units"] or 0, 3), round(pr["weighted_jaccard_units"] or 0, 3),
                     pr["temporal_best_specific"], pr["outcomes"]["B4"], json.dumps(f),
                     ";".join(f"{a['kind']}:{attr_label(a)}:{a['family']}:{a['tier_a'][0]}{a['tier_b'][0]}:nIC={a['nic'] if a['nic'] is None else round(a['nic'], 2)}"
                              for s in sh for a in s["attributes"])))
with (out / "candidate_pairs_B3.tsv").open("w") as fh:
    fh.write("patient\tdisease_a\tdisease_b\tsame_production_motif\tweighted_units\tkinds\tjaccard_units\tweighted_jaccard_units\t"
             "temporal\tB4_outcome\tflags\tevidence\n")
    for r in rows:
        fh.write("\t".join(map(str, r)) + "\n")
res["B3_candidate_pairs"] = {"n": len(rows), "flags": dict(flags),
                             "kinds": dict(Counter(k for r in rows for k in r[5].split(",") if k)),
                             "weighted_units": dict(sorted(Counter(r[4] for r in rows).items())),
                             "temporal_best": dict(Counter(r[8] for r in rows)),
                             "in_same_production_motif": sum(1 for r in rows if r[3] == "True")}

# ---- disjointness between semantic links and shared evidence --------------------------------------------------------
sem = [pr for p in P for pr in p["pairs"] if pr["semantic_categories"]]
res["established_pairs"] = {"n": len(sem), "with_any_shared_unit": sum(1 for pr in sem if pr["shared_units"]),
                            "with_specific_shared_unit": sum(1 for pr in sem if pr["shared_units_with_specificity"])}

# ---- feasibility ----------------------------------------------------------------------------------------------------
F = Counter()
for p in P:
    for k, v in p["feasibility"].items():
        if isinstance(v, dict):
            for kk, vv in v.items():
                F[f"{k}:{kk}"] += vv
        else:
            F[k] += v
res["feasibility"] = dict(sorted(F.items()))

# ---- therapeutic-area proxy (NOT a clinical reference) --------------------------------------------------------------
def tas(key):
    if not key.startswith("KG:"):
        return None
    n = kg.node(key[3:].split("|")[0])
    return frozenset(n.therapeutic_areas) if n and n.therapeutic_areas else None
score_of = {
    "B1": lambda pr: pr["jaccard_attr"] or 0.0, "B2": lambda pr: pr["weighted_jaccard_attr"] or 0.0,
    "B3u": lambda pr: pr["jaccard_units"] or 0.0, "B3": lambda pr: pr["weighted_jaccard_units"] or 0.0,
    "B4u": lambda pr: (pr["jaccard_units"] or 0.0) if pr["outcomes"]["B4u"] == CANDIDATE else 0.0,
    "B4": lambda pr: (pr["weighted_jaccard_units"] or 0.0) if pr["outcomes"]["B4"] == CANDIDATE else 0.0}
per_patient = {}
for p in P:
    pid = p["patient_id"]
    ds = [d for d in all_diseases[pid] if tas(d)]
    sem_pairs = {frozenset((pr["a"], pr["b"])) for pr in p["pairs"] if pr["semantic_categories"]}
    universe = {frozenset(x): int(bool(tas(x[0]) & tas(x[1]))) for x in combinations(ds, 2) if frozenset(x) not in sem_pairs}
    nz = {v: [] for v in score_of}
    seen = set()
    for pr in p["pairs"]:
        k = frozenset((pr["a"], pr["b"]))
        if k not in universe:
            continue
        seen.add(k)
        for v, fn in score_of.items():
            s = fn(pr)
            if s > 0:
                nz[v].append((s, bool(universe[k])))
    pos = sum(universe.values())
    per_patient[pid] = {"n": len(universe), "pos": pos, "nz": nz}
def agg(pids, v):
    n = sum(per_patient[x]["n"] for x in pids)
    pos = sum(per_patient[x]["pos"] for x in pids)
    nzs = [t for x in pids for t in per_patient[x]["nz"][v]]
    zero_pos = pos - sum(1 for _, y in nzs if y)
    zero_neg = (n - pos) - sum(1 for _, y in nzs if not y)
    return auc(nzs, zero_pos, zero_neg), nzs, n, pos
pids = list(per_patient)
proxy = {"universe_pairs": sum(per_patient[x]["n"] for x in pids), "positive_pairs": sum(per_patient[x]["pos"] for x in pids)}
proxy["base_rate"] = proxy["positive_pairs"] / proxy["universe_pairs"]
for v in score_of:
    a, nzs, n, pos = agg(pids, v)
    proxy[v] = {"auc": a, "scored_pairs": len(nzs), "scored_pairs_proxy_positive": sum(1 for _, y in nzs if y),
                "enrichment": (sum(1 for _, y in nzs if y) / len(nzs) / proxy["base_rate"]) if nzs else None}
rng = random.Random(20261218)
boots = defaultdict(list)
for _ in range(300):
    samp = [rng.choice(pids) for _ in pids]
    a = {v: agg(samp, v)[0] for v in score_of}
    for name, (x, y) in {"B2-B1": ("B2", "B1"), "B3u-B1": ("B3u", "B1"), "B3-B3u": ("B3", "B3u"),
                         "B3-B2": ("B3", "B2"), "B4-B3": ("B4", "B3"), "B4u-B3u": ("B4u", "B3u")}.items():
        if a[x] is not None and a[y] is not None:
            boots[name].append(a[x] - a[y])
def ci(xs):
    xs = sorted(xs)
    return [xs[int(0.025 * len(xs))], xs[int(0.975 * len(xs))]] if xs else None
proxy["auc_differences"] = {k: {"mean": st.mean(v), "ci95": ci(v)} for k, v in boots.items()}
res["therapeutic_area_proxy"] = proxy

# ---- agreement with production grouping (descriptive only: NOT precision / recall of clinical validity) -------------
agree = {}
for v in ("B1", "B2", "B3u", "B3", "B4u", "B4"):
    pr_all, prf_acc = [], []
    ob, bp, br = [], [], []
    for p in P:
        pid = p["patient_id"]
        pred = [{x["a"], x["b"]} for x in p["pairs"] if x["outcomes"][v] in (ESTABLISHED, DOCUMENTED, CANDIDATE)]
        ref = [g for g in b0_groups.get(pid, []) if len(g) > 1]
        items = all_diseases[pid]
        if ref or pred:
            ob.append(omega_index(pred, ref, items))
            b = bcubed_overlap(pred, ref, items)
            bp.append(b[0]); br.append(b[1])
        pr_all.append((pred, ref))
    tp = fp = fn = 0
    from metrics import pairs_of
    for pred, ref in pr_all:
        a, b = pairs_of(pred), pairs_of(ref)
        tp += len(a & b); fp += len(a - b); fn += len(b - a)
    agree[v] = {"pairs_in_both": tp, "pairs_only_in_variant": fp, "pairs_only_in_production": fn,
                "omega_mean": st.mean([x for x in ob if x is not None]) if ob else None,
                "bcubed_precision_mean": st.mean([x for x in bp if x is not None]) if bp else None,
                "bcubed_recall_mean": st.mean([x for x in br if x is not None]) if br else None}
res["agreement_with_production_motifs"] = agree

# ---- runtime / memory -----------------------------------------------------------------------------------------------
secs = [p["assessment_seconds"] for p in P]
res["runtime"] = {"assessment_total_s": sum(secs), "assessment_max_patient_ms": max(secs) * 1000,
                  "assessment_peak_mb_max_patient": max(p["assessment_peak_bytes"] for p in P) / 1e6}
(out / "results.json").write_text(json.dumps(res, indent=1, sort_keys=True))
print(json.dumps({k: res[k] for k in ("pairs", "outcomes_by_variant", "groups_by_variant", "B3_candidate_pairs",
                                      "established_pairs", "membership_change")}, indent=1))

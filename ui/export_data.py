"""Export Stage 6 F / Stage 7 / Stage 7.1 outputs to JSON for the motif explorer (read only).
Writes ui/public/data/index.json and one file per patient (patient data: git-ignored)."""
import argparse
import json
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
ap_ = argparse.ArgumentParser()
ap_.add_argument("--pipeline-root", help="a `semgen2 run --root` directory; default: the hand-run layout under runs/")
a_ = ap_.parse_args()
R = ROOT / "runs"
if a_.pipeline_root:
    P = Path(a_.pipeline_root)
    S6, S5, S7, S71 = P / "stage6", P / "stage5_final", P / "stage7", P / "stage7_1"
else:
    S6, S5, S7, S71 = R / "stage6_corrected/run", R / "stage5_final/run", R / "stage7/run", R / "stage7_extended/run"
OUT = ROOT / "ui" / "public" / "data"
OUT.mkdir(parents=True, exist_ok=True)
F = "F_corrected_clinical"

occ = pl.read_parquet(S6 / "motif_occurrences.parquet").filter(pl.col("config") == F)
bind = pl.read_parquet(S6 / "motif_occurrence_bindings.parquet").filter(pl.col("config") == F)
edges = pl.read_parquet(S6 / "motif_edges.parquet")
mot = pl.read_parquet(S6 / "motifs.parquet")
cand = pl.read_parquet(S5 / "anchor_candidates.parquet")
s7 = S7
summ = pl.read_parquet(s7 / "motif_feature_summary.parquet")
var = pl.read_parquet(s7 / "motif_feature_variables.parquet")
asc = pl.read_parquet(s7 / "motif_feature_associations.parquet")
ev = {r["evidence_id"]: r for r in pl.read_parquet(s7 / "feature_relevance_evidence.parquet").iter_rows(named=True)}
x = S71
ap = pl.read_parquet(x / "anchor_profile_summary.parquet")
av = pl.read_parquet(x / "anchor_feature_variables.parquet")
aa = pl.read_parquet(x / "anchor_feature_associations.parquet")
cov = dict(pl.read_parquet(x / "patient_profile_summary.parquet").select("patient_id", "physiological_profile_coverage").iter_rows())

label = dict(cand.select("anchor_key", "label").iter_rows())
for roles, labs in mot.select("clinical_roles", "role_labels").iter_rows():
    for r, l in zip(roles, labs):
        label.setdefault(r, l)


def lab(role):
    return label.get(role) or role.rsplit("|", 1)[-1]


def kind(rt):
    return {"Condition": "condition", "MedicationRequest": "request", "MedicationAdministration": "admin",
            "Procedure": "procedure", "Encounter": "encounter"}.get(rt, "other")


def why(ids):
    out = []
    for e in ids:
        r = ev[e]
        out.append({"anchor": lab(r["anchor_key"]), "kind": "condition" if r["anchor_kind"] == "condition" else "medication",
                    "state": r["evidence_state"], "lift": round(r["smoothed_lift"], 2), "q": round(r["q_bh"], 4), "by": bool(r["supported_under_by"]),
                    "n11": r["n_joint"]})
    return out


def values(df):
    return [{"v": r["actual_feature_value"], "match": r["value_is_evidence_supported_state"], "ctx": r["context_match_type"],
             "t0": str(r["support_start"])[:16], "t1": str(r["support_end"])[:16], "obs": len(r["source_observation_ids"] or [])}
            for r in df.sort("support_start").iter_rows(named=True)]


def variables(v, a, key, kid):
    out = []
    for r in v.filter(pl.col(key) == kid).sort("observable_label", "abstraction_type").iter_rows(named=True):
        out.append({"obs": r["observable_label"], "type": r["abstraction_type"].replace("_", " "), "status": r["availability_status"],
                    "scope": r["evidence_scope"], "evidence": r["evidence_supported_states"], "why": why(r["evidence_reference_ids"]),
                    "values": values(a.filter((pl.col(key) == kid) & (pl.col("feature_variable_id") == r["feature_variable_id"])))})
    return out


edge_by_pat = {}
for r in edges.iter_rows(named=True):
    edge_by_pat.setdefault(r["pattern_id"], []).append([r["source_index"], r["predicate"], r["target_index"]])
sm = {r["occurrence_id"]: r for r in summ.iter_rows(named=True)}
index = []
for pid in sorted(occ["patient_id"].unique()):
    po = occ.filter(pl.col("patient_id") == pid)
    pb = bind.filter(pl.col("patient_id") == pid)
    motifs = []
    for o in po.filter(pl.col("category") == "multi_role").iter_rows(named=True):
        s = sm[o["occurrence_id"]]
        nodes = [{"i": b["node_index"], "kind": kind(b["resource_type"]), "label": "Encounter" if b["resource_type"] == "Encounter" else lab(b["role"]),
                  "anchor": b["role"] in o["anchor_roles"], "time": (b["event_time_utc"] or "")[:16]}
                 for b in pb.filter(pl.col("occurrence_id") == o["occurrence_id"]).sort("node_index").iter_rows(named=True)]
        motifs.append({"id": o["occurrence_id"], "pattern": o["pattern_id"], "episode": o["root_episode_id"], "nodes": nodes,
                       "edges": edge_by_pat.get(o["pattern_id"], []), "kg": s["structural_evidence_status"],
                       "ctxOnly": s["contextual_only_variables"], "vars": variables(var, asc, "occurrence_id", o["occurrence_id"])})
    motifs.sort(key=lambda m: (-sum(v["status"] == "observed_value" for v in m["vars"]), -len(m["vars"]), -len(m["nodes"]), m["id"]))
    anchors = [{"id": r["anchor_profile_id"], "label": r["anchor_label"], "category": r["stage6_categories"], "encounter": r["encounter_id"],
                "episode": r["root_episode_id"], "ctxOnly": r["contextual_only_variables"], "vars": variables(av, aa, "anchor_profile_id", r["anchor_profile_id"])}
               for r in ap.filter(pl.col("patient_id") == pid).sort("anchor_profile_id").iter_rows(named=True)]
    cats = dict(po.group_by("category").len().iter_rows())
    p = {"id": pid, "coverage": cov.get(pid, "neither"), "categories": cats, "motifs": motifs, "anchors": anchors}
    (OUT / f"{pid}.json").write_text(json.dumps(p, separators=(",", ":")))
    index.append({"id": pid, "coverage": p["coverage"], "motifs": len(motifs), "annotated": sum(any(v["status"] == "observed_value" for v in m["vars"]) for m in motifs),
                  "anchors": len(anchors)})
(OUT / "index.json").write_text(json.dumps({"patients": index, "totals": {"patterns": summ["pattern_id"].n_unique(), "motifs": summ.height,
                                                                         "anchorProfiles": ap.height}}, separators=(",", ":")))
print(f"wrote {len(index)} patients to {OUT}")

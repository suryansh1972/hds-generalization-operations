"""Deterministic evidence examples from Stage 5 outputs (not chosen by expected clinical association).

Positive examples: per (family, path length), the valid concept pair recorded together in the most patients (ties by
key). Rejected examples: the most co-recorded pair per rejection kind. Only artifacts of runs/stage5 and the frozen
inputs are read.
"""
from __future__ import annotations

import json
from pathlib import Path

import polars as pl


def build(run: Path, stage4: Path, edges_path: Path, nodes_path: Path, out: Path) -> dict:
    pairs = pl.read_parquet(run / "clinical_relevance_pairs.parquet")
    paths = pl.read_parquet(run / "evidence_paths.parquet")
    pa_all = pl.read_parquet(run / "clinical_concepts_ref.parquet") if (run / "clinical_concepts_ref.parquet").exists() else None
    cands = pl.read_parquet(run / "anchor_candidates.parquet")
    cc = pl.read_parquet(stage4 / "clinical_concepts.parquet", columns=["concept_instance_id", "patient_id", "resource_id", "resource_type", "clinical_role",
                                                                        "source_system", "source_code", "label", "encounter_id", "event_time_utc"])
    from semgen2.anchors.correction import annotate  # noqa: F401  (keys come from stage5 candidates)
    mem = cands.select("anchor_key", "members").explode("members").rename({"members": "source_anchor_key"}) if "members" in cands.columns else \
        cands.select("anchor_key", pl.col("source_anchor_keys").str.split(" || ")).explode("source_anchor_keys").rename({"source_anchor_keys": "source_anchor_key"})
    cc = cc.with_columns(pl.concat_str([pl.col("resource_type"), pl.lit("|"), pl.col("clinical_role"), pl.lit("|"), pl.col("source_system"), pl.lit("|"), pl.col("source_code")]).alias("source_anchor_key"))
    inst = cc.join(mem, on="source_anchor_key", how="inner")
    pats = inst.group_by("anchor_key").agg(pl.col("patient_id").unique().alias("pts"))
    pmap = dict(zip(pats["anchor_key"], pats["pts"]))
    label = dict(zip(cands["anchor_key"], cands["label"]))

    def co(a, v):
        return sorted(set(pmap.get(a, [])) & set(pmap.get(v, [])))
    pr = pairs.with_columns(pl.struct("source_ct", "target_ct").map_elements(lambda s: len(co(s["source_ct"], s["target_ct"])), return_dtype=pl.Int64).alias("co_patients"))
    pid2 = {r["path_id"]: r for r in paths.to_dicts()}

    def describe(r, kind):
        cp = co(r["source_ct"], r["target_ct"])
        ex = {"kind": kind, "source_ct": r["source_ct"], "source_label": label.get(r["source_ct"]), "target_ct": r["target_ct"],
              "target_label": label.get(r["target_ct"]), "source_role": r["source_role"], "target_role": r["target_role"],
              "source_mapping": r["source_mapping"], "target_mapping": r["target_mapping"], "source_endpoints": r["source_endpoints"],
              "target_endpoints": r["target_endpoints"], "status": r["status"], "reason": r["reason"], "r_kg": r["r_kg"],
              "r_by_family": json.loads(r["r_by_family_json"]) if r["r_by_family_json"] else None, "co_recording_patients": len(cp)}
        if cp:
            p = cp[0]
            rec = inst.filter((pl.col("patient_id") == p) & pl.col("anchor_key").is_in([r["source_ct"], r["target_ct"]])).sort("anchor_key", "event_time_utc", "resource_id")
            ex["example_patient"] = p
            ex["recorded_instances"] = rec.select("anchor_key", "resource_type", "clinical_role", "resource_id", "source_code", "label", "encounter_id",
                                                  pl.col("event_time_utc").cast(pl.Utf8)).unique(["anchor_key", "resource_id"], maintain_order=True).head(4).to_dicts()
        if r["path_ids"]:
            ex["paths"] = []
            for i in r["path_ids"].split(";")[:3]:
                p = pid2[i]
                ex["paths"].append({"path_id": i, "family": p["family"], "nodes": list(zip(p["nodes"], p["node_types"], p["node_names"])),
                                    "relations": p["relations"], "edge_directions": p["edge_directions"], "edge_ids": p["edge_ids"],
                                    "edge_reliability": p["edge_reliability"], "decay": p["decay"], "r_path": p["r_path"],
                                    "calculation": f"{p['rho']}^({p['length']}-1) x " + " x ".join(str(w) for w in p["edge_reliability"]) + f" = {p['r_path']}",
                                    "edge_evidence": json.loads(p["edge_evidence_json"])})
        return ex
    out_ex = {"positive": [], "rejected": []}
    fams = paths.select("path_id", "family", "length")
    v2 = pr.filter(pl.col("path_ids").is_not_null()).with_columns(pl.col("path_ids").str.split(";").alias("pid")).explode("pid").join(
        fams, left_on="pid", right_on="path_id").unique(["source_ct", "target_ct", "family", "length"])
    for (fam, ln), g in sorted(v2.group_by("family", "length"), key=lambda x: (x[0][0], x[0][1])):
        best = g.sort(["co_patients", "source_ct", "target_ct"], descending=[True, False, False]).row(0, named=True)
        ex = describe(best, f"{fam} (|pi|={ln})")
        ex["paths"] = [x for x in ex.get("paths", []) if x["family"] == fam] or ex.get("paths", [])
        out_ex["positive"].append(ex)
    for st, kind in (("ambiguous_mapping", "ambiguous mapping"), ("missing_mapping", "missing mapping"),
                     ("unverified_mapping", "unverified mapping candidate"), ("no_admissible_path", "pair without sufficient evidence")):
        g = pr.filter((pl.col("status") == st) & pl.col("path_ids").is_null())
        if g.height:
            out_ex["rejected"].append(describe(g.sort(["co_patients", "source_ct", "target_ct"], descending=[True, False, False]).row(0, named=True), kind))
    # raw-graph rejections among completed no-path pairs: hub-capped bridges and inadmissible relations between endpoints
    nodes = pl.read_parquet(nodes_path, columns=["id", "label", "properties"]).with_columns(pl.col("properties").str.json_path_match("$.name").alias("name"))
    nm = dict(zip(nodes["id"], nodes["name"]))
    nop = pr.filter((pl.col("status") == "no_admissible_path") & pl.col("source_endpoints").is_not_null() & pl.col("target_endpoints").is_not_null())
    nop = nop.sort(["co_patients", "source_ct", "target_ct"], descending=[True, False, False])
    ends = {}
    for r in nop.head(5000).iter_rows(named=True):
        for a in r["source_endpoints"].split(";"):
            for b in r["target_endpoints"].split(";"):
                ends.setdefault((a, b), r)
                ends.setdefault((b, a), r)
    e = pl.scan_parquet(edges_path).with_row_index("row").filter(pl.col("from").is_in(list({k[0] for k in ends})) & pl.col("to").is_in(list({k[1] for k in ends}))).collect()
    e = e.filter(pl.struct("from", "to").map_elements(lambda s: (s["from"], s["to"]) in ends, return_dtype=pl.Boolean))
    seen = set()
    for row in e.sort("row").iter_rows(named=True):
        p = json.loads(row["properties"] or "{}")
        asserted = sorted({a.get("relation") for a in p.get("relation_assertions") or []})
        if p.get("relation_conflict"):
            why = "relation_conflict (mutually exclusive assertions " + "/".join(asserted) + ")"
        elif row["label"] in ("DRG-PHE", "DRG-DIS") and asserted == ["ASSOCIATED_WITH"]:
            why = "nonspecific_association (DRG-PHE ASSOCIATED_WITH is not an admissible family)"
        elif row["label"] == "DRG-DIS" and "INDICATION" in asserted and p.get("highest_clinical_trial_phase") != 4.0 and not any(
                a.get("source") == "DRUG_CENTRAL" and a.get("relation") == "INDICATION" for a in p.get("relation_assertions") or []):
            why = f"investigational_indication (Open Targets phase {p.get('highest_clinical_trial_phase')}; stored, not counted for C_KG)"
        else:
            why = None
        if not why or why.split(" ")[0] in seen:
            continue
        seen.add(why.split(" ")[0])
        r = ends[(row["from"], row["to"])]
        ex = describe(r, "inadmissible relation in the graph between mapped endpoints")
        ex["rejected_edge"] = {"edge_id": f"okg:edges.parquet#{row['row']}", "from": (row["from"], nm.get(row["from"])), "to": (row["to"], nm.get(row["to"])),
                               "label": row["label"], "relation": row["relation"], "assertions": p.get("relation_assertions"), "why_rejected": why}
        out_ex["rejected"].append(ex)
        if len(seen) >= 3:
            break
    # hub-restricted bridged evidence
    cs = pl.read_parquet(run / "anchor_comparison_sets.parquet").filter((pl.col("evaluation_status") == "no_admissible_path") & ~pl.col("direct_counted")
                                                                       & pl.col("min_bridge_hub_counted").is_not_null())
    if cs.height:
        h = cs.join(pr.select("source_ct", "target_ct", "co_patients"), left_on=["anchor_key", "comparison_key"], right_on=["source_ct", "target_ct"], how="left")
        h2 = cs.join(pr.select("source_ct", "target_ct", "co_patients"), left_on=["anchor_key", "comparison_key"], right_on=["target_ct", "source_ct"], how="left")
        h = pl.concat([h.filter(pl.col("co_patients").is_not_null()), h2.filter(pl.col("co_patients").is_not_null())]).sort(["co_patients", "anchor_key", "comparison_key"], descending=[True, False, False])
        r0 = h.row(0, named=True)
        a, v = sorted([r0["anchor_key"], r0["comparison_key"]])
        rr = pr.filter((pl.col("source_ct") == a) & (pl.col("target_ct") == v)).row(0, named=True)
        ex = describe(rr, "nonspecific hub: only bridged paths through an intermediate class above hub_max_children")
        ex["min_intermediate_children"] = r0["min_bridge_hub_counted"]
        out_ex["rejected"].append(ex)
    out.write_text(json.dumps(out_ex, indent=2, default=str))
    return out_ex

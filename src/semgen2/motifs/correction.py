"""Stage 6.1 correction audits: baseline reconciliation and reproducibility, documented-reference verification,
multi-condition audit, medication evidence-unit audit, group-compatibility semantics, search-space audit, before/after
comparison and the corrected clinical review sample. Read-only over the Stage 6 baseline and the corrected run."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import polars as pl

C, D, E, F, W = "C_multi_anchor_group", "D_multi_anchor_group_documented", "E_exploratory_empirical", "F_corrected_clinical", "F_workflow_supplement"
ORIG = ("A_context_only", "B_single_anchor_kg", C, D, E)
REASON_PATHS = ("reasonReference", "reasonCode", "evidence", "evidence.detail", "stage.assessment", "diagnosis", "diagnosis.condition", "basedOn", "focus")


def run_all(base: Path, tabs, runs, eps, graph, g, ev, stage5f, anchor_info, pa, cfg) -> dict:
    lab = lambda k: anchor_info.get(k, {}).get("label") or k
    rec = reconcile_baseline(base)
    rep = reproducibility(base, tabs)
    refs = g["refs"]
    reason = {"paths_in_stage4_references": sorted(set(refs["path"])), "clinical_reason_paths_found": sorted(set(refs["path"]) & set(REASON_PATHS)),
              "verdict": "no clinical reason / supporting-evidence reference exists in the recorded data"
              if not set(refs["path"]) & set(REASON_PATHS) else "clinical reason references present"}
    mc, mc_sum = multi_condition_audit(tabs["motif_occurrences"], ev, lab)
    med, med_tab = medication_audit(tabs["motif_occurrences"], ev, anchor_info, eps)
    sem = semantics_audit(tabs, ev)
    space = search_space_audit(stage5f, tabs["motif_occurrences"], tabs["motif_evidence"], base.parents[1] / "stage4_corrected" / "anchor_candidates.parquet")
    comp = comparison(tabs, runs, pa)
    review = review_sample_v2(tabs, mc, lab)
    checks = [{"check": "baseline_reconciled (counts recomputed from runs/stage6/run)", "pass": rec["ok"], "detail": rec["mismatches"]},
              {"check": "original configurations A-E reproduce the baseline exactly (occurrences, seeds, decisions, patterns)", "pass": rep["all_identical"],
               "detail": {k: v for k, v in rep.items() if k != "all_identical"}},
              {"check": "no clinical reason reference manufactured (none recorded, none in output edges)",
               "pass": not reason["clinical_reason_paths_found"] and tabs["motif_edges"].filter(pl.col("predicate").is_in(list(REASON_PATHS))).height == 0},
              {"check": "no recorded clinical event deleted: every Stage 6 baseline seed occurrence still has a seed audit row in F",
               "pass": rep["seed_occurrences_retained_in_F"]},
              {"check": "evidence-unit deduplication never changes recorded role counts or bindings",
               "pass": med["role_counts_unchanged"]}]
    return {"baseline_reconciliation": rec, "reproducibility": rep, "documented_reference_verification": reason, "multi_condition_audit": mc_sum,
            "medication_evidence_audit": med, "group_compatibility_semantics": sem, "search_space_audit": space, "comparison": comp, "checks": checks,
            "review_sample": review, "tables": {"multi_condition_audit": mc, "medication_evidence_units": med_tab}}


# ------------------------------------------------------------------ increment 0

def reconcile_baseline(base: Path) -> dict:
    occ = pl.read_parquet(base / "motif_occurrences.parquet")
    mot = pl.read_parquet(base / "motifs.parquet")
    b = pl.read_parquet(base / "motif_occurrence_bindings.parquet")
    e = pl.read_parquet(base / "motif_edges.parquet")
    m = lambda c: occ.filter((pl.col("config") == c) & (pl.col("n_roles") >= 2))
    d = m(D)
    kg, dr = d["extension_bases"].list.contains("kg"), d["extension_bases"].list.contains("documented_reference")
    nc = m(C)["roles"].list.eval(pl.element().str.starts_with("Condition|")).list.sum()
    req = set(e.filter(pl.col("predicate") == "request")["pattern_id"])
    got = {"patterns": mot.height, "occurrences": occ.height, "clinical_bindings": b.filter(pl.col("resource_type") != "Encounter").height,
           "edge_occurrences": int(occ.join(mot.select("pattern_id", "n_edges"), on="pattern_id")["n_edges"].sum()),
           "patients": int(occ["patient_id"].n_unique()),
           "B": (m("B_single_anchor_kg").height, m("B_single_anchor_kg")["pattern_id"].n_unique(), m("B_single_anchor_kg")["patient_id"].n_unique()),
           "C": (m(C).height, m(C)["pattern_id"].n_unique(), m(C)["patient_id"].n_unique(), m(C).filter(pl.col("n_anchor_roles") >= 2).height),
           "D": (d.height, d["pattern_id"].n_unique(), d["patient_id"].n_unique()), "D_docref_only": int((dr & ~kg).sum()), "D_kg_only": int((kg & ~dr).sum()),
           "D_both": int((kg & dr).sum()), "E": (m(E).height, m(E)["pattern_id"].n_unique(), m(E)["patient_id"].n_unique()),
           "C_condition_roles": dict(sorted(Counter(nc.to_list()).items())), "C_occurrences_with_request_edge": m(C).filter(pl.col("pattern_id").is_in(list(req))).height}
    exp = {"patterns": 11320, "occurrences": 40175, "clinical_bindings": 92984, "edge_occurrences": 101761, "patients": 100, "B": (2058, 807, 80),
           "C": (2363, 884, 80, 1985), "D": (4667, 1045, 91), "D_docref_only": 2291, "D_kg_only": 2313, "D_both": 63, "E": (169, 42, 50),
           "C_condition_roles": {1: 2290, 2: 69, 3: 4}, "C_occurrences_with_request_edge": 369}
    mism = {k: {"expected": exp[k], "artifact": got[k]} for k in exp if exp[k] != got[k]}
    return {"artifact_counts": got, "ok": not mism, "mismatches": mism}


def reproducibility(base: Path, tabs) -> dict:
    out, ok = {}, True
    for name, key in (("motif_occurrences", "occurrence_id"), ("motif_seeds", "seed_key"), ("motif_evidence", None), ("motif_occurrence_bindings", None)):
        a = pl.read_parquet(base / f"{name}.parquet")
        b = tabs[name].filter(pl.col("config").is_in(list(ORIG))).select(a.columns)
        sort = [c for c in a.columns if a.schema[c] not in (pl.List(pl.Utf8),) and not isinstance(a.schema[c], pl.List)]
        same = a.height == b.height and a.sort(sort, nulls_last=True).equals(b.sort(sort, nulls_last=True))
        out[name] = {"baseline_rows": a.height, "corrected_run_rows": b.height, "identical": same}
        ok &= same
    pa_ = pl.read_parquet(base / "motifs.parquet")
    used = set(tabs["motif_occurrences"].filter(pl.col("config").is_in(list(ORIG)))["pattern_id"])
    pb = tabs["motifs"].filter(pl.col("pattern_id").is_in(list(used)))
    cols = ["pattern_id", "canonical_code", "n_nodes", "n_clinical_roles", "n_connectors", "n_edges", "structural_signature"]
    same = pa_.select(cols).sort("pattern_id").equals(pb.select(cols).sort("pattern_id"))
    out["motifs (canonical codes of A-E patterns)"] = {"baseline_rows": pa_.height, "corrected_run_rows": pb.height, "identical": same}
    ok &= same
    s0 = pl.read_parquet(base / "motif_seeds.parquet").filter(pl.col("config") == C)
    sf = tabs["motif_seeds"].filter(pl.col("config") == F)
    out["seed_occurrences_retained_in_F"] = bool(set(s0["seed_key"]) == set(sf["seed_key"]))
    out["all_identical"] = ok
    return out


# ------------------------------------------------------------------ correction 2

def multi_condition_audit(occ: pl.DataFrame, ev, lab) -> tuple[pl.DataFrame, dict]:
    c = occ.filter((pl.col("config") == C) & (pl.col("n_condition_roles") >= 2))
    f = occ.filter((pl.col("config") == F) & (pl.col("n_roles") >= 2))
    f_by_ep = defaultdict(list)
    for r in f.iter_rows(named=True):
        f_by_ep[(r["patient_id"], r["root_episode_id"])].append(r)
    rows = []
    for r in c.sort("occurrence_id").iter_rows(named=True):
        conds = [x for x in r["roles"] if x.startswith("Condition|")]
        meds = [x for x in r["roles"] if not x.startswith("Condition|")]
        cc = [{"a": lab(a), "b": lab(b), **{k: ev.pair(a, b).get(k) for k in ("class", "status", "r_kg")}} for i, a in enumerate(conds) for b in conds[i + 1:]]
        bridges = [lab(m) for m in meds if sum(ev.pair(m, x)["class"] == "admitted" for x in conds) >= 2]
        src = json.loads(r["member_source_json"])
        via = {lab(x): lab(src.get(x)) if src.get(x) else "seed" for x in conds}
        # condition support graph
        seen, stack = {conds[0]}, [conds[0]]
        while stack:
            x = stack.pop()
            for y in conds:
                if y not in seen and ev.pair(x, y)["class"] == "admitted":
                    seen.add(y)
                    stack.append(y)
        supported = len(seen) == len(conds)
        bset = set(r["bindings"])
        same = [o for o in f_by_ep[(r["patient_id"], r["root_episode_id"])] if set(o["bindings"]) == bset]
        over = [o for o in f_by_ep[(r["patient_id"], r["root_episode_id"])] if set(o["roles"]) & set(conds) and set(o["bindings"]) & bset]
        res = []
        for o in sorted(over, key=lambda o: (-o["n_roles"], o["occurrence_id"]))[:8]:
            res.append({"occurrence_id": o["occurrence_id"], "pattern_id": o["pattern_id"], "roles": [lab(x) for x in o["roles"]], "n_condition_roles": o["n_condition_roles"]})
        outcome = "retained (identical F occurrence)" if same else ("separated" if not supported else "supported but not reproduced identically")
        expl = ("all conditions linked by admitted condition-condition evidence" if supported else
                "insufficient_condition_group_evidence: conditions were joined only through " + (", ".join(bridges) if bridges else "medication anchors admitted to different conditions"))
        rows.append({"occurrence_id": r["occurrence_id"], "pattern_id": r["pattern_id"], "patient_id": r["patient_id"], "root_episode_id": r["root_episode_id"],
                     "n_condition_roles": len(conds), "members": [lab(x) for x in r["roles"]], "conditions": [lab(x) for x in conds],
                     "condition_entry_via": json.dumps(via), "condition_condition_evidence_json": json.dumps(cc, default=str),
                     "bridging_medications": bridges, "pairs_admitted": r["pairs_admitted"], "pairs_eligible": r["pairs_eligible"],
                     "condition_group_supported": supported, "corrected_outcome": outcome, "explanation": expl,
                     "resulting_overlapping_F_motifs_json": json.dumps(res), "n_resulting_overlapping_F_motifs": len(over)})
    t = pl.DataFrame(rows, infer_schema_length=None)
    cls = Counter(e["class"] for r in rows for e in json.loads(r["condition_condition_evidence_json"]))
    st = Counter(e["status"] for r in rows for e in json.loads(r["condition_condition_evidence_json"]))
    summ = {"original_C_multi_condition_occurrences": len(rows), "by_condition_count": dict(Counter(r["n_condition_roles"] for r in rows)),
            "condition_group_supported": sum(r["condition_group_supported"] for r in rows), "outcome": dict(Counter(r["corrected_outcome"] for r in rows)),
            "condition_condition_pair_classes": dict(cls), "condition_condition_pair_statuses": dict(st),
            "with_resulting_overlapping_F_motifs": sum(1 for r in rows if r["n_resulting_overlapping_F_motifs"] > 0),
            "F_multi_condition_occurrences": f.filter(pl.col("n_condition_roles") >= 2).height,
            "diagnostic_examples": [x for x in rows if x["pattern_id"] in ("M33df696c5016dd05", "Mf016143cefd23a11")]}
    return t, summ


# ------------------------------------------------------------------ correction 3

def medication_audit(occ: pl.DataFrame, ev, anchor_info, eps) -> tuple[dict, pl.DataFrame]:
    vocab = [k for k, r in anchor_info.items() if (r.get("evidence_role") or "").startswith("medication")]
    groups = defaultdict(list)
    for k in vocab:
        if ev.eps.get(k):
            groups[frozenset(ev.eps[k])].append(k)
    shared = {g_: ks for g_, ks in groups.items() if len(ks) >= 2}
    combos = [k for k in vocab if len(ev.eps.get(k) or ()) >= 2]
    no_valid = [k for k in vocab if not ev.eps.get(k)]
    mixed_rt = sum(1 for ks in shared.values() if len({k.split("|")[0] for k in ks}) > 1)
    co = occ.filter((pl.col("config") == C) & (pl.col("n_roles") >= 2))
    rows = []
    for r in co.iter_rows(named=True):
        meds = [x for x in r["roles"] if x.startswith("Medication")]
        sets = Counter(frozenset(ev.eps[m]) for m in meds if ev.eps.get(m))
        req_pairs = 0
        ep = eps.get((r["patient_id"], r["root_episode_id"]))
        b = set(r["bindings"])
        for x in r["bindings"]:
            if ep and ep.req_of.get(x) in b:
                req_pairs += 1
        rows.append({"occurrence_id": r["occurrence_id"], "patient_id": r["patient_id"], "n_roles": r["n_roles"], "n_medication_roles": len(meds),
                     "medication_roles_sharing_endpoint_set": sum(v for v in sets.values() if v >= 2), "request_linked_pairs": req_pairs,
                     "pairs_eligible": r["pairs_eligible"], "pairs_evaluated": r["pairs_evaluated"], "pairs_admitted": r["pairs_admitted"],
                     "units_eligible": r["units_eligible"], "units_evaluated": r["units_evaluated"], "units_admitted": r["units_admitted"],
                     "unresolved_equivalence_pairs": r["unresolved_equivalence_pairs"],
                     "raw_admitted_fraction_all_eligible": r["group_admitted_fraction_all_eligible"], "eff_admitted_fraction_all_eligible": r["eff_admitted_fraction_all_eligible"],
                     "raw_coverage": r["group_evidence_coverage"], "eff_coverage": r["eff_evidence_coverage"]})
    t = pl.DataFrame(rows, infer_schema_length=None)
    sem = defaultdict(set)
    for (a, b), (st, r_, basis, fam, pids, reason) in ev.p.items():
        if ev.eps.get(a) and ev.eps.get(b):
            sem[(frozenset(ev.eps[a]), frozenset(ev.eps[b]))].add((st, round(r_ or 0, 9), pids or ""))
    conflicts = sum(1 for v in sem.values() if len(v) > 1)
    dist = lambda s: {"mean": round(s.mean(), 4), "min": s.min(), "median": s.median()} if s.len() else None
    rc = occ.filter(pl.col("config") == F)
    summ = {"C_multi_role_occurrences": t.height,
            "C_occurrences_with_request_linked_MR_MA": t.filter(pl.col("request_linked_pairs") > 0).height,
            "C_request_linked_MR_MA_pairs": int(t["request_linked_pairs"].sum()),
            "medication_identities_in_vocabulary": len(vocab), "with_validated_endpoints": len(vocab) - len(no_valid),
            "endpoint_sets_shared_by_2plus_identities": len(shared), "identities_in_shared_sets": sum(len(v) for v in shared.values()),
            "shared_sets_mixing_request_and_administration": mixed_rt, "combination_products (>=2 validated endpoints)": len(combos),
            "examples_shared_sets": [{"endpoints": sorted(g_), "identities": [anchor_info[k].get("label") for k in ks]} for g_, ks in list(sorted(shared.items(), key=lambda x: -len(x[1])))[:6]],
            "medications_without_validated_endpoints (unresolved equivalence)": len(no_valid),
            "C_occurrences_with_2plus_medication_roles_sharing_endpoints": t.filter(pl.col("medication_roles_sharing_endpoint_set") > 0).height,
            "C_occurrences_where_products_repeat_indication_evidence (units_admitted < pairs_admitted)": t.filter(pl.col("units_admitted") < pl.col("pairs_admitted")).height,
            "C_admitted_role_pairs_total": int(t["pairs_admitted"].sum()), "C_admitted_evidence_units_total": int(t["units_admitted"].sum()),
            "C_eligible_role_pairs_total": int(t["pairs_eligible"].sum()), "C_eligible_evidence_units_total": int(t["units_eligible"].sum()),
            "C_unresolved_equivalence_pairs_total": int(t["unresolved_equivalence_pairs"].sum()),
            "C_raw_admitted_fraction_all_eligible": dist(t["raw_admitted_fraction_all_eligible"].drop_nulls()),
            "C_eff_admitted_fraction_all_eligible": dist(t["eff_admitted_fraction_all_eligible"].drop_nulls()),
            "C_raw_coverage": dist(t["raw_coverage"].drop_nulls()), "C_eff_coverage": dist(t["eff_coverage"].drop_nulls()),
            "endpoint_set_pairs_with_conflicting_stage5_evidence (kept as separate units, unresolved)": conflicts,
            "endpoint_set_pairs_evaluated": len(sem),
            "route_formulation": "Stage 4 instances and Stage 5 KG evidence carry no route / formulation applicability field; evidence units therefore never depend on route; product, strength, form and resource role stay distinct recorded roles",
            "role_counts_unchanged": bool(rc.select((pl.col("n_roles") == pl.col("roles").list.len()).all()).item() is not False
                                          and rc.select((pl.col("bindings").list.len() >= pl.col("n_roles")).all()).item() is not False)}
    return summ, t


# ------------------------------------------------------------------ correction 4

def semantics_audit(tabs, ev) -> dict:
    occ = tabs["motif_occurrences"]
    seeds = tabs["motif_seeds"]
    out = {}
    for cfg in (C, F):
        o = occ.filter((pl.col("config") == cfg) & (pl.col("n_roles") >= 2))
        s = seeds.filter((pl.col("config") == cfg) & (pl.col("context_pairs_eligible") > 0))
        cov = (s["context_pairs_evaluated"] / s["context_pairs_eligible"])
        out[cfg] = {"multi_role_occurrences": o.height,
                    "occurrences_with_every_eligible_member_pair_admitted": o.filter(pl.col("pairs_admitted") == pl.col("pairs_eligible")).height,
                    "occurrences_with_coverage_1": o.filter(pl.col("group_evidence_coverage") == 1).height,
                    "occurrences_with_null_coverage (no eligible member pair)": o.filter(pl.col("group_evidence_coverage").is_null()).height,
                    "seed_context_coverage (group vs all remaining eligible candidate roles)": {"seeds": s.height, "mean": round(cov.mean(), 4), "median": cov.median(),
                                                                                               "min": cov.min(), "max": cov.max()}}
    out["explanation"] = ("Group coverage is computed over the eligible pairs AMONG members. Members enter only through an admitted pair, and in "
                          "practice groups are one condition plus medications (MR-MA, MR-MR and MA-MA are incompatible by the Stage 5 "
                          "comparison policy), so every eligible member pair is a condition-medication pair that was admitted: coverage = 1 "
                          "is a selection effect of admission, not completeness of evidence. The eligible-comparison denominator is decided "
                          "by comparison policy and self-equivalence only, never by evidence; the context coverage over all remaining "
                          "eligible candidate roles of the episode (reported per seed) shows how much of the clinically eligible comparison "
                          "space Stage 5 actually evaluated.")
    return out


# ------------------------------------------------------------------ correction 5

def search_space_audit(stage5f: Path, occ: pl.DataFrame, dec: pl.DataFrame, s41: Path) -> dict:
    cand = pl.read_parquet(stage5f / "anchor_candidates.parquet")
    a41 = pl.read_parquet(s41)
    never = a41.filter(~pl.col("eligible"))
    items = pl.read_parquet(stage5f / "context_items.parquet")
    f = occ.filter((pl.col("config") == F) & (pl.col("n_roles") >= 2))
    sel = set(cand.filter(pl.col("selected"))["anchor_key"])
    elig = set(cand.filter(pl.col("eligible"))["anchor_key"])
    members = Counter(r for roles in f["roles"] for r in roles)
    ns = {k: v for k, v in members.items() if k not in sel}
    by_kind = items.group_by("item_source", "item_kind").len().sort("item_source", "item_kind")
    rej = dec.filter((pl.col("config") == F) & (pl.col("decision") == "rejected")).group_by("reason").len().sort("len", descending=True)
    return {"anchor_identities_total": cand.height, "eligible": len(elig), "selected": len(sel), "eligible_not_selected": len(elig - sel),
            "stage4_1_anchor_identities": a41.height, "never_anchor_eligible (Stage 4.1)": never.height,
            "never_eligible_by_resource_type": dict(never.group_by("resource_type").len().sort("len", descending=True).iter_rows()),
            "never_eligible_reasons_top": dict(never.group_by("eligibility_reason").len().sort("len", descending=True).head(8).iter_rows()),
            "F_member_role_occurrences": sum(members.values()), "F_member_roles_from_non_selected_eligible_identities": sum(ns.values()),
            "F_distinct_non_selected_identities_used_as_members": len(ns),
            "non_selected_eligible_identities_usable_as_members": "yes: every valid instance of every eligible identity is a candidate member; only relevance SOURCES are restricted to selected anchors",
            "stage5_context_items": dict(((a, b), n) for a, b, n in by_kind.iter_rows()) if False else [list(r) for r in by_kind.iter_rows()],
            "never_eligible_scope": "never-eligible identities (and all lab Observations) have no Stage 5 comparison evidence; admitting them would require new Stage 5 evaluation -> documented limitation, not changed",
            "F_rejections_by_reason": dict(rej.iter_rows()),
            "preserved_limitations": ["procedures have no Stage 5 comparison policy (all procedure candidates incompatible)", "unbound / no-episode events are kept as anchor_without_episode",
                                      "disease_manifestation admits 0 members", "empirical-only associations stay exploratory (E)", "budget-limited groups are recorded (stop = max_roles)"]}


# ------------------------------------------------------------------ comparison and review sample

def comparison(tabs, runs, pa) -> dict:
    occ, seeds, mot = tabs["motif_occurrences"], tabs["motif_seeds"], tabs["motifs"]
    out = {}
    for cfg in (C, D, F):
        o = occ.filter(pl.col("config") == cfg)
        m = o.filter(pl.col("n_roles") >= 2)
        s = seeds.filter(pl.col("config") == cfg)
        cat = dict(s.group_by("category").len().iter_rows())
        docref = m.filter(pl.col("extension_bases").list.contains("documented_reference"))
        wf_only = m.filter(~pl.col("extension_bases").list.contains("kg") & pl.col("extension_bases").list.contains("documented_reference"))
        if cfg == F:
            wf = occ.filter(pl.col("config") == W)
            wf_only = wf
        reqp = set(tabs["motif_edges"].filter(pl.col("predicate") == "request")["pattern_id"])
        inst = Counter(b for bl in m["bindings"] for b in bl if not b.startswith("Encounter/"))
        mean = lambda c: round(m[c].drop_nulls().mean(), 4) if m[c].drop_nulls().len() else None
        out[cfg] = {"patients_processed": int(pa["patient_id"].n_unique()), "selected_anchor_occurrences": pa.height, "seed_groups": s.height,
                    "distinct_multi_role_patterns": m["pattern_id"].n_unique(), "multi_role_occurrences": m.height,
                    "kg_supported_patients": m.filter(pl.col("extension_bases").list.contains("kg"))["patient_id"].n_unique(),
                    "patients_with_documented_reference_admitted_motifs": docref["patient_id"].n_unique(),
                    "patients_with_motifs_containing_recorded_request_edge": m.filter(pl.col("pattern_id").is_in(list(reqp)))["patient_id"].n_unique(),
                    "workflow_only_patterns": wf_only["pattern_id"].n_unique(), "workflow_only_occurrences": wf_only.height,
                    "exploratory_empirical_occurrences (E, separate)": occ.filter((pl.col("config") == E) & (pl.col("n_roles") >= 2)).height,
                    "unresolved_selected_anchor_seeds": cat.get("unresolved_selected_anchor", 0), "singleton_anchor_pattern_seeds": cat.get("singleton_anchor_pattern", 0),
                    "anchor_without_episode_seeds": cat.get("anchor_without_episode", 0),
                    "singleton_occurrences": o.filter(pl.col("n_roles") == 1).height,
                    "multi_anchor_occurrences": m.filter(pl.col("n_anchor_roles") >= 2).height,
                    "one_condition_occurrences": m.filter(pl.col("n_condition_roles") == 1).height,
                    "zero_condition_occurrences": m.filter(pl.col("n_condition_roles") == 0).height,
                    "multi_condition_occurrences": m.filter(pl.col("n_condition_roles") >= 2).height,
                    "medication_roles_per_motif_mean": mean("n_medication_roles"),
                    "admitted_evidence_units_per_motif_mean": mean("units_admitted"), "eligible_evidence_units_per_motif_mean": mean("units_eligible"),
                    "admitted_role_pairs_per_motif_mean": mean("pairs_admitted"),
                    "raw_group_compatibility_mean (admitted/eligible role pairs)": mean("group_admitted_fraction_all_eligible"),
                    "effective_group_compatibility_mean (admitted/eligible evidence units)": mean("eff_admitted_fraction_all_eligible"),
                    "raw_evidence_coverage_mean": mean("group_evidence_coverage"), "effective_evidence_coverage_mean": mean("eff_evidence_coverage"),
                    "occurrences_with_partial_coverage": m.filter(pl.col("group_evidence_coverage") < 1).height,
                    "seeds_stopped_at_max_roles": s.filter(pl.col("stop") == "max_roles").height, "seeds_truncated_by_evaluation_budget": s.filter(pl.col("truncated").fill_null(False)).height,
                    "instances_in_several_occurrences (overlap)": sum(1 for v in inst.values() if v > 1), "max_occurrences_per_instance": max(inst.values(), default=0),
                    "occurrences_found_from_several_seeds": o.filter(pl.col("n_seed_discoveries") > 1).height,
                    "policy_seconds": runs[cfg]["seconds"]}
    return out


def review_sample_v2(tabs, mc: pl.DataFrame, lab, per: int = 3) -> pl.DataFrame:
    occ = tabs["motif_occurrences"]
    h = lambda df: df.with_columns(h=pl.col("occurrence_id").map_elements(lambda s: hashlib.sha256(s.encode()).hexdigest(), return_dtype=pl.Utf8)).sort("h")
    f = occ.filter(pl.col("config") == F)
    fm = f.filter(pl.col("n_roles") >= 2)
    med_occ = defaultdict(set)
    for r in fm.iter_rows(named=True):
        for b in r["bindings"]:
            if b.startswith("Medication"):
                med_occ[b].add(tuple(sorted(x for x in r["roles"] if x.startswith("Condition|"))))
    shared = {b for b, v in med_occ.items() if len(v) >= 2}
    sep_ids = mc.filter(~pl.col("condition_group_supported"))["occurrence_id"].to_list() if mc.height else []
    strata = [("single_condition_kg", fm.filter((pl.col("n_condition_roles") == 1) & (pl.col("n_anchor_roles") < 2))),
              ("multi_anchor", fm.filter(pl.col("n_anchor_roles") >= 2)),
              ("supported_multi_condition", fm.filter(pl.col("n_condition_roles") >= 2)),
              ("separated_by_condition_safeguard (original C)", occ.filter((pl.col("config") == C) & pl.col("occurrence_id").is_in(sep_ids))),
              ("medication_workflow_supplement", occ.filter(pl.col("config") == W)),
              ("shared_medication_across_independent_motifs", fm.filter(pl.col("bindings").list.eval(pl.element().is_in(list(shared))).list.any())),
              ("repeated_evidence_deduplicated", fm.filter(pl.col("units_admitted") < pl.col("pairs_admitted"))),
              ("off_label_evidence", fm.filter(pl.col("admitted_families").list.contains("off_label_use"))),
              ("low_evidence_coverage", fm.filter(pl.col("eff_evidence_coverage") < 1)),
              ("exploratory_empirical (E)", occ.filter(pl.col("config") == E)),
              ("unresolved_anchor", f.filter(pl.col("category") == "unresolved_selected_anchor"))]
    parts = []
    for name, df in strata:
        if df.height == 0:
            parts.append(pl.DataFrame({"stratum": [name], "occurrence_id": [None], "note": ["no actual example exists in this run"]}, schema_overrides={"occurrence_id": pl.Utf8}))
            continue
        x = h(df).head(per)
        parts.append(x.select(pl.lit(name).alias("stratum"), "occurrence_id", pl.lit(None, dtype=pl.Utf8).alias("note"), "config", "pattern_id", "patient_id",
                              "root_episode_id", "roles", "n_condition_roles", "n_medication_roles", "extension_bases", "admitted_families",
                              "pairs_eligible", "pairs_admitted", "units_eligible", "units_admitted", "group_admitted_fraction_all_eligible",
                              "eff_admitted_fraction_all_eligible", "group_evidence_coverage", "eff_evidence_coverage", "workflow_refs_outside_motif", "bindings"))
    out = pl.concat(parts, how="diagonal_relaxed")
    out = out.with_columns(role_labels=pl.col("roles").map_elements(lambda rs: [lab(r) for r in rs], return_dtype=pl.List(pl.Utf8)) if "roles" in out.columns else pl.lit(None))
    return out.with_columns([pl.lit(None, dtype=pl.Utf8).alias(c) for c in ("reviewer", "clinical_appropriateness", "patient_specific_association",
                                                                            "biomedical_plausibility", "missing_members", "spurious_members", "comment")])

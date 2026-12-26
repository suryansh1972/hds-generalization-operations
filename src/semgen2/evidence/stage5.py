"""Stage 5: mapping safeguards, OptimusKG mapping admissibility, typed evidence relevance (Eq. 17), anchor comparison
sets and evidence connectivity (Eq. 14), anchor scores (Eq. 15), evidence-ranked selection and bindings.

Inputs are read-only: runs/stage1-3, runs/stage4 (clinical concepts), runs/stage4_corrected (CT dictionary, OptimusKG
mappings, baseline candidates). Outputs go to runs/stage5. The Stage 4 / 4.1 functions are reused unchanged.
"""
from __future__ import annotations

import json
import re
import resource
import time
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.anchors.correction import annotate, candidate_input
from semgen2.anchors.pipeline import _sha, bind, build_candidates, candidates_frame, patient_table, watched_inputs
from semgen2.anchors.scoring import COMPONENTS, Scored, rank_and_select, score_type
from semgen2.evidence.kg import ClinicalRelevance, build_path_index, eq17, load_edges

STAGE5_VERSION = "stage5-evidence-0.1.0"
COND_TYPES = ("disease_or_condition", "clinical_finding")
MED_TYPES = ("medication_request", "medication_administration")
EVALUATED = ("valid_computed", "no_admissible_path")


# ------------------------------------------------------------------ 3.1 hierarchical-term safeguard

def ht_review(dictionary: pl.DataFrame, conso: pl.DataFrame, atoms: pl.DataFrame | None) -> pl.DataFrame:
    """One row per HT-fallback identity: corroborating independent atoms in the same CUI and the decision."""
    ht = dictionary.filter(pl.col("canonical_source").str.contains("hierarchical term", literal=True))
    indep = conso.filter((pl.col("suppress") == "N") & (((pl.col("sab") == "ICD9CM") & (pl.col("tty") == "PT")) |
                         ((pl.col("sab") == "SNOMEDCT_US") & pl.col("tty").is_in(["FN", "PT"]))))
    rows = []
    for r in ht.iter_rows(named=True):
        hits = indep.filter(pl.col("cui") == r["umls_cui"]).select("sab", "code").unique().sort("sab", "code")
        ev = [f"{s}|{c}" for s, c in hits.iter_rows()]
        strings = None
        if atoms is not None:
            own = atoms.filter((pl.col("cui") == r["umls_cui"]) & (pl.col("sab") == "ICD10CM") & (pl.col("code") == r["source_code"]) & (pl.col("tty") == "HT"))["str"].to_list()
            oth = atoms.filter((pl.col("cui") == r["umls_cui"]) & pl.col("sab").is_in(["ICD9CM", "SNOMEDCT_US"]) & pl.col("tty").is_in(["PT", "FN"]) & (pl.col("suppress") == "N"))
            kids = atoms.filter((pl.col("sab") == "ICD10CM") & (pl.col("tty") == "PT") & pl.col("code").str.starts_with(r["source_code"]) & (pl.col("code") != r["source_code"]))
            strings = json.dumps({"ht_string": own[:1], "independent_atoms": [f"{a}|{b}|{c}" for a, b, c in oth.select("sab", "code", "str").unique().sort("sab", "code", "str").iter_rows()][:6],
                                  "current_children": sorted({f"{a} {b}" for a, b in kids.select("code", "str").iter_rows()})[:8]})
        rows.append({"issue": "hierarchical_term_fallback", "resource_type": r["resource_type"], "source_system": r["source_system"],
                     "source_code": r["source_code"], "source_label": r["source_label"], "umls_cui": r["umls_cui"],
                     "patients": r["patients"], "stage41_canonical_ct_id": r["canonical_ct_id"],
                     "decision": "exact_preserved_corroborated" if ev else "reverted_to_source_identity",
                     "independent_synonymy_atoms": ";".join(ev) or None,
                     "evidence": (f"UMLS 2026AB: the code's HT atom shares {r['umls_cui']} with independent preferred atoms {', '.join(ev)}"
                                  if ev else f"UMLS 2026AB: {r['umls_cui']} holds no ICD9CM PT or SNOMEDCT_US FN/PT atom; the HT names a "
                                  "classification header whose equivalence to an independent clinical concept is not established"),
                     "umls_strings_json": strings})
    return pl.DataFrame(rows, infer_schema_length=None)


def apply_ht(dictionary: pl.DataFrame, review: pl.DataFrame) -> pl.DataFrame:
    rev = review.filter(pl.col("decision") == "reverted_to_source_identity").select("source_system", "source_code").with_columns(pl.lit(True).alias("_rev"))
    d = dictionary.join(rev, on=["source_system", "source_code"], how="left")
    r = pl.col("_rev").fill_null(False)
    return d.with_columns(
        pl.when(r).then(None).otherwise(pl.col("canonical_ct_id")).alias("canonical_ct_id"),
        pl.when(r).then(None).otherwise(pl.col("canonical_label")).alias("canonical_label"),
        pl.when(r).then(None).otherwise(pl.col("canonical_relation")).alias("canonical_relation"),
        pl.when(r).then(pl.lit("unresolved_ht_uncorroborated")).otherwise(pl.col("canonical_status")).alias("canonical_status"),
        pl.when(r).then(pl.lit("ht_uncorroborated")).otherwise(pl.col("okg_mapping_status")).alias("okg_mapping_status"),
    ).drop("_rev")


# ------------------------------------------------------------------ 3.2 mapping admissibility

def admissibility(dictionary: pl.DataFrame, okg: pl.DataFrame, cfg: dict) -> tuple[pl.DataFrame, dict]:
    """Detailed per (source identity, candidate node) admissibility, and per identity {status, endpoints}."""
    pol = cfg["mapping_admissibility"]
    key = ["resource_type", "clinical_role", "source_system", "source_code"]
    d = dictionary.select(key + ["semantic_type", "canonical_status", "okg_mapping_status"])
    o = okg.join(d, on=key, how="inner", nulls_equal=True)
    o = o.with_columns(pl.col("evidence").str.extract(r"ingredient (\d+) ").alias("ingredient_rxcui"))
    rows, ident = [], {}
    for k, g in o.group_by(key, maintain_order=True):
        g = g.sort("okg_node_id")
        sem = g["semantic_type"][0]
        ht_bad = g["canonical_status"][0] == "unresolved_ht_uncorroborated"
        cls = []
        for r in g.iter_rows(named=True):
            rel, val, nt = r["mapping_relation"], r["validation_status"], r["okg_node_type"]
            if ht_bad and rel == "exact":
                c, why = "unsupported_mapping_relation", "canonical identity reverted (HT fallback not corroborated): CUI-based link is not exact"
            elif rel == "exact" and val == "validated" and nt in ("DIS", "PHE") and sem in COND_TYPES and pol["admit_exact_identity"]:
                c, why = "exact_identity", r["evidence"]
            elif rel == "has_ingredient" and val == "validated" and nt == "DRG" and sem in MED_TYPES and pol["admit_ingredient_level"]:
                c, why = "ingredient_level", r["evidence"]
            elif rel in ("broader", "narrower") and val == "validated":
                c, why = f"{rel}_deferred", f"{rel} mapping: no relation-specific policy admits it (admit_{rel}=false)"
            elif rel == "exact" and val == "validated":
                c, why = "unsupported_mapping_relation", f"exact link to {nt} incompatible with semantic type {sem}"
            elif rel == "related_unverified" or val == "unverified":
                c, why = "unverified_candidate", r["evidence"]
            else:
                c, why = "unresolved", r["evidence"]
            cls.append([r, c, why])
        ex = [x for x in cls if x[1] == "exact_identity"]
        for nt in {x[0]["okg_node_type"] for x in ex}:
            same = [x for x in ex if x[0]["okg_node_type"] == nt]
            if len(same) > 1:
                for x in same:
                    x[1], x[2] = "ambiguous", f"{len(same)} exact {nt} nodes for one identity; none selected"
        ing = [x for x in cls if x[1] == "ingredient_level"]
        amb_ing = False
        for i in {x[0]["ingredient_rxcui"] for x in ing}:
            same = [x for x in ing if x[0]["ingredient_rxcui"] == i]
            if len(same) > 1:
                amb_ing = True
                for x in same:
                    x[1], x[2] = "ambiguous", f"ingredient RxNorm {i} reaches {len(same)} distinct drug nodes; none selected"
        if amb_ing:
            for x in cls:
                if x[1] == "ingredient_level":
                    x[1], x[2] = "ambiguous", "another ingredient of the product is ambiguous: product not admitted"
        adm = [x for x in cls if x[1] in ("exact_identity", "ingredient_level")]
        for r, c, why in cls:
            rows.append({**{kk: r[kk] for kk in key}, "semantic_type": sem, "okg_node_id": r["okg_node_id"], "okg_node_type": r["okg_node_type"],
                         "okg_node_name": r["okg_node_name"], "mapping_relation": r["mapping_relation"], "validation_status": r["validation_status"],
                         "mapping_source": r["mapping_source"], "stage41_ambiguous_flag": r["ambiguous"], "ingredient_rxcui": r["ingredient_rxcui"],
                         "admissibility_class": c, "admissible": c in ("exact_identity", "ingredient_level"), "reason": why})
        if adm:
            st = "admissible"
        elif any(x[1] == "ambiguous" for x in cls):
            st = "ambiguous_mapping"
        elif any(x[1] in ("broader_deferred", "narrower_deferred", "unsupported_mapping_relation") for x in cls):
            st = "unsupported_mapping_relation"
        elif any(x[1] == "unverified_candidate" for x in cls):
            st = "unverified_mapping"
        else:
            st = "missing_mapping"
        ident[tuple(k)] = {"status": st, "endpoints": [(x[0]["okg_node_id"], x[0]["okg_node_type"], x[1]) for x in adm]}
    for r in d.iter_rows(named=True):
        k = tuple(r[x] for x in key)
        if k in ident:
            continue
        st = ("no_compatible_node_type" if r["okg_mapping_status"] == "no_compatible_node_type" else
              "unsupported_mapping_relation" if r["canonical_status"] == "unresolved_ht_uncorroborated" else "missing_mapping")
        ident[k] = {"status": st, "endpoints": []}
        rows.append({**{kk: r[kk] for kk in key}, "semantic_type": r["semantic_type"], "okg_node_id": None, "okg_node_type": None, "okg_node_name": None,
                     "mapping_relation": None, "validation_status": None, "mapping_source": None, "stage41_ambiguous_flag": None,
                     "ingredient_rxcui": None, "admissibility_class": st, "admissible": False, "reason": "no OptimusKG mapping record"})
    return pl.DataFrame(rows, infer_schema_length=None), ident


def _split_key(k: str) -> tuple:
    p = k.split("|", 3)
    return tuple(p) if len(p) == 4 else (p[0], p[1], None, None)


# ------------------------------------------------------------------ connectivity + scoring

def qualifies(direct: bool, hub: int | None, L: int, rho: float, tau: float, cap: int | None) -> bool:
    """With structural w(e)=1: a direct counted path gives R=1, a bridged one R=rho (if its hub passes the cap)."""
    if direct and 1.0 >= tau:
        return True
    return L >= 2 and hub is not None and (cap is None or hub <= cap) and rho >= tau


def connectivity(cs: pl.DataFrame, tau: float, L: int, rho: float, cap: int | None, min_cov: float, ci: bool = False) -> pl.DataFrame:
    dcol, hcol = ("direct_counted_ci", "min_bridge_hub_counted_ci") if ci else ("direct_counted", "min_bridge_hub_counted")
    q = pl.col(dcol) & pl.lit(1.0 >= tau)
    bridged = pl.lit(L >= 2 and rho >= tau) & pl.col(hcol).is_not_null()
    if cap is not None:
        bridged = bridged & (pl.col(hcol) <= cap)
    ev = pl.col("evaluation_status").is_in(list(EVALUATED))
    x = cs.with_columns(((q | bridged) & ev).alias("_q"))
    a = x.group_by("anchor_key").agg(
        pl.len().alias("comparison_total"), ev.sum().alias("comparison_evaluated"), pl.col("_q").sum().alias("comparison_qualifying"),
        (pl.col("evaluation_status") == "search_budget_exhausted").sum().alias("comparison_inconclusive"),
        (~ev & (pl.col("evaluation_status") != "search_budget_exhausted")).sum().alias("comparison_unmapped_or_unknown"),
        pl.col("anchor_mapping").first())
    return a.with_columns(
        (pl.col("comparison_evaluated") / pl.col("comparison_total")).alias("evidence_coverage"),
        (pl.col("comparison_qualifying") / pl.col("comparison_total")).alias("c_kg_eq14_lower_bound"),
        pl.when(pl.col("comparison_evaluated") > 0).then(pl.col("comparison_qualifying") / pl.col("comparison_evaluated")).alias("c_kg_evaluated_subset"),
    ).with_columns(
        pl.when(pl.col("anchor_mapping") != "admissible").then(pl.concat_str([pl.lit("anchor mapping "), pl.col("anchor_mapping")]))
          .when(pl.col("evidence_coverage") < min_cov).then(pl.lit(f"evidence coverage below {min_cov}"))
          .alias("c_kg_unavailable_reason")
    ).with_columns(pl.when(pl.col("c_kg_unavailable_reason").is_null()).then(pl.col("c_kg_eq14_lower_bound")).alias("c_kg")).sort("anchor_key")


def score_and_select(cands: pl.DataFrame, conn: pl.DataFrame, k_t: int | None, tie_break: list[str], no_policy_reason: dict) -> tuple[list[dict], dict]:
    elig = cands.filter(pl.col("eligible")).join(conn.select("anchor_key", "c_kg", "c_kg_unavailable_reason"), on="anchor_key", how="left")
    out, summ = [], {}
    have = set(conn["anchor_key"])
    for t in sorted(set(elig["anchor_type"])):
        rows = elig.filter(pl.col("anchor_type") == t).to_dicts()
        for r in rows:
            if r["anchor_key"] not in have:
                r["c_kg_unavailable_reason"] = no_policy_reason.get(r["semantic_type"], "no comparison policy")
        tiers = {"evidence_evaluated": [r for r in rows if r["c_kg"] is not None], "partial": [r for r in rows if r["c_kg"] is None]}
        summ[t] = {}
        for tier, rr in tiers.items():
            if not rr:
                continue
            unavailable = {"query_relevance": "no representative eligibility query workload"}
            if tier == "partial":
                unavailable["evidence_connectivity"] = "C_KG unavailable (see c_kg_unavailable_reason)"
            sc = [Scored(r["anchor_key"], {"informativeness": r["informativeness_bits"], "support": float(r["support"]),
                                           "query_relevance": None, "evidence_connectivity": r["c_kg"]}) for r in rr]
            s = score_type(sc, unavailable)
            for r, x in zip(rr, sc):
                r["score"] = x.score
                for c in COMPONENTS:
                    r[f"norm_{c}"], r[f"status_{c}"], r[f"weight_{c}"] = x.normalized[c], x.status[c], x.weights[c]
                r["evidence_tier"] = tier
            ranked = rank_and_select(rr, k_t if tier == "evidence_evaluated" else 0, tie_break)
            for r in ranked:
                r["k_t"] = k_t
                r["selection_status"] = ("selected" if r["selected"] else "not_selected_outside_quota") if tier == "evidence_evaluated" else "provisional_partial_evidence"
            sco = [r["score"] for r in rr if r["score"] is not None] or [0.0]
            mean = sum(sco) / len(sco)
            summ[t][tier] = {"n": len(rr), "score_distinct_values": len(set(sco)), "score_variance": sum((v - mean) ** 2 for v in sco) / len(sco),
                             "selected": sum(r["selected"] for r in ranked), "components": s["components"], "effective_weights": s["effective_weights"],
                             "largest_tie": max(sco.count(v) for v in set(sco))}
            out += ranked
    return out, summ


# ------------------------------------------------------------------ run

def run_stage5(stage1: Path, stage2: Path, stage3: Path, stage4: Path, stage41: Path, out_dir: Path, raw_cfg: dict, policy: dict,
               cfg: dict, registry: dict, paths: dict, shas: dict, ht_atoms: Path | None = None, log=print) -> dict:
    t0 = time.time()
    watched = watched_inputs(stage1, stage2, stage3) + sorted(p for d in (stage4, stage41) for p in d.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    timings = {}

    def tick(name):
        timings[name] = round(time.time() - t0, 1)
        log(f"[{timings[name]:>6}s] {name}")
    dictionary = pl.read_parquet(stage41 / "ct_dictionary.parquet")
    okg_map = pl.read_parquet(stage41 / "optimuskg_mappings.parquet")
    base = pl.read_parquet(stage41 / "anchor_candidates.parquet")
    conso = pl.read_parquet(paths["umls_index"] / "conso.parquet")
    atoms = pl.read_parquet(ht_atoms) if ht_atoms and ht_atoms.exists() else None
    # 3.1
    review = ht_review(dictionary, conso, atoms)
    dct = apply_ht(dictionary, review)
    concepts0 = pl.read_parquet(stage4 / "clinical_concepts.parquet")
    c = annotate(concepts0, dct, raw_cfg, policy)
    ci = candidate_input(c)
    pids = sorted(pl.read_csv(stage41 / "patient_summary.csv")["patient_id"].to_list())
    cands = candidates_frame(build_candidates(ci, pids, raw_cfg)[0])
    members = (ci.filter(pl.col("instance_valid")).group_by("anchor_key").agg(
        pl.col("source_anchor_key").unique().sort().alias("members"), pl.col("semantic_type").drop_nulls().mode().sort().first().alias("semantic_type")))
    cands = cands.join(members, on="anchor_key", how="left").with_columns(
        pl.col("members").list.len().alias("source_identities_merged"), pl.col("members").list.join(" || ").alias("source_anchor_keys"))
    tick("safeguards + recomputed candidates")
    # 3.2
    adm_rows, ident = admissibility(dct, okg_map, cfg)
    anchor_adm = {}
    for ak, mem in zip(cands["anchor_key"], cands["members"]):
        sts = [ident.get(_split_key(m), {"status": "missing_mapping", "endpoints": []}) for m in mem]
        eps = sorted({e for s in sts for e in s["endpoints"]})
        st = "admissible" if eps else next((s["status"] for s in sts if s["status"] == "ambiguous_mapping"), sts[0]["status"] if sts else "missing_mapping")
        anchor_adm[ak] = {"status": st, "endpoints": eps, "member_statuses": ";".join(sorted({s["status"] for s in sts}))}
    cands = cands.with_columns(pl.col("anchor_key").replace_strict({k: v["status"] for k, v in anchor_adm.items()}, default=None).alias("mapping_admissibility"),
                               pl.col("anchor_key").replace_strict({k: ";".join(n for n, _, _ in v["endpoints"]) for k, v in anchor_adm.items()}, default=None).alias("okg_endpoints"),
                               pl.col("anchor_key").replace_strict({k: ";".join(sorted({b for _, _, b in v["endpoints"]})) for k, v in anchor_adm.items()}, default=None).alias("endpoint_basis"))
    discrepancy = aggregate_discrepancy(base, ident)
    tick("mapping admissibility")
    # 4-6 graph
    nodes = pl.read_parquet(paths["optimus_nodes"], columns=["id", "label", "properties"]).with_columns(
        pl.col("properties").str.json_path_match("$.name").alias("name")).drop("properties")
    node_label = dict(zip(nodes["id"], nodes["label"]))
    node_name = dict(zip(nodes["id"], nodes["name"]))
    edges, edge_stats = load_edges(paths["optimus_edges"], node_label, log)
    tick("evidence edges loaded")
    elig = cands.filter(pl.col("eligible"))
    drugs = {n for k in elig["anchor_key"] for n, t, _ in anchor_adm[k]["endpoints"] if t == "DRG"}
    conds = {n for k in elig["anchor_key"] for n, t, _ in anchor_adm[k]["endpoints"] if t in ("DIS", "PHE")}
    index = build_path_index(edges, drugs, conds, node_label, cfg, registry, log)
    tick("typed path index")
    concept_info = {r["anchor_key"]: {"semantic_type": r["semantic_type"], "role": r["clinical_role"], "admissibility": anchor_adm[r["anchor_key"]]["status"],
                                      "endpoints": anchor_adm[r["anchor_key"]]["endpoints"]} for r in elig.iter_rows(named=True)}
    rel = ClinicalRelevance(concept_info, index, registry, cfg)
    # 10 comparison sets
    pol = cfg["comparison_policy"]["by_anchor_semantic_type"]
    vocab = elig.select("anchor_key", "anchor_type", "semantic_type")
    cs_rows = []
    for a, at, sem in vocab.iter_rows():
        for rule in pol.get(sem, []):
            vv = vocab.filter((pl.col("anchor_type") == rule["anchor_type"]) & (pl.col("anchor_key") != a))
            if rule.get("semantic_type"):
                vv = vv.filter(pl.col("semantic_type") == rule["semantic_type"])
            for v, _, vsem in vv.sort("anchor_key").iter_rows():
                p = rel.pair(a, v)
                cs_rows.append({"anchor_key": a, "anchor_type": at, "anchor_semantic_type": sem, "comparison_key": v,
                                "comparison_semantic_type": vsem, "comparison_rule": f"{rule['anchor_type']}" + (f"[{rule['semantic_type']}]" if rule.get("semantic_type") else ""),
                                "rule_reason": rule["reason"], "anchor_mapping": concept_info[a]["admissibility"],
                                "comparison_mapping": concept_info[v]["admissibility"], "evaluation_status": p["status"],
                                "search_complete": p["search_complete"], "r_kg": p["r_kg"], "direct_counted": p["direct_counted"],
                                "min_bridge_hub_counted": p["min_bridge_hub_counted"], "direct_counted_ci": p["direct_counted_ci"],
                                "min_bridge_hub_counted_ci": p["min_bridge_hub_counted_ci"]})
    cs = pl.DataFrame(cs_rows, infer_schema_length=None)
    ps_ = cfg["path_search"]
    tau, rho, L, cap = cfg["tau_E"]["value"], cfg["rho"]["value"], ps_["max_path_length"]["value"], ps_["hub_max_children"]["value"]
    min_cov = cfg["min_comparison_coverage"]["value"]
    cs = cs.with_columns((pl.col("r_kg").fill_null(-1.0) >= tau).alias("qualifies"))
    tick(f"comparison sets ({cs.height:,} anchor-comparison pairs, {len(rel.cache):,} distinct concept pairs)")
    conn = connectivity(cs, tau, L, rho, cap, min_cov)
    conn = conn.with_columns(pl.lit(tau).alias("tau_E"), pl.lit(rho).alias("rho"), pl.lit(L).alias("max_path_length"), pl.lit(cap).alias("hub_max_children"),
                             pl.lit(min_cov).alias("min_comparison_coverage"))
    no_pol = {"clinical_procedure": "no admissible OptimusKG relation family for procedures (no procedure node type)",
              "identified_organism": "no admissible OptimusKG relation family for organisms (no organism node type)"}
    k_t = cfg["type_quota"]["default_k_t"]
    tie = raw_cfg["tie_break"]["order"]
    scored, score_summary = score_and_select(cands, conn, k_t, tie, no_pol)
    tick("connectivity + scores")
    scored_df = pl.DataFrame(scored, infer_schema_length=None).drop("members")
    final = pl.concat([scored_df, cands.filter(~pl.col("eligible")).drop("members")], how="diagonal_relaxed")
    final = final.with_columns(pl.col("selected").fill_null(False), pl.col("selection_status").fill_null("excluded_below_min_support"),
                               pl.col("evidence_tier").fill_null("not_eligible"))
    final = final.join(conn.drop("anchor_mapping", "c_kg", "c_kg_unavailable_reason"), on="anchor_key", how="left")
    b4 = base.select("anchor_key", pl.col("rank_in_type").alias("stage41_rank_in_type"), pl.col("score").alias("stage41_score"),
                     pl.col("okg_mapping_status").alias("stage41_okg_mapping_status"))
    final = final.join(b4, on="anchor_key", how="left").sort(["anchor_type", "evidence_tier", "rank_in_type", "anchor_key"], nulls_last=True)
    final = final.with_columns(pl.when(pl.col("evidence_tier") == "evidence_evaluated").then(pl.lit("evidence-ranked anchor candidate"))
                               .when(pl.col("evidence_tier") == "partial").then(pl.lit("provisional: evidence connectivity unavailable")).alias("candidate_label"))
    # 13 bindings
    pa = bind(ci, final.with_columns(pl.col("selected")))
    pa = pa.join(final.select("anchor_key", "c_kg", "evidence_coverage", "evidence_tier", "mapping_admissibility", "okg_endpoints",
                              "status_evidence_connectivity", "status_query_relevance", "selection_status"), on="anchor_key", how="left")
    pa = pa.join(c.select("concept_instance_id", "source_anchor_key", "semantic_type", "assertion_status", pl.col("label").alias("recorded_label"),
                          pl.col("source_code").alias("recorded_source_code"), pl.col("source_system").alias("recorded_source_system")),
                 on="concept_instance_id", how="left")
    enc = pl.read_parquet(stage1 / "encounters.parquet").select("patient_id", "encounter_id")
    psum = patient_table(c.with_columns(pl.col("record_valid").alias("instance_valid")), pa, pids, enc, stage2, stage3)
    prov_keys = set(final.filter(pl.col("evidence_tier") == "partial")["anchor_key"])
    unsel_keys = set(final.filter(pl.col("selection_status") == "not_selected_outside_quota")["anchor_key"])
    extra = ci.filter(pl.col("instance_valid")).group_by("patient_id").agg(
        pl.col("anchor_key").filter(pl.col("anchor_key").is_in(list(prov_keys))).n_unique().alias("provisional_candidate_concepts"),
        pl.col("anchor_key").filter(pl.col("anchor_key").is_in(list(unsel_keys))).n_unique().alias("evidence_ranked_not_selected_concepts"))
    psum = psum.join(extra, on="patient_id", how="left").fill_null(0).with_columns(
        (pl.col("selected_anchor_concepts") == 0).alias("residual_no_evidence_ranked_anchor"))
    tick("bindings")
    # sensitivity
    sens = sensitivity(cs, cands, cfg, raw_cfg, no_pol)
    tick("sensitivity")
    # outputs
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs_df, paths_df = relevance_tables(rel, node_label, node_name, index)
    paths_df = attach_edge_evidence(paths_df, edges)
    adm_rows.write_parquet(out_dir / "mapping_admissibility.parquet")
    pl.concat([review.drop("umls_strings_json").with_columns(pl.lit(None, pl.Utf8).alias("anchor_key")), discrepancy], how="diagonal_relaxed").write_csv(out_dir / "mapping_safeguard_report.csv")
    review.write_parquet(out_dir / "ht_fallback_review.parquet")
    (out_dir / "relation_registry.json").write_text(json.dumps(registry, indent=2))
    pairs_df.write_parquet(out_dir / "clinical_relevance_pairs.parquet")
    paths_df.write_parquet(out_dir / "evidence_paths.parquet")
    cs.write_parquet(out_dir / "anchor_comparison_sets.parquet")
    conn.write_parquet(out_dir / "anchor_connectivity.parquet")
    final.write_parquet(out_dir / "anchor_candidates.parquet")
    pa.write_parquet(out_dir / "patient_anchors.parquet")
    final.filter(pl.col("eligible")).select(
        "anchor_type", "evidence_tier", "rank_in_type", "stage41_rank_in_type", "label", "semantic_type", "selection_status", "score",
        "support", pl.col("informativeness_bits").round(4), "c_kg", pl.col("evidence_coverage").round(4), "comparison_total",
        "comparison_evaluated", "comparison_qualifying", "c_kg_unavailable_reason", "mapping_admissibility", "endpoint_basis", "okg_endpoints",
        "status_evidence_connectivity", "status_query_relevance", "weight_evidence_connectivity", "source_identities_merged", "anchor_key"
    ).write_csv(out_dir / "anchor_inventory.csv")
    psum.write_csv(out_dir / "patient_summary.csv")
    rusage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    after = {str(p): _sha(p) for p in watched}
    report = {"run": {"stage": STAGE5_VERSION, "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "seconds": round(time.time() - t0, 1), "peak_rss_mb": round(rusage / (1024 * 1024 if rusage > 10**8 else 1024), 1),
                      "timings": timings, "patients": len(pids)},
              "edge_admission": edge_stats, "path_index": index.stats, "score_summary": score_summary, "sensitivity": sens,
              "results": results_summary(c, ci, cands, final, adm_rows, anchor_adm, cs, conn, pa, psum, base, review, discrepancy, pairs_df, paths_df, edges, nodes)}
    checks = run_checks(c, concepts0, final, cs, conn, pa, psum, pids, before, after, paths_df, pairs_df, cfg, rel, ci)
    report["checks"] = checks
    report["all_checks_pass"] = all(x["pass"] for x in checks)
    (out_dir / "evidence_config.json").write_text(json.dumps({
        "stage": STAGE5_VERSION, "evidence_config": cfg, "relation_registry_version": registry["version"], "anchor_config": raw_cfg,
        "config_sha256": shas, "graph_files": {k: {"path": str(paths[k]), "sha256": _sha(paths[k])} for k in ("optimus_edges", "optimus_nodes")},
        "umls_index": str(paths["umls_index"]), "ht_atoms_cache": str(ht_atoms) if ht_atoms else None,
        "reused": {"fhir_references": {"path": str(stage4 / "fhir_references.parquet"), "sha256": before[str(stage4 / "fhir_references.parquet")]}},
        "input_sha256": before}, indent=2, default=str))
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    rc = recalc(out_dir, cfg)
    report["independent_recalculation"] = rc
    report["checks"].append({"check": "independent_recalculation_from_artifacts", "pass": all(v["pass"] for v in rc.values()), "detail": {k: v["n"] for k, v in rc.items()}})
    report["all_checks_pass"] = all(x["pass"] for x in report["checks"])
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    log(f"done in {report['run']['seconds']}s; checks {sum(x['pass'] for x in report['checks'])}/{len(report['checks'])}")
    return report


def aggregate_discrepancy(base: pl.DataFrame, ident: dict) -> pl.DataFrame:
    rows = []
    for r in base.filter(pl.col("eligible") & pl.col("okg_mapping_status").str.contains("validated")).iter_rows(named=True):
        mem = (r["source_anchor_keys"] or "").split(" || ")
        sts = [ident.get(_split_key(m), {"status": "missing_mapping"})["status"] for m in mem]
        if "admissible" not in sts:
            rows.append({"issue": "aggregate_validated_without_admissible_detail", "anchor_key": r["anchor_key"], "source_label": r["label"],
                         "patients": r["support"], "decision": "not admitted for evidence retrieval",
                         "evidence": f"Stage 4.1 aggregate okg_mapping_status '{r['okg_mapping_status']}'; detailed member statuses {sorted(set(sts))}"})
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame({"issue": [], "anchor_key": []}, schema={"issue": pl.Utf8, "anchor_key": pl.Utf8})


def relevance_tables(rel: ClinicalRelevance, node_label: dict, node_name: dict, index) -> tuple[pl.DataFrame, pl.DataFrame]:
    pair_rows, path_rows, seen = [], [], {}
    for (a, v), r in sorted(rel.cache.items()):
        ids = []
        for p in r["paths"]:
            k = (p["family"], tuple(p["edge_ids"]))
            if k not in seen:
                seen[k] = f"P{len(seen) + 1:07d}"
                path_rows.append({"path_id": seen[k], "family": p["family"], "start_node": p["nodes"][0], "end_node": p["nodes"][-1],
                                  "nodes": p["nodes"], "node_types": [node_label.get(n) for n in p["nodes"]], "node_names": [node_name.get(n) for n in p["nodes"]],
                                  "relations": p["relations"], "edge_ids": p["edge_ids"], "edge_directions": p["directions"], "length": p["length"],
                                  "edge_reliability": p["weights"], "reliability_mode": "structural", "rho": rel.rho,
                                  "decay": rel.rho ** (p["length"] - 1), "r_path": p["r_path"], "intermediate_children": p["intermediate_children"]})
            ids.append(seen[k])
        pair_rows.append({k: r[k] for k in ("source_ct", "target_ct", "source_role", "target_role", "source_mapping", "target_mapping",
                                            "source_endpoints", "target_endpoints", "allowed_families", "n_paths_found", "r_kg", "min_counted_length",
                                            "path_orientation", "status", "search_complete", "reason", "registry_version", "config_version")}
                         | {"r_by_family_json": json.dumps(r["r_by_family"], sort_keys=True) if r["r_by_family"] else None,
                            "path_ids": ";".join(ids) or None})
    pairs = pl.DataFrame(pair_rows, infer_schema_length=None)
    paths = pl.DataFrame(path_rows, infer_schema_length=None) if path_rows else pl.DataFrame()
    return pairs, paths


def attach_edge_evidence(paths_df: pl.DataFrame, edges: pl.DataFrame) -> pl.DataFrame:
    if paths_df.is_empty():
        return paths_df
    need = set(e for l in paths_df["edge_ids"] for e in l)
    ev = edges.filter(pl.col("edge_id").is_in(list(need))).unique("edge_id", keep="first")
    rec = {r["edge_id"]: {k: r[k] for k in ("from", "to", "label", "relation", "sources", "assertions", "phase", "references", "evidence_type", "frequency", "onset")}
           for r in ev.to_dicts()}
    return paths_df.with_columns(pl.col("edge_ids").map_elements(lambda l: json.dumps([{"edge_id": e, **rec.get(e, {})} for e in l]), return_dtype=pl.Utf8).alias("edge_evidence_json"))


def sensitivity(cs, cands, cfg, raw_cfg, no_pol) -> dict:
    ps_ = cfg["path_search"]
    base_kw = dict(tau=cfg["tau_E"]["value"], L=ps_["max_path_length"]["value"], rho=cfg["rho"]["value"], cap=ps_["hub_max_children"]["value"],
                   min_cov=cfg["min_comparison_coverage"]["value"])
    tie = raw_cfg["tie_break"]["order"]

    def run(**kw):
        p = {**base_kw, **kw}
        ci = p.pop("ci", False)
        k = p.pop("k_t", cfg["type_quota"]["default_k_t"])
        conn = connectivity(cs, p["tau"], p["L"], p["rho"], p["cap"], p["min_cov"], ci)
        sc, sm = score_and_select(cands, conn, k, tie, no_pol)
        ev = [r for r in sc if r["evidence_tier"] == "evidence_evaluated"]
        return {"params": {**p, "contraindication_counted": ci, "k_t": k}, "evidence_evaluated": len(ev),
                "with_nonzero_c_kg": sum(1 for r in ev if r["c_kg"] > 0), "selected": sum(r["selected"] for r in sc),
                "distinct_scores_by_type": {t: s.get("evidence_evaluated", {}).get("score_distinct_values") for t, s in sm.items()}}
    out = {"baseline": run()}
    out["tau_E"] = [run(tau=x) for x in cfg["tau_E"]["sensitivity"]]
    out["rho"] = [run(rho=x) for x in cfg["rho"]["sensitivity"]]
    out["max_path_length"] = [run(L=x) for x in (1, 2)]
    out["hub_max_children"] = [run(cap=x) for x in ps_["hub_max_children"]["sensitivity"]]
    out["min_comparison_coverage"] = [run(min_cov=x) for x in cfg["min_comparison_coverage"]["sensitivity"]]
    out["contraindication_counted"] = [run(ci=True)]
    out["k_t"] = [run(k_t=x) for x in cfg["type_quota"]["sensitivity"]]
    return out


def results_summary(c, ci, cands, final, adm_rows, anchor_adm, cs, conn, pa, psum, base, review, discrepancy, pairs_df, paths_df, edges, nodes) -> dict:
    e = final.filter(pl.col("eligible"))
    ident_status = adm_rows.group_by("resource_type", "clinical_role", "source_system", "source_code").agg(
        pl.col("admissibility_class").unique().sort().str.join("|").alias("classes"), pl.col("admissible").any().alias("adm"))
    anc = e.group_by("anchor_type", "mapping_admissibility").len().sort("anchor_type", "mapping_admissibility")
    cls = adm_rows.filter(pl.col("okg_node_id").is_not_null()).group_by("admissibility_class").len().sort("admissibility_class")
    pairs_status = pairs_df.group_by("status").len().sort("status")
    paths_len = paths_df.group_by("family", "length").len().sort("family", "length") if paths_df.height else None
    inter = paths_df.filter(pl.col("length") == 2).with_columns(pl.col("node_types").list.get(1).alias("t")).group_by("family", "t").len().sort("family") if paths_df.height else None
    return {
        "A_mapping": {"eligible_anchor_identities": e.height, "anchor_admissibility": anc.to_dicts(),
                      "candidate_rows_by_class": cls.to_dicts(),
                      "source_identities_admissible": int(ident_status["adm"].sum()), "source_identities": ident_status.height,
                      "ht_review": review.group_by("decision").len().to_dicts(), "aggregate_discrepancies": discrepancy.height},
        "B_graph": {"nodes": nodes.height, "node_types": nodes.group_by("label").len().sort("label").to_dicts(),
                    "admitted_edge_family_rows": edges.group_by("label", "family").len().sort("label", "family").to_dicts()},
        "C_relevance": {"distinct_concept_pairs": pairs_df.height, "pairs_by_status": pairs_status.to_dicts(),
                        "r_kg_distribution": pairs_df.filter(pl.col("r_kg").is_not_null()).group_by("r_kg").len().sort("r_kg").to_dicts(),
                        "retained_paths_by_family_length": paths_len.to_dicts() if paths_len is not None else [],
                        "intermediate_node_types": inter.to_dicts() if inter is not None else [],
                        "comparison_pairs_by_status": cs.group_by("anchor_type", "evaluation_status").len().sort("anchor_type", "evaluation_status").to_dicts()},
        "D_anchors": {"eligible": e.height, "by_tier": e.group_by("anchor_type", "evidence_tier").len().sort("anchor_type", "evidence_tier").to_dicts(),
                      "selected_by_type": e.filter(pl.col("selected")).group_by("anchor_type").len().sort("anchor_type").to_dicts(),
                      "occurrences": pa.height, "patients_with_selected_anchor": int((psum["selected_anchor_concepts"] > 0).sum()),
                      "encounters_with_selected_anchor": int(psum["encounters_with_anchor"].sum()),
                      "residual_patients": psum.filter(pl.col("residual_no_evidence_ranked_anchor"))["patient_id"].to_list(),
                      "c_kg_distribution_by_type": e.filter(pl.col("c_kg").is_not_null()).group_by("anchor_type").agg(
                          pl.len().alias("n"), (pl.col("c_kg") > 0).sum().alias("nonzero"), pl.col("c_kg").max().alias("max"),
                          pl.col("c_kg").median().alias("median"), pl.col("evidence_coverage").median().alias("coverage_median")).sort("anchor_type").to_dicts(),
                      "unavailable_reasons": e.filter(pl.col("c_kg").is_null()).group_by("anchor_type", "c_kg_unavailable_reason").len().sort("anchor_type").to_dicts()},
    }


def run_checks(c, concepts0, final, cs, conn, pa, psum, pids, before, after, paths_df, pairs_df, cfg, rel, ci) -> list[dict]:
    out = []

    def add(n, ok, d=None):
        out.append({"check": n, "pass": bool(ok), "detail": d})
    add("all_patients_accounted", psum.height == len(pids) == 100)
    add("all_concept_instances_preserved", c.height == concepts0.height)
    add("frozen_stage1_to_4_1_unchanged", before == after, f"{len(before)} files")
    e = final.filter(pl.col("eligible"))
    add("unmapped_anchor_c_kg_unavailable_not_zero", e.filter(pl.col("mapping_admissibility") != "admissible")["c_kg"].is_null().all())
    add("comparison_keys_distinct_per_anchor", cs.group_by("anchor_key").agg(pl.col("comparison_key").n_unique() == pl.len()).to_series(1).all())
    add("comparison_never_self", (cs["anchor_key"] != cs["comparison_key"]).all())
    add("comparison_set_independent_of_paths", cs.group_by("anchor_type", "comparison_rule").agg(pl.col("comparison_key").n_unique()).height > 0 and
        cs.group_by("anchor_key", "comparison_rule").len().group_by("comparison_rule").agg(pl.col("len").n_unique()).to_series(1).max() <= 2,
        "within a rule every anchor sees the same vocabulary (sizes differ by at most the anchor itself)")
    recount = cs.group_by("anchor_key").agg(pl.col("qualifies").sum().alias("q"), pl.len().alias("n"))
    j = conn.join(recount, on="anchor_key")
    add("eq14_matches_recount", ((j["comparison_qualifying"] == j["q"]) & (j["comparison_total"] == j["n"])).all())
    add("c_kg_in_unit_interval", e["c_kg"].drop_nulls().is_between(0, 1).all())
    add("r_kg_in_unit_interval", pairs_df["r_kg"].drop_nulls().is_between(0, 1).all())
    add("non_computed_pairs_have_no_r", pairs_df.filter(pl.col("status") != "valid_computed")["r_kg"].is_null().all())
    add("unverified_or_ambiguous_never_retrieved", pairs_df.filter(pl.col("source_mapping").is_in(["unverified_mapping", "ambiguous_mapping", "missing_mapping", "unsupported_mapping_relation"]) |
        pl.col("target_mapping").is_in(["unverified_mapping", "ambiguous_mapping", "missing_mapping", "unsupported_mapping_relation"]))["n_paths_found"].sum() == 0)
    add("every_path_edge_is_a_graph_row", paths_df.is_empty() or paths_df["edge_ids"].explode().str.starts_with("okg:edges.parquet#").all())
    add("path_length_bound", paths_df.is_empty() or (paths_df["length"] <= cfg["path_search"]["max_path_length"]["value"]).all())
    add("paths_acyclic", paths_df.is_empty() or (paths_df["nodes"].list.n_unique() == paths_df["nodes"].list.len()).all())
    add("hub_cap_enforced", paths_df.is_empty() or (paths_df.filter(pl.col("length") == 2)["intermediate_children"] <= cfg["path_search"]["hub_max_children"]["value"]).all())
    add("eq17_recomputed", paths_df.is_empty() or ((paths_df["r_path"] - paths_df["decay"] * paths_df["edge_reliability"].list.eval(pl.element().log()).list.sum().exp()).abs() < 1e-12).all())
    ev = e.filter(pl.col("evidence_tier") == "evidence_evaluated")
    sc = ev.with_columns(sum(pl.col(f"norm_{k}").fill_null(0) * pl.col(f"weight_{k}").fill_null(0) for k in COMPONENTS).alias("_s"))
    add("eq15_recomputed", ((sc["_s"] - sc["score"]).abs() < 1e-9).all())
    add("weights_sum_to_one", e.with_columns(sum(pl.col(f"weight_{k}").fill_null(0) for k in COMPONENTS).alias("_w"))["_w"].__sub__(1).abs().max() < 1e-9)
    add("query_relevance_unavailable", e["status_query_relevance"].eq("unavailable").all())
    add("partial_never_selected", not e.filter(pl.col("evidence_tier") == "partial")["selected"].any())
    add("selection_within_quota", e.filter(pl.col("selected")).group_by("anchor_type").len()["len"].max() <= (cfg["type_quota"]["default_k_t"] or 10**9))
    add("selected_anchor_instances_recorded", pa.join(ci.select("concept_instance_id", "anchor_key", "instance_valid"), on=["concept_instance_id", "anchor_key"], how="left")["instance_valid"].fill_null(False).all())
    add("no_evidence_edge_in_patient_graph", "path_ids" not in pa.columns and "r_kg" not in pa.columns)
    add("roles_preserved", (pa["anchor_key"].str.split("|").list.get(1) == pa["clinical_role"]).all())
    add("residual_patients_retained", psum.height == len(pids))
    add("deterministic_pair_cache", all(rel.pair(a, v)["r_kg"] == rel.pair(a, v)["r_kg"] and rel.pair(a, v)["r_kg"] == rel.pair(v, a)["r_kg"]
                                        for a, v in list(rel.cache)[:2000]))
    return out


def recalc(out_dir: Path, cfg: dict, n: int = 300, seed: int = 11) -> dict:
    """Independent recalculation from the written artifacts only."""
    res = {}
    paths = pl.read_parquet(out_dir / "evidence_paths.parquet")
    s = paths.sample(min(n, paths.height), seed=seed) if paths.height else paths
    ok = all(abs(eq17([(r["length"], list(r["edge_reliability"]))], r["rho"]) - r["r_path"]) < 1e-12 for r in s.iter_rows(named=True))
    res["path_scores"] = {"n": s.height, "pass": ok}
    pairs = pl.read_parquet(out_dir / "clinical_relevance_pairs.parquet").filter(pl.col("path_ids").is_not_null() & (pl.col("status") == "valid_computed"))
    pmap = dict(zip(paths["path_id"], paths.select("family", "length", "edge_reliability", "rho", "intermediate_children").to_dicts()))
    fams = set(cfg["connectivity_families"]["value"])
    sp = pairs.sample(min(n, pairs.height), seed=seed)
    bad = 0
    for r in sp.iter_rows(named=True):
        ps = [pmap[i] for i in r["path_ids"].split(";") if pmap[i]["family"] in fams]
        if ps and abs(eq17([(p["length"], list(p["edge_reliability"])) for p in ps], ps[0]["rho"]) - r["r_kg"]) > 1e-12:
            bad += 1
    res["pair_max_over_retained_paths"] = {"n": sp.height, "pass": bad == 0}
    cs = pl.read_parquet(out_dir / "anchor_comparison_sets.parquet")
    conn = pl.read_parquet(out_dir / "anchor_connectivity.parquet")
    tau = cfg["tau_E"]["value"]
    sa = conn.sample(min(n, conn.height), seed=seed)
    bad = 0
    for r in sa.iter_rows(named=True):
        x = cs.filter(pl.col("anchor_key") == r["anchor_key"])
        q = int((x["r_kg"].fill_null(-1) >= tau).sum())
        if q != r["comparison_qualifying"] or abs(q / x.height - r["c_kg_eq14_lower_bound"]) > 1e-12:
            bad += 1
    res["connectivity"] = {"n": sa.height, "pass": bad == 0}
    cand = pl.read_parquet(out_dir / "anchor_candidates.parquet").filter(pl.col("evidence_tier") == "evidence_evaluated")
    from semgen2.anchors.scoring import percentile_ranks
    bad = 0
    for t in set(cand["anchor_type"]):
        x = cand.filter(pl.col("anchor_type") == t).sort("anchor_key")
        comps = {}
        for k, col in (("informativeness", "informativeness_bits"), ("support", "support"), ("evidence_connectivity", "c_kg")):
            comps[k] = percentile_ranks([float(v) for v in x[col]])
        use = [k for k, v in comps.items() if v is not None]
        for i, sc in enumerate(x["score"]):
            exp = sum(comps[k][i] for k in use) / len(use)
            bad += abs(exp - sc) > 1e-9
    res["anchor_scores"] = {"n": cand.height, "pass": bad == 0}
    return res

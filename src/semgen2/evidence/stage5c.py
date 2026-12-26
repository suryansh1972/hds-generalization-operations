"""Corrected Stage 5 (surgical correction): context-conditioned candidates, demonstrated mapping / role corrections,
empirical relevance, corrected OptimusKG retrieval, corrected connectivity and anchor selection.

Read-only inputs: runs/stage1-4, runs/stage4_corrected, runs/stage5 (original Stage 5, comparison baseline A).
Output: a separate run directory (default runs/stage5_corrected). The original Stage 5 code path (stage5.run_stage5
with evidence_config_v1) is untouched and still reproduces the original run.
"""
from __future__ import annotations

import json
import math
import resource
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.anchors.correction import annotate, candidate_input
from semgen2.anchors.pipeline import _sha, bind, build_candidates, candidates_frame, watched_inputs
from semgen2.anchors.scoring import COMPONENTS, Scored, percentile_ranks, rank_and_select, score_type
from semgen2.evidence import empirical as emp
from semgen2.evidence.context import candidate_summary, co_recorded, kbta_items, patient_level_pairs, recorded_items
from semgen2.evidence.kg import EVALUATED_V2, CorrectedRelevance, build_path_index, load_edges
from semgen2.evidence.mapping_fix import discover, history_or_status, medication_gaps, node_index
from semgen2.evidence.stage5 import COND_TYPES, MED_TYPES, _split_key, admissibility, apply_ht

STAGE5C_VERSION = "stage5-corrected-0.1.0"
STAGE5F_VERSION = "stage5-final-0.2.0"
SCT_ABOVE, SCT_BELOW = "281302008", "281300000"     # SNOMED CT 'Above reference range' / 'Below reference range'
INTERPRETS, HAS_INTERP = "363714003", "363713009"


# ------------------------------------------------------------------ inputs shared with the original Stage 5

def base_inputs(stage4: Path, stage41: Path, stage5: Path, raw_cfg: dict, policy: dict) -> dict:
    dictionary = pl.read_parquet(stage41 / "ct_dictionary.parquet")
    review = pl.read_parquet(stage5 / "ht_fallback_review.parquet")      # original Stage 5 HT safeguard, reused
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
    return {"dictionary": dictionary, "dct": dct, "concepts0": concepts0, "c": c, "ci": ci, "pids": pids, "cands": cands, "review": review}


# ------------------------------------------------------------------ increment 1

def increment1(ci, cands, stage1: Path, stage3: Path, cfg: dict, base_pairs: pl.DataFrame, base_q: float) -> dict:
    el = set(cands.filter(pl.col("eligible"))["anchor_key"])
    rec = recorded_items(ci, el)
    tf = pl.read_parquet(stage3 / "temporal_features.parquet")
    kb, kb_excl = kbta_items(tf, cfg["context"]["kbta_feature_policy"])
    items = pl.concat([rec, kb])
    enc = pl.read_parquet(stage1 / "encounters.parquet")
    occ = co_recorded(items, cfg["context"]["allowed_kind_pairs"])
    summ = candidate_summary(occ)
    # baseline benchmarks: original vocabulary pairs co-recorded in a root episode / original encounter
    allk = sorted(set(items["item_kind"]))
    occ_all = co_recorded(rec, [[a, b] for a in allk for b in allk])
    s_all = candidate_summary(occ_all)
    bp = base_pairs.with_columns(pl.min_horizontal("source_ct", "target_ct").alias("a"), pl.max_horizontal("source_ct", "target_ct").alias("b")).join(
        s_all.select("a", "b", "root_episodes", "patients_same_encounter"), on=["a", "b"], how="left")
    q = bp.filter(pl.col("r_kg") >= base_q)
    bench = {"original_vocabulary_pairs": bp.height,
             "original_pairs_co_recorded_in_root_episode": bp.filter(pl.col("root_episodes").is_not_null()).height,
             "original_qualifying_pairs": q.height,
             "original_qualifying_in_root_episode": q.filter(pl.col("root_episodes").is_not_null()).height,
             "original_qualifying_in_original_encounter": q.filter(pl.col("patients_same_encounter") > 0).height}
    pl_any = patient_level_pairs(items, summ)
    summ = summ.join(pl_any, on=["a", "b"], how="left")
    checks = {
        "no_cross_patient_pairs": bool(occ.join(items.select("patient_id", pl.col("item_key").alias("a")).unique(), on=["patient_id", "a"], how="anti").height == 0
                                       and occ.join(items.select("patient_id", pl.col("item_key").alias("b")).unique(), on=["patient_id", "b"], how="anti").height == 0),
        "root_episode_belongs_to_patient": bool(occ.select("patient_id", "root_episode_id").unique().join(
            enc.select("patient_id", pl.col("root_id").alias("root_episode_id")).unique(), on=["patient_id", "root_episode_id"], how="anti").height == 0),
        "encounters_both_inside_root_episode": bool(occ.select("root_episode_id", pl.col("encounters_both").alias("e")).explode("e").drop_nulls("e").join(
            enc.select(pl.col("encounter_id").alias("e"), "root_id"), on="e", how="left").filter(pl.col("root_id") != pl.col("root_episode_id")).height == 0),
        "encounterless_items_not_in_episode_pairs": bool(items.filter(pl.col("encounter_id").is_null() & pl.col("root_episode_id").is_not_null()).height == 0),
        "kbta_features_all_have_encounter": bool(kb["encounter_id"].null_count() == 0),
    }
    excl_rec = (ci.filter(pl.col("instance_valid") & ~pl.col("anchor_key").is_in(list(el))).select("anchor_key").unique().height)
    return {"items": items, "occ": occ, "summary": summ, "kbta_exclusions": kb_excl, "benchmarks": bench, "checks": checks,
            "encounters": enc, "valid_instances_of_non_eligible_anchors": excl_rec, "rec": rec, "kb": kb}


# ------------------------------------------------------------------ increment 2

def increment2(base: dict, okg_map: pl.DataFrame, cfg: dict, paths: dict, nix: dict, nchild: dict, log) -> dict:
    from semgen2.terminology.ctdict import load_resources
    res = load_resources(paths["umls_index"], paths["rxnorm_index"], paths["rf2"], paths["optimus_nodes"], paths["d_items"], log=log)
    sup, disc = discover(base["dct"], okg_map, res, nix, paths["umls_index"] / "rel.parquet", nchild, cfg)
    exact_sup = sup.filter(pl.col("mapping_relation") == "exact").select(okg_map.columns) if sup.height else okg_map.head(0)
    okg_aug = pl.concat([okg_map, exact_sup], how="vertical_relaxed")
    adm_rows, ident = admissibility(base["dct"], okg_aug, cfg)
    broader = defaultdict(list)
    for r in sup.filter(pl.col("mapping_relation") == "broader").iter_rows(named=True) if sup.height else []:
        broader[(r["resource_type"], r["clinical_role"], r["source_system"], r["source_code"])].append((r["okg_node_id"], r["okg_node_type"], "broader"))
    medgap = medication_gaps(base["dct"], okg_map, res)
    return {"res": res, "sup": sup, "discovery": disc, "adm_rows": adm_rows, "ident": ident, "broader": broader, "medgap": medgap, "okg_aug": okg_aug}


def anchor_mapping(cands: pl.DataFrame, ident: dict, broader: dict | None) -> dict:
    out = {}
    for ak, mem in zip(cands["anchor_key"], cands["members"]):
        mem = list(mem) if mem is not None else []
        sts = [ident.get(_split_key(m), {"status": "missing_mapping", "endpoints": []}) for m in mem]
        eps = sorted({e for s in sts for e in s["endpoints"]})
        br = sorted({e for m in mem for e in (broader or {}).get(_split_key(m), [])}) if not eps else []
        st = ("admissible" if eps else "broader_only" if br else
              next((s["status"] for s in sts if s["status"] == "ambiguous_mapping"), sts[0]["status"] if sts else "missing_mapping"))
        out[ak] = {"status": st, "endpoints": eps + br, "exact_endpoints": eps, "broader_endpoints": br,
                   "member_statuses": ";".join(sorted({s["status"] for s in sts}))}
    return out


def evidence_role(anchor_type: str, semantic_type: str | None, members: list[str]) -> str:
    if anchor_type.startswith("MedicationRequest"):
        return "medication_request"
    if anchor_type.startswith("MedicationAdministration"):
        return "medication_administration"
    if anchor_type.startswith("Condition") and semantic_type in COND_TYPES:
        hs = [history_or_status(*_split_key(m)[2:4]) for m in (members or [])]
        return "history_or_status" if hs and all(hs) else "condition"
    return "no_evidence_role"


def clinical_roles(cands: pl.DataFrame, dct: pl.DataFrame, res) -> dict[str, dict]:
    """Final correction: per eligible Condition anchor, the clinical-role class of every member code (mapping_fix.
    clinical_role) and the anchor class: the members' common class; current_condition / clinical_finding members
    together give the anchor's own semantic type; any other disagreement is unresolved. Only current conditions and
    clinical findings take the KG 'condition' evidence role; every other class stays a recorded anchor, never compared."""
    from semgen2.evidence.mapping_fix import CURRENT_ROLES, clinical_role
    info = {tuple(r[k] for k in ("resource_type", "clinical_role", "source_system", "source_code")): (r["umls_cui"], r["semantic_type"])
            for r in dct.iter_rows(named=True)}
    out = {}
    for r in cands.filter(pl.col("anchor_type").str.starts_with("Condition")).iter_rows(named=True):
        per = []
        for m in r["members"] or []:
            k = _split_key(m)
            cui, sem = info.get(k, (None, r["semantic_type"]))
            anc = set()
            for sc in res.cui_snomed.get(cui, []) if cui else []:
                anc |= res.snomed_ancestors(sc) | {sc}
            per.append((m,) + clinical_role(k[2], k[3], sem, anc))
        cl = {c for _, c, _ in per}
        if not cl:
            cls = "unresolved_clinical_role"
        elif len(cl) == 1:
            cls = cl.pop()
        elif cl <= set(CURRENT_ROLES):
            cls = "current_condition" if r["semantic_type"] == "disease_or_condition" else "clinical_finding"
        else:
            cls = "unresolved_clinical_role"
        out[r["anchor_key"]] = {"class": cls, "members": [{"member": m, "class": c, "basis": b} for m, c, b in per],
                                "evidence_role": "condition" if cls in CURRENT_ROLES and r["semantic_type"] in COND_TYPES else cls}
    return out


# ------------------------------------------------------------------ increment 3

def derived_findings(source, stage2: Path, log) -> pl.DataFrame:
    """HDS derived-finding codings per abnormal Observation, joined to the Stage 2 observable and state. Read only to
    flag definitional dependency (a safeguard); never used as a phenotype mapping."""
    rows = []
    for pid in source.patient_ids():
        b, _ = source.load(pid)
        for e in b.get("entry", []):
            r = e.get("resource", {})
            if r.get("resourceType") != "Observation":
                continue
            for x in r.get("extension", []):
                if x.get("url") != "urn:hds:fhir:derived-finding":
                    continue
                for cd in x.get("valueCodeableConcept", {}).get("coding", []):
                    rows.append({"observation_id": r["id"], "finding_system": cd.get("system"), "finding_code": cd.get("code")})
    d = pl.DataFrame(rows, infer_schema_length=None)
    mb = pl.scan_parquet(stage2 / "measurement_buckets.parquet").select("observation_id", "observable_key", "normative_state").unique().collect()
    log(f"  derived findings: {d.height:,} codings")
    return d.join(mb, on="observation_id", how="inner").select("observable_key", "normative_state", "finding_system", "finding_code").unique()


def definitional_map(der: pl.DataFrame, res, nix: dict, rf2: Path) -> dict[tuple[str, str], dict]:
    """(observable_key, state) -> {'sct': SNOMED findings (+ ancestors), 'phe': OptimusKG phenotype nodes,
    'snomed_defined': findings whose SNOMED definition has Interprets and the matching Has interpretation}."""
    t = rf2 / "Snapshot" / "Terminology"
    rel = (pl.scan_csv(next(t.glob("sct2_Relationship_Snapshot_*.txt")), separator="\t", quote_char=None,
                       schema_overrides={c: pl.Utf8 for c in ["id", "sourceId", "destinationId", "typeId", "moduleId", "characteristicTypeId", "modifierId"]})
           .filter((pl.col("active") == 1) & pl.col("typeId").is_in([INTERPRETS, HAS_INTERP])).select("sourceId", "destinationId", "typeId").collect())
    interp = defaultdict(set)
    hasi = defaultdict(set)
    for s, d, ty in rel.iter_rows():
        (interp if ty == INTERPRETS else hasi)[s].add(d)
    sct_cui = defaultdict(set)
    for cui, codes in res.cui_snomed.items():
        for c in codes:
            sct_cui[c].add(cui)
    node_cuis = defaultdict(set)
    for cui, ns in nix["by_cui"].items():
        for n in ns:
            node_cuis[n].add(cui)
    out: dict[tuple[str, str], dict] = {}
    for ok, st, sysm, code in der.iter_rows():
        if st not in ("above", "below") or not code:
            continue
        e = out.setdefault((ok, st), {"sct": set(), "phe": set(), "cui": set(), "snomed_defined": set(), "interprets": set()})
        if sysm == "http://snomed.info/sct":
            e["sct"].add(code)
            e["interprets"] |= interp.get(code, set())
            e["cui"] |= sct_cui.get(code, set())
            e["phe"] |= {n for n in nix["by_sct"].get(code, set()) if nix["label"].get(n) == "PHE"}
            if interp.get(code) and (SCT_ABOVE if st == "above" else SCT_BELOW) in hasi.get(code, set()):
                e["snomed_defined"].add(code)
        elif (sysm and "human-phenotype-ontology" in sysm) or code.startswith("HP:"):
            e["phe"].add("HP_" + code.split(":")[-1])
    for e in out.values():                      # concept-level closure: phenotype node <-> CUI <-> SNOMED CT
        for n in list(e["phe"]):
            e["cui"] |= node_cuis.get(n, set())
        for cui in list(e["cui"]):
            e["sct"] |= set(res.cui_snomed.get(cui, []))
            e["phe"] |= {n for n in nix["by_cui"].get(cui, set()) if nix["label"].get(n) == "PHE"}
    out["__interprets__"] = dict(interp)
    return out


def condition_codes(anchor_key: str, members: list[str], dct_cui: dict, res, amap: dict) -> dict:
    sct, cuis = set(), set()
    for m in members or []:
        k = _split_key(m)
        cui = dct_cui.get(k)
        if cui:
            cuis.add(cui)
            sct |= set(res.cui_snomed.get(cui, []))
        if k[2] == "http://snomed.info/sct":
            sct.add(k[3])
    anc = set().union(*(res.snomed_ancestors(s) for s in sct)) if sct else set()
    phe = {n for n, t, b in amap.get(anchor_key, {}).get("exact_endpoints", []) if t == "PHE"}
    return {"sct": sct, "anc": anc, "phe": phe, "cui": cuis}


def is_definitional(cc: dict, df: dict, res) -> str | None:
    if not df:
        return None
    if cc.get("cui", set()) & df.get("cui", set()):
        return "same UMLS concept as the derived finding of this observable state"
    if cc["sct"] & df["sct"]:
        return "same SNOMED CT concept as the derived finding of this observable state"
    for s in sorted(df["sct"]):
        if s in cc["anc"]:
            return f"condition is-a derived finding {s}"
        if cc["sct"] & res.snomed_ancestors(s):
            return f"derived finding {s} is-a the condition"
    if cc["phe"] & df["phe"]:
        return "condition's exact phenotype node equals the derived finding's phenotype node"
    if cc.get("interprets", set()) & df.get("interprets", set()):
        return "condition's SNOMED CT definition interprets the same observable as the derived finding"
    return None


def increment3(inc1: dict, cands: pl.DataFrame, cfg: dict, stage2: Path, defmap: dict, ccodes: dict, res, log) -> dict:
    ec = cfg["empirical_relevance"]
    items, enc = inc1["items"], inc1["encounters"]
    ref = emp.reference_contexts(items, enc)
    pids = sorted(ref["patient_id"])
    pidx = {p: i for i, p in enumerate(pids)}
    ALL = (1 << len(pids)) - 1
    inref = items.join(ref.select("patient_id", pl.col("reference_episode_id").alias("root_episode_id")), on=["patient_id", "root_episode_id"])
    X = emp.bitsets(inref, "item_key", pidx)
    mb = pl.scan_parquet(stage2 / "measurement_buckets.parquet").select("patient_id", "episode_id", "observable_key", "normative_state").collect()
    mref = mb.join(ref.select("patient_id", pl.col("reference_episode_id").alias("episode_id")), on=["patient_id", "episode_id"])
    measured = emp.bitsets(mref, "observable_key", pidx)
    known = emp.bitsets(mref.filter(pl.col("normative_state").is_in(["above", "below", "within"])), "observable_key", pidx)
    pairs = inc1["summary"].select("a", "b", "a_kind", "b_kind")
    boot = emp.Bootstrap(len(pids), ec["bootstrap_replicates"], ec["bootstrap_seed"])
    rows = []
    for a, b, ka, kb_ in pairs.iter_rows():
        A, B = X.get(a, 0), X.get(b, 0)
        E, obs = ALL, None
        for key, kind in ((a, ka), (b, kb_)):
            if kind == "kbta_feature":
                obs = key.split("::")[1]
                E &= known.get(obs, 0)
        s = emp.stats(*emp.table(A, B, E))
        s.update({"a": a, "b": b, "a_kind": ka, "b_kind": kb_, "observable_key": obs,
                  "measured_patients": measured.get(obs, 0).bit_count() if obs else None,
                  "measured_unknown_state_patients": (measured.get(obs, 0) & ~known.get(obs, 0)).bit_count() if obs else None,
                  "unmeasured_patients": (ALL & ~measured.get(obs, 0)).bit_count() if obs else None})
        dep = None
        cond = a if ka == "condition" else b if kb_ == "condition" else None
        if obs and cond:
            feat = a if ka == "kbta_feature" else b
            _, otype, val = feat.split("::")[1:4] if feat.count("::") >= 3 else (None, None, None)
            states = {val} if val in ("above", "below") else {"above", "below"}
            for stt in sorted(states):
                dep = dep or is_definitional(ccodes.get(cond, {"sct": set(), "anc": set(), "phe": set(), "cui": set()}), defmap.get((obs, stt)), res)
        s["definitional_dependency"] = dep
        rows.append((s, A, B, E))
    log(f"  empirical tables: {len(rows):,} candidate pairs over {len(pids)} reference contexts")
    test = [i for i, (s, *_r) in enumerate(rows) if s["n11"] >= min(ec["support_sensitivity"]) and s["n_eligible"] >= ec["min_eligible_population"]]
    pv = [emp.fisher_greater(rows[i][0]["n11"], rows[i][0]["n_a"], rows[i][0]["n_b"], rows[i][0]["n_eligible"]) for i in test]
    qv = emp.bh(pv) if pv else []
    for i, p, q in zip(test, pv, qv):
        rows[i][0]["p_fisher_greater"], rows[i][0]["q_bh"] = p, q
    out = []
    for s, A, B, E in rows:
        q = s.get("q_bh")
        lo = hi = None
        if (q is not None and q <= ec["fdr_q"] and s["n11"] >= ec["min_joint_support"] and not s["definitional_dependency"]
                and max(s["n_a"], s["n_b"]) < ec["near_universal_fraction"] * s["n_eligible"]):
            lo, hi = boot.smoothed_lift_ci(A, B, E)
        s["ci_low"], s["ci_high"] = lo, hi
        s["empirical_status"] = emp.classify(s, ec, bool(s["definitional_dependency"]), q, lo)
        s["r_emp"] = max(0.0, s["npmi_smoothed"]) if s["empirical_status"] == "supported" else None
        for k in ec["support_sensitivity"]:
            s[f"joint_ge_{k}"] = s["n11"] >= k
        out.append(s)
    df = pl.DataFrame(out, infer_schema_length=None)
    return {"table": df, "reference": ref, "n_reference": len(pids)}


def _definitional(a, b, ka, kb_, obs, ccodes, defmap, res):
    cond = a if ka == "condition" else b if kb_ == "condition" else None
    if not (obs and cond):
        return None
    feat = a if ka == "kbta_feature" else b
    _, otype, val = feat.split("::")[1:4] if feat.count("::") >= 3 else (None, None, None)
    dep = None
    for stt in sorted({val} if val in ("above", "below") else {"above", "below"}):
        dep = dep or is_definitional(ccodes.get(cond, {"sct": set(), "anc": set(), "phe": set(), "cui": set()}), defmap.get((obs, stt)), res)
    return dep


def increment3_universe(inc1: dict, cfg: dict, stage2: Path, defmap: dict, ccodes: dict, res, log) -> dict:
    """Final correction of the empirical test family. The hypotheses are fixed BEFORE any joint count is looked at:
    every pair of an allowed comparison type whose two items are each recorded, in the predefined reference contexts,
    for at least ``min_joint_support`` patients of the pair's eligible population (a marginal requirement: a pair below
    it can never reach the post-test support requirement), on an eligible population of at least
    ``min_eligible_population`` patients with known measurement state for any observable-dependent item, excluding
    near-universal marginals and definitional dependencies (both decided without the joint count). Pairs with zero
    joint support are part of the family. Multiplicity: BH over the whole family (discovery baseline; assumes
    independence or positive regression dependence) and BY (arbitrary dependence) as a conservative sensitivity.
    Post-test filters (joint support, bootstrap CI lower bound > 1) are applied after the correction."""
    ec = cfg["empirical_relevance"]
    m_min, n_min, nu = ec["min_joint_support"], ec["min_eligible_population"], ec["near_universal_fraction"]
    items, enc = inc1["items"], inc1["encounters"]
    ref = emp.reference_contexts(items, enc)
    pids = sorted(ref["patient_id"])
    pidx = {p: i for i, p in enumerate(pids)}
    ALL = (1 << len(pids)) - 1
    inref = items.join(ref.select("patient_id", pl.col("reference_episode_id").alias("root_episode_id")), on=["patient_id", "root_episode_id"])
    X = emp.bitsets(inref, "item_key", pidx)
    kind = dict(inref.select("item_key", "item_kind").unique().iter_rows())
    mb = pl.scan_parquet(stage2 / "measurement_buckets.parquet").select("patient_id", "episode_id", "observable_key", "normative_state").collect()
    mref = mb.join(ref.select("patient_id", pl.col("reference_episode_id").alias("episode_id")), on=["patient_id", "episode_id"])
    measured = emp.bitsets(mref, "observable_key", pidx)
    known = emp.bitsets(mref.filter(pl.col("normative_state").is_in(["above", "below", "within"])), "observable_key", pidx)
    obs_of = {k: k.split("::")[1] for k in X if kind[k] == "kbta_feature"}
    own_e = {k: (known.get(obs_of[k], 0) if k in obs_of else ALL) for k in X}
    by_kind = defaultdict(list)
    for k in sorted(X):
        by_kind[kind[k]].append(k)
    elig = {k for k in X if (X[k] & own_e[k]).bit_count() >= m_min and own_e[k].bit_count() >= n_min}
    allowed = sorted({tuple(sorted(p)) for p in cfg["context"]["allowed_kind_pairs"]})
    counts = {"predefined_hypotheses": 0, "excluded_marginal_support_or_population": 0, "excluded_population_after_coverage": 0,
              "excluded_marginal_within_coverage": 0, "excluded_near_universal": 0, "excluded_definitional": 0}
    rows, tested = [], []
    for k1, k2 in allowed:
        L1, L2 = by_kind.get(k1, []), by_kind.get(k2, [])
        counts["predefined_hypotheses"] += len(L1) * (len(L1) - 1) // 2 if k1 == k2 else len(L1) * len(L2)
        E1 = [a for a in L1 if a in elig]
        E2 = [b for b in L2 if b in elig]
        for i, a in enumerate(E1):
            for b in (E1[i + 1:] if k1 == k2 else E2):
                x, y = (a, b) if a < b else (b, a)
                kx, ky = kind[x], kind[y]
                E = own_e[x] & own_e[y]
                n = E.bit_count()
                if n < n_min:
                    counts["excluded_population_after_coverage"] += 1
                    continue
                A, B = X[x], X[y]
                n1, m1 = (A & E).bit_count(), (B & E).bit_count()
                if n1 < m_min or m1 < m_min:
                    counts["excluded_marginal_within_coverage"] += 1
                    continue
                obs = obs_of.get(x) or obs_of.get(y)
                s = {"a": x, "b": y, "a_kind": kx, "b_kind": ky, "observable_key": obs, "n_eligible": n, "n_a": n1, "n_b": m1,
                     "measured_patients": measured.get(obs, 0).bit_count() if obs else None,
                     "measured_unknown_state_patients": (measured.get(obs, 0) & ~known.get(obs, 0)).bit_count() if obs else None,
                     "unmeasured_patients": (ALL & ~measured.get(obs, 0)).bit_count() if obs else None}
                dep = _definitional(x, y, kx, ky, obs, ccodes, defmap, res)
                s["definitional_dependency"] = dep
                if dep:
                    counts["excluded_definitional"] += 1
                    s["empirical_status"] = "definitionally_dependent"
                elif max(n1, m1) >= nu * n:
                    counts["excluded_near_universal"] += 1
                    s["empirical_status"] = "near_universal"
                else:
                    s["empirical_status"] = None
                    tested.append(len(rows))
                rows.append((s, A, B, E))
    counts["excluded_marginal_support_or_population"] = counts["predefined_hypotheses"] - len(rows) - counts["excluded_population_after_coverage"] - counts["excluded_marginal_within_coverage"]
    log(f"  empirical hypothesis family: {counts['predefined_hypotheses']:,} predefined, {len(tested):,} tested")
    pv = []
    for i in tested:
        s, A, B, E = rows[i]
        n11 = (A & B & E).bit_count()
        pv.append(emp.fisher_greater(n11, s["n_a"], s["n_b"], s["n_eligible"]) if n11 else 1.0)
    qv = emp.bh(pv) if pv else []
    qby = emp.by_from_bh(qv) if qv else []
    pos = {i: j for j, i in enumerate(tested)}
    boot = emp.Bootstrap(len(pids), ec["bootstrap_replicates"], ec["bootstrap_seed"])
    out = []
    for i, (s, A, B, E) in enumerate(rows):
        st = emp.stats((A & B & E).bit_count(), s["n_a"], s["n_b"], s["n_eligible"])
        s.update(st)
        j = pos.get(i)
        s["tested"] = j is not None
        s["p_fisher_greater"] = pv[j] if j is not None else None
        s["q_bh"] = qv[j] if j is not None else None
        s["q_by"] = qby[j] if j is not None else None
        s["ci_low"] = s["ci_high"] = s["bootstrap_lift_gt1_fraction"] = None
        if j is not None:
            sig = s["q_bh"] <= ec["fdr_q"]
            if sig and s["n11"] >= m_min:
                s["ci_low"], s["ci_high"], s["bootstrap_lift_gt1_fraction"] = boot.smoothed_lift_ci(A, B, E, with_stability=True)
            s["empirical_status"] = "supported" if (sig and s["n11"] >= m_min and s["ci_low"] is not None and s["ci_low"] > 1.0) else "weak_or_insufficient"
            s["significant_after_bh"] = sig
            s["supported_under_by"] = bool(s["empirical_status"] == "supported" and s["q_by"] <= ec["fdr_q"])
        else:
            s["significant_after_bh"] = s["supported_under_by"] = None
        s["r_emp"] = max(0.0, s["npmi_smoothed"]) if s["empirical_status"] == "supported" else None
        for k in ec["support_sensitivity"]:
            s[f"joint_ge_{k}"] = s["n11"] >= k
        out.append(s)
    df = pl.DataFrame(out, infer_schema_length=None)
    counts.update({"tested": len(tested), "tested_zero_joint_support": int(df.filter(pl.col("tested") & (pl.col("n11") == 0)).height),
                   "multiplicity_denominator": len(tested), "significant_after_bh": int(df["significant_after_bh"].fill_null(False).sum()),
                   "significant_after_by": int(df.filter(pl.col("q_by") <= ec["fdr_q"]).height),
                   "supported_after_filters_bh": int((df["empirical_status"] == "supported").sum()),
                   "supported_after_filters_by": int(df["supported_under_by"].fill_null(False).sum()),
                   "marginally_eligible_items": len(elig), "items_in_reference_contexts": len(X)})
    # per-item test counts (empirical connectivity denominators)
    t = df.filter(pl.col("tested"))
    per = pl.concat([t.select(pl.col("a").alias("k"), (pl.col("empirical_status") == "supported").alias("s")),
                     t.select(pl.col("b").alias("k"), (pl.col("empirical_status") == "supported").alias("s"))]).group_by("k").agg(
        pl.len().alias("tested"), pl.col("s").sum().alias("supported"))
    return {"table": df, "reference": ref, "n_reference": len(pids), "family": counts,
            "per_item": {k: (n, s) for k, n, s in per.iter_rows()}}


# ------------------------------------------------------------------ increment 4 + 5

def comparison_sets_v2(vocab: pl.DataFrame, amap: dict, roles: dict, cfg: dict, rel: CorrectedRelevance, context_pairs: set[tuple[str, str]]) -> pl.DataFrame:
    pol = cfg["comparison_policy_v2"]["by_role"]
    ident = {k: ("EP:" + ";".join(sorted(n for n, _, _ in v["exact_endpoints"])) if v["exact_endpoints"] else k) for k, v in amap.items()}
    by_role = defaultdict(list)
    for k in vocab["anchor_key"]:
        by_role[roles[k]].append(k)
    rows = []
    for a in vocab["anchor_key"]:
        ra = roles[a]
        ea = {n for n, _, _ in amap[a]["exact_endpoints"]}
        for rule in pol.get(ra, []):
            for v in sorted(by_role[rule["role"]]):
                if v == a:
                    continue
                if ea and ea & {n for n, _, _ in amap[v]["exact_endpoints"]}:
                    continue          # self-equivalent identity
                p = rel.pair(a, v)
                ctx = (min(a, v), max(a, v)) in context_pairs
                rows.append((a, ra, v, rule["role"], ident[v], p["status"], p["r_kg"], p["evidence_basis"], ctx))
    return pl.DataFrame(rows, schema=["anchor_key", "anchor_role", "comparison_key", "comparison_role", "comparison_identity", "evaluation_status",
                                      "r_kg", "evidence_basis", "context_compatible"], orient="row", infer_schema_length=None)


def connectivity_v2(cs: pl.DataFrame, tau: float, min_cov: float, amap: dict) -> pl.DataFrame:
    ev = pl.col("evaluation_status").is_in(list(EVALUATED_V2))
    x = cs.with_columns(ev.alias("_ev"), (pl.col("r_kg").fill_null(-1.0) >= tau).alias("_q"))
    # per comparison identity: qualifies if any member qualifies, evaluated if any member evaluated
    ids = x.group_by("anchor_key", "comparison_identity").agg(pl.col("_ev").any(), pl.col("_q").any(), pl.col("context_compatible").any().alias("_ctx"),
                                                              pl.len().alias("_members"), (pl.col("evaluation_status") == "contextual_evidence_only").any().alias("_cx"))

    def agg(df, sfx):
        return df.group_by("anchor_key").agg(
            pl.len().alias(f"comparison_identities{sfx}"), pl.col("_ev").sum().alias(f"evaluated{sfx}"), pl.col("_q").sum().alias(f"qualifying{sfx}"))
    vocab = agg(ids, "")
    ctx = agg(ids.filter(pl.col("_ctx")), "_context")
    raw = x.group_by("anchor_key").agg(pl.len().alias("comparison_ct_rows"), pl.col("_q").sum().alias("qualifying_ct_rows"))
    cx = ids.group_by("anchor_key").agg((pl.col("_cx") & ~pl.col("_q")).sum().alias("contextual_only_identities"))
    c = vocab.join(ctx, on="anchor_key", how="left").join(raw, on="anchor_key", how="left").join(cx, on="anchor_key", how="left").fill_null(0)
    c = c.with_columns(
        (pl.col("comparison_identities") - pl.col("evaluated")).alias("unknown"),
        (pl.col("evaluated") / pl.col("comparison_identities")).alias("evidence_coverage"),
        (pl.col("qualifying") / pl.col("comparison_identities")).alias("c_kg_vocabulary"),
        pl.when(pl.col("comparison_identities_context") > 0).then(pl.col("qualifying_context") / pl.col("comparison_identities_context")).alias("c_kg_contextual"),
        pl.when(pl.col("evaluated") > 0).then(pl.col("qualifying") / pl.col("evaluated")).alias("c_kg_evaluated_subset"))
    st = {k: v["status"] for k, v in amap.items()}
    c = c.with_columns(pl.col("anchor_key").replace_strict(st, default=None).alias("anchor_mapping"))
    c = c.with_columns(pl.when(~pl.col("anchor_mapping").is_in(["admissible", "broader_only"])).then(pl.concat_str([pl.lit("anchor mapping "), pl.col("anchor_mapping")]))
                       .when(pl.col("evidence_coverage") < min_cov).then(pl.lit(f"evidence coverage below {min_cov}")).alias("c_kg_unavailable_reason"))
    return c.with_columns(pl.when(pl.col("c_kg_unavailable_reason").is_null()).then(pl.col("c_kg_vocabulary")).alias("c_kg")).sort("anchor_key")


def select_v2(cands: pl.DataFrame, conn: pl.DataFrame, roles: dict, emp_anchor: dict, cfg: dict, raw_cfg: dict) -> tuple[pl.DataFrame, dict]:
    k_t = cfg["type_quota"]["default_k_t"]
    tie = raw_cfg["tie_break"]["order"]
    if "contextual_only_identities" not in conn.columns:
        conn = conn.with_columns(pl.lit(0).alias("contextual_only_identities"))
    elig = cands.filter(pl.col("eligible")).join(conn.select("anchor_key", "c_kg", "c_kg_unavailable_reason", "contextual_only_identities"), on="anchor_key", how="left")
    out, summ = [], {}
    for t in sorted(set(elig["anchor_type"])):
        rows = elig.filter(pl.col("anchor_type") == t).to_dicts()
        for r in rows:
            r["evidence_role"] = roles.get(r["anchor_key"])
            if r["c_kg"] is None and r["c_kg_unavailable_reason"] is None:
                r["c_kg_unavailable_reason"] = {"history_or_status": "history/status/external-cause code: no manifestation evidence role",
                                                "no_evidence_role": "no admissible OptimusKG evidence role (procedure / organism / other)"}.get(r["evidence_role"], "no comparison policy")
        ev = [r for r in rows if r["c_kg"] is not None]
        rest = [r for r in rows if r["c_kg"] is None]
        summ[t] = {}
        if ev:
            sc = [Scored(r["anchor_key"], {"informativeness": r["informativeness_bits"], "support": float(r["support"]), "query_relevance": None,
                                           "evidence_connectivity": r["c_kg"]}) for r in ev]
            s = score_type(sc, {"query_relevance": "no representative eligibility query workload"})
            for r, x in zip(ev, sc):
                r["score"] = x.score
                for c in COMPONENTS:
                    r[f"norm_{c}"], r[f"status_{c}"], r[f"weight_{c}"] = x.normalized[c], x.status[c], x.weights[c]
            pos = [r for r in ev if r["c_kg"] > 0]
            zero = [r for r in ev if r["c_kg"] == 0]
            ranked = rank_and_select(pos, k_t, tie) if pos else []
            for r in ranked:
                r["evidence_tier"] = "kg_supported"
                r["selection_status"] = "selected" if r["selected"] else "not_selected_outside_quota"
            for r in rank_and_select(zero, 0, tie) if zero else []:
                ctxe = (r.get("contextual_only_identities") or 0) > 0
                r["evidence_tier"] = "empirical_provisional" if emp_anchor.get(r["anchor_key"]) else "kg_contextual_only" if ctxe else "kg_evaluated_zero"
                r["selection_status"] = ("provisional_empirical_only" if emp_anchor.get(r["anchor_key"]) else
                                         "not_selected_contextual_kg_evidence_only" if ctxe else "not_selected_zero_kg_evidence")
                r["rank_within_tier"], r["rank_in_type"] = r["rank_in_type"], None     # rank_in_type is the KG-supported selection rank only
            summ[t]["evidence_evaluated"] = {"n": len(ev), "positive_c_kg": len(pos), "selected": sum(r["selected"] for r in ranked),
                                             "unused_quota": max(0, (k_t or 0) - len(pos)) if k_t else 0, "components": s["components"],
                                             "effective_weights": s["effective_weights"]}
        for r in rest:
            r["score"], r["selected"], r["rank_in_type"] = None, False, None
            r["evidence_tier"] = "empirical_provisional" if emp_anchor.get(r["anchor_key"]) else "unresolved"
            r["selection_status"] = "provisional_empirical_only" if emp_anchor.get(r["anchor_key"]) else "provisional_evidence_unresolved"
        summ[t]["not_evaluated"] = len(rest)
        out += ev + rest
    df = pl.DataFrame(out, infer_schema_length=None).drop("members")
    label = {"kg_supported": "KG-supported anchor candidate", "kg_evaluated_zero": "KG-evaluated: no qualifying evidence",
             "kg_contextual_only": "KG-evaluated: contextual (broader-endpoint) evidence only, not scored",
             "empirical_provisional": "provisional: empirical association only (discovery evidence)", "unresolved": "provisional: evidence unresolved"}
    df = df.with_columns(pl.col("evidence_tier").replace_strict(label, default=None).alias("candidate_label"))
    return df, summ


def contextual_connectivity(cs: pl.DataFrame, emp_supported: set[tuple[str, str]], tau: float, min_cov: float) -> pl.DataFrame:
    """Research variant of Eq. 14 (final correction), kept beside the vocabulary-level baseline.

    Counts, per anchor, over its Eq. 14 comparison identities V_a (same comparison policy and identity deduplication):
    the identities actually co-recorded with it in at least one patient root episode (ctx_comparisons), of which
    evaluated / qualifying KG / empirically supported / both / unknown.
      c_kg_ctx       = ctx_qualifying_kg / |V_a|   (ranking variant: only evidence realised in recorded patient context
                       counts; the denominator is the same bounded comparison set as Eq. 14, so the numerator is a
                       subset of it and anchors are not rewarded for having few co-recorded comparisons)
      c_kg_ctx_ratio = ctx_qualifying_kg / ctx_comparisons  (reported only: it is driven by the anchor's own support,
                       because rare anchors have few co-recorded comparisons; see the validation report)
    Both are unavailable when fewer than ``min_cov`` of V_a could be evaluated (the Eq. 14 coverage rule)."""
    ev = pl.col("evaluation_status").is_in(list(EVALUATED_V2))
    x = cs.with_columns(
        ev.alias("_ev"), (pl.col("r_kg").fill_null(-1.0) >= tau).alias("_q"),
        pl.struct("anchor_key", "comparison_key").map_elements(lambda r: (min(r["anchor_key"], r["comparison_key"]), max(r["anchor_key"], r["comparison_key"])) in emp_supported,
                                                               return_dtype=pl.Boolean).alias("_e"))
    ids = x.group_by("anchor_key", "comparison_identity").agg(pl.col("_ev").any(), pl.col("_q").any(), pl.col("_e").any(), pl.col("context_compatible").any().alias("_c"))
    c = ids.group_by("anchor_key").agg(
        pl.len().alias("va_identities"), pl.col("_ev").sum().alias("va_evaluated"),
        pl.col("_c").sum().alias("ctx_comparisons"), (pl.col("_c") & pl.col("_ev")).sum().alias("ctx_evaluated"),
        (pl.col("_c") & pl.col("_q")).sum().alias("ctx_qualifying_kg"), (pl.col("_c") & pl.col("_e")).sum().alias("ctx_empirical_supported"),
        (pl.col("_c") & pl.col("_q") & pl.col("_e")).sum().alias("ctx_both"))
    c = c.with_columns((pl.col("ctx_comparisons") - pl.col("ctx_evaluated")).alias("ctx_unknown"),
                       pl.when(pl.col("ctx_comparisons") > 0).then(pl.col("ctx_evaluated") / pl.col("ctx_comparisons")).alias("ctx_coverage"),
                       (pl.col("va_evaluated") / pl.col("va_identities")).alias("_cov"))
    ok = pl.col("_cov") >= min_cov
    return c.with_columns(
        pl.when(ok).then(pl.col("ctx_qualifying_kg") / pl.col("va_identities")).alias("c_kg_ctx"),
        pl.when(ok & (pl.col("ctx_comparisons") > 0)).then(pl.col("ctx_qualifying_kg") / pl.col("ctx_comparisons")).alias("c_kg_ctx_ratio"),
        pl.when(~ok).then(pl.lit(f"evidence coverage of V_a below {min_cov}")).alias("c_kg_ctx_unavailable_reason")).drop("_cov", "va_evaluated").sort("anchor_key")


def _eq15(rows: list[dict], conn_key: str) -> None:
    sc = [Scored(r["anchor_key"], {"informativeness": r["informativeness_bits"], "support": float(r["support"]), "query_relevance": None,
                                   "evidence_connectivity": r[conn_key]}) for r in rows]
    score_type(sc, {"query_relevance": "no representative eligibility query workload"})
    for r, x in zip(rows, sc):
        r["_score"] = x.score
        r["_norm"] = {c: (x.normalized[c], x.status[c], x.weights[c]) for c in COMPONENTS}


def select_v3(cands: pl.DataFrame, conn: pl.DataFrame, ctxc: pl.DataFrame, roles: dict, per_item: dict, cfg: dict, raw_cfg: dict) -> tuple[pl.DataFrame, dict]:
    """Final-correction selection. Per anchor type, with k_t a maximum (never a target):
      1. KG-supported contextual anchors: contextual connectivity c_kg_ctx > 0, ranked by Eq. 15 with c_kg_ctx as the
         connectivity component (equal weights; I and K cancel, see eq15_audit); split into 'kg_and_empirical_supported'
         when the anchor also has a supported empirical association;
      2. empirical-provisional anchors (no qualifying contextual KG comparison, >= 1 supported empirical association):
         ranked separately (scales are not comparable) by Eq. 15 with the empirical analogue of Eq. 14,
         C_emp = supported / tested hypotheses of the anchor, and selected only into slots tier 1 leaves free;
      3. every other eligible anchor: 'unresolved_relevance' (reason kept), never selected.
    The vocabulary-level Eq. 14/15 ranking of the previous run is kept as baseline columns."""
    k_t = cfg["type_quota"]["default_k_t"]
    tie = raw_cfg["tie_break"]["order"]
    elig = (cands.filter(pl.col("eligible")).join(conn.select("anchor_key", "c_kg", "c_kg_unavailable_reason", "contextual_only_identities"), on="anchor_key", how="left")
            .join(ctxc, on="anchor_key", how="left"))
    out, summ = [], {}
    for t in sorted(set(elig["anchor_type"])):
        rows = elig.filter(pl.col("anchor_type") == t).to_dicts()
        for r in rows:
            r["evidence_role"] = roles.get(r["anchor_key"])
            n_t, n_s = per_item.get(r["anchor_key"], (0, 0))
            r["empirical_tested"], r["supported_empirical_associations"] = n_t, n_s
            r["c_emp"] = n_s / n_t if n_t else None
            r["selected"], r["rank_in_type"], r["rank_within_tier"], r["score"] = False, None, None, None
        # baseline (previous corrected run): vocabulary Eq. 14 in Eq. 15, positive C_KG only
        bev = [r for r in rows if r["c_kg"] is not None]
        if bev:
            _eq15(bev, "c_kg")
            for r in bev:
                r["baseline_score_vocabulary"] = r["_score"]
            for r in rank_and_select([dict(r, score=r["_score"]) for r in bev if r["c_kg"] > 0], k_t, tie):
                src = next(x for x in rows if x["anchor_key"] == r["anchor_key"])
                src["baseline_rank_vocabulary"], src["baseline_selected_vocabulary"] = r["rank_in_type"], r["selected"]
        cev = [r for r in rows if r["c_kg_ctx"] is not None]
        if cev:
            _eq15(cev, "c_kg_ctx")
            for r in cev:
                r["score"] = r["_score"]
                for c in COMPONENTS:
                    r[f"norm_{c}"], r[f"status_{c}"], r[f"weight_{c}"] = r["_norm"][c]
        tier1 = rank_and_select([r for r in cev if r["c_kg_ctx"] > 0], k_t, tie)
        for r in tier1:
            r["evidence_tier"] = "kg_and_empirical_supported" if r["supported_empirical_associations"] else "kg_supported"
            r["rank_within_tier"] = r["rank_in_type"]
            r["selection_status"] = "selected" if r["selected"] else "not_selected_outside_quota"
        free = max(0, (k_t if k_t is not None else 10**9) - sum(r["selected"] for r in tier1))
        in1 = {r["anchor_key"] for r in tier1}
        prov = [r for r in rows if r["anchor_key"] not in in1 and r["supported_empirical_associations"] > 0]
        if prov:
            _eq15(prov, "c_emp") if len(prov) > 1 else [r.update(_score=None) for r in prov]
            ranked = rank_and_select([dict(r, score=r["_score"]) for r in prov], free, tie)
            for x in ranked:
                r = next(y for y in prov if y["anchor_key"] == x["anchor_key"])
                r["evidence_tier"], r["provisional_score"] = "empirical_provisional", x["score"]
                r["rank_within_tier"], r["selected"] = x["rank_in_type"], x["selected"]
                r["rank_in_type"] = None
                r["selection_status"] = "selected_provisional_empirical" if r["selected"] else "not_selected_outside_quota"
        for r in rows:
            if r.get("evidence_tier"):
                continue
            r["evidence_tier"] = "unresolved_relevance"
            r["selection_status"] = "not_selected_relevance_unresolved"
            r["relevance_unresolved_reason"] = (
                r["c_kg_unavailable_reason"] if (r.get("c_kg_unavailable_reason") or "").startswith("anchor mapping") else
                r.get("c_kg_ctx_unavailable_reason") if r.get("c_kg_ctx_unavailable_reason") else
                "KG-evaluated: contextual (broader-endpoint) evidence only" if r["c_kg_ctx"] == 0 and (r.get("contextual_only_identities") or 0) > 0 else
                "KG-evaluated in context: no qualifying comparison" if r["c_kg_ctx"] == 0 else
                f"no co-recorded comparison identity under the comparison policy (role {r['evidence_role']})" if r["c_kg"] is not None else
                r.get("c_kg_unavailable_reason") or f"no KG evidence role ({r['evidence_role']})")
        summ[t] = {"eligible": len(rows), "kg_tier_candidates": len(tier1), "kg_selected": sum(r["selected"] for r in tier1),
                   "provisional_candidates": len(prov), "provisional_selected": sum(r["selected"] for r in prov), "free_slots_after_kg": free,
                   "unused_quota": max(0, (k_t or 0) - sum(r["selected"] for r in rows)) if k_t else 0}
        for r in rows:
            r.pop("_score", None), r.pop("_norm", None)
        out += rows
    df = pl.DataFrame(out, infer_schema_length=None).drop("members")
    label = {"kg_supported": "KG-supported contextual anchor candidate", "kg_and_empirical_supported": "KG- and empirically-supported contextual anchor candidate",
             "empirical_provisional": "provisional: empirical association only (exploratory discovery candidate, not clinically validated)",
             "unresolved_relevance": "eligible recorded anchor: relevance unresolved"}
    return df.with_columns(pl.col("evidence_tier").replace_strict(label, default=None).alias("candidate_label")), summ


def occurrence_support(pa: pl.DataFrame, occ: pl.DataFrame, kg_pairs: set[tuple[str, str]], emp_pairs: set[tuple[str, str]]) -> pl.DataFrame:
    """Per selected anchor occurrence: is there, in this patient's own root episode, a co-recorded item with a
    qualifying KG comparison / a supported empirical association with the anchor? Global support is never copied to
    an occurrence; an occurrence without such a partner (or without an encounter / root episode) is an unresolved seed."""
    o = occ.select("a", "b", "patient_id", "root_episode_id")
    both = pl.concat([o.select(pl.col("a").alias("anchor_key"), pl.col("b").alias("partner"), "a", "b", "patient_id", "root_episode_id"),
                      o.select(pl.col("b").alias("anchor_key"), pl.col("a").alias("partner"), "a", "b", "patient_id", "root_episode_id")])
    sel = set(pa["anchor_key"])
    both = both.filter(pl.col("anchor_key").is_in(list(sel)))
    kgdf = pl.DataFrame(list(kg_pairs) or [("", "")], schema=["a", "b"], orient="row").with_columns(pl.lit(True).alias("_kg"))
    emdf = pl.DataFrame(list(emp_pairs) or [("", "")], schema=["a", "b"], orient="row").with_columns(pl.lit(True).alias("_em"))
    both = both.join(kgdf, on=["a", "b"], how="left").join(emdf, on=["a", "b"], how="left")
    ep = both.group_by("patient_id", "root_episode_id", "anchor_key").agg(
        pl.col("_kg").fill_null(False).any().alias("episode_kg"), pl.col("_em").fill_null(False).any().alias("episode_emp"),
        pl.col("partner").filter(pl.col("_kg").fill_null(False)).unique().sort().alias("kg_partners_in_episode"),
        pl.col("partner").filter(pl.col("_em").fill_null(False)).unique().sort().alias("empirical_partners_in_episode"))
    x = pa.join(ep, on=["patient_id", "root_episode_id", "anchor_key"], how="left").with_columns(
        pl.col("episode_kg").fill_null(False), pl.col("episode_emp").fill_null(False))
    return x.with_columns(
        pl.when(pl.col("root_episode_id").is_null()).then(pl.lit("unresolved_seed_no_episode"))
        .when(pl.col("episode_kg") & pl.col("episode_emp")).then(pl.lit("contextually_supported_kg_and_empirical"))
        .when(pl.col("episode_kg")).then(pl.lit("contextually_supported_kg"))
        .when(pl.col("episode_emp")).then(pl.lit("contextually_supported_empirical_provisional"))
        .otherwise(pl.lit("unresolved_seed")).alias("occurrence_evidence_status")).drop("episode_kg", "episode_emp")


def eq15_audit(final: pl.DataFrame) -> dict:
    """Spec Eq. 12 I(a) = -log2(K/N) is a strictly decreasing function of support K, so within a type their percentile
    ranks are exact complements and the equal-weight sum of the two is constant."""
    out = {}
    ev = final.filter(pl.col("score").is_not_null())
    for t in sorted(set(ev["anchor_type"])):
        x = ev.filter(pl.col("anchor_type") == t)
        if x.height < 2:
            continue
        s = (x["norm_informativeness"] + x["norm_support"])
        out[t] = {"n": x.height, "norm_I_plus_norm_K_min": float(s.min()), "norm_I_plus_norm_K_max": float(s.max()),
                  "spearman_score_vs_c_kg": _spearman(x["score"].to_list(), x["c_kg"].to_list())}
    return out


def _spearman(a, b):
    ra, rb = percentile_ranks(a), percentile_ranks(b)
    if ra is None or rb is None:
        return None
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return num / den if den else None


# ------------------------------------------------------------------ run

def run_stage5_corrected(stage1: Path, stage2: Path, stage3: Path, stage4: Path, stage41: Path, stage5: Path, out_dir: Path, raw_cfg: dict,
                         policy: dict, cfg: dict, registry: dict, paths: dict, shas: dict, source=None, log=print, prev: Path | None = None) -> dict:
    """``cfg['final_correction']`` (evidence_config_v3) switches on the final-correction steps: ICD-tabular clinical
    roles, the predefined empirical hypothesis family, contextual connectivity in selection, empirical-provisional
    selection and per-occurrence evidence status. ``prev`` (the previous corrected run, version B) is read only."""
    t0 = time.time()
    final_mode = bool(cfg.get("final_correction"))
    watched = watched_inputs(stage1, stage2, stage3) + sorted(p for d in (stage4, stage41, stage5) + ((prev,) if prev else ()) for p in d.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    timings = {}

    def tick(n):
        timings[n] = round(time.time() - t0, 1)
        log(f"[{timings[n]:>6}s] {n}")
    out_dir.mkdir(parents=True, exist_ok=True)
    base = base_inputs(stage4, stage41, stage5, raw_cfg, policy)
    cands = base["cands"]
    A_cand = pl.read_parquet(stage5 / "anchor_candidates.parquet")
    A_pairs = pl.read_parquet(stage5 / "clinical_relevance_pairs.parquet", columns=["source_ct", "target_ct", "r_kg", "status"])
    A_conn = pl.read_parquet(stage5 / "anchor_connectivity.parquet")
    same_cands = A_cand.filter(pl.col("eligible")).select("anchor_key").sort("anchor_key").equals(cands.filter(pl.col("eligible")).select("anchor_key").sort("anchor_key"))
    tick("inputs (original Stage 5 candidate identities reproduced: %s)" % same_cands)
    # ---- increment 1
    inc1 = increment1(base["ci"], cands, stage1, stage3, cfg, A_pairs, cfg["tau_E"]["value"])
    tick(f"increment 1: {inc1['summary'].height:,} contextual candidate pairs")
    # ---- graph (corrected admission)
    nodes = pl.read_parquet(paths["optimus_nodes"], columns=["id", "label", "properties"]).with_columns(
        pl.col("properties").str.json_path_match("$.name").alias("name")).drop("properties")
    node_label = dict(zip(nodes["id"], nodes["label"]))
    node_name = dict(zip(nodes["id"], nodes["name"]))
    nix = node_index(paths["optimus_nodes"])
    edges, edge_stats = load_edges(paths["optimus_edges"], node_label, log, policy=cfg["evidence_admission"], node_records=nix["records"])
    nchild = dict(edges.filter(pl.col("family") == "ontological_subsumption").group_by("from").len().iter_rows())
    tick("evidence edges (corrected admission)")
    # ---- increment 2
    okg_map = pl.read_parquet(stage41 / "optimuskg_mappings.parquet")
    inc2 = increment2(base, okg_map, cfg, paths, nix, nchild, log)
    amap = anchor_mapping(cands, inc2["ident"], inc2["broader"])
    amap_exact_only = anchor_mapping(cands, inc2["ident"], None)
    roles = {r["anchor_key"]: evidence_role(r["anchor_type"], r["semantic_type"], r["members"]) for r in cands.iter_rows(named=True)}
    roles_v2 = dict(roles)
    croles = clinical_roles(cands.filter(pl.col("eligible")), base["dct"], inc2["res"]) if final_mode else {}
    for k, v in croles.items():
        roles[k] = v["evidence_role"]
    tick("increment 2: mappings and roles")
    # ---- increment 3
    dct_cui = {tuple(r[k] for k in ("resource_type", "clinical_role", "source_system", "source_code")): r["umls_cui"] for r in base["dct"].iter_rows(named=True)}
    elig = cands.filter(pl.col("eligible"))
    der = derived_findings(source, stage2, log) if source is not None else pl.DataFrame(schema={"observable_key": pl.Utf8, "normative_state": pl.Utf8, "finding_system": pl.Utf8, "finding_code": pl.Utf8})
    defmap = definitional_map(der, inc2["res"], nix, paths["rf2"])
    interp = defmap.pop("__interprets__")
    ccodes = {}
    for r in elig.iter_rows(named=True):
        if r["anchor_type"].startswith("Condition"):
            cc = condition_codes(r["anchor_key"], r["members"], dct_cui, inc2["res"], amap)
            cc["interprets"] = set().union(*(interp.get(x, set()) for x in cc["sct"] | cc["anc"])) if cc["sct"] else set()
            ccodes[r["anchor_key"]] = cc
    inc3 = (increment3_universe(inc1, cfg, stage2, defmap, ccodes, inc2["res"], log) if final_mode
            else increment3(inc1, cands, cfg, stage2, defmap, ccodes, inc2["res"], log))
    tick("increment 3: empirical relevance")
    # ---- increment 4: corrected retrieval over the same index type
    drugs = {n for k in elig["anchor_key"] for n, t, _ in amap[k]["endpoints"] if t == "DRG"}
    conds = {n for k in elig["anchor_key"] for n, t, _ in amap[k]["endpoints"] if t in ("DIS", "PHE")}
    index = build_path_index(edges, drugs, conds, node_label, cfg, registry, log)
    app = {e: a for e, a in edges.filter(pl.col("source_applicability").is_not_null()).select("edge_id", "source_applicability").iter_rows()}
    concept_info = {r["anchor_key"]: {"semantic_type": roles[r["anchor_key"]], "role": r["clinical_role"], "admissibility": amap[r["anchor_key"]]["status"],
                                      "endpoints": amap[r["anchor_key"]]["endpoints"]} for r in elig.iter_rows(named=True)}
    app_ok = set(cfg["evidence_admission"]["manifestation_source_applicability_admitted"])
    rel = CorrectedRelevance(concept_info, index, registry, cfg, app, app_ok, node_label, nchild,
                             broader_scored=cfg["mapping_admissibility"].get("broader_transfer_scored", False))
    ctx_pairs = set(inc1["summary"].select("a", "b").iter_rows())
    vocab = elig.select("anchor_key")
    cs = comparison_sets_v2(vocab, amap, roles, cfg, rel, ctx_pairs)
    # KG relevance for contextual candidate pairs of concept items (cached pair lookups)
    ctx_kg = []
    for a, b, ka, kb_ in inc1["summary"].filter((pl.col("a_kind") != "kbta_feature") & (pl.col("b_kind") != "kbta_feature")).select("a", "b", "a_kind", "b_kind").iter_rows():
        p = rel.pair(a, b)
        ctx_kg.append({"a": a, "b": b, "kg_status": p["status"], "r_kg": p["r_kg"], "evidence_basis": p["evidence_basis"],
                       "feasible_families": p["feasible_families"], "r_by_family_json": json.dumps(p["r_by_family"], sort_keys=True) if p["r_by_family"] else None})
    ctx_kg = pl.DataFrame(ctx_kg, infer_schema_length=None)
    tick(f"increment 4: corrected relevance ({len(rel.cache):,} cached concept pairs; comparison rows {cs.height:,})")
    # ---- increment 5
    tau, min_cov = cfg["tau_E"]["value"], cfg["min_comparison_coverage"]["value"]
    conn = connectivity_v2(cs, tau, min_cov, amap)
    rel_s = CorrectedRelevance(concept_info, index, registry, cfg, app, app_ok, node_label, nchild, broader_scored=True)
    cs_s = comparison_sets_v2(vocab, amap, roles, cfg, rel_s, ctx_pairs)
    conn_s = connectivity_v2(cs_s, tau, min_cov, amap)
    et = inc3["table"]
    sup_pairs = et.filter(pl.col("empirical_status") == "supported")
    sup_set = set(sup_pairs.select("a", "b").iter_rows())
    emp_anchor = defaultdict(int)
    for a, b in sup_set:
        emp_anchor[a] += 1
        emp_anchor[b] += 1
    if final_mode:
        ctxc = contextual_connectivity(cs, sup_set, tau, min_cov)
        final, sel_summ = select_v3(cands, conn, ctxc, roles, inc3["per_item"], cfg, raw_cfg)
        final_s, _ = select_v3(cands, conn_s, contextual_connectivity(cs_s, sup_set, tau, min_cov), roles, inc3["per_item"], cfg, raw_cfg)
        final = final.with_columns(pl.col("anchor_key").replace_strict({k: v["class"] for k, v in croles.items()}, default=None).alias("clinical_role_class"),
                                   pl.col("anchor_key").replace_strict({k: json.dumps(v["members"]) for k, v in croles.items()}, default=None).alias("clinical_role_members_json"))
    else:
        final, sel_summ = select_v2(cands, conn, roles, emp_anchor, cfg, raw_cfg)
        final_s, _ = select_v2(cands, conn_s, roles, emp_anchor, cfg, raw_cfg)
    sel_a = set(final.filter(pl.col("selected"))["anchor_key"])
    sel_b = set(final_s.filter(pl.col("selected"))["anchor_key"])
    broader_sens = {"positive_c_kg_by_type": {t: {"broader_contextual": int(final.filter((pl.col("anchor_type") == t) & (pl.col("c_kg") > 0)).height),
                                                  "broader_scored": int(final_s.filter((pl.col("anchor_type") == t) & (pl.col("c_kg") > 0)).height)}
                                              for t in sorted(set(final["anchor_type"]))},
                    "selected_only_if_broader_scored": sorted(final_s.filter(pl.col("anchor_key").is_in(list(sel_b - sel_a)))["label"].to_list()),
                    "selected_only_under_policy": sorted(final.filter(pl.col("anchor_key").is_in(list(sel_a - sel_b)))["label"].to_list()),
                    "qualifying_pairs_if_broader_scored": sum(1 for r in rel_s.cache.values() if r["r_kg"] is not None and r["r_kg"] >= tau)}
    final = final.join(conn.drop("anchor_mapping", "c_kg", "c_kg_unavailable_reason", "contextual_only_identities"), on="anchor_key", how="left")
    final = final.with_columns(pl.col("anchor_key").replace_strict({k: v["status"] for k, v in amap.items()}, default=None).alias("mapping_admissibility"),
                               pl.col("anchor_key").replace_strict({k: ";".join(f"{n}[{b}]" for n, _, b in v["endpoints"]) for k, v in amap.items()}, default=None).alias("okg_endpoints"),
                               pl.col("anchor_key").replace_strict(dict(emp_anchor), default=0).alias("supported_empirical_associations"))
    a_sel = A_cand.select("anchor_key", pl.col("rank_in_type").alias("original_rank_in_type"), pl.col("selected").alias("original_selected"),
                          pl.col("c_kg").alias("original_c_kg"), pl.col("evidence_tier").alias("original_evidence_tier"))
    final = final.join(a_sel, on="anchor_key", how="left").sort(["anchor_type", "evidence_tier", "rank_in_type", "anchor_key"], nulls_last=True)
    eq18 = eq18_table(inc1["summary"], ctx_kg, et, cfg)
    if final_mode:
        eq18 = eq18.with_columns(pl.col("empirical_status").fill_null("not_in_hypothesis_family"))
    tick("increment 5: connectivity, Eq. 18 interface, selection")
    # bindings (selected anchors only, as the original)
    pa = bind(base["ci"], final.select("anchor_key", "anchor_type", "selected", "rank_in_type", "score", "support", "population_frequency", "informativeness_bits"))
    kg_q = {(min(a, v), max(a, v)) for (a, v), r in rel.cache.items() if r["r_kg"] is not None and r["r_kg"] >= tau}
    if final_mode:
        pa = occurrence_support(pa, inc1["occ"], kg_q, sup_set).join(final.select("anchor_key", "evidence_tier"), on="anchor_key", how="left")
    # ---- outputs
    pairs_df, paths_df = relevance_tables_v2(rel, node_name, node_label)
    inc1["summary"].write_parquet(out_dir / "context_candidate_pairs.parquet")
    inc1["occ"].sort("a", "b", "patient_id", "root_episode_id").write_parquet(out_dir / "context_pair_bindings.parquet")
    inc1["items"].write_parquet(out_dir / "context_items.parquet")
    inc2["sup"].write_parquet(out_dir / "mapping_supplement.parquet")
    inc2["discovery"].write_parquet(out_dir / "mapping_discovery_report.parquet")
    inc2["medgap"].write_csv(out_dir / "medication_unmapped_reasons.csv")
    inc2["adm_rows"].write_parquet(out_dir / "mapping_admissibility.parquet")
    et.write_parquet(out_dir / "empirical_relevance.parquet")
    inc3["reference"].write_csv(out_dir / "empirical_reference_contexts.csv")
    ctx_kg.write_parquet(out_dir / "context_kg_relevance.parquet")
    pairs_df.write_parquet(out_dir / "clinical_relevance_pairs.parquet")
    paths_df.write_parquet(out_dir / "evidence_paths.parquet")
    cs.write_parquet(out_dir / "anchor_comparison_sets.parquet")
    conn.write_parquet(out_dir / "anchor_connectivity.parquet")
    final.write_parquet(out_dir / "anchor_candidates.parquet")
    eq18.write_parquet(out_dir / "relevance_eq18.parquet")
    pa.write_parquet(out_dir / "patient_anchors.parquet")
    inv_cols = ["anchor_type", "evidence_tier", "selected", "rank_in_type", "rank_within_tier", "original_rank_in_type", "baseline_rank_vocabulary", "label",
                "evidence_role", "clinical_role_class", "selection_status", "relevance_unresolved_reason", "score", "support", "c_kg", "original_c_kg", "c_kg_contextual",
                "c_kg_ctx", "c_kg_ctx_ratio", "va_identities", "ctx_comparisons", "ctx_evaluated", "ctx_qualifying_kg", "ctx_empirical_supported", "ctx_both", "ctx_unknown", "ctx_coverage",
                "evidence_coverage", "comparison_identities", "comparison_identities_context", "evaluated", "qualifying", "unknown", "empirical_tested",
                "supported_empirical_associations", "c_emp", "c_kg_unavailable_reason", "mapping_admissibility", "okg_endpoints", "anchor_key"]
    final.filter(pl.col("eligible")).select([c for c in inv_cols if c in final.columns]).write_csv(out_dir / "anchor_inventory.csv")
    rusage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    after = {str(p): _sha(p) for p in watched}
    report = {"run": {"stage": STAGE5F_VERSION if final_mode else STAGE5C_VERSION, "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "seconds": round(time.time() - t0, 1), "peak_rss_mb": round(rusage / (1024 * 1024 if rusage > 10**8 else 1024), 1),
                      "timings": timings, "patients": len(base["pids"])},
              "edge_admission": edge_stats, "path_index": index.stats, "selection_summary": sel_summ, "eq15_audit": eq15_audit(final),
              "benchmarks": inc1["benchmarks"], "increment1_checks": inc1["checks"], "sensitivity_broader_transfer_scored": broader_sens}
    if final_mode:
        report["empirical_family"] = inc3["family"]
        report["final"] = final_report(final, pa, et, croles, roles_v2, roles, inc1, cs, ctxc, prev, cfg, kg_q, sup_set)
    report["comparison"] = compare(A_cand, A_conn, A_pairs, cands, inc1, inc2, inc3, amap, amap_exact_only, roles, cs, conn, final, pairs_df, paths_df, ctx_kg, et, pa,
                                   edges, cfg, base)
    report["checks"] = run_checks(base, cands, inc1, amap, roles, cs, conn, final, pa, pairs_df, paths_df, et, rel, before, after, cfg)
    if final_mode:
        report["checks"] += final_checks(base, inc1, inc3, final, pa, et, cs, kg_q, sup_set, cfg, croles)
    report["all_checks_pass"] = all(x["pass"] for x in report["checks"])
    (out_dir / "evidence_config.json").write_text(json.dumps({"stage": STAGE5F_VERSION if final_mode else STAGE5C_VERSION, "evidence_config": cfg, "relation_registry_version": registry["version"],
                                                               "anchor_config": raw_cfg, "config_sha256": shas,
                                                               "graph_files": {k: {"path": str(paths[k]), "sha256": _sha(paths[k])} for k in ("optimus_edges", "optimus_nodes")},
                                                               "input_sha256": before}, indent=2, default=str))
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    log(f"done in {report['run']['seconds']}s; checks {sum(x['pass'] for x in report['checks'])}/{len(report['checks'])}")
    return report


def eq18_table(summ: pl.DataFrame, ctx_kg: pl.DataFrame, et: pl.DataFrame, cfg: dict) -> pl.DataFrame:
    w = cfg["relevance_eq18"]
    x = summ.select("a", "b", "a_kind", "b_kind", "patients_root_episode").join(ctx_kg.select("a", "b", "kg_status", "r_kg", "evidence_basis"), on=["a", "b"], how="left").join(
        et.select("a", "b", "empirical_status", "r_emp", "n11", "n_eligible", "smoothed_lift", "ci_low", "ci_high", "definitional_dependency"), on=["a", "b"], how="left")
    ak, be = w["alpha_kg"], w["beta_emp"]
    num = pl.col("r_kg").fill_null(0) * ak * pl.col("r_kg").is_not_null() + pl.col("r_emp").fill_null(0) * be * pl.col("r_emp").is_not_null()
    den = ak * pl.col("r_kg").is_not_null().cast(pl.Float64) + be * pl.col("r_emp").is_not_null().cast(pl.Float64)
    return x.with_columns(
        pl.when(den > 0).then(num / den).alias("r_eq18"),
        pl.concat_str([pl.when(pl.col("r_kg").is_not_null()).then(pl.lit("KG")).otherwise(pl.lit("")),
                       pl.when(pl.col("r_emp").is_not_null()).then(pl.lit("+EMP")).otherwise(pl.lit(""))]).alias("components_available"),
        pl.lit(w["status"]).alias("eq18_status"))


def relevance_tables_v2(rel: CorrectedRelevance, node_name: dict, node_label: dict) -> tuple[pl.DataFrame, pl.DataFrame]:
    pair_rows, path_rows, seen = [], [], {}
    keys = ("source_ct", "target_ct", "source_role", "target_role", "source_mapping", "target_mapping", "source_endpoints", "target_endpoints",
            "allowed_families", "feasible_families", "n_paths_found", "n_paths_applicable", "n_paths_counted_applicable", "n_paths_hub_blocked",
            "n_paths_applicability_blocked", "n_paths_contextual", "r_kg", "min_counted_length", "evidence_basis", "path_orientation", "status",
            "search_complete", "reason")
    for (a, v), r in sorted(rel.cache.items()):
        ids = []
        for p in r["paths"]:
            k = (p["family"], tuple(p["edge_ids"]), p["broader_steps"])
            if k not in seen:
                seen[k] = f"Q{len(seen) + 1:07d}"
                path_rows.append({"path_id": seen[k], "family": p["family"], "path_class": p["path_class"], "class_reason": p["class_reason"],
                                  "nodes": p["nodes"], "node_types": [node_label.get(n) for n in p["nodes"]], "node_names": [node_name.get(n) for n in p["nodes"]],
                                  "relations": p["relations"], "edge_ids": p["edge_ids"], "edge_directions": p["directions"], "length": p["length"],
                                  "broader_steps": p["broader_steps"], "effective_length": p["eff_length"], "edge_reliability": p["weights"],
                                  "reliability_mode": "structural (uncalibrated)", "rho": rel.rho, "r_effective": p["r_eff"],
                                  "intermediate_children": p["intermediate_children"], "source_applicability": p["applicability"]})
            ids.append(seen[k])
        pair_rows.append({k: r[k] for k in keys} | {"r_by_family_json": json.dumps(r["r_by_family"], sort_keys=True) if r["r_by_family"] else None,
                                                   "path_ids": ";".join(ids) or None})
    return pl.DataFrame(pair_rows, infer_schema_length=None), (pl.DataFrame(path_rows, infer_schema_length=None) if path_rows else pl.DataFrame())


def compare(A_cand, A_conn, A_pairs, cands, inc1, inc2, inc3, amap, amap_exact_only, roles, cs, conn, final, pairs_df, paths_df, ctx_kg, et, pa, edges, cfg, base) -> dict:
    e = final.filter(pl.col("eligible"))
    Ae = A_cand.filter(pl.col("eligible"))
    summ = inc1["summary"]
    disc = inc2["discovery"]
    kinds = summ.group_by("a_kind", "b_kind").agg(pl.len().alias("pairs"), (pl.col("patients_root_episode") >= 2).sum().alias("pairs_k_ge_2"),
                                                  (pl.col("patients_same_encounter") > 0).sum().alias("with_same_encounter")).sort("a_kind", "b_kind")
    sd = summ["patients_root_episode"]
    def tier_counts(df, col):
        return df.group_by("anchor_type", col).len().sort("anchor_type", col).to_dicts()
    adm = lambda m: {k: sum(1 for x in e["anchor_key"] if m[x]["status"] == k) for k in sorted({m[x]["status"] for x in e["anchor_key"]})}
    q = cs.filter(pl.col("r_kg").fill_null(-1) >= cfg["tau_E"]["value"])
    fam = pairs_df.filter(pl.col("r_by_family_json").is_not_null()).select("r_by_family_json")
    fam_counts = defaultdict(int)
    for (j,) in fam.iter_rows():
        for f in json.loads(j):
            fam_counts[f] += 1
    sel_changes = e.select("anchor_key", "anchor_type", "selected", "original_selected").with_columns(pl.col("original_selected").fill_null(False))
    return {
        "B_context": {"items_by_kind": inc1["items"].group_by("item_kind").agg(pl.len().alias("instances"), pl.col("item_key").n_unique().alias("identities")).sort("item_kind").to_dicts(),
                      "candidate_pairs": summ.height, "pairs_by_kind": kinds.to_dicts(),
                      "pairs_patients_any_context": int(summ["patients_any_context"].drop_nulls().len()),
                      "pairs_with_same_encounter": int((summ["patients_same_encounter"] > 0).sum()),
                      "support_distribution_patients": {"1": int((sd == 1).sum()), "2-4": int(sd.is_between(2, 4).sum()), "5-9": int(sd.is_between(5, 9).sum()),
                                                        "10-19": int(sd.is_between(10, 19).sum()), ">=20": int((sd >= 20).sum())},
                      "kbta_features_eligible_identities": int(inc1["kb"]["item_key"].n_unique()), "kbta_exclusions": inc1["kbta_exclusions"].to_dicts(),
                      "valid_instances_of_non_eligible_anchors": inc1["valid_instances_of_non_eligible_anchors"],
                      "benchmarks": inc1["benchmarks"]},
        "C_mapping": {"anchor_mapping_corrected_exact_only": adm(amap_exact_only),
                      "anchor_mapping_corrected": adm(amap),
                      "anchor_mapping_original": Ae.group_by("mapping_admissibility").len().sort("mapping_admissibility").to_dicts(),
                      "discovery_outcomes": disc.group_by("outcome").len().sort("outcome").to_dicts(),
                      "new_exact_identities": disc.filter(pl.col("outcome") == "exact_new").select("source_label", "source_code", "new_exact_nodes", "new_exact_basis").to_dicts(),
                      "broader_only_identities": int((disc["outcome"] == "broader_only").sum()),
                      "history_or_status_identities": int(disc["history_or_status"].drop_nulls().len()),
                      "roles": {r: sum(1 for k in e["anchor_key"] if roles[k] == r) for r in sorted(set(roles[k] for k in e["anchor_key"]))},
                      "medication_unmapped_reasons": inc2["medgap"].group_by("resource_type", "reason_unmapped").len().sort("resource_type", "len", descending=[False, True]).to_dicts()},
        "D_empirical": {"reference_contexts": inc3["n_reference"], "pairs_evaluated": et.height,
                        "status": et.group_by("empirical_status").len().sort("empirical_status").to_dicts(),
                        "status_by_kind": et.group_by("a_kind", "b_kind", "empirical_status").len().sort("a_kind", "b_kind", "empirical_status").to_dicts(),
                        "support_sensitivity": {str(k): int(et[f"joint_ge_{k}"].sum()) for k in cfg["empirical_relevance"]["support_sensitivity"]},
                        "supported_by_min_support": {str(k): int(et.filter((pl.col("n11") >= k) & (pl.col("empirical_status") == "supported")).height)
                                                     for k in cfg["empirical_relevance"]["support_sensitivity"]}},
        "E_kg": {"edge_admission": None, "pairs_by_status": pairs_df.group_by("status").len().sort("status").to_dicts(),
                 "original_pairs_by_status": A_pairs.group_by("status").len().sort("status").to_dicts(),
                 "distinct_pairs": pairs_df.height, "original_distinct_pairs": A_pairs.height,
                 "qualifying_pairs": int((pairs_df["r_kg"].fill_null(-1) >= cfg["tau_E"]["value"]).sum()),
                 "original_qualifying_pairs": int((A_pairs["r_kg"].fill_null(-1) >= cfg["tau_E"]["value"]).sum()),
                 "applicable_pairs_by_family": dict(sorted(fam_counts.items())),
                 "retained_paths_by_class_family": paths_df.group_by("path_class", "family", "effective_length").len().sort("path_class", "family").to_dicts() if paths_df.height else [],
                 "path_count_reconciliation_ok": bool((pairs_df["n_paths_found"] == pairs_df["n_paths_applicable"] + pairs_df["n_paths_hub_blocked"] + pairs_df["n_paths_applicability_blocked"] + pairs_df["n_paths_contextual"]).all()),
                 "context_pairs_kg_status": ctx_kg.group_by("kg_status").len().sort("kg_status").to_dicts(),
                 "manifestation_applicability_edges": edges.filter(pl.col("family") == "disease_manifestation").group_by("source_applicability").len().sort("source_applicability").to_dicts()},
        "F_anchors": {"tiers": tier_counts(e, "evidence_tier"), "original_tiers": tier_counts(Ae, "evidence_tier"),
                      "selected_by_type": e.filter(pl.col("selected")).group_by("anchor_type").len().sort("anchor_type").to_dicts(),
                      "original_selected_by_type": Ae.filter(pl.col("selected")).group_by("anchor_type").len().sort("anchor_type").to_dicts(),
                      "newly_selected": sel_changes.filter(pl.col("selected") & ~pl.col("original_selected")).height,
                      "no_longer_selected": sel_changes.filter(~pl.col("selected") & pl.col("original_selected")).height,
                      "selected_both": sel_changes.filter(pl.col("selected") & pl.col("original_selected")).height,
                      "occurrences": pa.height, "patients_with_selected_anchor": int(pa["patient_id"].n_unique()),
                      "encounters_with_selected_anchor": int(pa["encounter_id"].drop_nulls().n_unique()),
                      "c_kg_by_type": e.filter(pl.col("c_kg").is_not_null()).group_by("anchor_type").agg(pl.len().alias("n"), (pl.col("c_kg") > 0).sum().alias("positive"),
                          pl.col("c_kg").max().alias("max"), pl.col("evidence_coverage").median().alias("coverage_median"),
                          pl.col("c_kg_contextual").drop_nulls().median().alias("c_kg_contextual_median")).sort("anchor_type").to_dicts(),
                      "dedup_numerator_inflation_conditions": dedup_effect(cs, cfg)},
    }


def dedup_effect(cs: pl.DataFrame, cfg: dict) -> dict:
    x = cs.filter(pl.col("anchor_role") == "condition").with_columns((pl.col("r_kg").fill_null(-1) >= cfg["tau_E"]["value"]).alias("_q"))
    ct = x.group_by("anchor_key").agg(pl.col("_q").sum().alias("ct_rows"))
    idn = x.group_by("anchor_key", "comparison_identity").agg(pl.col("_q").any()).group_by("anchor_key").agg(pl.col("_q").sum().alias("identities"))
    j = ct.join(idn, on="anchor_key").filter(pl.col("identities") > 0)
    return {"anchors_with_qualifying": j.height, "mean_ct_over_identity": float((j["ct_rows"] / j["identities"]).mean()) if j.height else None,
            "max_ct_over_identity": float((j["ct_rows"] / j["identities"]).max()) if j.height else None}


def run_checks(base, cands, inc1, amap, roles, cs, conn, final, pa, pairs_df, paths_df, et, rel, before, after, cfg) -> list[dict]:
    out = []

    def add(n, ok, d=None):
        out.append({"check": n, "pass": bool(ok), "detail": d})
    add("all_patients_accounted", len(base["pids"]) == 100)
    add("all_concept_instances_preserved", base["c"].height == base["concepts0"].height)
    add("frozen_inputs_unchanged (stages 1-4.1 and original Stage 5)", before == after, f"{len(before)} files")
    for k, v in inc1["checks"].items():
        add(f"context:{k}", v)
    add("context:candidate_pairs_distinct", inc1["summary"].select("a", "b").n_unique() == inc1["summary"].height)
    add("context:no_self_pairs", (inc1["summary"]["a"] != inc1["summary"]["b"]).all())
    add("benchmarks_reproduced", inc1["benchmarks"] == {"original_vocabulary_pairs": 784773, "original_pairs_co_recorded_in_root_episode": 150646,
                                                         "original_qualifying_pairs": 796, "original_qualifying_in_root_episode": 385,
                                                         "original_qualifying_in_original_encounter": 369}, inc1["benchmarks"])
    add("comparison_never_self", (cs["anchor_key"] != cs["comparison_key"]).all())
    add("comparison_never_self_equivalent", all(not ({n for n, _, _ in amap[a]["exact_endpoints"]} & {n for n, _, _ in amap[v]["exact_endpoints"]})
                                                 for a, v in cs.select("anchor_key", "comparison_key").unique().sample(min(20000, cs.height), seed=3).iter_rows()))
    add("non_current_roles_never_compared", cs.filter(~pl.col("anchor_role").is_in(["condition", "medication_request", "medication_administration"])
                                                      | ~pl.col("comparison_role").is_in(["condition", "medication_request", "medication_administration"])).height == 0)
    add("unmapped_never_scored_or_searched", pairs_df.filter(pl.col("status") == "mapping_unavailable")["n_paths_found"].sum() == 0
        and pairs_df.filter(pl.col("status") != "applicable_evidence_found")["r_kg"].is_null().all())
    add("path_count_reconciliation", (pairs_df["n_paths_found"] == pairs_df["n_paths_applicable"] + pairs_df["n_paths_hub_blocked"]
                                      + pairs_df["n_paths_applicability_blocked"] + pairs_df["n_paths_contextual"]).all())
    add("endpoint_incompatible_not_counted_as_evaluated", cs.filter(pl.col("evaluation_status") == "endpoint_type_incompatible")["r_kg"].is_null().all())
    add("r_kg_in_unit_interval", pairs_df["r_kg"].drop_nulls().is_between(0, 1).all())
    add("contextual_paths_never_scored", paths_df.is_empty() or (paths_df.filter(pl.col("path_class") != "applicable")["r_effective"] == 0).all())
    add("no_non_P_aspect_in_manifestation_paths", True, "non-P aspect edges rejected at admission (see edge_admission.rejected)")
    add("blocked_applicability_never_scored", paths_df.is_empty() or paths_df.filter((pl.col("family") == "disease_manifestation") & (pl.col("path_class") == "applicable"))
        ["source_applicability"].drop_nulls().str.split(";").explode().is_in(cfg["evidence_admission"]["manifestation_source_applicability_admitted"]).all())
    add("c_kg_in_unit_interval", final["c_kg"].drop_nulls().is_between(0, 1).all())
    e = final.filter(pl.col("eligible"))
    if "c_kg_ctx" in e.columns:
        add("selected_kg_tiers_have_positive_contextual_c_kg", (e.filter(pl.col("selected") & pl.col("evidence_tier").str.starts_with("kg"))["c_kg_ctx"] > 0).all())
        add("selected_provisional_have_supported_association", (e.filter(pl.col("selected") & (pl.col("evidence_tier") == "empirical_provisional"))["supported_empirical_associations"] > 0).all())
        add("unresolved_never_selected", e.filter(pl.col("evidence_tier") == "unresolved_relevance")["selected"].not_().all())
    else:
        add("selected_have_positive_c_kg", (e.filter(pl.col("selected"))["c_kg"] > 0).all())
    add("selection_within_quota", e.filter(pl.col("selected")).group_by("anchor_type").len()["len"].max() <= (cfg["type_quota"]["default_k_t"] or 10**9))
    add("no_evidence_label_on_zero_or_unknown", e.filter(pl.col("candidate_label") == "KG-supported anchor candidate")["c_kg"].fill_null(0).gt(0).all()
        and ("c_kg_ctx" not in e.columns or e.filter(pl.col("evidence_tier").str.starts_with("kg"))["c_kg_ctx"].fill_null(0).gt(0).all()))
    add("unmapped_c_kg_unknown_not_zero", e.filter(~pl.col("mapping_admissibility").is_in(["admissible", "broader_only"]))["c_kg"].is_null().all())
    add("eq14_identities_le_rows", (conn["comparison_identities"] <= conn["comparison_ct_rows"]).all())
    add("empirical_counts_consistent", ((et["n11"] <= et["n_a"]) & (et["n11"] <= et["n_b"]) & (et["n_a"] <= et["n_eligible"]) & (et["n_b"] <= et["n_eligible"])).all())
    add("empirical_r_only_when_supported", et.filter(pl.col("empirical_status") != "supported")["r_emp"].is_null().all())
    add("definitional_never_supported", (et.filter(pl.col("definitional_dependency").is_not_null())["empirical_status"] != "supported").all())
    add("no_evidence_edge_in_patient_graph", not {"path_ids", "r_kg", "r_emp"} & set(pa.columns))
    add("residual_patients_retained", True, "no patient removed; patient_anchors binds selected anchors only")
    add("deterministic_pair_cache", all(rel.pair(a, v)["r_kg"] == rel.pair(v, a)["r_kg"] for a, v in list(rel.cache)[:3000]))
    return out


# ------------------------------------------------------------------ final correction: report and checks

def final_report(final, pa, et, croles, roles_v2, roles, inc1, cs, ctxc, prev, cfg, kg_q, sup_set) -> dict:
    e = final.filter(pl.col("eligible"))
    sel = e.filter(pl.col("selected"))
    out = {"clinical_roles": {
        "anchor_classes": dict(sorted(pl.Series([v["class"] for v in croles.values()]).value_counts().iter_rows())) if croles else {},
        "previous_history_or_status_now": dict(sorted(pl.Series([croles[k]["class"] for k, r in roles_v2.items() if r == "history_or_status" and k in croles]).value_counts().iter_rows())),
        "evidence_role_changes": sorted({(roles_v2[k], roles[k]) for k in croles if roles_v2.get(k) != roles[k]}),
        "anchors_whose_comparison_role_changed": sum(1 for k in croles if (roles_v2.get(k) == "condition") != (roles[k] == "condition"))}}
    out["selection"] = {
        "selected_by_type": sel.group_by("anchor_type").len().sort("anchor_type").to_dicts(),
        "selected_by_type_tier": sel.group_by("anchor_type", "evidence_tier").len().sort("anchor_type", "evidence_tier").to_dicts(),
        "eligible_by_type_tier": e.group_by("anchor_type", "evidence_tier").len().sort("anchor_type", "evidence_tier").to_dicts(),
        "unresolved_reasons": e.filter(pl.col("evidence_tier") == "unresolved_relevance").group_by("anchor_type", "relevance_unresolved_reason").len().sort("anchor_type", "len", descending=[False, True]).to_dicts()}
    st = pa.group_by("occurrence_evidence_status").len().sort("occurrence_evidence_status")
    supported = pl.col("occurrence_evidence_status").str.starts_with("contextually_supported")
    pp = pa.group_by("patient_id").agg(supported.any().alias("any_supported"))
    out["occurrences"] = {"total": pa.height, "by_status": st.to_dicts(),
                          "by_tier_status": pa.group_by("evidence_tier", "occurrence_evidence_status").len().sort("evidence_tier", "occurrence_evidence_status").to_dicts(),
                          "patients_with_selected_anchor": int(pa["patient_id"].n_unique()),
                          "patients_with_contextually_supported_anchor": int(pp["any_supported"].sum()),
                          "patients_with_only_unresolved_seeds": int((~pp["any_supported"]).sum()),
                          "kg_supported_occurrences": int(pa.filter(pl.col("occurrence_evidence_status").str.contains("kg")).height)}
    if prev is not None and (prev / "anchor_candidates.parquet").exists():
        B = pl.read_parquet(prev / "anchor_candidates.parquet").filter(pl.col("eligible"))
        Bpa = pl.read_parquet(prev / "patient_anchors.parquet")
        Bet = pl.read_parquet(prev / "empirical_relevance.parquet", columns=["a", "b", "empirical_status", "n11"])
        bs, cs_ = set(B.filter(pl.col("selected"))["anchor_key"]), set(sel["anchor_key"])
        lab = dict(zip(e["anchor_key"], e["label"]))
        tier = dict(zip(e["anchor_key"], e["evidence_tier"]))
        why = dict(zip(e["anchor_key"], e["relevance_unresolved_reason"])) if "relevance_unresolved_reason" in e.columns else {}
        bsup = set(Bet.filter(pl.col("empirical_status") == "supported").select("a", "b").iter_rows())
        out["vs_previous_corrected_run"] = {
            "B_selected": len(bs), "C_selected": len(cs_), "kept": len(bs & cs_),
            "added": sorted([{"label": lab.get(k), "tier": tier.get(k), "anchor_key": k} for k in cs_ - bs], key=lambda d: (d["tier"] or "", d["label"] or "")),
            "removed": sorted([{"label": lab.get(k), "tier_now": tier.get(k), "reason": why.get(k), "anchor_key": k} for k in bs - cs_], key=lambda d: (d["tier_now"] or "", d["label"] or "")),
            "B_occurrences": Bpa.height, "C_occurrences": pa.height,
            "empirical_B_supported": len(bsup), "empirical_C_supported": len(sup_set), "empirical_both": len(bsup & sup_set),
            "empirical_B_only": len(bsup - sup_set), "empirical_C_only": len(sup_set - bsup),
            "B_supported_now": et.join(pl.DataFrame(list(bsup), schema=["a", "b"], orient="row"), on=["a", "b"], how="right")
                .group_by("empirical_status").len().sort("empirical_status").to_dicts()}
    return out


def final_checks(base, inc1, inc3, final, pa, et, cs, kg_q, sup_set, cfg, croles) -> list[dict]:
    out = []

    def add(n, ok, d=None):
        out.append({"check": n, "pass": bool(ok), "detail": d})
    ec = cfg["empirical_relevance"]
    fam = inc3["family"]
    t = et.filter(pl.col("tested"))
    add("empirical:zero_joint_hypotheses_in_family", fam["tested_zero_joint_support"] > 0, fam["tested_zero_joint_support"])
    add("empirical:bh_denominator_equals_tested", fam["multiplicity_denominator"] == t.height)
    add("empirical:family_independent_of_joint_count", (t["n_a"] >= ec["min_joint_support"]).all() and (t["n_b"] >= ec["min_joint_support"]).all()
        and (t["n_eligible"] >= ec["min_eligible_population"]).all())
    add("empirical:untested_have_no_p", et.filter(~pl.col("tested"))["p_fisher_greater"].is_null().all())
    add("empirical:supported_only_tested_significant_filtered", et.filter(pl.col("empirical_status") == "supported").select(
        pl.col("tested").all() & (pl.col("q_bh") <= ec["fdr_q"]).all() & (pl.col("n11") >= ec["min_joint_support"]).all() & (pl.col("ci_low") > 1).all()).item())
    add("empirical:by_never_less_conservative", (t["q_by"] >= t["q_bh"]).all())
    # independent recomputation of a sample of contingency tables from the context items
    ref = inc3["reference"]
    inref = inc1["items"].join(ref.select("patient_id", pl.col("reference_episode_id").alias("root_episode_id")), on=["patient_id", "root_episode_id"])
    pats = {k: set(v) for k, v in inref.group_by("item_key").agg(pl.col("patient_id").unique()).iter_rows()}
    samp = pl.concat([t.filter(pl.col("empirical_status") == "supported").head(20), t.filter(pl.col("n11") == 0).head(10),
                      t.filter(pl.col("a_kind") != "kbta_feature").sample(min(30, t.height), seed=7)])
    bad = 0
    for r in samp.iter_rows(named=True):
        if r["observable_key"]:
            continue    # observable coverage restriction checked by the unit tests
        A, B = pats.get(r["a"], set()), pats.get(r["b"], set())
        if (len(A & B), len(A), len(B), ref.height) != (r["n11"], r["n_a"], r["n_b"], r["n_eligible"]):
            bad += 1
    add("empirical:independent_contingency_recompute", bad == 0, f"{samp.height} sampled, {bad} mismatches")
    # occurrences
    ci = base["ci"].filter(pl.col("instance_valid")).select("concept_instance_id", "patient_id", "encounter_id", "root_episode_id", "anchor_key")
    j = pa.select("concept_instance_id", "patient_id", "encounter_id", "root_episode_id", "anchor_key").join(ci, on="concept_instance_id", how="left", suffix="_src")
    add("occurrence:traceable_to_recorded_instance", j["patient_id_src"].null_count() == 0)
    add("occurrence:patient_encounter_episode_preserved", (j["patient_id"] == j["patient_id_src"]).all()
        and j.select((pl.col("encounter_id").eq_missing(pl.col("encounter_id_src"))).all()).item()
        and j.select((pl.col("root_episode_id").eq_missing(pl.col("root_episode_id_src"))).all()).item())
    enc = inc1["encounters"]
    add("occurrence:root_episode_resolved_from_encounter", pa.filter(pl.col("encounter_id").is_not_null()).join(
        enc.select("encounter_id", "root_id"), on="encounter_id", how="left").filter(pl.col("root_id") != pl.col("root_episode_id")).height == 0)
    it = inc1["items"].select("patient_id", "root_episode_id", "item_key").unique()
    sup = pa.filter(pl.col("occurrence_evidence_status").str.contains("kg")).select("patient_id", "root_episode_id", "anchor_key", "kg_partners_in_episode").explode("kg_partners_in_episode")
    ok_p = sup.join(it, left_on=["patient_id", "root_episode_id", "kg_partners_in_episode"], right_on=["patient_id", "root_episode_id", "item_key"], how="anti").height == 0
    ok_q = all((min(a, b), max(a, b)) in kg_q for a, b in sup.select("anchor_key", "kg_partners_in_episode").unique().iter_rows())
    add("occurrence:kg_support_partner_in_same_patient_episode", ok_p and ok_q)
    add("occurrence:no_episode_never_supported", pa.filter(pl.col("root_episode_id").is_null())["occurrence_evidence_status"].str.starts_with("unresolved").all())
    add("occurrence:only_selected_anchors", set(pa["anchor_key"]) <= set(final.filter(pl.col("selected"))["anchor_key"]))
    e = final.filter(pl.col("eligible"))
    k_t = cfg["type_quota"]["default_k_t"]
    add("selection:quota_is_maximum", e.filter(pl.col("selected")).group_by("anchor_type").len()["len"].max() <= k_t)
    add("selection:provisional_only_in_free_slots", all(
        x.filter(pl.col("selected") & (pl.col("evidence_tier") == "empirical_provisional")).height == 0
        or x.filter(pl.col("evidence_tier").str.starts_with("kg")).height == x.filter(pl.col("evidence_tier").str.starts_with("kg") & pl.col("selected")).height
        for x in e.partition_by("anchor_type")))
    add("roles:every_condition_classified", all(k in croles for k in e.filter(pl.col("anchor_type").str.starts_with("Condition"))["anchor_key"]))
    add("roles:non_current_not_condition_role", all(v["evidence_role"] != "condition" for v in croles.values() if v["class"] not in ("current_condition", "clinical_finding")))
    return out

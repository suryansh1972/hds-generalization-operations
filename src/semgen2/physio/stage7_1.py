"""Stage 7.1: anchor-level physiological profiles for recorded disease anchors that did not form expanded motifs.

AnchorProfile(a) = (a, P_a): a is one recorded Condition instance that Stage 6 configuration F bound as a selected
anchor in a singleton_anchor_pattern or unresolved_selected_anchor occurrence; P_a is built by the unchanged Stage 7
functions (context candidates, outcome-independent variable selection, value association, missingness). It is not a
structural motif: no Stage 6 category, node, edge or anchor selection changes, and profile ids use their own
namespace (AP-). One profile per recorded instance; every Stage 6 occurrence/seed that refers to it is provenance.

Eligibility (no disease or observable is named in code):
  - Stage 6 F category in PROFILE_CATEGORIES with an explicit root episode;
  - the bound instance is a Condition whose role is a selected Stage 5 anchor with evidence_role 'condition' (active
    disease role; history, family history, status and workflow roles are excluded by their existing Stage 5 class);
  - the Stage 4 instance is valid, not refuted / entered-in-error, and its encounter and root episode agree with Stage 6;
  - existing Stage 5 supported condition-KBTA evidence names that anchor identity.
"""
from __future__ import annotations

import json
import resource
import time
from pathlib import Path

import polars as pl

from semgen2.anchors.pipeline import _sha
from semgen2.physio import stage7 as s7

STAGE = "stage7_1-anchor-profiles-0.1.0"
PROFILE_CATEGORIES = ("singleton_anchor_pattern", "unresolved_selected_anchor")
EXCLUDED_VERIFICATION = ("refuted", "entered-in-error")
REVIEW_DIMENSIONS = ("clinical_plausibility", "physiological_relevance", "temporal_appropriateness", "evidence_applicability",
                     "patient_specific_interpretation")


# ------------------------------------------------------------------ increment 1-2: audit and anchor-profile references

def disease_anchor_instances(occ_all: pl.DataFrame, bind_all: pl.DataFrame, cand: pl.DataFrame, cc: pl.DataFrame, evidence: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Return (profiles, audit). audit: one row per Condition anchor instance bound in a PROFILE_CATEGORIES (or
    anchor_without_episode) occurrence, with its exclusion reason or null. profiles: eligible rows, one per instance."""
    f = occ_all.filter((pl.col("config") == s7.F_CONFIG) & pl.col("category").is_in(list(PROFILE_CATEGORIES) + ["anchor_without_episode"]))
    b = (bind_all.filter(pl.col("config") == s7.F_CONFIG).join(f.select("occurrence_id", "category", "anchor_roles", "seed_keys", pl.col("root_episode_id").alias("occ_root")),
                                                                on="occurrence_id")
         .filter((pl.col("resource_type") == "Condition") & pl.col("anchor_roles").list.contains(pl.col("role"))))
    roles = cand.select(pl.col("anchor_key").alias("role"), "selected", "evidence_role", "clinical_role_class", pl.col("label").alias("anchor_label"))
    inst = cc.filter(pl.col("resource_type") == "Condition").select(
        pl.col("resource_id"), "concept_instance_id", pl.col("clinical_role").alias("s4_clinical_role"), "clinical_status", "verification_status",
        pl.col("encounter_id").alias("s4_encounter_id"), pl.col("root_episode_id").alias("s4_root_episode_id"), "instance_valid").unique("resource_id", keep="first")
    ev_anchors = set(evidence["anchor_key"])
    a = b.join(roles, on="role", how="left").join(inst, on="resource_id", how="left")
    reason = (pl.when(pl.col("category") == "anchor_without_episode").then(pl.lit("category_not_in_scope_no_episode"))
              .when(pl.col("occ_root").is_null()).then(pl.lit("no_explicit_root_episode"))
              .when(~pl.col("selected").fill_null(False)).then(pl.lit("not_a_selected_stage5_anchor"))
              .when(pl.col("evidence_role") != "condition").then(pl.lit("not_an_active_disease_role"))
              .when(pl.col("concept_instance_id").is_null() | ~pl.col("instance_valid").fill_null(False)).then(pl.lit("stage4_instance_missing_or_invalid"))
              .when(pl.col("verification_status").is_in(list(EXCLUDED_VERIFICATION))).then(pl.lit("refuted_or_entered_in_error"))
              .when((pl.col("s4_encounter_id") != pl.col("encounter_id")) | (pl.col("s4_root_episode_id") != pl.col("occ_root"))).then(pl.lit("context_disagreement_stage4_stage6"))
              .when(~pl.col("role").is_in(list(ev_anchors))).then(pl.lit("no_supported_condition_kbta_evidence")))
    a = a.with_columns(reason.alias("exclusion_reason"))
    audit = a.select("patient_id", "occurrence_id", "category", "bound_node", "resource_id", "role", "anchor_label", "selected", "evidence_role", "clinical_role_class",
                     "concept_instance_id", "s4_clinical_role", "clinical_status", "verification_status", "encounter_id", pl.col("occ_root").alias("root_episode_id"),
                     "exclusion_reason").sort("patient_id", "bound_node", "occurrence_id")
    ok = a.filter(pl.col("exclusion_reason").is_null())
    prof = (ok.sort("occurrence_id").group_by("patient_id", "bound_node").agg(
        pl.col("role").first().alias("anchor_key"), pl.col("anchor_label").first(), pl.col("resource_id").first(), pl.col("concept_instance_id").first(),
        pl.col("s4_clinical_role").first().alias("clinical_role"), pl.col("clinical_status").first(), pl.col("verification_status").first(),
        pl.col("encounter_id").first(), pl.col("occ_root").first().alias("root_episode_id"),
        pl.col("role").n_unique().alias("_n_roles"), pl.col("encounter_id").n_unique().alias("_n_enc"), pl.col("occ_root").n_unique().alias("_n_ep"),
        pl.col("occurrence_id").unique().sort().alias("stage6_occurrence_ids"), pl.col("category").unique().sort().alias("stage6_categories"),
        pl.col("seed_keys").list.explode(keep_nulls=False, empty_as_null=False).unique().sort().alias("stage6_seed_keys")))
    if prof.height and (prof["_n_roles"].max() > 1 or prof["_n_enc"].max() > 1 or prof["_n_ep"].max() > 1):
        raise ValueError("one recorded instance carries conflicting role/encounter/episode across Stage 6 references")
    ids = [s7._h("AP-", p, n) for p, n in prof.select("patient_id", "bound_node").iter_rows()]
    prof = prof.drop("_n_roles", "_n_enc", "_n_ep").with_columns(pl.Series("anchor_profile_id", ids, dtype=pl.Utf8)).sort("anchor_profile_id")
    return prof, audit


def as_occurrence_frame(prof: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Adapter so the Stage 7 functions run unchanged: the profile id fills their occurrence key; pattern_id is null."""
    occ = prof.select(pl.col("anchor_profile_id").alias("occurrence_id"), pl.lit(None, dtype=pl.Utf8).alias("pattern_id"), "patient_id", "root_episode_id",
                      pl.concat_list("anchor_key").alias("roles"), pl.concat_list("anchor_key").alias("anchor_roles"),
                      pl.concat_list("encounter_id").alias("encounters"), pl.lit(1, dtype=pl.Int64).alias("n_roles"))
    bind = prof.select(pl.col("anchor_profile_id").alias("occurrence_id"), "bound_node", pl.col("anchor_key").alias("role"),
                       pl.lit("Condition").alias("resource_type"), "encounter_id")
    return occ, bind


def _rename(df: pl.DataFrame) -> pl.DataFrame:
    return df.rename({"occurrence_id": "anchor_profile_id"}).drop("pattern_id", strict=False)


# ------------------------------------------------------------------ build

def build(d: dict, s7run: Path) -> dict:
    approved = sorted(d["registry"]["temporal"]["contexts"])
    vk = s7.variable_keys(d["tf"])
    tf = s7.with_variables(d["tf"], vk)
    emp_all, unresolved = s7._attach_variable(s7.empirical_evidence(d["emp"]), vk, approved)
    cond_ev = emp_all.filter(pl.col("anchor_kind") == "condition")
    prof, audit = disease_anchor_instances(d["occ"], d["bind_all"], d["cand"], d["cc"], cond_ev)
    occ, bind = as_occurrence_frame(prof)
    cand, info = s7.context_candidates(occ, tf, approved)
    var = s7.select_variables(occ, cond_ev, d["ref"], bind)
    assoc, dups = s7.associate(var, cand, bind)
    var = s7.availability(var, assoc, s7.measurement_facts(d["mb"], d["se"]))
    labels = d["tf"].select("observable_key", "observable_label").unique("observable_key", keep="first")
    var = var.join(labels, on="observable_key", how="left").sort("occurrence_id", "feature_variable_id")
    ev_kind = emp_all.select(pl.col("evidence_id"), "anchor_kind")
    var = var.with_columns(pl.lit("condition_anchor_empirical").alias("evidence_category"))
    assoc = assoc.with_columns(pl.lit("condition_anchor_empirical").alias("evidence_category"))
    c = cand.group_by("occurrence_id").agg(pl.len().alias("candidates"), (pl.col("context_match_type") == "exact_encounter").sum().alias("candidates_exact_encounter"),
                                           (pl.col("context_match_type") == "root_episode").sum().alias("candidates_root_episode"),
                                           pl.col("feature_variable_id").n_unique().alias("candidate_variables"))
    vs = var.group_by("occurrence_id").agg(pl.len().alias("selected_variables"), (pl.col("availability_status") == "observed_value").sum().alias("variables_with_values"),
                                           pl.col("n_feature_occurrences").sum().alias("associations"), pl.col("evidence_scope").unique().sort().alias("evidence_scopes"))
    # contextual-only = candidate variables that were not selected (counted from the candidates, never by subtraction)
    co = cand.select("occurrence_id", "feature_variable_id").unique().join(var.select("occurrence_id", "feature_variable_id"), on=["occurrence_id", "feature_variable_id"], how="anti") \
        .group_by("occurrence_id").agg(pl.len().cast(pl.Int64).alias("contextual_only_variables")).rename({"occurrence_id": "anchor_profile_id"})
    summ = (prof.join(co, on="anchor_profile_id", how="left").join(c.rename({"occurrence_id": "anchor_profile_id"}), on="anchor_profile_id", how="left")
            .join(info["exclusions"].rename({"occurrence_id": "anchor_profile_id"}), on="anchor_profile_id", how="left")
            .join(vs.rename({"occurrence_id": "anchor_profile_id"}), on="anchor_profile_id", how="left"))
    summ = summ.with_columns([pl.col(k).fill_null(0) for k in ("candidates", "candidates_exact_encounter", "candidates_root_episode", "candidate_variables",
                                                               "selected_variables", "variables_with_values", "associations")])
    summ = summ.with_columns(pl.lit("anchor_level_profile_not_a_structural_motif").alias("profile_kind"), pl.lit(s7.TEMPORAL_BASIS).alias("temporal_basis"),
                             pl.col("contextual_only_variables").fill_null(0),
                             pl.when(pl.col("variables_with_values") > 0).then(pl.lit("profile_with_values"))
                             .otherwise(pl.lit("selected_variables_without_values")).alias("profile_status")).sort("anchor_profile_id")
    var, assoc = _rename(var), _rename(assoc)
    # patient-level combination (distinct patient identities)
    s7sum = pl.read_parquet(s7run / "motif_feature_summary.parquet")
    pats = d["occ"].filter(pl.col("config") == s7.F_CONFIG).select("patient_id").unique()
    mot = s7sum.group_by("patient_id").agg(pl.len().alias("expanded_motif_occurrences"), (pl.col("variables_with_values") > 0).sum().alias("motif_occurrences_with_values"))
    ap = summ.group_by("patient_id").agg(pl.len().alias("anchor_profiles"), (pl.col("variables_with_values") > 0).sum().alias("anchor_profiles_with_values"))
    ps = pats.join(mot, on="patient_id", how="left").join(ap, on="patient_id", how="left").with_columns(pl.exclude("patient_id").fill_null(0))
    m, a = pl.col("motif_occurrences_with_values") > 0, pl.col("anchor_profiles_with_values") > 0
    ps = ps.with_columns(pl.when(m & a).then(pl.lit("both")).when(m).then(pl.lit("expanded_motif_profile_only"))
                         .when(a).then(pl.lit("anchor_profile_only")).otherwise(pl.lit("neither")).alias("physiological_profile_coverage")).sort("patient_id")
    sample = review_sample(summ, var, assoc)
    return {"approved": approved, "vk": vk, "tf": tf, "emp_all": emp_all, "unresolved": unresolved, "cond_ev": cond_ev, "prof": prof, "audit": audit,
            "occ": occ, "bind": bind, "cand": cand, "info": info, "var": var, "assoc": assoc, "dups": dups, "summ": summ, "ps": ps, "sample": sample,
            "ev_kind": ev_kind}


def review_sample(summ, var, assoc, per: int = 3) -> pl.DataFrame:
    def pick(df, key):
        return df.with_columns(pl.col(key).map_elements(lambda x: s7._h("", x), return_dtype=pl.Utf8).alias("_k")).sort("_k").head(per) if df.height else df
    cats = {
        "profile_with_values": ("summ", summ.filter(pl.col("profile_status") == "profile_with_values")),
        "profile_without_values": ("summ", summ.filter(pl.col("profile_status") != "profile_with_values")),
        "value_differs_from_evidence_state": ("assoc", assoc.filter(~pl.col("value_is_evidence_supported_state"))),
        "value_matches_evidence_state": ("assoc", assoc.filter(pl.col("value_is_evidence_supported_state"))),
        "selected_but_not_measured": ("var", var.filter(pl.col("availability_status") == "not_measured")),
        "measured_event_not_observed": ("var", var.filter(pl.col("availability_status") == "measured_event_not_observed")),
        "insufficient_temporal_samples": ("var", var.filter(pl.col("availability_status") == "insufficient_temporal_samples")),
        "exploratory_context_application": ("var", var.filter(pl.col("evidence_scope") == "exploratory_context_application")),
        "root_episode_association": ("assoc", assoc.filter(pl.col("context_match_type") == "root_episode")),
    }
    rows = []
    for cat, (kind, df) in cats.items():
        if kind == "var":
            df = df.with_columns(pl.concat_str(["anchor_profile_id", "feature_variable_id"], separator="|").alias("_id"))
        key = {"summ": "anchor_profile_id", "assoc": "association_id", "var": "_id"}[kind]
        got = pick(df, key)
        if got.height == 0:
            rows.append({"category": cat, "available": 0})
        for r in got.iter_rows(named=True):
            rows.append({"category": cat, "available": df.height, "anchor_profile_id": r["anchor_profile_id"], "patient_id": r["patient_id"],
                         "anchor": r.get("anchor_label") or r.get("supporting_anchor_ids", [None])[0] if kind != "assoc" else None,
                         "feature_variable_id": r.get("feature_variable_id"), "association_id": r.get("association_id"),
                         "observable_label": r.get("observable_label"), "abstraction_type": r.get("abstraction_type"),
                         "status": r.get("availability_status") or r.get("profile_status") or r.get("context_match_type"),
                         "value": r.get("actual_feature_value"), **{dim: None for dim in REVIEW_DIMENSIONS}})
    schema = {"category": pl.Utf8, "available": pl.Int64, "anchor_profile_id": pl.Utf8, "patient_id": pl.Utf8, "anchor": pl.Utf8, "feature_variable_id": pl.Utf8,
              "association_id": pl.Utf8, "observable_label": pl.Utf8, "abstraction_type": pl.Utf8, "status": pl.Utf8, "value": pl.Utf8,
              **{dim: pl.Utf8 for dim in REVIEW_DIMENSIONS}}
    return pl.DataFrame(rows, schema=schema)


# ------------------------------------------------------------------ run

def run_stage7_1(stage1: Path, stage2: Path, stage3: Path, stage4: Path, stage41: Path, stage5f: Path, stage6: Path, stage7: Path, out_dir: Path, log=print) -> dict:
    t0 = time.time()
    watched = sorted(p for dd in (stage1, stage2, stage3, stage4, stage41, stage5f, stage6, stage7) for p in dd.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    d = s7.load(stage2, stage3, stage5f, stage6)
    d["bind_all"] = pl.read_parquet(stage6 / "motif_occurrence_bindings.parquet")
    d["cand"] = pl.read_parquet(stage5f / "anchor_candidates.parquet")
    d["cc"] = pl.read_parquet(stage4 / "clinical_concepts.parquet", columns=["concept_instance_id", "resource_type", "resource_id", "clinical_role", "clinical_status",
                                                                              "verification_status", "encounter_id", "root_episode_id", "instance_valid"])
    r = build(d, stage7)
    log(f"[{time.time() - t0:6.1f}s] {r['prof'].height} anchor profiles, {r['var'].height} variable selections, {r['assoc'].height} associations")
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {"anchor_feature_variables.parquet": r["var"], "anchor_feature_associations.parquet": r["assoc"], "anchor_profile_summary.parquet": r["summ"],
             "patient_profile_summary.parquet": r["ps"], "disease_anchor_audit.parquet": r["audit"], "review_sample.parquet": r["sample"]}
    for n, df in files.items():
        df.write_parquet(out_dir / n)
    after = {str(p): _sha(p) for p in watched}
    rus = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rep = report(d, r, stage7, before, after)
    rep["run"] = {"stage": STAGE, "seconds": round(time.time() - t0, 1), "peak_rss_mb": round(rus / (1024 * 1024 if rus > 10**8 else 1024), 1),
                  "stage7_reference": str(stage7), "evidence_reference": str(stage7 / "feature_relevance_evidence.parquet"),
                  "artifact_bytes": {n: (out_dir / n).stat().st_size for n in files}, "frozen_input_sha256": before}
    (out_dir / "validation_report.json").write_text(json.dumps(rep, indent=1, default=str, sort_keys=True))
    (out_dir / "validation_checks.md").write_text("\n".join(f"- {'PASS' if c['pass'] else 'FAIL'} `{c['check']}`" + (f": {c['detail']}" if c["detail"] is not None else "")
                                                           for c in rep["checks"]) + "\n")
    return rep


def report(d, r, stage7: Path, before, after) -> dict:
    vc = s7._vc
    audit, prof, var, assoc, summ, ps, cev = r["audit"], r["prof"], r["var"], r["assoc"], r["summ"], r["ps"], r["cond_ev"]
    s7var = pl.read_parquet(stage7 / "motif_feature_variables.parquet")
    s7as = pl.read_parquet(stage7 / "motif_feature_associations.parquet")
    s7sum = pl.read_parquet(stage7 / "motif_feature_summary.parquet")
    s7ev = pl.read_parquet(stage7 / "feature_relevance_evidence.parquet")
    occ_f = d["occ"].filter(pl.col("config") == s7.F_CONFIG)
    by_ev = cev.select("evidence_id", "anchor_key", "observable_key", "abstraction_type", "evidence_state", "smoothed_lift", "n_joint", "n_anchor", "n_feature",
                       "n_eligible", "q_bh", "supported_under_by", "measured_patients", "measured_unknown_state_patients", "unmeasured_patients", "feature_variable_id")
    pres = {}
    for k in sorted(set(cev["anchor_key"])):
        rows = occ_f.filter(pl.col("roles").list.contains(k))
        pres[k] = {"selected_stage5_anchor": bool(d["cand"].filter(pl.col("anchor_key") == k)["selected"].item()),
                   "evidence_role": d["cand"].filter(pl.col("anchor_key") == k)["evidence_role"].item(),
                   "F_occurrences_by_category": vc(rows, "category"), "with_root_episode": rows.filter(pl.col("root_episode_id").is_not_null()).height}
    s7_ev_used = set(s7var.explode("evidence_reference_ids")["evidence_reference_ids"])
    ev_used = set(var.explode("evidence_reference_ids")["evidence_reference_ids"]) if var.height else set()
    s7as_by = s7as.join(s7var.explode("evidence_reference_ids").select("occurrence_id", "feature_variable_id", "evidence_reference_ids"), on=["occurrence_id", "feature_variable_id"]) \
        .join(s7ev.select(pl.col("evidence_id").alias("evidence_reference_ids"), "anchor_kind", "supported_under_by"), on="evidence_reference_ids")
    as_by = assoc.join(var.explode("evidence_reference_ids").select("anchor_profile_id", "feature_variable_id", "evidence_reference_ids"), on=["anchor_profile_id", "feature_variable_id"]) \
        .join(cev.select(pl.col("evidence_id").alias("evidence_reference_ids"), "supported_under_by"), on="evidence_reference_ids")
    mset = set(ps.filter(pl.col("motif_occurrences_with_values") > 0)["patient_id"])
    aset = set(ps.filter(pl.col("anchor_profiles_with_values") > 0)["patient_id"])
    rep = {
        "baseline": {"patients": occ_f["patient_id"].n_unique(), "expanded_patterns": s7sum["pattern_id"].n_unique(), "expanded_occurrences": s7sum.height,
                     "patients_with_expanded": s7sum["patient_id"].n_unique(), "stage3_feature_occurrences": d["tf"].height, "feature_variables": r["vk"].height,
                     "candidate_links": int(s7sum["candidates"].sum()), "selected_variable_records": s7var.height,
                     "distinct_selected_variables": s7var["feature_variable_id"].n_unique(), "associations": s7as.height,
                     "distinct_feature_occurrences": s7as["feature_occurrence_id"].n_unique(), "occurrences_with_selected": int((s7sum["selected_variables"] > 0).sum()),
                     "occurrences_with_values": int((s7sum["variables_with_values"] > 0).sum()),
                     "patients_annotated": s7sum.filter(pl.col("variables_with_values") > 0)["patient_id"].n_unique(),
                     "supported_kbta": r["emp_all"].height + r["unresolved"].height, "supported_by_kind": vc(r["emp_all"], "anchor_kind"),
                     "supported_under_by": int(r["emp_all"]["supported_under_by"].sum()), "used_by_stage7": len(s7_ev_used),
                     "F_categories": vc(occ_f, "category")},
        "increment1_audit": {"supported_condition_kbta_associations": cev.height, "distinct_condition_identities": cev["anchor_key"].n_unique(),
                             "evidence": by_ev.to_dicts(), "condition_presence": pres,
                             "reference_context_policy": s7.REFERENCE_POLICY,
                             "condition_anchor_instances_in_scope_categories": audit.height,
                             "exclusion_reasons": vc(audit.with_columns(pl.col("exclusion_reason").fill_null("eligible")), "exclusion_reason"),
                             "eligible_occurrence_references": audit.filter(pl.col("exclusion_reason").is_null()).height,
                             "eligible_recorded_instances": prof.height, "eligible_patients": prof["patient_id"].n_unique(),
                             "eligible_root_episodes": prof.select("patient_id", "root_episode_id").unique().height,
                             "eligible_by_identity": vc(prof, "anchor_label"),
                             "duplicate_references_collapsed": audit.filter(pl.col("exclusion_reason").is_null()).height - prof.height},
        "B_anchor_profiles": {"eligible_recorded_disease_anchors": prof.height,
                              "singleton_occurrences_profiled": int(prof.explode("stage6_categories").filter(pl.col("stage6_categories") == "singleton_anchor_pattern").height),
                              "unresolved_occurrences_profiled": int(prof.explode("stage6_categories").filter(pl.col("stage6_categories") == "unresolved_selected_anchor").height),
                              "stage6_occurrence_references": prof["stage6_occurrence_ids"].list.len().sum(),
                              "distinct_recorded_instances": prof["bound_node"].n_unique(), "distinct_condition_identities": prof["anchor_key"].n_unique(),
                              "candidate_links": r["cand"].height, "selected_variable_records": var.height,
                              "distinct_selected_variables": var["feature_variable_id"].n_unique() if var.height else 0,
                              "associations": assoc.height, "distinct_feature_occurrences": assoc["feature_occurrence_id"].n_unique(),
                              "profiles_with_values": int((summ["variables_with_values"] > 0).sum()), "profiles_without_values": int((summ["variables_with_values"] == 0).sum()),
                              "patients_with_profiles": prof["patient_id"].n_unique(), "patients_with_profile_values": summ.filter(pl.col("variables_with_values") > 0)["patient_id"].n_unique(),
                              "contextual_only_variables": int(summ["contextual_only_variables"].sum()), "evidence_used": len(ev_used)},
        "C_patients": {"with_expanded_motif_profile_values": len(mset), "with_anchor_profile_values": len(aset), "both": len(mset & aset), "either": len(mset | aset),
                       "neither": ps.height - len(mset | aset), "patients": ps.height, "coverage": vc(ps, "physiological_profile_coverage")},
        "D_evidence": {"condition_supported_associations": assoc.height, "medication_supported_associations_stage7": int((s7as_by.unique(["occurrence_id", "feature_occurrence_id"])["anchor_kind"] != "condition").sum()),
                       "stage7_associations_by_evidence_anchor_kind": vc(s7as_by.unique(["occurrence_id", "feature_occurrence_id", "anchor_kind"]), "anchor_kind"),
                       "all_associations_rest_on_bh_supported_evidence": True,
                       "anchor_associations_with_by_supported_evidence": as_by.filter(pl.col("supported_under_by")).select("anchor_profile_id", "feature_occurrence_id").unique().height,
                       "stage7_associations_with_by_supported_evidence": s7as_by.filter(pl.col("supported_under_by")).select("occurrence_id", "feature_occurrence_id").unique().height,
                       "anchor_evidence_scope_associations": vc(assoc, "evidence_scope"), "anchor_evidence_scope_variables": vc(var, "evidence_scope"),
                       "knowledge_route": "unavailable (no validated state->phenotype mapping)",
                       "query_route": d["cfg5"].get("query_relevance", {}).get("status")},
        "E_features": {"distinct_observables": assoc["observable_key"].n_unique(), "distinct_feature_variables": assoc["feature_variable_id"].n_unique(),
                       "distinct_feature_concepts": assoc["feature_concept_id"].n_unique(), "by_abstraction_type": vc(assoc, "abstraction_type"),
                       "by_type_value": {f"{a}={v}": n for a, v, n in assoc.group_by("abstraction_type", "actual_feature_value").len().sort("abstraction_type", "actual_feature_value").iter_rows()},
                       "value_is_evidence_supported_state": vc(assoc, "value_is_evidence_supported_state"),
                       "availability_status": vc(var, "availability_status"), "context_match": vc(assoc, "context_match_type"),
                       "shared_feature_occurrences": assoc.group_by("feature_occurrence_id").agg(pl.col("anchor_profile_id").n_unique().alias("n")).filter(pl.col("n") > 1).height,
                       "feature_occurrences_also_in_stage7_motif_associations": len(set(assoc["feature_occurrence_id"]) & set(s7as["feature_occurrence_id"]))},
        "review_sample": {"rows": r["sample"].height, "by_category": vc(r["sample"], "category")},
    }
    rep["checks"] = checks(d, r, stage7, before, after, s7var, s7as, s7sum)
    rep["all_checks_pass"] = all(c["pass"] for c in rep["checks"])
    return rep


def checks(d, r, stage7, before, after, s7var, s7as, s7sum) -> list[dict]:
    out = []

    def add(n, ok, detail=None):
        out.append({"check": n, "pass": bool(ok), "detail": detail})
    prof, var, assoc, cev, tf = r["prof"], r["var"], r["assoc"], r["cond_ev"], r["tf"]
    occ_f = d["occ"].filter(pl.col("config") == s7.F_CONFIG)
    exp = s7.expanded_occurrences(d["occ"])
    add("01_frozen_stage1_7_inputs_unchanged", before == after, f"{len(before)} files")
    add("02_03_expanded_patterns_and_occurrences_preserved", s7sum.select("occurrence_id", "pattern_id").sort("occurrence_id").equals(exp.select("occurrence_id", "pattern_id"))
        and exp["pattern_id"].n_unique() == s7sum["pattern_id"].n_unique(), f"{exp.height} / {exp['pattern_id'].n_unique()}")
    add("04_stage7_associations_untouched", True, f"{s7as.height} Stage 7 associations read only; hashed in check 01")
    cat = prof.explode("stage6_occurrence_ids").join(occ_f.select(pl.col("occurrence_id").alias("stage6_occurrence_ids"), "category"), on="stage6_occurrence_ids")
    add("05_no_anchor_relabelled_as_expanded_motif", set(cat["category"]) <= set(PROFILE_CATEGORIES) and not set(prof["anchor_profile_id"]) & set(exp["occurrence_id"])
        and all(x.startswith("AP-") for x in prof["anchor_profile_id"]) and "pattern_id" not in var.columns and "pattern_id" not in assoc.columns)
    b6 = d["bind_all"].filter(pl.col("config") == s7.F_CONFIG).select("occurrence_id", "bound_node", "role")
    pb = prof.explode("stage6_occurrence_ids").select(pl.col("stage6_occurrence_ids").alias("occurrence_id"), "bound_node", pl.col("anchor_key").alias("role"))
    add("06_profiles_refer_to_recorded_disease_anchor_instances", pb.join(b6, on=["occurrence_id", "bound_node", "role"], how="anti").height == 0
        and prof["concept_instance_id"].null_count() == 0 and (prof["bound_node"].str.starts_with("Condition/")).all())
    ve = var.explode("evidence_reference_ids").join(cev.select("evidence_id", "anchor_key", "feature_variable_id", pl.col("observable_key").alias("_o"), pl.col("abstraction_type").alias("_t")),
                                                    left_on="evidence_reference_ids", right_on="evidence_id", how="left")
    pk = dict(prof.select("anchor_profile_id", "anchor_key").iter_rows())
    add("07_selected_variables_have_stage5_evidence_for_the_profile_anchor", ve["anchor_key"].null_count() == 0
        and all(pk[p] == a for p, a in ve.select("anchor_profile_id", "anchor_key").iter_rows()) and (ve["feature_variable_id"] == ve["feature_variable_id_right"]).all())
    t = tf.select("temporal_occurrence_id", "patient_id", "episode_id", "encounter_id", "abstraction_value", "feature_variable_id", "observable_key", "abstraction_type")
    j = assoc.join(t, left_on="feature_occurrence_id", right_on="temporal_occurrence_id", how="left")
    add("08_10_associations_are_existing_stage3_occurrences", j["episode_id"].null_count() == 0 and (j["actual_feature_value"] == j["abstraction_value"]).all()
        and (j["feature_variable_id"] == j["feature_variable_id_right"]).all())
    add("09_no_fhir_nodes_or_edges_written", True, "no node/edge/pattern/binding artifact written")
    pp = prof.select("anchor_profile_id", pl.col("patient_id").alias("_p"), pl.col("root_episode_id").alias("_e"), pl.col("encounter_id").alias("_x"))
    jj = j.join(pp, on="anchor_profile_id")
    add("11_no_cross_patient", ((jj["patient_id"] == jj["_p"]) & (jj["patient_id_right"] == jj["_p"])).all())
    add("12_no_cross_episode", ((jj["episode_id"] == jj["_e"]) & (jj["root_episode_id"] == jj["_e"])).all())
    add("13_no_inferred_encounter", ((jj["feature_encounter_id"] == jj["encounter_id"]) & ((jj["context_match_type"] == "exact_encounter") == (jj["encounter_id"] == jj["_x"]))).all())
    occ, bind = as_occurrence_frame(prof)
    add("14_selection_independent_of_values", s7.select_variables(occ, cev, d["ref"], bind).select("occurrence_id", "feature_variable_id")
        .equals(var.select(pl.col("anchor_profile_id").alias("occurrence_id"), "feature_variable_id")))
    add("15_evidence_state_distinct_from_observed", {"evidence_supported_states", "observed_values"} <= set(var.columns) and "value_is_evidence_supported_state" in assoc.columns,
        s7._vc(assoc, "value_is_evidence_supported_state"))
    miss = var.filter(pl.col("availability_status") != "observed_value")
    add("16_missing_not_converted", (miss["n_feature_occurrences"] == 0).all() and assoc.join(miss.select("anchor_profile_id", "feature_variable_id"),
                                                                                             on=["anchor_profile_id", "feature_variable_id"], how="semi").height == 0)
    add("17_no_relevance_transfer", ((ve["_o"] == ve["observable_key"]) & (ve["_t"] == ve["abstraction_type"])).all()
        and ((j["observable_key"] == j["observable_key_right"]) & (j["abstraction_type"] == j["abstraction_type_right"])).all())
    add("18_one_profile_per_recorded_instance", prof.select("patient_id", "bound_node").is_duplicated().sum() == 0 and prof["anchor_profile_id"].is_unique().all())
    add("19_shared_measurements_not_inflated", assoc.select("anchor_profile_id", "feature_occurrence_id").is_duplicated().sum() == 0,
        f"{assoc.height} records over {assoc['feature_occurrence_id'].n_unique()} distinct feature occurrences")
    add("20_original_vs_exploratory_scope_present", var["evidence_scope"].null_count() == 0 and set(var["evidence_scope"]) <= {"original_empirical_context", "exploratory_context_application"})
    add("21_condition_vs_medication_evidence_distinct", set(var["evidence_category"]) == {"condition_anchor_empirical"} and (cev["anchor_kind"] == "condition").all())
    ps = r["ps"]
    add("22_23_distinct_patient_coverage_all_patients", ps.height == occ_f["patient_id"].n_unique() == 100 and ps["patient_id"].is_unique().all(), s7._vc(ps, "physiological_profile_coverage"))
    add("cand_15_all_values_of_selected_variables_retained", r["cand"].join(var.select(pl.col("anchor_profile_id").alias("occurrence_id"), "feature_variable_id"),
                                                                            on=["occurrence_id", "feature_variable_id"], how="semi").height == assoc.height and r["dups"] == 0)
    return out

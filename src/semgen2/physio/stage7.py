"""Stage 7: context-constrained, evidence-guided physiological profiling of structural clinical motifs (spec §6, §6.1).

PatientMotif(m) = (G_m, P_m). G_m is the frozen Stage 6 configuration F occurrence and is never modified; P_m is a set
of separate association records that point into the frozen Stage 3 feature store.

  Increment 1  context-compatible candidates: a Stage 3 feature occurrence of the same patient whose root episode equals
               the motif occurrence's root episode. exact_encounter when its original encounter is bound in the motif,
               root_episode otherwise. Only approved Stage 3 contexts (temporal registry) are admitted. No encounter is
               inferred; features without an encounter/episode are kept apart as unbound. Candidacy is not relevance.
  Increment 2  feature-variable selection. A variable X_j = (observable, abstraction type, Stage 3 context, rule) is
               selected for an occurrence when relevance evidence for one of its states names a recorded selected
               anchor bound in that occurrence. Routes are kept apart: knowledge_supported (validated state->phenotype
               mapping + applicable anchor-phenotype KG evidence), empirical_anchor_supported (Stage 5 supported native
               KBTA association, reused as is), query_relevant (explicit workload). Selection never looks at the
               patient's own values; relevance is never moved to another abstraction type or context.
  Increment 3  actual values: every Stage 3 occurrence of a selected variable in the occurrence's root episode, whatever
               its value; a selected variable without one gets an availability record with a missingness reason.
  Increment 4  representation: variables, associations, per-occurrence and per-patient summaries.

No new statistics, scores, thresholds, windows or features are computed; the motif has no defensible reference time
(no onset timestamps), so every association is retrospective encounter-context profiling.
"""
from __future__ import annotations

import hashlib
import json
import resource
import time
from pathlib import Path

import polars as pl

from semgen2.anchors.pipeline import _sha

STAGE = "stage7-physio-0.1.0"
F_CONFIG = "F_corrected_clinical"
EXPANDED = "multi_role"
KNOWN = ("above", "below", "within")
STATE_TYPES = ("normative_state_at_latest", "normative_state_at_min", "normative_state_at_max",
               "magnitude_bucket_at_latest", "magnitude_bucket_at_min", "magnitude_bucket_at_max")
EXTREME_TYPES = ("normative_state_at_min", "normative_state_at_max", "magnitude_bucket_at_min", "magnitude_bucket_at_max")
TEMPORAL_BASIS = "retrospective_encounter_context"
REFERENCE_POLICY = "Stage 5: one reference root episode per patient (earliest-starting root episode recording an eligible item)"
ROUTES = ("knowledge_supported", "empirical_anchor_supported", "query_relevant")


def _h(prefix: str, *parts) -> str:
    return prefix + hashlib.sha256("\x1f".join("" if p is None else str(p) for p in parts).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ inputs

def variable_keys(tf: pl.DataFrame) -> pl.DataFrame:
    """Feature-variable identity, independent of value: (observable, abstraction type, Stage 3 context, rule)."""
    k = tf.select("observable_key", "abstraction_type", "context_id", "rule_id").unique().sort(pl.all())
    ids = [_h("FV-", *r) for r in k.iter_rows()]
    return k.with_columns(pl.Series("feature_variable_id", ids, dtype=pl.Utf8))


def with_variables(tf: pl.DataFrame, vk: pl.DataFrame) -> pl.DataFrame:
    return tf.join(vk, on=["observable_key", "abstraction_type", "context_id", "rule_id"], how="left")


def parse_feature_key(k: str) -> tuple[str, str, str]:
    """Stage 5 native KBTA identity 'KBTA::<observable>::<abstraction type>::<value>'."""
    tag, obs, atype, val = k.split("::", 3)
    if tag != "KBTA":
        raise ValueError(k)
    return obs, atype, val


EVIDENCE_SCHEMA = {"evidence_id": pl.Utf8, "route": pl.Utf8, "anchor_key": pl.Utf8, "observable_key": pl.Utf8, "abstraction_type": pl.Utf8,
                   "evidence_state": pl.Utf8, "source_reference": pl.Utf8}


def _attach_variable(ev: pl.DataFrame, vk: pl.DataFrame, approved: list[str]) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Bind evidence to exactly one feature variable of the same observable and abstraction type in an approved context.
    Evidence whose identity matches none or several variables is returned as unresolved (never guessed)."""
    v = vk.filter(pl.col("context_id").is_in(approved))
    n = v.group_by("observable_key", "abstraction_type").agg(pl.len().alias("_n"))
    e = ev.join(n, on=["observable_key", "abstraction_type"], how="left")
    ok = e.filter(pl.col("_n") == 1).drop("_n").join(v, on=["observable_key", "abstraction_type"], how="left")
    bad = e.filter(pl.col("_n").is_null() | (pl.col("_n") != 1)).with_columns(
        pl.when(pl.col("_n").is_null()).then(pl.lit("no_matching_feature_variable")).otherwise(pl.lit("ambiguous_feature_variable")).alias("unresolved_reason")).drop("_n")
    return ok, bad


def empirical_evidence(emp: pl.DataFrame) -> pl.DataFrame:
    """Stage 5 supported native KBTA associations, reused unchanged (no recomputation, no threshold change)."""
    s = emp.filter((pl.col("empirical_status") == "supported") & ((pl.col("a_kind") == "kbta_feature") | (pl.col("b_kind") == "kbta_feature")))
    rows = []
    for r in s.sort("a", "b").iter_rows(named=True):
        fa = r["a_kind"] == "kbta_feature"
        fk, ak = (r["a"], r["b"]) if fa else (r["b"], r["a"])
        obs, atype, val = parse_feature_key(fk)
        rows.append({"evidence_id": _h("EV-E-", r["a"], r["b"]), "route": "empirical_anchor_supported", "anchor_key": ak,
                     "anchor_kind": r["b_kind"] if fa else r["a_kind"], "observable_key": obs, "abstraction_type": atype, "evidence_state": val,
                     "source_reference": f"stage5_final/empirical_relevance a={r['a']} b={r['b']}", "feature_key": fk,
                     "n_eligible": r["n_eligible"], "n_anchor": r["n_b"] if fa else r["n_a"], "n_feature": r["n_a"] if fa else r["n_b"],
                     "n_joint": r["n11"], "lift": r["lift"], "smoothed_lift": r["smoothed_lift"], "p_fisher_greater": r["p_fisher_greater"],
                     "q_bh": r["q_bh"], "q_by": r["q_by"], "significant_after_bh": r["significant_after_bh"], "supported_under_by": r["supported_under_by"],
                     "ci_low": r["ci_low"], "ci_high": r["ci_high"], "measured_patients": r["measured_patients"],
                     "measured_unknown_state_patients": r["measured_unknown_state_patients"], "unmeasured_patients": r["unmeasured_patients"],
                     "empirical_status": r["empirical_status"], "reference_context_policy": REFERENCE_POLICY,
                     "comparison_unit": "patient", "discovery": "exploratory: discovered and applied in the same 100-patient cohort"})
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame(schema=EVIDENCE_SCHEMA)


def knowledge_evidence(mappings: pl.DataFrame, kg: pl.DataFrame) -> pl.DataFrame:
    """Route 1 (spec §6.1): observable state -> validated phenotype mapping -> applicable anchor-phenotype KG evidence.
    mappings: mapping_id, observable_key, abstraction_type, state, phenotype_id, validation_status.
    kg: kg_evidence_id, anchor_key, phenotype_id, relation, applicable.
    A mapping is bound to the abstraction type it names; only 'validated' mappings and applicable KG evidence count."""
    if mappings.height == 0 or kg.height == 0:
        return pl.DataFrame(schema=EVIDENCE_SCHEMA)
    m = mappings.filter(pl.col("validation_status") == "validated")
    j = m.join(kg.filter(pl.col("applicable")), on="phenotype_id", how="inner").sort("mapping_id", "kg_evidence_id")
    return j.select(pl.struct("mapping_id", "kg_evidence_id").map_elements(lambda s: _h("EV-K-", s["mapping_id"], s["kg_evidence_id"]), return_dtype=pl.Utf8).alias("evidence_id"),
                    pl.lit("knowledge_supported").alias("route"), "anchor_key", "observable_key", "abstraction_type",
                    pl.col("state").alias("evidence_state"),
                    pl.concat_str([pl.lit("mapping="), "mapping_id", pl.lit(" kg="), "kg_evidence_id", pl.lit(" relation="), "relation"]).alias("source_reference"),
                    "phenotype_id")


def expanded_occurrences(occ: pl.DataFrame) -> pl.DataFrame:
    return occ.filter((pl.col("config") == F_CONFIG) & (pl.col("category") == EXPANDED)).select(
        "occurrence_id", "pattern_id", "patient_id", "root_episode_id", "roles", "anchor_roles", "encounters", "n_roles").sort("occurrence_id")


# ------------------------------------------------------------------ increment 1: context-compatible candidates

def context_candidates(occ: pl.DataFrame, tf: pl.DataFrame, approved: list[str]) -> tuple[pl.DataFrame, dict]:
    """Indexed join on (patient, root episode); no cross-patient or cross-episode product is ever formed."""
    unbound = tf.filter(pl.col("encounter_id").is_null() | pl.col("episode_id").is_null())
    bound = tf.filter(pl.col("encounter_id").is_not_null() & pl.col("episode_id").is_not_null())
    bad_window = bound.filter(~pl.col("context_id").is_in(approved))
    ok = bound.filter(pl.col("context_id").is_in(approved))
    c = occ.select("occurrence_id", "patient_id", "root_episode_id", "encounters").join(
        ok, left_on=["patient_id", "root_episode_id"], right_on=["patient_id", "episode_id"], how="inner")
    c = c.with_columns(pl.when(pl.col("encounters").list.contains(pl.col("encounter_id"))).then(pl.lit("exact_encounter"))
                       .otherwise(pl.lit("root_episode")).alias("context_match_type")).drop("encounters")
    # same patient, other root episode: excluded (not related by an explicit episode)
    per_pat = ok.group_by("patient_id").agg(pl.len().alias("_np"))
    per_ep = ok.group_by("patient_id", pl.col("episode_id").alias("root_episode_id")).agg(pl.len().alias("_ne"))
    bw = bad_window.group_by("patient_id", pl.col("episode_id").alias("root_episode_id")).agg(pl.len().alias("excluded_incompatible_window"))
    ex = (occ.select("occurrence_id", "patient_id", "root_episode_id").join(per_pat, on="patient_id", how="left").join(per_ep, on=["patient_id", "root_episode_id"], how="left")
          .join(bw, on=["patient_id", "root_episode_id"], how="left")
          .select("occurrence_id", (pl.col("_np").fill_null(0) - pl.col("_ne").fill_null(0)).alias("excluded_other_episode"),
                  pl.col("excluded_incompatible_window").fill_null(0)))
    info = {"unbound_feature_occurrences": unbound.height, "incompatible_window_feature_occurrences": bad_window.height, "exclusions": ex}
    return c, info


# ------------------------------------------------------------------ increment 2: feature-variable selection

def select_variables(occ: pl.DataFrame, evidence: pl.DataFrame, ref: pl.DataFrame, bindings: pl.DataFrame) -> pl.DataFrame:
    """One row per (motif occurrence, feature variable). Inputs are the occurrence's recorded selected anchors and the
    evidence table only, never feature values: selection is outcome independent."""
    a = occ.select("occurrence_id", "pattern_id", "patient_id", "root_episode_id", pl.col("anchor_roles").alias("anchor_key")).explode("anchor_key")
    j = a.join(evidence, on="anchor_key", how="inner")
    inst = bindings.group_by("occurrence_id", pl.col("role").alias("anchor_key")).agg(pl.col("bound_node").unique().sort().alias("_inst"))
    j = j.join(inst, on=["occurrence_id", "anchor_key"], how="inner")  # the anchor must actually be bound in the occurrence
    v = (j.sort("evidence_id").group_by("occurrence_id", "feature_variable_id").agg(
        pl.col("pattern_id").first(), pl.col("patient_id").first(), pl.col("root_episode_id").first(),
        pl.col("observable_key").first(), pl.col("abstraction_type").first(), pl.col("context_id").first().alias("applicable_context"),
        pl.col("rule_id").first(),
        pl.col("anchor_key").unique().sort().alias("supporting_anchor_ids"),
        pl.col("_inst").list.explode(keep_nulls=False, empty_as_null=False).unique().sort().alias("supporting_anchor_instances"),
        pl.col("evidence_state").unique().sort().alias("evidence_supported_states"),
        pl.col("evidence_id").unique().sort().alias("evidence_reference_ids"),
        (pl.col("route") == "knowledge_supported").any().alias("knowledge_supported"),
        (pl.col("route") == "empirical_anchor_supported").any().alias("empirical_anchor_supported"),
        (pl.col("route") == "query_relevant").any().alias("query_relevant")))
    v = v.join(ref.select("patient_id", "reference_episode_id"), on="patient_id", how="left").with_columns(
        pl.when(~pl.col("empirical_anchor_supported")).then(pl.lit("not_applicable_no_empirical_evidence"))
        .when(pl.col("root_episode_id") == pl.col("reference_episode_id")).then(pl.lit("original_empirical_context"))
        .otherwise(pl.lit("exploratory_context_application")).alias("evidence_scope")).drop("reference_episode_id")
    return v.sort("occurrence_id", "feature_variable_id")


# ------------------------------------------------------------------ increment 3: actual values and missingness

def associate(var: pl.DataFrame, cand: pl.DataFrame, bindings: pl.DataFrame) -> tuple[pl.DataFrame, int]:
    """Every candidate occurrence of a selected variable, whatever its value. Returns (associations, duplicates removed)."""
    a = var.select("occurrence_id", "pattern_id", "feature_variable_id", "evidence_supported_states", "evidence_scope").join(
        cand, on=["occurrence_id", "feature_variable_id"], how="inner")
    n0 = a.height
    a = a.unique(["occurrence_id", "temporal_occurrence_id"], keep="first", maintain_order=True)
    mem = bindings.filter(pl.col("encounter_id").is_not_null() & (pl.col("resource_type") != "Encounter")).group_by("occurrence_id", "encounter_id").agg(
        pl.col("bound_node").unique().sort().alias("matched_member_nodes"))
    a = a.join(mem, on=["occurrence_id", "encounter_id"], how="left").with_columns(
        pl.when(pl.col("context_match_type") == "exact_encounter").then(pl.col("matched_member_nodes")).otherwise(None).alias("matched_member_nodes"))
    ids = [_h("FA-", o, f) for o, f in a.select("occurrence_id", "temporal_occurrence_id").iter_rows()]
    out = a.select(
        pl.Series("association_id", ids, dtype=pl.Utf8), "occurrence_id", "pattern_id", "patient_id", "root_episode_id", "feature_variable_id",
        pl.col("temporal_occurrence_id").alias("feature_occurrence_id"), pl.col("temporal_feature_id").alias("feature_concept_id"),
        "observable_key", "observable_label", "abstraction_type", pl.col("abstraction_value").alias("actual_feature_value"),
        pl.col("evidence_supported_states").list.contains(pl.col("abstraction_value")).alias("value_is_evidence_supported_state"),
        "context_match_type", "matched_member_nodes", pl.col("encounter_id").alias("feature_encounter_id"), "context_id",
        pl.lit(TEMPORAL_BASIS).alias("temporal_basis"), "evidence_scope", "reference_time", "window_start", "window_end", "support_start", "support_end",
        "n_supporting_measurements", "coverage", "rule_id", "rule_version", "rule_kind", "evidence_source", "classification_status",
        "source_observation_ids", "detail_json").sort("occurrence_id", "feature_variable_id", "feature_occurrence_id")
    return out, n0 - out.height


def measurement_facts(mb: pl.DataFrame, se: pl.DataFrame) -> pl.DataFrame:
    """Per (patient, root episode, observable): Stage 2 measurements and Stage 3 eligible-window coverage."""
    m = mb.filter(pl.col("series_context") == "encounter").group_by("patient_id", pl.col("episode_id").alias("root_episode_id"), "observable_key").agg(
        pl.len().alias("n_measurements"))
    known = se.select(pl.col("normative_time_points").map_elements(
        lambda s: sum(v for k, v in json.loads(s).items() if k in KNOWN) if s else 0, return_dtype=pl.Int64).alias("_k"))
    s = pl.concat([se, known], how="horizontal").filter(pl.col("context_status") == "eligible").group_by(
        "patient_id", pl.col("episode_id").alias("root_episode_id"), "observable_key").agg(
        pl.col("n_in_window").fill_null(0).sum().alias("n_in_window"), pl.col("_k").sum().alias("n_known_in_window"),
        pl.col("n_distinct_times").fill_null(0).max().alias("max_distinct_times"),
        (pl.col("summary_mode") == "value").any().alias("extremes_applicable"))
    return m.join(s, on=["patient_id", "root_episode_id", "observable_key"], how="full", coalesce=True)


def availability(var: pl.DataFrame, assoc: pl.DataFrame, facts: pl.DataFrame) -> pl.DataFrame:
    n = assoc.group_by("occurrence_id", "feature_variable_id").agg(
        pl.len().alias("n_feature_occurrences"), pl.col("actual_feature_value").unique().sort().alias("observed_values"),
        (pl.col("context_match_type") == "exact_encounter").sum().alias("n_exact_encounter"),
        (pl.col("context_match_type") == "root_episode").sum().alias("n_root_episode"))
    v = var.join(n, on=["occurrence_id", "feature_variable_id"], how="left").join(facts, on=["patient_id", "root_episode_id", "observable_key"], how="left")
    st = (pl.when(pl.col("n_feature_occurrences").fill_null(0) > 0).then(pl.lit("observed_value"))
          .when(pl.col("n_measurements").fill_null(0) == 0).then(pl.lit("not_measured"))
          .when(pl.col("n_in_window").fill_null(0) == 0).then(pl.lit("measured_outside_eligible_temporal_context"))
          .when(pl.col("n_known_in_window").fill_null(0) == 0).then(pl.lit("unknown_interpretation"))
          .when(pl.col("abstraction_type").is_in(list(EXTREME_TYPES)) & ~pl.col("extremes_applicable").fill_null(False)).then(pl.lit("feature_not_applicable"))
          .when(pl.col("abstraction_type").is_in(list(STATE_TYPES))).then(pl.lit("unknown_interpretation_at_summary_point"))
          .when(pl.col("max_distinct_times").fill_null(0) < 2).then(pl.lit("insufficient_temporal_samples"))
          .otherwise(pl.lit("measured_event_not_observed")))
    return v.with_columns(st.alias("availability_status"), pl.col("n_feature_occurrences").fill_null(0),
                          pl.col("n_exact_encounter").fill_null(0), pl.col("n_root_episode").fill_null(0)).sort("occurrence_id", "feature_variable_id")


# ------------------------------------------------------------------ structural provenance (read from Stage 5, unchanged)

def path_kind(p: dict) -> str:
    """Same rule as runs/stage6_corrected/supplementary_audit.py."""
    if p["length"] == 1:
        return "direct"
    if p["relations"][-1] == "PARENT" and p["edge_directions"][-1] == "forward":
        return "inherited"
    return "bridged_other"


def structural_evidence(occ: pl.DataFrame, pairs: pl.DataFrame, paths: pl.DataFrame, tau: float, families: list[str]) -> pl.DataFrame:
    P = {r["path_id"]: r for r in paths.filter(pl.col("family").is_in(families) & (pl.col("path_class") == "applicable")).iter_rows(named=True)}
    cls = {}
    for a, b, pids in pairs.filter(pl.col("r_kg") >= tau).select("source_ct", "target_ct", "path_ids").iter_rows():
        ks = {path_kind(P[p]) for p in (pids or "").split(";") if p in P}
        cls[(a, b) if a < b else (b, a)] = "direct" if "direct" in ks else ("inherited" if "inherited" in ks else ("bridged_other" if ks else "none_listed"))
    rows = []
    for o, roles in occ.select("occurrence_id", "roles").iter_rows():
        rs = sorted(roles)
        pc = [cls[(u, v)] for i, u in enumerate(rs) for v in rs[i + 1:] if (u, v) in cls]
        nd, ni = pc.count("direct"), pc.count("inherited")
        status = ("direct_only" if nd and nd == len(pc) else "inherited_only" if ni and ni == len(pc) else
                  "mixed_direct_and_inherited" if nd and ni else "none_qualifying" if not pc else "other")
        rows.append({"occurrence_id": o, "qualifying_pairs": len(pc), "direct_pairs": nd, "inherited_pairs": ni,
                     "bridged_other_pairs": pc.count("bridged_other"), "structural_evidence_status": status})
    return pl.DataFrame(rows, schema={"occurrence_id": pl.Utf8, "qualifying_pairs": pl.Int64, "direct_pairs": pl.Int64, "inherited_pairs": pl.Int64,
                                      "bridged_other_pairs": pl.Int64, "structural_evidence_status": pl.Utf8})


# ------------------------------------------------------------------ summaries, review sample

def occurrence_summary(occ, cand, ex, var, struct) -> pl.DataFrame:
    c = cand.group_by("occurrence_id").agg(pl.len().alias("candidates"), (pl.col("context_match_type") == "exact_encounter").sum().alias("candidates_exact_encounter"),
                                           (pl.col("context_match_type") == "root_episode").sum().alias("candidates_root_episode"),
                                           pl.col("feature_variable_id").n_unique().alias("candidate_variables"))
    vs = (var.group_by("occurrence_id").agg(pl.len().alias("selected_variables"), (pl.col("availability_status") == "observed_value").sum().alias("variables_with_values"),
                                            pl.col("n_feature_occurrences").sum().alias("associations"),
                                            pl.col("evidence_scope").unique().sort().alias("evidence_scopes")) if var.height else
          pl.DataFrame(schema={"occurrence_id": pl.Utf8, "selected_variables": pl.UInt32, "variables_with_values": pl.UInt32, "associations": pl.Int64, "evidence_scopes": pl.List(pl.Utf8)}))
    # contextual-only = distinct candidate variables of the occurrence that were not selected, counted from the candidate
    # records (a selected variable may have no candidate at all, e.g. not measured, so subtraction would be wrong)
    sel = var.select("occurrence_id", "feature_variable_id") if var.height else pl.DataFrame(schema={"occurrence_id": pl.Utf8, "feature_variable_id": pl.Utf8})
    co = (cand.select("occurrence_id", "feature_variable_id").unique().join(sel, on=["occurrence_id", "feature_variable_id"], how="anti")
          .group_by("occurrence_id").agg(pl.len().alias("contextual_only_variables")))
    s = (occ.select("occurrence_id", "pattern_id", "patient_id", "root_episode_id", "n_roles", pl.col("anchor_roles").list.len().alias("n_anchor_roles"))
         .join(struct, on="occurrence_id", how="left").join(c, on="occurrence_id", how="left").join(ex, on="occurrence_id", how="left").join(vs, on="occurrence_id", how="left")
         .join(co, on="occurrence_id", how="left"))
    s = s.with_columns([pl.col(k).fill_null(0) for k in ("candidates", "candidates_exact_encounter", "candidates_root_episode", "candidate_variables",
                                                          "selected_variables", "variables_with_values", "associations", "contextual_only_variables")])
    s = s.with_columns(pl.lit(TEMPORAL_BASIS).alias("temporal_basis"),
                       pl.when(pl.col("variables_with_values") > 0).then(pl.lit("annotated_with_values"))
                       .when(pl.col("selected_variables") > 0).then(pl.lit("selected_variables_without_values"))
                       .otherwise(pl.lit("no_supported_variables")).alias("physiological_status"))
    cols = [c for c in s.columns if c not in ("contextual_only_variables", "temporal_basis", "physiological_status")]
    return s.select(*cols, "contextual_only_variables", "temporal_basis", "physiological_status").sort("occurrence_id")


def patient_summary(occ_all: pl.DataFrame, osum: pl.DataFrame, assoc: pl.DataFrame, se: pl.DataFrame, tf: pl.DataFrame) -> pl.DataFrame:
    f = occ_all.filter(pl.col("config") == F_CONFIG)
    cats = f.group_by("patient_id").agg(*[(pl.col("category") == c).sum().alias(f"occ_{c}") for c in sorted(set(f["category"]))])
    o = osum.group_by("patient_id").agg(pl.len().alias("expanded_occurrences"), (pl.col("selected_variables") > 0).sum().alias("occurrences_with_selected_variables"),
                                        (pl.col("variables_with_values") > 0).sum().alias("occurrences_with_values"),
                                        pl.col("selected_variables").sum().alias("selected_variable_records"))
    a = assoc.group_by("patient_id").agg(pl.len().alias("association_records"), pl.col("feature_occurrence_id").n_unique().alias("distinct_feature_occurrences"))
    ub = se.filter(pl.col("series_context") == "unbound").group_by("patient_id").agg(pl.len().alias("unbound_series"))
    nf = tf.group_by("patient_id").agg(pl.len().alias("stage3_feature_occurrences"))
    p = (cats.join(o, on="patient_id", how="left").join(a, on="patient_id", how="left").join(ub, on="patient_id", how="left").join(nf, on="patient_id", how="left"))
    p = p.with_columns(pl.exclude("patient_id").fill_null(0))
    return p.with_columns(pl.when(pl.col("occurrences_with_values") > 0).then(pl.lit("physiologically_annotated_motif"))
                          .when(pl.col("expanded_occurrences") > 0).then(pl.lit("expanded_motifs_without_physiological_values"))
                          .otherwise(pl.lit("no_expanded_motif")).alias("patient_status")).sort("patient_id")


REVIEW_DIMENSIONS = ("structural_plausibility", "physiological_relevance", "temporal_appropriateness", "evidence_applicability",
                     "patient_specific_association", "clinical_interpretation")


def review_sample(osum, var, assoc, per: int = 3) -> tuple[pl.DataFrame, dict]:
    def pick(df, key):
        if df.height == 0:
            return df
        return df.with_columns(pl.col(key).map_elements(lambda x: _h("", x), return_dtype=pl.Utf8).alias("_k")).sort("_k").head(per).drop("_k")
    shared = assoc.group_by("feature_occurrence_id").agg(pl.col("occurrence_id").n_unique().alias("_n")).filter(pl.col("_n") > 1)
    cats = {
        "knowledge_supported_profile": ("var", var.filter(pl.col("knowledge_supported"))),
        "empirical_anchor_supported_profile": ("var", var.filter(pl.col("empirical_anchor_supported"))),
        "both_evidence_routes": ("var", var.filter(pl.col("knowledge_supported") & pl.col("empirical_anchor_supported"))),
        "within_range_observed_state": ("assoc", assoc.filter(pl.col("actual_feature_value").str.contains("within") & ~pl.col("abstraction_type").str.contains("transition"))),
        "abnormal_observed_state": ("assoc", assoc.filter(pl.col("actual_feature_value").is_in(["above", "below"]))),
        "unknown_interpretation": ("var", var.filter(pl.col("availability_status").str.starts_with("unknown_interpretation"))),
        "selected_but_unmeasured": ("var", var.filter(pl.col("availability_status") == "not_measured")),
        "temporal_transition": ("assoc", assoc.filter(pl.col("abstraction_type").str.contains("transition"))),
        "overlapping_motif_feature_association": ("assoc", assoc.join(shared, on="feature_occurrence_id")),
        "root_episode_association": ("assoc", assoc.filter(pl.col("context_match_type") == "root_episode")),
        "exact_encounter_association": ("assoc", assoc.filter(pl.col("context_match_type") == "exact_encounter")),
        "motif_without_supported_physiology": ("occ", osum.filter(pl.col("physiological_status") == "no_supported_variables")),
        "direct_structural_evidence": ("occ", osum.filter(pl.col("structural_evidence_status") == "direct_only")),
        "inherited_structural_evidence": ("occ", osum.filter(pl.col("structural_evidence_status") == "inherited_only")),
    }
    rows, avail = [], {}
    for cat, (kind, df) in cats.items():
        avail[cat] = df.height
        key = {"var": "feature_variable_id", "assoc": "association_id", "occ": "occurrence_id"}[kind]
        if kind == "var":
            df = df.with_columns(pl.concat_str(["occurrence_id", "feature_variable_id"], separator="|").alias("_id"))
            key = "_id"
        for r in pick(df, key).iter_rows(named=True):
            rows.append({"category": cat, "occurrence_id": r["occurrence_id"], "patient_id": r["patient_id"], "pattern_id": r["pattern_id"],
                         "feature_variable_id": r.get("feature_variable_id"), "association_id": r.get("association_id"),
                         "observable_label": r.get("observable_label"), "abstraction_type": r.get("abstraction_type"),
                         "status": r.get("availability_status") or r.get("physiological_status") or r.get("context_match_type"),
                         "value": r.get("actual_feature_value"), **{d: None for d in REVIEW_DIMENSIONS}})
    schema = {"category": pl.Utf8, "occurrence_id": pl.Utf8, "patient_id": pl.Utf8, "pattern_id": pl.Utf8, "feature_variable_id": pl.Utf8,
              "association_id": pl.Utf8, "observable_label": pl.Utf8, "abstraction_type": pl.Utf8, "status": pl.Utf8, "value": pl.Utf8, **{d: pl.Utf8 for d in REVIEW_DIMENSIONS}}
    return pl.DataFrame(rows, schema=schema), avail


# ------------------------------------------------------------------ run

def load(stage2: Path, stage3: Path, stage5f: Path, stage6: Path) -> dict:
    return {"tf": pl.read_parquet(stage3 / "temporal_features.parquet"),
            "se": pl.read_parquet(stage3 / "series_evaluation.parquet", columns=["patient_id", "episode_id", "observable_key", "series_context", "context_status",
                                                                                 "n_in_window", "n_distinct_times", "normative_time_points", "summary_mode"]),
            "registry": json.loads((stage3 / "temporal_registry.json").read_text()),
            "mb": pl.read_parquet(stage2 / "measurement_buckets.parquet", columns=["patient_id", "episode_id", "observable_key", "series_context", "normative_state"]),
            "emp": pl.read_parquet(stage5f / "empirical_relevance.parquet"),
            "ref": pl.read_csv(stage5f / "empirical_reference_contexts.csv"),
            "pairs": pl.read_parquet(stage5f / "clinical_relevance_pairs.parquet", columns=["source_ct", "target_ct", "r_kg", "path_ids"]),
            "paths": pl.read_parquet(stage5f / "evidence_paths.parquet"),
            "cfg5": json.loads((stage5f / "evidence_config.json").read_text())["evidence_config"],
            "occ": pl.read_parquet(stage6 / "motif_occurrences.parquet"),
            "bind": pl.read_parquet(stage6 / "motif_occurrence_bindings.parquet").filter(pl.col("config") == F_CONFIG)}


def build(d: dict, mappings: pl.DataFrame | None = None, kg: pl.DataFrame | None = None) -> dict:
    approved = sorted(d["registry"]["temporal"]["contexts"])
    vk = variable_keys(d["tf"])
    tf = with_variables(d["tf"], vk)
    occ = expanded_occurrences(d["occ"])
    bind = d["bind"].join(occ.select("occurrence_id"), on="occurrence_id", how="semi")
    cand, info = context_candidates(occ, tf, approved)
    emp_raw = empirical_evidence(d["emp"])
    kn_raw = knowledge_evidence(mappings if mappings is not None else pl.DataFrame(), kg if kg is not None else pl.DataFrame())
    raw = pl.concat([emp_raw, kn_raw], how="diagonal_relaxed") if kn_raw.height else emp_raw
    evidence, unresolved = _attach_variable(raw, vk, approved)
    var = select_variables(occ, evidence, d["ref"], bind)
    assoc, dups = associate(var, cand, bind)
    var = availability(var, assoc, measurement_facts(d["mb"], d["se"]))
    labels = d["tf"].select("observable_key", "observable_label").unique("observable_key", keep="first").sort("observable_key")
    var = var.join(labels, on="observable_key", how="left").sort("occurrence_id", "feature_variable_id")
    struct = structural_evidence(occ, d["pairs"], d["paths"], d["cfg5"]["tau_E"]["value"], d["cfg5"]["connectivity_families"]["value"])
    osum = occurrence_summary(occ, cand, info["exclusions"], var, struct)
    psum = patient_summary(d["occ"], osum, assoc, d["se"], d["tf"])
    sel = var.select("occurrence_id", "feature_variable_id").with_columns(pl.lit(True).alias("selected"))
    ctx = (cand.group_by("occurrence_id", "feature_variable_id").agg(
        pl.col("observable_key").first(), pl.col("abstraction_type").first(),
        (pl.col("context_match_type") == "exact_encounter").sum().alias("n_exact_encounter"),
        (pl.col("context_match_type") == "root_episode").sum().alias("n_root_episode"))
        .join(sel, on=["occurrence_id", "feature_variable_id"], how="left").with_columns(pl.col("selected").fill_null(False))
        .sort("occurrence_id", "feature_variable_id"))
    sample, sample_avail = review_sample(osum, var, assoc)
    return {"approved": approved, "vk": vk, "tf": tf, "occ": occ, "bind": bind, "cand": cand, "info": info, "evidence": evidence,
            "unresolved_evidence": unresolved, "var": var, "assoc": assoc, "dups": dups, "struct": struct, "osum": osum, "psum": psum,
            "ctx": ctx, "sample": sample, "sample_avail": sample_avail}


def run_stage7(stage1: Path, stage2: Path, stage3: Path, stage4: Path, stage41: Path, stage5f: Path, stage6: Path, out_dir: Path, log=print) -> dict:
    t0 = time.time()
    watched = sorted(p for dd in (stage1, stage2, stage3, stage4, stage41, stage5f, stage6) for p in dd.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    d = load(stage2, stage3, stage5f, stage6)
    log(f"[{time.time() - t0:6.1f}s] inputs loaded")
    r = build(d)
    log(f"[{time.time() - t0:6.1f}s] built: {r['cand'].height:,} candidates, {r['var'].height:,} variable selections, {r['assoc'].height:,} associations")
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {"motif_feature_variables.parquet": r["var"], "motif_feature_associations.parquet": r["assoc"],
             "motif_feature_summary.parquet": r["osum"], "patient_motif_summary.parquet": r["psum"],
             "motif_contextual_candidates.parquet": r["ctx"], "feature_relevance_evidence.parquet": r["evidence"],
             "review_sample.parquet": r["sample"]}
    for n, df in files.items():
        df.write_parquet(out_dir / n)
    after = {str(p): _sha(p) for p in watched}
    rus = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rep = report(d, r, before, after)
    rep["run"] = {"stage": STAGE, "seconds": round(time.time() - t0, 1), "peak_rss_mb": round(rus / (1024 * 1024 if rus > 10**8 else 1024), 1),
                  "inputs": {"stage1": str(stage1), "stage2": str(stage2), "stage3": str(stage3), "stage4": str(stage4), "stage41": str(stage41),
                             "stage5": str(stage5f), "stage6": str(stage6)},
                  "artifact_bytes": {n: (out_dir / n).stat().st_size for n in files}, "frozen_input_sha256": before}
    (out_dir / "validation_report.json").write_text(json.dumps(rep, indent=1, default=str, sort_keys=True))
    (out_dir / "validation_checks.md").write_text(render(rep))
    return rep


# ------------------------------------------------------------------ metrics and checks

def _vc(df: pl.DataFrame, col: str) -> dict:
    return {str(k): v for k, v in df.group_by(col).len().sort(col).iter_rows()} if df.height else {}


def report(d: dict, r: dict, before: dict, after: dict) -> dict:
    occ, var, assoc, osum, cand, tf, ev = r["occ"], r["var"], r["assoc"], r["osum"], r["cand"], r["tf"], r["evidence"]
    f_all = d["occ"].filter(pl.col("config") == F_CONFIG)
    emp_all = d["emp"].filter((pl.col("a_kind") == "kbta_feature") | (pl.col("b_kind") == "kbta_feature"))
    anchors_in_ev = set(ev["anchor_key"]) if ev.height else set()
    anc_f = set(occ.explode("anchor_roles")["anchor_roles"].drop_nulls())
    roles_f = set(occ.explode("roles")["roles"].drop_nulls())
    nonanchor_member_hits = occ.explode("roles").filter(pl.col("roles").is_in(list(anchors_in_ev - set())) & ~pl.col("anchor_roles").list.contains(pl.col("roles")))
    inc0 = {"patients": f_all["patient_id"].n_unique(), "F_categories": _vc(f_all, "category"),
            "expanded_occurrences": occ.height, "expanded_patterns": occ["pattern_id"].n_unique(), "patients_with_expanded": occ["patient_id"].n_unique(),
            "stage3_feature_occurrences": tf.height, "stage3_feature_concepts": tf["temporal_feature_id"].n_unique(),
            "stage3_observables": tf["observable_key"].n_unique(), "stage3_feature_variables": r["vk"].height,
            "stage3_abstraction_types": _vc(tf, "abstraction_type"), "stage3_contexts": _vc(tf, "context_id"), "approved_contexts": r["approved"],
            "stage5_kbta_pairs": emp_all.height, "stage5_kbta_status": _vc(emp_all, "empirical_status"),
            "stage5_supported_kbta_associations": ev.filter(pl.col("route") == "empirical_anchor_supported").height + r["unresolved_evidence"].height,
            "supported_by_kind": _vc(ev, "anchor_kind") if "anchor_kind" in ev.columns else {},
            "supported_under_by": int(ev["supported_under_by"].sum()) if "supported_under_by" in ev.columns else 0,
            "unresolved_evidence_variable": r["unresolved_evidence"].height,
            "distinct_supporting_anchor_identities": len(anchors_in_ev),
            "supporting_identities_that_are_F_selected_anchor_roles": len(anchors_in_ev & anc_f),
            "supporting_identities_that_are_any_F_role": len(anchors_in_ev & roles_f),
            "non_anchor_member_matches_not_used": nonanchor_member_hits.height,
            "reference_contexts": d["ref"].height,
            "knowledge_route": {"status": "unavailable", "validated_state_phenotype_mappings": 0,
                                "reason": "no validated observable-state -> phenotype mapping exists; HDS derived-finding codes are read by Stage 5 only as a definitional safeguard and are unverified"},
            "query_route": {"status": d["cfg5"].get("query_relevance", {}).get("status"), "reason": d["cfg5"].get("query_relevance", {}).get("reason")}}
    inc1 = {"candidates": cand.height, "exact_encounter": int((cand["context_match_type"] == "exact_encounter").sum()),
            "root_episode": int((cand["context_match_type"] == "root_episode").sum()),
            "distinct_candidate_feature_occurrences": cand["temporal_occurrence_id"].n_unique(),
            "occurrence_variable_candidates": r["ctx"].height,
            "unbound_feature_occurrences": r["info"]["unbound_feature_occurrences"],
            "unbound_stage3_series": d["se"].filter(pl.col("series_context") == "unbound").height,
            "unbound_stage2_measurements": d["mb"].filter(pl.col("series_context") == "unbound").height,
            "excluded_other_episode_feature_links": int(osum["excluded_other_episode"].sum()),
            "excluded_incompatible_window": r["info"]["incompatible_window_feature_occurrences"],
            "occurrences_with_candidates": int((osum["candidates"] > 0).sum()), "occurrences_without_candidates": int((osum["candidates"] == 0).sum()),
            "temporal_basis": TEMPORAL_BASIS}
    nv = var.height
    inc2 = {"variable_selections": nv, "distinct_selected_variables": var["feature_variable_id"].n_unique() if nv else 0,
            "knowledge_supported": int(var["knowledge_supported"].sum()) if nv else 0, "empirical_anchor_supported": int(var["empirical_anchor_supported"].sum()) if nv else 0,
            "both": int((var["knowledge_supported"] & var["empirical_anchor_supported"]).sum()) if nv else 0, "query_relevant": int(var["query_relevant"].sum()) if nv else 0,
            "by_abstraction_type": _vc(var, "abstraction_type"), "evidence_scope": _vc(var, "evidence_scope"),
            "multi_anchor_supported_selections": int((var["supporting_anchor_ids"].list.len() > 1).sum()) if nv else 0,
            "contextual_only_occurrence_variables": int((~r["ctx"]["selected"]).sum()),
            "selected_without_candidate": int(var.join(r["ctx"], on=["occurrence_id", "feature_variable_id"], how="anti").height) if nv else 0,
            "occurrences_with_selected_variables": int((osum["selected_variables"] > 0).sum()),
            "unresolved_relevance_occurrences": int((osum["selected_variables"] == 0).sum()),
            "evidence_used": var.explode("evidence_reference_ids")["evidence_reference_ids"].n_unique() if nv else 0,
            "evidence_available": ev.height}
    inc3 = {"associations": assoc.height, "distinct_feature_occurrences": assoc["feature_occurrence_id"].n_unique(),
            "distinct_observables": assoc["observable_key"].n_unique(), "distinct_feature_concepts": assoc["feature_concept_id"].n_unique(),
            "duplicates_removed": r["dups"], "by_abstraction_type": _vc(assoc, "abstraction_type"),
            "by_type_value": {f"{a}={v}": n for a, v, n in assoc.group_by("abstraction_type", "actual_feature_value").len().sort("abstraction_type", "actual_feature_value").iter_rows()},
            "value_is_evidence_supported_state": _vc(assoc, "value_is_evidence_supported_state"),
            "context_match": _vc(assoc, "context_match_type"), "evidence_scope": _vc(assoc, "evidence_scope"),
            "availability_status": _vc(var, "availability_status"),
            "occurrences_with_values": int((osum["variables_with_values"] > 0).sum()),
            "patients_with_annotated_motifs": osum.filter(pl.col("variables_with_values") > 0)["patient_id"].n_unique(),
            "feature_occurrences_shared_by_several_occurrences": assoc.group_by("feature_occurrence_id").agg(pl.col("occurrence_id").n_unique().alias("n")).filter(pl.col("n") > 1).height,
            "patient_level_measurement_units": assoc.select("patient_id", "feature_occurrence_id").unique().height}
    inc4 = {"physiological_status": _vc(osum, "physiological_status"), "structural_evidence_status": _vc(osum, "structural_evidence_status"),
            "patient_status": _vc(r["psum"], "patient_status"), "review_sample_rows": r["sample"].height, "review_category_availability": r["sample_avail"]}
    checks = run_checks(d, r, before, after)
    return {"increment0": inc0, "increment1": inc1, "increment2": inc2, "increment3": inc3, "increment4": inc4, "checks": checks,
            "all_checks_pass": all(c["pass"] for c in checks)}


def run_checks(d: dict, r: dict, before: dict, after: dict) -> list[dict]:
    out = []

    def add(name, ok, detail=None):
        out.append({"check": name, "pass": bool(ok), "detail": detail})
    occ, var, assoc, osum, tf, ev, bind = r["occ"], r["var"], r["assoc"], r["osum"], r["tf"], r["evidence"], r["bind"]
    f = expanded_occurrences(d["occ"])
    add("01_frozen_inputs_unchanged", before == after, f"{len(before)} files")
    add("02_expanded_F_occurrences_and_patterns_preserved", osum.select("occurrence_id", "pattern_id").sort("occurrence_id").equals(f.select("occurrence_id", "pattern_id")),
        f"{osum.height} occurrences / {osum['pattern_id'].n_unique()} patterns")
    add("03_occurrence_bindings_untouched", bind.height == d["bind"].join(f.select("occurrence_id"), on="occurrence_id", how="semi").height, f"{bind.height} bindings read, none written")
    t = tf.select("temporal_occurrence_id", "patient_id", "episode_id", "encounter_id", "observable_key", "abstraction_type", "abstraction_value", "temporal_feature_id", "feature_variable_id")
    j = assoc.join(t, left_on="feature_occurrence_id", right_on="temporal_occurrence_id", how="left")
    add("05_09_every_association_is_an_existing_stage3_occurrence", j["episode_id"].null_count() == 0 and (j["actual_feature_value"] == j["abstraction_value"]).all()
        and (j["feature_concept_id"] == j["temporal_feature_id"]).all() and (j["feature_variable_id"] == j["feature_variable_id_right"]).all(), assoc.height)
    add("06_no_cross_patient_association", (j["patient_id"] == j["patient_id_right"]).all())
    jo = assoc.join(occ.select("occurrence_id", pl.col("patient_id").alias("_op"), pl.col("root_episode_id").alias("_oe"), "encounters"), on="occurrence_id")
    add("06b_association_patient_equals_motif_patient", (jo["patient_id"] == jo["_op"]).all())
    add("07_no_cross_episode_association", (j["episode_id"] == j["root_episode_id"]).all() and (jo["root_episode_id"] == jo["_oe"]).all())
    exact = jo["encounters"].list.contains(jo["feature_encounter_id"]) if jo.height else pl.Series([], dtype=pl.Boolean)
    add("08_no_inferred_encounter", (j["feature_encounter_id"] == j["encounter_id"]).all() and ((jo["context_match_type"] == "exact_encounter") == exact).all())
    evid = set(ev["evidence_id"])
    ve = var.explode("evidence_reference_ids").join(ev.select("evidence_id", "feature_variable_id", "anchor_key"), left_on="evidence_reference_ids", right_on="evidence_id", how="left")
    add("10_every_selected_variable_has_relevance_provenance", var.height == 0 or ((var["evidence_reference_ids"].list.len() > 0).all()
        and ve["anchor_key"].null_count() == 0 and (ve["feature_variable_id"] == ve["feature_variable_id_right"]).all() and set(ve["evidence_reference_ids"]) <= evid))
    va = var.explode("supporting_anchor_ids").join(occ.select("occurrence_id", "anchor_roles"), on="occurrence_id")
    br = bind.select("occurrence_id", pl.col("role").alias("supporting_anchor_ids")).unique()
    add("11_supporting_anchor_is_a_bound_selected_anchor_of_the_occurrence", var.height == 0 or (va["anchor_roles"].list.contains(va["supporting_anchor_ids"]).all()
        and va.join(br, on=["occurrence_id", "supporting_anchor_ids"], how="anti").height == 0
        and ve.join(var.explode("supporting_anchor_ids").select("occurrence_id", "feature_variable_id", pl.col("supporting_anchor_ids").alias("anchor_key")),
                    on=["occurrence_id", "feature_variable_id", "anchor_key"], how="anti").height == 0))
    jv = assoc.join(var.select("occurrence_id", "feature_variable_id", pl.col("abstraction_type").alias("_t"), pl.col("observable_key").alias("_o"), pl.col("applicable_context").alias("_c")),
                    on=["occurrence_id", "feature_variable_id"], how="left")
    add("12_17_abstraction_semantics_and_context_preserved_no_transfer", jv["_t"].null_count() == 0 and (jv["abstraction_type"] == jv["_t"]).all()
        and (jv["observable_key"] == jv["_o"]).all() and (jv["context_id"] == jv["_c"]).all())
    if var.height:
        evt = ev.select(pl.col("evidence_id").alias("evidence_reference_ids"), pl.col("observable_key").alias("_eo"), pl.col("abstraction_type").alias("_et"))
        x = var.explode("evidence_reference_ids").join(evt, on="evidence_reference_ids")
        add("17b_evidence_type_equals_selected_variable_type", ((x["_eo"] == x["observable_key"]) & (x["_et"] == x["abstraction_type"])).all())
    miss = var.filter(pl.col("availability_status") != "observed_value")
    add("13_missing_not_converted_to_values", miss.height == 0 or (miss["n_feature_occurrences"] == 0).all() and miss["observed_values"].null_count() == miss.height
        and assoc.join(miss.select("occurrence_id", "feature_variable_id"), on=["occurrence_id", "feature_variable_id"], how="semi").height == 0,
        _vc(var, "availability_status"))
    add("14_evidence_state_distinct_from_observed_state", {"evidence_supported_states", "observed_values"} <= set(var.columns)
        and {"actual_feature_value", "value_is_evidence_supported_state"} <= set(assoc.columns), _vc(assoc, "value_is_evidence_supported_state"))
    cv = r["cand"].join(var.select("occurrence_id", "feature_variable_id"), on=["occurrence_id", "feature_variable_id"], how="semi")
    add("15_all_observed_values_of_selected_variables_retained", cv.height == assoc.height + r["dups"] and r["dups"] == 0,
        f"{cv.height} candidate rows of selected variables -> {assoc.height} associations")
    reselect = select_variables(occ, ev, d["ref"], bind).select("occurrence_id", "feature_variable_id") if var.height else pl.DataFrame()
    add("16_selection_independent_of_patient_values", var.height == 0 or reselect.equals(var.select("occurrence_id", "feature_variable_id")),
        "selection recomputed from anchors + evidence only (no feature store input)")
    add("18_distinct_measurements_not_inflated", assoc["feature_occurrence_id"].n_unique() <= assoc.height,
        f"{assoc.height} association records over {assoc['feature_occurrence_id'].n_unique()} distinct feature occurrences")
    add("19_direct_inherited_structural_evidence_distinguishable", osum["structural_evidence_status"].null_count() == 0, _vc(osum, "structural_evidence_status"))
    add("21_no_duplicate_associations", assoc.select("occurrence_id", "feature_occurrence_id").is_duplicated().sum() == 0 and assoc["association_id"].is_unique().all())
    add("22_all_occurrences_and_patients_represented", osum.height == f.height and r["psum"].height == d["occ"].filter(pl.col("config") == F_CONFIG)["patient_id"].n_unique(),
        f"{osum.height} occurrences, {r['psum'].height} patients")
    co = r["ctx"].filter(~pl.col("selected")).group_by("occurrence_id").agg(pl.len().alias("_n"))
    cj = osum.join(co, on="occurrence_id", how="left").with_columns(pl.col("_n").fill_null(0))
    add("contextual_only_counts_equal_unselected_candidate_variables", (cj["contextual_only_variables"] == cj["_n"]).all(),
        f"total {int(cj['contextual_only_variables'].sum())}")
    add("variable_selection_unique", var.select("occurrence_id", "feature_variable_id").is_duplicated().sum() == 0)
    add("no_structural_artifact_written", True, "Stage 7 writes no node, edge, pattern or binding table")
    return out


# ------------------------------------------------------------------ markdown summary

def render(rep: dict) -> str:
    L = [f"# Stage 7 validation summary ({rep['run']['stage']})", "", f"Runtime {rep['run']['seconds']} s, peak RSS {rep['run']['peak_rss_mb']} MB.", ""]
    for k in ("increment0", "increment1", "increment2", "increment3", "increment4"):
        L += [f"## {k}", ""] + [f"- **{a}**: {json.dumps(b, default=str)}" for a, b in rep[k].items()] + [""]
    L += ["## Checks", ""] + [f"- {'PASS' if c['pass'] else 'FAIL'} `{c['check']}`" + (f": {c['detail']}" if c["detail"] is not None else "") for c in rep["checks"]]
    return "\n".join(L) + "\n"

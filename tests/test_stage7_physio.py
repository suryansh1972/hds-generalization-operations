"""Stage 7 invariants on synthetic data (test fixtures only; not patient results)."""
from datetime import datetime, timezone

import polars as pl
import pytest

from semgen2.physio import stage7 as s7

CTX = "CTX-ENC-RETRO-1"
CR, K = "lab|creatinine", "lab|potassium"
A, B, C, Z = "Med|A", "Med|B", "Condition|C", "Med|Z"
T = datetime(2100, 1, 2, tzinfo=timezone.utc)


def feat(fid, pid, enc, ep, obs, atype, val, ctx=CTX, rule="WV-WINDOW-STATE-1"):
    return {"temporal_occurrence_id": fid, "temporal_feature_id": f"{obs}::{atype}::{val}", "patient_id": pid, "encounter_id": enc, "episode_id": ep,
            "observable_key": obs, "observable_label": obs, "abstraction_type": atype, "abstraction_value": val, "context_id": ctx,
            "reference_time": T, "window_start": T, "window_end": T, "support_start": T, "support_end": T, "n_supporting_measurements": 1,
            "coverage": 1.0, "rule_id": rule, "rule_version": "1.0.0", "rule_kind": "computational", "evidence_source": "x",
            "classification_status": "definitive", "source_observation_ids": [f"obs-{fid}"], "detail_json": "{}"}


TF = pl.DataFrame([
    feat("f1", "P1", "X1", "E1", CR, "normative_state_at_latest", "within"),           # exact encounter, normal value
    feat("f2", "P1", "X2", "E1", CR, "normative_state_at_latest", "above"),            # same root episode, other encounter
    feat("f3", "P1", "X3", "E2", CR, "normative_state_at_latest", "above"),            # other root episode
    feat("f4", "P2", "X1", "E1", CR, "normative_state_at_latest", "above"),            # other patient (same ids on purpose)
    feat("f5", "P1", "X1", "E1", CR, "repeated_observed_normative", "above", rule="HZ-REPEATED-1"),  # other abstraction type
    feat("f6", "P1", "X1", "E1", CR, "normative_state_at_latest", "above", ctx="CTX-OTHER"),         # unapproved window
    feat("f7", "P1", None, None, CR, "normative_state_at_latest", "above"),             # unbound
])
OCC = pl.DataFrame({"occurrence_id": ["O1", "O2", "O3"], "pattern_id": ["M1", "M2", "M3"], "patient_id": ["P1"] * 3, "root_episode_id": ["E1"] * 3,
                    "roles": [[A, C], [A, B], [C, "Med|D"]], "anchor_roles": [[A], [A, B], [C, "Med|D"]], "encounters": [["X1"]] * 3, "n_roles": [2, 2, 2]})
BIND = pl.DataFrame({"occurrence_id": ["O1", "O1", "O1", "O2", "O2", "O3", "O3"],
                     "bound_node": ["MA/a1", "Condition/c1", "Encounter/X1", "MA/a1", "MA/b1", "Condition/c1", "MA/d1"],
                     "role": [A, C, "Encounter", A, B, C, "Med|D"], "resource_type": ["MA", "Condition", "Encounter", "MA", "MA", "Condition", "MA"],
                     "encounter_id": ["X1"] * 7})
REF = pl.DataFrame({"patient_id": ["P1"], "reference_episode_id": ["E1"]})


def evidence_rows(rows):
    return pl.DataFrame([{"evidence_id": f"EV{i}", "route": "empirical_anchor_supported", "anchor_key": a, "observable_key": o, "abstraction_type": t,
                          "evidence_state": s, "source_reference": "test"} for i, (a, o, t, s) in enumerate(rows)])


def pipeline(ev_rows=((A, CR, "normative_state_at_latest", "above"), (B, CR, "normative_state_at_latest", "above"), (Z, CR, "normative_state_at_latest", "above")),
             ref=REF, occ=OCC, bind=BIND, mb=None, se=None):
    vk = s7.variable_keys(TF)
    tf = s7.with_variables(TF, vk)
    cand, info = s7.context_candidates(occ, tf, [CTX])
    ev, unresolved = s7._attach_variable(evidence_rows(ev_rows), vk, [CTX])
    var = s7.select_variables(occ, ev, ref, bind)
    assoc, dups = s7.associate(var, cand, bind)
    mb = mb if mb is not None else pl.DataFrame({"patient_id": ["P1"], "episode_id": ["E1"], "observable_key": [CR], "series_context": ["encounter"], "normative_state": ["within"]})
    se = se if se is not None else pl.DataFrame({"patient_id": ["P1"], "episode_id": ["E1"], "observable_key": [CR], "series_context": ["encounter"], "context_status": ["eligible"],
                                                 "n_in_window": [3], "n_distinct_times": [3], "normative_time_points": ['{"within": 3}'], "summary_mode": ["value"]})
    var = s7.availability(var, assoc, s7.measurement_facts(mb, se))
    struct = pl.DataFrame({"occurrence_id": occ["occurrence_id"], "qualifying_pairs": [1] * occ.height, "direct_pairs": [1] * occ.height,
                           "inherited_pairs": [0] * occ.height, "bridged_other_pairs": [0] * occ.height, "structural_evidence_status": ["direct_only"] * occ.height})
    osum = s7.occurrence_summary(occ, cand, info["exclusions"], var, struct)
    return {"cand": cand, "info": info, "ev": ev, "unresolved": unresolved, "var": var, "assoc": assoc, "dups": dups, "osum": osum}


@pytest.fixture(scope="module")
def r():
    return pipeline()


def cand_type(r, occ, fid):
    x = r["cand"].filter((pl.col("occurrence_id") == occ) & (pl.col("temporal_occurrence_id") == fid))
    return x["context_match_type"].to_list()


def test_exact_encounter(r):
    assert cand_type(r, "O1", "f1") == ["exact_encounter"]


def test_same_root_episode_other_encounter(r):
    assert cand_type(r, "O1", "f2") == ["root_episode"]
    a = r["assoc"].filter(pl.col("feature_occurrence_id") == "f2")
    assert set(a["feature_encounter_id"]) == {"X2"} and a["matched_member_nodes"].null_count() == a.height  # original encounter preserved, none inferred


def test_other_root_episode_rejected(r):
    assert "f3" not in set(r["cand"]["temporal_occurrence_id"])
    assert r["osum"].filter(pl.col("occurrence_id") == "O1")["excluded_other_episode"].item() == 1


def test_other_patient_rejected(r):
    assert "f4" not in set(r["cand"]["temporal_occurrence_id"])


def test_unbound_kept_apart(r):
    assert "f7" not in set(r["cand"]["temporal_occurrence_id"]) and r["info"]["unbound_feature_occurrences"] == 1


def test_unknown_motif_reference_time_is_retrospective(r):
    assert set(r["assoc"]["temporal_basis"]) == {s7.TEMPORAL_BASIS}
    assert (r["assoc"]["reference_time"] == T).all()  # the feature's own Stage 3 reference time, never a motif time


def test_incompatible_window_rejected(r):
    assert "f6" not in set(r["cand"]["temporal_occurrence_id"]) and r["info"]["incompatible_window_feature_occurrences"] == 1


def test_knowledge_route_valid_mapping():
    m = pl.DataFrame({"mapping_id": ["m1"], "observable_key": [CR], "abstraction_type": ["normative_state_at_latest"], "state": ["above"],
                      "phenotype_id": ["HP:elevated_creatinine"], "validation_status": ["validated"]})
    kg = pl.DataFrame({"kg_evidence_id": ["k1"], "anchor_key": [C], "phenotype_id": ["HP:elevated_creatinine"], "relation": ["disease_manifestation"], "applicable": [True]})
    ev = s7.knowledge_evidence(m, kg)
    assert ev.height == 1 and ev["route"].item() == "knowledge_supported"
    vk = s7.variable_keys(TF)
    ev, _ = s7._attach_variable(ev, vk, [CTX])
    var = s7.select_variables(OCC, ev, REF, BIND)
    assert set(var["occurrence_id"]) == {"O3"} and var["knowledge_supported"].all() and not var["empirical_anchor_supported"].any()
    assert (var["evidence_scope"] == "not_applicable_no_empirical_evidence").all()


def test_knowledge_route_unverified_mapping_rejected():
    m = pl.DataFrame({"mapping_id": ["m1"], "observable_key": [CR], "abstraction_type": ["normative_state_at_latest"], "state": ["above"],
                      "phenotype_id": ["HP:x"], "validation_status": ["unverified_hds_derived_finding"]})
    kg = pl.DataFrame({"kg_evidence_id": ["k1"], "anchor_key": [C], "phenotype_id": ["HP:x"], "relation": ["disease_manifestation"], "applicable": [True]})
    assert s7.knowledge_evidence(m, kg).height == 0
    m2 = m.with_columns(pl.lit("validated").alias("validation_status"))
    assert s7.knowledge_evidence(m2, kg.with_columns(pl.lit(False).alias("applicable"))).height == 0


def test_native_empirical_association_reused_unchanged():
    base = {"a_kind": "condition", "b_kind": "kbta_feature", "observable_key": CR, "n_eligible": 90, "n_a": 10, "n_b": 20, "measured_patients": 90,
            "measured_unknown_state_patients": 2, "unmeasured_patients": 8, "n11": 6, "lift": 2.7, "smoothed_lift": 2.5, "p_fisher_greater": 0.001,
            "q_bh": 0.03, "q_by": 0.2, "ci_low": 1.2, "ci_high": 4.0, "significant_after_bh": True, "supported_under_by": False}
    emp = pl.DataFrame([{**base, "a": C, "b": f"KBTA::{CR}::normative_state_at_max::above", "empirical_status": "supported"},
                        {**base, "a": C, "b": f"KBTA::{K}::normative_state_at_max::above", "empirical_status": "weak_or_insufficient"}])
    ev = s7.empirical_evidence(emp)
    assert ev.height == 1
    x = ev.row(0, named=True)
    assert (x["anchor_key"], x["observable_key"], x["abstraction_type"], x["evidence_state"]) == (C, CR, "normative_state_at_max", "above")
    assert (x["smoothed_lift"], x["q_bh"], x["supported_under_by"], x["n_joint"], x["n_anchor"], x["n_feature"]) == (2.5, 0.03, False, 6, 10, 20)


def test_supporting_anchor_absent_rejected(r):
    assert "EV2" not in set(r["var"].explode("evidence_reference_ids")["evidence_reference_ids"])  # anchor Z is in no occurrence
    unbound_anchor = BIND.filter(pl.col("bound_node") != "MA/b1")  # B listed as anchor role of O2 but not bound
    var = pipeline(bind=unbound_anchor)["var"]
    assert var.filter(pl.col("occurrence_id") == "O2")["supporting_anchor_ids"].to_list() == [[A]]


def test_above_range_evidence_within_range_value_retained(r):
    a = r["assoc"].filter((pl.col("occurrence_id") == "O1") & (pl.col("feature_occurrence_id") == "f1")).row(0, named=True)
    assert a["actual_feature_value"] == "within" and a["value_is_evidence_supported_state"] is False
    v = r["var"].filter(pl.col("occurrence_id") == "O1").row(0, named=True)
    assert v["evidence_supported_states"] == ["above"] and v["observed_values"] == ["above", "within"]


def test_selected_variable_without_measurement():
    rr = pipeline(ev_rows=((A, K, "normative_state_at_latest", "above"),), )
    # K has no Stage 3 variable at all: unresolved evidence, never a manufactured row
    assert rr["var"].height == 0 and rr["unresolved"]["unresolved_reason"].to_list() == ["no_matching_feature_variable"]
    tf2 = pl.concat([TF, pl.DataFrame([feat("g1", "P9", "Y", "E9", K, "normative_state_at_latest", "above")])])
    vk = s7.variable_keys(tf2)
    ev, _ = s7._attach_variable(evidence_rows([(A, K, "normative_state_at_latest", "above")]), vk, [CTX])
    var = s7.select_variables(OCC, ev, REF, BIND)
    cand, _ = s7.context_candidates(OCC, s7.with_variables(tf2, vk), [CTX])
    assoc, _ = s7.associate(var, cand, BIND)
    mb = pl.DataFrame(schema={"patient_id": pl.Utf8, "episode_id": pl.Utf8, "observable_key": pl.Utf8, "series_context": pl.Utf8, "normative_state": pl.Utf8})
    se = pl.DataFrame(schema={"patient_id": pl.Utf8, "episode_id": pl.Utf8, "observable_key": pl.Utf8, "series_context": pl.Utf8, "context_status": pl.Utf8,
                              "n_in_window": pl.Int64, "n_distinct_times": pl.Int64, "normative_time_points": pl.Utf8, "summary_mode": pl.Utf8})
    v = s7.availability(var, assoc, s7.measurement_facts(mb, se))
    assert assoc.height == 0 and set(v["availability_status"]) == {"not_measured"} and (v["n_feature_occurrences"] == 0).all()
    assert v["observed_values"].null_count() == v.height


def test_unknown_interpretation_distinct_from_not_measured():
    tf2 = pl.concat([TF, pl.DataFrame([feat("g1", "P9", "Y", "E9", K, "repeated_observed_normative", "above", rule="HZ-REPEATED-1")])])
    vk = s7.variable_keys(tf2)
    ev, _ = s7._attach_variable(evidence_rows([(A, K, "repeated_observed_normative", "above")]), vk, [CTX])
    var = s7.select_variables(OCC, ev, REF, BIND)
    assoc = s7.associate(var, s7.context_candidates(OCC, s7.with_variables(tf2, vk), [CTX])[0], BIND)[0]
    mb = pl.DataFrame({"patient_id": ["P1"], "episode_id": ["E1"], "observable_key": [K], "series_context": ["encounter"], "normative_state": ["unknown"]})
    se = pl.DataFrame({"patient_id": ["P1"], "episode_id": ["E1"], "observable_key": [K], "series_context": ["encounter"], "context_status": ["eligible"],
                       "n_in_window": [2], "n_distinct_times": [2], "normative_time_points": ['{"unknown": 2}'], "summary_mode": ["value"]})
    assert set(s7.availability(var, assoc, s7.measurement_facts(mb, se))["availability_status"]) == {"unknown_interpretation"}
    se2 = se.with_columns(pl.lit('{"within": 1}').alias("normative_time_points"), pl.lit(1).alias("n_distinct_times"))
    assert set(s7.availability(var, assoc, s7.measurement_facts(mb, se2))["availability_status"]) == {"insufficient_temporal_samples"}
    se3 = se.with_columns(pl.lit('{"within": 2}').alias("normative_time_points"))
    assert set(s7.availability(var, assoc, s7.measurement_facts(mb, se3))["availability_status"]) == {"measured_event_not_observed"}


def test_latest_state_evidence_not_transferred_to_other_types(r):
    assert "f5" not in set(r["assoc"]["feature_occurrence_id"])
    assert set(r["var"]["abstraction_type"]) == {"normative_state_at_latest"}


def test_original_empirical_context_restriction():
    assert set(pipeline()["var"]["evidence_scope"]) == {"original_empirical_context"}
    other = pipeline(ref=pl.DataFrame({"patient_id": ["P1"], "reference_episode_id": ["E2"]}))
    assert set(other["var"]["evidence_scope"]) == {"exploratory_context_application"}
    assert set(other["assoc"]["evidence_scope"]) == {"exploratory_context_application"}


def test_feature_shared_by_overlapping_motifs(r):
    f1 = r["assoc"].filter(pl.col("feature_occurrence_id") == "f1")
    assert sorted(f1["occurrence_id"]) == ["O1", "O2"] and r["assoc"]["feature_occurrence_id"].n_unique() == 2
    assert r["assoc"].select("occurrence_id", "feature_occurrence_id").is_duplicated().sum() == 0 and r["dups"] == 0


def test_multiple_anchors_support_one_variable(r):
    v = r["var"].filter(pl.col("occurrence_id") == "O2")
    assert v.height == 1 and v["supporting_anchor_ids"].to_list() == [[A, B]] and v["supporting_anchor_instances"].to_list() == [["MA/a1", "MA/b1"]]
    assert r["assoc"].filter(pl.col("occurrence_id") == "O2").height == 2  # f1, f2: anchors are provenance, not extra measurements


def test_motif_without_physiological_support_retained(r):
    o3 = r["osum"].filter(pl.col("occurrence_id") == "O3").row(0, named=True)
    assert o3["physiological_status"] == "no_supported_variables" and o3["candidates"] > 0 and r["osum"].height == 3


def test_deterministic_association_identity():
    a, b = pipeline()["assoc"], pipeline()["assoc"]
    assert a.equals(b)
    row = a.row(0, named=True)
    assert row["association_id"] == s7._h("FA-", row["occurrence_id"], row["feature_occurrence_id"])


def test_selection_ignores_patient_values():
    tf_abn = TF.with_columns(pl.lit("above").alias("abstraction_value"))
    vk1, vk2 = s7.variable_keys(TF), s7.variable_keys(tf_abn)
    e1, _ = s7._attach_variable(evidence_rows([(A, CR, "normative_state_at_latest", "above")]), vk1, [CTX])
    e2, _ = s7._attach_variable(evidence_rows([(A, CR, "normative_state_at_latest", "above")]), vk2, [CTX])
    assert s7.select_variables(OCC, e1, REF, BIND).equals(s7.select_variables(OCC, e2, REF, BIND))


def test_contextual_only_count_with_selected_but_unmeasured_variable():
    """Regression: a selected variable with no candidate (not measured) must not reduce the contextual-only count."""
    tf2 = pl.concat([TF, pl.DataFrame([feat("g1", "P9", "Y", "E9", K, "normative_state_at_latest", "above")])])   # K exists only for another patient
    vk = s7.variable_keys(tf2)
    ev, _ = s7._attach_variable(evidence_rows([(A, CR, "normative_state_at_latest", "above"), (A, K, "normative_state_at_latest", "above")]), vk, [CTX])
    occ = OCC.filter(pl.col("occurrence_id") == "O1")
    cand, info = s7.context_candidates(occ, s7.with_variables(tf2, vk), [CTX])
    var = s7.select_variables(occ, ev, REF, BIND)
    assert var.height == 2   # CR (measured) and K (not measured in E1)
    assoc, _ = s7.associate(var, cand, BIND)
    mb = pl.DataFrame({"patient_id": ["P1"], "episode_id": ["E1"], "observable_key": [CR], "series_context": ["encounter"], "normative_state": ["within"]})
    se = pl.DataFrame({"patient_id": ["P1"], "episode_id": ["E1"], "observable_key": [CR], "series_context": ["encounter"], "context_status": ["eligible"],
                       "n_in_window": [3], "n_distinct_times": [3], "normative_time_points": ['{"within": 3}'], "summary_mode": ["value"]})
    var = s7.availability(var, assoc, s7.measurement_facts(mb, se))
    assert dict(var.select("observable_key", "availability_status").iter_rows()) == {CR: "observed_value", K: "not_measured"}
    struct = pl.DataFrame({"occurrence_id": ["O1"], "qualifying_pairs": [1], "direct_pairs": [1], "inherited_pairs": [0], "bridged_other_pairs": [0],
                           "structural_evidence_status": ["direct_only"]})
    row = s7.occurrence_summary(occ, cand, info["exclusions"], var, struct).row(0, named=True)
    assert row["candidate_variables"] == 2 and row["selected_variables"] == 2     # candidates: CR latest, CR repeated
    assert row["contextual_only_variables"] == 1                                   # CR repeated only (old subtraction gave 0)
    empty = s7.occurrence_summary(occ, cand.head(0), info["exclusions"], var, struct).row(0, named=True)
    assert empty["contextual_only_variables"] == 0                                 # never negative / wrapped

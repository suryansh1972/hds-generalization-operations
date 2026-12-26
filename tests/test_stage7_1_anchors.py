"""Stage 7.1 anchor-profile eligibility and reuse of the Stage 7 association (synthetic fixtures only)."""
import polars as pl

from semgen2.physio import stage7 as s7
from semgen2.physio import stage7_1 as s71
from tests.test_stage7_physio import CR, CTX, REF, TF

D, H, M = "Condition|encounter_diagnosis|D", "Condition|encounter_diagnosis|HIST", "MedReq|M"
F = s7.F_CONFIG


def occ(oid, cat, role, ep="E1", seed=None):
    return {"occurrence_id": oid, "config": F, "category": cat, "patient_id": "P1", "root_episode_id": ep, "anchor_roles": [role], "roles": [role],
            "seed_keys": [seed or f"seed-{oid}"]}


OCC = pl.DataFrame([occ("S1", "singleton_anchor_pattern", D), occ("U1", "unresolved_selected_anchor", D, seed="seed-U1"),
                    occ("U2", "unresolved_selected_anchor", D, seed="seed-U2"), occ("W1", "anchor_without_episode", D, ep=None),
                    occ("H1", "singleton_anchor_pattern", H), occ("M1", "unresolved_selected_anchor", M), occ("X1", "multi_role", D),
                    occ("R1", "singleton_anchor_pattern", D)])
BIND = pl.DataFrame({"occurrence_id": ["S1", "U1", "U2", "W1", "H1", "M1", "X1", "R1"], "config": [F] * 8,
                     "bound_node": ["Condition/c1", "Condition/c2", "Condition/c2", "Condition/c3", "Condition/h1", "MedReq/m1", "Condition/c9", "Condition/r1"],
                     "resource_type": ["Condition"] * 5 + ["MedReq", "Condition", "Condition"], "role": [D, D, D, D, H, M, D, D],
                     "resource_id": ["c1", "c2", "c2", "c3", "h1", "m1", "c9", "r1"], "patient_id": ["P1"] * 8,
                     "encounter_id": ["X1", "X2", "X2", "X1", "X1", "X1", "X1", "X1"]})
CAND = pl.DataFrame({"anchor_key": [D, H, M], "selected": [True, True, True], "evidence_role": ["condition", "historical_condition", "medication"],
                     "clinical_role_class": ["current_condition", "historical_condition", None], "label": ["Disease D", "History of D", "Med M"]})
CC = pl.DataFrame({"resource_type": ["Condition"] * 5, "resource_id": ["c1", "c2", "c3", "h1", "r1"], "concept_instance_id": ["i1", "i2", "i3", "ih", "ir"],
                   "clinical_role": ["encounter_diagnosis"] * 5, "clinical_status": [None] * 5, "verification_status": [None, None, None, None, "refuted"],
                   "encounter_id": ["X1", "X2", "X1", "X1", "X1"], "root_episode_id": ["E1", "E1", None, "E1", "E1"], "instance_valid": [True] * 5})
EV = pl.DataFrame({"evidence_id": ["EVd", "EVh"], "anchor_key": [D, H], "anchor_kind": ["condition", "condition"], "route": ["empirical_anchor_supported"] * 2,
                   "observable_key": [CR, CR], "abstraction_type": ["normative_state_at_latest"] * 2, "evidence_state": ["above", "above"]})


def profiles():
    return s71.disease_anchor_instances(OCC, BIND, CAND, CC, EV)


def test_eligibility_and_exclusion_reasons():
    prof, audit = profiles()
    reasons = dict(audit.select("occurrence_id", "exclusion_reason").iter_rows())
    assert reasons["W1"] == "category_not_in_scope_no_episode"
    assert reasons["H1"] == "not_an_active_disease_role"          # history role, though it has evidence
    assert reasons["R1"] == "refuted_or_entered_in_error"
    assert "M1" not in reasons and "X1" not in reasons             # medication anchors and expanded motifs are not in scope
    assert sorted(prof["bound_node"]) == ["Condition/c1", "Condition/c2"]


def test_repeated_references_give_one_profile_with_provenance():
    prof, _ = profiles()
    c2 = prof.filter(pl.col("bound_node") == "Condition/c2").row(0, named=True)
    assert c2["stage6_occurrence_ids"] == ["U1", "U2"] and c2["stage6_seed_keys"] == ["seed-U1", "seed-U2"]
    assert prof["anchor_profile_id"].str.starts_with("AP-").all() and prof["anchor_profile_id"].is_unique().all()


def test_no_evidence_means_no_profile():
    prof, audit = s71.disease_anchor_instances(OCC, BIND, CAND, CC, EV.filter(pl.col("anchor_key") == H))
    assert prof.height == 0 and set(audit.filter(pl.col("occurrence_id").is_in(["S1", "U1"]))["exclusion_reason"]) == {"no_supported_condition_kbta_evidence"}


def test_stage7_association_reused_for_anchor_profiles():
    prof, _ = profiles()
    o, b = s71.as_occurrence_frame(prof)
    vk = s7.variable_keys(TF)
    ev, _ = s7._attach_variable(EV.filter(pl.col("anchor_key") == D), vk, [CTX])
    var = s7.select_variables(o, ev, REF, b)
    cand, _ = s7.context_candidates(o, s7.with_variables(TF, vk), [CTX])
    a, dups = s7.associate(var, cand, b)
    c1 = dict(prof.select("bound_node", "anchor_profile_id").iter_rows())["Condition/c1"]
    got = {(r["feature_occurrence_id"], r["context_match_type"], r["actual_feature_value"]) for r in a.filter(pl.col("occurrence_id") == c1).iter_rows(named=True)}
    assert got == {("f1", "exact_encounter", "within"), ("f2", "root_episode", "above")}   # within-range value retained; encounter not inferred
    assert dups == 0 and "f3" not in set(a["feature_occurrence_id"]) and "f5" not in set(a["feature_occurrence_id"])

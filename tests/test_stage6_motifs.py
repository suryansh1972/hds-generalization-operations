"""Stage 6 motif identification and construction tests: synthetic graphs plus one real-data run check."""
import json
import os
from collections import defaultdict
from pathlib import Path

import polars as pl
import pytest

from semgen2.motifs.stage6 import Episode, Evidence, canonical, evaluate, expand, group_compat, pattern_id, structure

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "src/semgen2/resources/motif_config_v1.json").read_text())
BUD = {k: v for k, v in CFG["budgets"].items() if k != "provenance"}
POL = CFG["policies"]
COND, COND2, MR, MA, PROC = "Condition|dx|C1", "Condition|dx|C2", "MedicationRequest|rx|D1", "MedicationAdministration|ma|D1", "Procedure|px|P1"
MR2 = "MedicationRequest|rx|D2"


def inst(i, role, kind, rtype, enc, path="encounter", patient="P1", root="E0", t="2100-01-01"):
    return {"id": f"{rtype}/{i}", "node": f"{rtype}/{i}", "role": role, "kind": kind, "rtype": rtype, "rid": i, "enc": enc, "root": root, "enc_path": path,
            "patient": patient, "time": t, "status": "completed", "request_id": None}


def episode():
    ep = Episode("P1", "E0", {"E1": "E0", "E2": "E0"})
    for n in [inst("c1", COND, "condition", "Condition", "E1"), inst("c2", COND2, "condition", "Condition", "E2"),
              inst("r1", MR, "medication_request", "MedicationRequest", "E1"), inst("r2", MR2, "medication_request", "MedicationRequest", "E2"),
              inst("a1", MA, "medication_administration", "MedicationAdministration", "E2", path="context"), inst("p1", PROC, "procedure", "Procedure", "E0")]:
        ep.by_role[n["role"]].append(n)
    ep.req_of["MedicationAdministration/a1"] = "MedicationRequest/r1"
    ep.reqd_by["MedicationRequest/r1"].append("MedicationAdministration/a1")
    return ep


def evidence(pairs):
    rows = [{"source_ct": a, "target_ct": b, "status": st, "r_kg": r, "evidence_basis": "kg", "r_by_family_json": json.dumps({"therapeutic_indication": r or 0}),
             "path_ids": None, "reason": None} for a, b, st, r in pairs]
    p = pl.DataFrame(rows, schema={"source_ct": pl.Utf8, "target_ct": pl.Utf8, "status": pl.Utf8, "r_kg": pl.Float64, "evidence_basis": pl.Utf8,
                                   "r_by_family_json": pl.Utf8, "path_ids": pl.Utf8, "reason": pl.Utf8})
    emp = pl.DataFrame({"a": [COND2], "b": [MR2], "a_kind": ["condition"], "b_kind": ["medication_request"], "empirical_status": ["supported"], "q_bh": [0.01],
                        "q_by": [0.2], "n11": [5], "smoothed_lift": [3.0], "ci_low": [1.5], "definitional_dependency": [False]})
    cand = pl.DataFrame({"anchor_key": [COND, COND2, MR, MR2, MA, PROC], "evidence_role": ["condition", "condition", "medication_request", "medication_request",
                                                                                         "medication_administration", "procedure"],
                         "okg_endpoints": ["X1[exact_identity]", "X2[exact_identity]", "D1[exact_identity]", "D2[exact_identity]", "D1[exact_identity]", None]})
    pol = {"condition": [{"role": "medication_request"}, {"role": "condition"}], "medication_request": [{"role": "condition"}],
           "medication_administration": [{"role": "condition"}]}
    return Evidence(p, emp, cand, pol, 0.5, ["therapeutic_indication", "off_label_use", "disease_manifestation"])


def test_paths_use_recorded_edges_with_original_direction():
    ep = episode()
    c1, c2, a1, r1 = ep.by_role[COND][0], ep.by_role[COND2][0], ep.by_role[MA][0], ep.by_role[MR][0]
    assert ep.path(c1, c2) == [("Condition/c1", "encounter", "Encounter/E1"), ("Encounter/E1", "partOf", "Encounter/E0"), ("Encounter/E2", "partOf", "Encounter/E0"),
                               ("Condition/c2", "encounter", "Encounter/E2")]
    assert ep.path(r1, a1) == [("MedicationAdministration/a1", "request", "MedicationRequest/r1")]   # reverse traversal keeps direction


def test_no_path_across_unrelated_encounter_trees():
    ep = Episode("P1", "E0", {"E1": "E0"})
    x, y = inst("x", COND, "condition", "Condition", "E1"), inst("y", COND2, "condition", "Condition", "F9")
    assert ep.path(x, y) is None


def test_admission_kg_doc_ref_incompatible_and_coverage():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (COND2, MR, "no_admissible_path", 0.0)])
    seed = ep.by_role[COND][0]
    members = {COND: {"inst": seed, "is_anchor": True}}
    e = evaluate(ep, ev, POL["B_single_anchor_kg"], BUD, members, COND, MR)
    assert e["admissible"] and e["basis"] == "kg" and e["inst"]["id"] == "MedicationRequest/r1"
    assert not evaluate(ep, ev, POL["B_single_anchor_kg"], BUD, members, COND, PROC)["admissible"]
    assert evaluate(ep, ev, POL["B_single_anchor_kg"], BUD, members, COND, PROC)["reason"] == "no_compatible_comparison_role"
    # MA has no admitted KG pair with C1 (pair absent) -> unavailable, not a contradiction
    gc = group_compat(ev, members, MA)
    assert gc["unavailable"] == 1 and gc["admitted_fraction_evaluated"] is None and gc["evidence_coverage"] == 0
    # policy D admits MA through the recorded order-administration reference to the admitted MR
    members[MR] = {"inst": ep.by_role[MR][0], "is_anchor": True}
    d = evaluate(ep, ev, POL["D_multi_anchor_group_documented"], BUD, members, COND, MA)
    assert d["admissible"] and d["basis"] == "documented_reference" and d["inst"]["id"] == "MedicationAdministration/a1"
    assert not evaluate(ep, ev, POL["C_multi_anchor_group"], BUD, members, COND, MA)["admissible"]
    # group compatibility: C2 vs {C1, MR}: C1-C2 unavailable, MR-C2 evaluated not admitted
    gc = group_compat(ev, members, COND2)
    assert (gc["eligible"], gc["evaluated"], gc["admitted"]) == (2, 1, 0) and gc["evidence_coverage"] == 0.5 and gc["admitted_fraction_all_eligible"] == 0


def test_self_equivalent_pair_is_incompatible():
    ev = evidence([(MR, MA, "applicable_evidence_found", 1.0)])
    assert ev.pair(MR, MA)["class"] == "incompatible"


def test_broader_and_non_counted_are_not_admitted():
    ev = evidence([(COND, MR, "contextual_evidence_only", 0.0), (COND2, MR, "applicable_evidence_found", 0.2)])
    assert ev.pair(COND, MR)["class"] == "evaluated" and ev.pair(COND, MR)["broader_context"]
    assert ev.pair(COND2, MR)["class"] == "evaluated"


def test_empirical_only_admitted_only_in_exploratory_policy():
    ep = episode()
    ev = evidence([])
    members = {COND2: {"inst": ep.by_role[COND2][0], "is_anchor": True}}
    assert not evaluate(ep, ev, POL["D_multi_anchor_group_documented"], BUD, members, COND2, MR2)["admissible"]
    e = evaluate(ep, ev, POL["E_exploratory_empirical"], BUD, members, COND2, MR2)
    assert e["admissible"] and e["basis"] == "empirical"


def test_radius_budget_rejects_long_paths():
    ep = episode()
    ev = evidence([(COND, COND2, "applicable_evidence_found", 1.0)])
    members = {COND: {"inst": ep.by_role[COND][0], "is_anchor": True}}
    e = evaluate(ep, ev, POL["B_single_anchor_kg"], {**BUD, "max_radius": 2}, members, COND, COND2)
    assert not e["admissible"] and e["reason"] == "outside_traversal_radius"


def test_secondary_anchor_only_from_selected_vocabulary_and_no_transitive_growth():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (MR, COND2, "applicable_evidence_found", 1.0)])
    seed = ep.by_role[COND][0]
    c = expand(ep, ev, POL["C_multi_anchor_group"], BUD, seed, selected={COND, MR})
    assert set(c["members"]) == {COND, MR, COND2}                          # MR is a selected anchor -> relevance source for C2
    c2 = expand(ep, ev, POL["C_multi_anchor_group"], BUD, seed, selected={COND})
    assert set(c2["members"]) == {COND, MR}                                # MR not selected -> cannot bring C2 in
    b = expand(ep, ev, POL["B_single_anchor_kg"], BUD, seed, selected={COND, MR})
    assert set(b["members"]) == {COND, MR}


def test_max_roles_budget_recorded():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (COND, COND2, "applicable_evidence_found", 1.0), (COND, MR2, "applicable_evidence_found", 1.0)])
    r = expand(ep, ev, POL["B_single_anchor_kg"], {**BUD, "max_roles": 2}, ep.by_role[COND][0], set())
    assert len(r["members"]) == 2 and r["stop"] == "max_roles"


def test_structure_has_no_member_member_edges_and_canonical_is_id_and_seed_independent():
    ep = episode()
    insts = [ep.by_role[COND][0], ep.by_role[COND2][0], ep.by_role[MA][0], ep.by_role[MR][0]]
    nodes, edges = structure(ep, insts)
    clin = {n for n, _, k in nodes if k == "clinical"}
    assert all(not (s in clin and d in clin) or p == "request" for s, p, d in edges)     # only recorded MA.request links two members
    assert ("Patient" not in json.dumps(edges))
    code, _ = canonical(nodes, edges)
    nodes2, edges2 = structure(ep, list(reversed(insts)))
    assert canonical(nodes2, edges2)[0] == code
    ren = {n: f"z{i}" for i, (n, _, _) in enumerate(nodes)}
    assert canonical([(ren[n], l, k) for n, l, k in nodes], [(ren[s], p, ren[d]) for s, p, d in edges])[0] == code
    assert pattern_id(code).startswith("M")


def test_canonical_distinguishes_direction_and_multiplicity():
    a = canonical([("x", "A", "c"), ("y", "B", "c")], [("x", "r", "y")])[0]
    b = canonical([("x", "A", "c"), ("y", "B", "c")], [("y", "r", "x")])[0]
    c = canonical([("x", "A", "c"), ("y", "B", "c"), ("z", "B", "c")], [("x", "r", "y"), ("x", "r", "z")])[0]
    assert a != b and a != c


def test_repeated_events_bind_distinct_nearest_instance():
    ep = episode()
    ep.by_role[MR].append(inst("r9", MR, "medication_request", "MedicationRequest", "E2", t="2100-01-02"))
    ev = evidence([(COND2, MR, "applicable_evidence_found", 1.0)])
    e = evaluate(ep, ev, POL["B_single_anchor_kg"], BUD, {COND2: {"inst": ep.by_role[COND2][0], "is_anchor": True}}, COND2, MR)
    assert e["inst"]["id"] == "MedicationRequest/r9" and len(e["path"]) == 2


@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="real-data run")
def test_real_stage6_run_outputs():
    d = ROOT / "runs/stage6/run"
    r = json.loads((d / "validation_report.json").read_text())
    assert r["all_checks_pass"] and r["inputs"]["unchanged"]
    assert r["increment_6_1"]["audit"]["stage5_pairs_without_fhir_path"] == 0
    occ = pl.read_parquet(d / "motif_occurrences.parquet")
    assert occ.filter(pl.col("config") != "E_exploratory_empirical").filter(pl.col("extension_bases").list.contains("empirical")).height == 0
    e = pl.read_parquet(d / "motif_edges.parquet")
    assert set(e["predicate"]) <= {"encounter", "context", "partOf", "request"}


# ---------------------------------------------------------------- Stage 6.1 corrections

CFG2 = json.loads((ROOT / "src/semgen2/resources/motif_config_v2.json").read_text())
FPOL, WPOL = CFG2["policies"]["F_corrected_clinical"], CFG2["policies"]["F_workflow_supplement"]
MA2 = "MedicationAdministration|ma|D1b"     # second product sharing D1's validated endpoint


def evidence2(pairs, extra_eps=None):
    ev = evidence(pairs)
    ev.role[MA2] = "medication_administration"
    ev.eps[MA2] = {"D1"}
    for k, v in (extra_eps or {}).items():
        ev.eps[k] = v
    return ev


def test_v1_config_unchanged_and_v2_keeps_a_to_e():
    assert "F_corrected_clinical" not in CFG["policies"] and CFG["policies"]["D_multi_anchor_group_documented"]["final"]
    for k in CFG["policies"]:
        a, b = dict(CFG["policies"][k]), dict(CFG2["policies"][k])
        a.pop("final", None), a.pop("note", None), b.pop("note", None)
        assert a == b


def test_order_fulfilment_alone_cannot_build_primary_motif():
    ep = episode()
    ev = evidence([])                          # no KG evidence at all
    seed = ep.by_role[MA][0]
    f = expand(ep, ev, FPOL, BUD, seed, {MA, MR})
    assert set(f["members"]) == {MA}           # request-linked MR not admitted in F
    w = expand(ep, ev, WPOL, BUD, seed, {MA, MR})
    assert set(w["members"]) == {MA, MR} and w["members"][MR]["basis"] == "documented_reference"


def test_qualifying_condition_medication_motif_and_request_edge_preserved():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (COND, MA, "applicable_evidence_found", 1.0)])
    f = expand(ep, ev, FPOL, BUD, ep.by_role[COND][0], {COND})
    assert set(f["members"]) == {COND, MR, MA} and all(m["basis"] in ("seed", "kg") for m in f["members"].values())
    nodes, edges = structure(ep, [m["inst"] for m in f["members"].values()])
    assert ("MedicationAdministration/a1", "request", "MedicationRequest/r1") in edges


def test_two_unrelated_conditions_sharing_indicated_medication_are_not_merged():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (COND2, MR, "applicable_evidence_found", 1.0), (COND, COND2, "no_admissible_path", 0.0)])
    c = expand(ep, ev, POL["C_multi_anchor_group"], BUD, ep.by_role[COND][0], {COND, MR})
    assert COND2 in c["members"]                                   # original C merges through the shared medication
    f = expand(ep, ev, FPOL, BUD, ep.by_role[COND][0], {COND, MR})
    assert COND2 not in f["members"] and f["final"][COND2]["reason"] == "insufficient_condition_group_evidence"
    # the second condition keeps its own anchor-centred motif, overlapping on the shared medication
    f2 = expand(ep, ev, FPOL, BUD, ep.by_role[COND2][0], {COND2, MR})
    assert set(f2["members"]) == {COND2, MR}


def test_explicitly_related_conditions_are_grouped():
    ep = episode()
    ev = evidence([(COND, COND2, "applicable_evidence_found", 1.0)])
    f = expand(ep, ev, FPOL, BUD, ep.by_role[COND][0], {COND})
    assert COND2 in f["members"]


def test_medication_seed_admits_first_condition_but_not_unsupported_second():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (COND2, MR, "applicable_evidence_found", 0.9)])
    f = expand(ep, ev, FPOL, BUD, ep.by_role[MR][0], {MR})
    conds = [r for r in f["members"] if r.startswith("Condition|")]
    assert len(conds) == 1
    other = (set([COND, COND2]) - set(conds)).pop()
    assert f["final"][other]["reason"] == "insufficient_condition_group_evidence"


def test_missing_mapping_and_broader_only_condition_relation_are_insufficient():
    ep = episode()
    for st in (None, "contextual_evidence_only", "mapping_unavailable"):
        pairs = [(COND, MR, "applicable_evidence_found", 1.0), (COND2, MR, "applicable_evidence_found", 1.0)]
        if st:
            pairs.append((COND, COND2, st, 0.0))
        f = expand(ep, evidence(pairs), FPOL, BUD, ep.by_role[COND][0], {COND, MR})
        assert COND2 not in f["members"] and f["final"][COND2]["reason"] == "insufficient_condition_group_evidence"


def test_secondary_anchor_cannot_bypass_condition_safeguard():
    ep = episode()
    ev = evidence([(COND, MR, "applicable_evidence_found", 1.0), (MR, COND2, "applicable_evidence_found", 1.0)])
    f = expand(ep, ev, FPOL, BUD, ep.by_role[COND][0], selected={COND, MR, COND2})
    assert f["members"][MR]["is_anchor"] and COND2 not in f["members"]


def test_repeated_ingredient_evidence_counts_once_and_roles_unchanged():
    ep = episode()
    ep.by_role[MA2].append(inst("a2", MA2, "medication_administration", "MedicationAdministration", "E1", path="context"))
    ev = evidence2([(COND, MA, "applicable_evidence_found", 1.0), (COND, MA2, "applicable_evidence_found", 1.0)])
    members = {MA: {"inst": ep.by_role[MA][0], "is_anchor": True}, MA2: {"inst": ep.by_role[MA2][0], "is_anchor": True}}
    gc = group_compat(ev, members, COND)
    assert (gc["admitted"], gc["eligible"]) == (2, 2) and (gc["units_admitted"], gc["units_eligible"]) == (1, 1)
    assert gc["admitted_fraction_all_eligible"] == gc["eff_admitted_fraction_all_eligible"] == 1.0
    f = expand(ep, ev, FPOL, BUD, ep.by_role[COND][0], {COND})
    assert {MA, MA2} <= set(f["members"])                          # both recorded roles kept


def test_different_evidence_or_endpoints_are_not_merged():
    ep = episode()
    ep.by_role[MA2].append(inst("a2", MA2, "medication_administration", "MedicationAdministration", "E1", path="context"))
    # same endpoint but Stage 5 recorded different evidence -> separate units
    ev = evidence2([(COND, MA, "applicable_evidence_found", 1.0), (COND, MA2, "applicable_evidence_found", 0.6)])
    members = {MA: {"inst": ep.by_role[MA][0], "is_anchor": True}, MA2: {"inst": ep.by_role[MA2][0], "is_anchor": True}}
    assert group_compat(ev, members, COND)["units_eligible"] == 2
    # combination product (two validated endpoints) is never merged with its single-ingredient component
    ev = evidence2([(COND, MA, "applicable_evidence_found", 1.0), (COND, MA2, "applicable_evidence_found", 1.0)], {MA2: {"D1", "D9"}})
    assert group_compat(ev, members, COND)["units_eligible"] == 2


def test_unverified_equivalence_stays_unresolved():
    ep = episode()
    ep.by_role[MA2].append(inst("a2", MA2, "medication_administration", "MedicationAdministration", "E1", path="context"))
    ev = evidence2([(COND, MA, "applicable_evidence_found", 1.0), (COND, MA2, "applicable_evidence_found", 1.0)], {MA2: set()})
    members = {MA: {"inst": ep.by_role[MA][0], "is_anchor": True}, MA2: {"inst": ep.by_role[MA2][0], "is_anchor": True}}
    gc = group_compat(ev, members, COND)
    assert gc["units_eligible"] == 2 and gc["unresolved_equivalence_pairs"] == 1


def test_zero_denominators_are_null_for_effective_scores():
    ep = episode()
    gc = group_compat(evidence([]), {PROC: {"inst": ep.by_role[PROC][0], "is_anchor": True}}, MR)
    assert gc["units_eligible"] == 0 and gc["eff_evidence_coverage"] is None and gc["eff_admitted_fraction_all_eligible"] is None


@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="real-data run")
def test_real_stage6_corrected_outputs():
    d = ROOT / "runs/stage6_corrected/run"
    r = json.loads((d / "validation_report.json").read_text())
    assert r["all_checks_pass"] and r["stage6_1"]["reproducibility"]["all_identical"]
    occ = pl.read_parquet(d / "motif_occurrences.parquet").filter(pl.col("config") == "F_corrected_clinical")
    assert occ.filter(pl.col("n_condition_roles") >= 2).height == 0
    assert occ.filter(pl.col("extension_bases").list.contains("documented_reference")).height == 0

"""Corrected Stage 5: context candidates, mapping/role corrections, empirical relevance, corrected KG retrieval,
connectivity and selection. Synthetic unit tests plus a real-data test over the corrected run."""
from __future__ import annotations

import copy
import json
import os

import polars as pl
import pytest

from semgen2.evidence import empirical as emp
from semgen2.evidence.context import candidate_summary, co_recorded, kbta_items
from semgen2.evidence.kg import CorrectedRelevance, build_path_index, load_edges, source_applicability
from semgen2.evidence.mapping_fix import history_or_status
from semgen2.evidence.stage5c import connectivity_v2, evidence_role, is_definitional, select_v2
from semgen2.settings import REPO_ROOT
from test_stage5_evidence import LABEL, edge, ind, parent, write

RES = REPO_ROOT / "src" / "semgen2" / "resources"
CFG2 = json.loads((RES / "evidence_config_v2.json").read_text())
REG2 = json.loads((RES / "relation_registry_v2.json").read_text())
RAW = json.loads((RES / "anchor_config_v1.json").read_text())


def dp(d, p, refs=("OMIM:1",), aspect=("P",)):
    return edge(d, p, "DIS-PHE", "PHENOTYPE_PRESENT", sources={"direct": ["OPEN_TARGETS"]}, references=list(refs), aspect=list(aspect),
                qualifier_not=False, frequency=[])


def ct(role, eps, adm="admissible"):
    return {"semantic_type": role, "role": role, "admissibility": adm, "endpoints": eps}


def engine(tmp_path, rows, concepts, records=None, c=None, broader_scored=False):
    c = copy.deepcopy(c or CFG2)
    e, stats = load_edges(write(tmp_path, rows), LABEL, log=lambda *_: None, policy=c["evidence_admission"], node_records=records or {})
    drugs = {n for v in concepts.values() for n, t, _ in v["endpoints"] if t == "DRG"}
    conds = {n for v in concepts.values() for n, t, _ in v["endpoints"] if t in ("DIS", "PHE")}
    ix = build_path_index(e, drugs, conds, LABEL, c, REG2, log=lambda *_: None)
    nchild = dict(e.filter(pl.col("family") == "ontological_subsumption").group_by("from").len().iter_rows())
    app = {a: b for a, b in e.filter(pl.col("source_applicability").is_not_null()).select("edge_id", "source_applicability").iter_rows()}
    rel = CorrectedRelevance(concepts, ix, REG2, c, app, set(c["evidence_admission"]["manifestation_source_applicability_admitted"]), LABEL, nchild,
                             broader_scored=broader_scored)
    return rel, stats, e


MED = lambda n="D1": ct("medication_request", [(n, "DRG", "ingredient_level")])
COND = lambda n="X", t="DIS", b="exact_identity": ct("condition", [(n, t, b)])


# ------------------------------------------------------------------ context (increment 1)

def _items():
    return pl.DataFrame({
        "patient_id": ["p1", "p1", "p1", "p2", "p2", "p1"],
        "item_key": ["A", "B", "C", "A", "B", "D"],
        "item_kind": ["condition", "medication_request", "condition", "condition", "medication_request", "condition"],
        "encounter_id": ["e1", "e2", "e3", "e9", "e9", None],
        "root_episode_id": ["r1", "r1", "r2", "r9", "r9", None],
        "source_instance_id": ["i1", "i2", "i3", "i4", "i5", "i6"], "item_source": ["recorded_concept"] * 6})


def test_context_same_patient_and_root_episode_only():
    occ = co_recorded(_items(), [["condition", "medication_request"], ["condition", "condition"]])
    s = candidate_summary(occ)
    assert set(zip(s["a"], s["b"])) == {("A", "B")}           # C is in another root episode; D has no encounter
    r = s.row(0, named=True)
    assert r["patients_root_episode"] == 2 and r["root_episodes"] == 2
    assert r["patients_same_encounter"] == 1                    # p2 records both in e9; p1 in different encounters of r1
    assert set(occ["patient_id"]) == {"p1", "p2"} and (occ["root_episode_id"].is_in(["r1", "r9"])).all()


def test_context_original_encounters_preserved_and_kind_bounded():
    occ = co_recorded(_items(), [["condition", "condition"]])
    assert occ.height == 0                                       # condition-medication not allowed here
    occ = co_recorded(_items(), [["condition", "medication_request"]])
    enc = dict(zip(occ["patient_id"], occ["encounters_both"].to_list()))
    assert enc["p1"] == [] and enc["p2"] == ["e9"]


def test_context_self_equivalent_dropped():
    occ = co_recorded(_items(), [["condition", "medication_request"]], self_equivalent={"A": "X", "B": "X"})
    assert occ.height == 0


def test_kbta_native_identity_and_exclusions():
    tf = pl.DataFrame({"patient_id": ["p"] * 4, "temporal_occurrence_id": ["t1", "t2", "t3", "t4"],
                       "temporal_feature_id": ["o|1::normative_state_at_latest::above", "o|1::normative_state_at_latest::within",
                                               "o|1::magnitude_bucket_at_max::5-9", "o|1::observed_normative_transition::within -> below"],
                       "observable_key": ["o|1"] * 4, "abstraction_type": ["normative_state_at_latest", "normative_state_at_latest", "magnitude_bucket_at_max", "observed_normative_transition"],
                       "abstraction_value": ["above", "within", "5-9", "within -> below"], "classification_status": ["definitive"] * 4,
                       "encounter_id": ["e"] * 4, "episode_id": ["r"] * 4})
    items, excl = kbta_items(tf, CFG2["context"]["kbta_feature_policy"])
    assert set(items["item_key"]) == {"KBTA::o|1::normative_state_at_latest::above", "KBTA::o|1::observed_normative_transition::within -> below"}
    assert dict(zip(excl["exclusion_reason"], excl["occurrences"]))["normal_state_only"] == 1


# ------------------------------------------------------------------ roles and mapping (increment 2)

def test_history_status_codes_by_classification_structure():
    assert history_or_status("http://hl7.org/fhir/sid/icd-10-cm", "Z79.4")
    assert history_or_status("http://hl7.org/fhir/sid/icd-9-cm", "V15.82")
    assert history_or_status("http://hl7.org/fhir/sid/icd-9-cm", "E849.7")
    assert history_or_status("http://hl7.org/fhir/sid/icd-10-cm", "I10") is None
    assert history_or_status("http://hl7.org/fhir/sid/icd-9-cm", "401.9") is None
    m = "Condition|encounter_diagnosis|http://hl7.org/fhir/sid/icd-10-cm|Z79.4"
    assert evidence_role("Condition:encounter_diagnosis", "clinical_finding", [m]) == "history_or_status"
    assert evidence_role("Condition:encounter_diagnosis", "disease_or_condition",
                         [m, "Condition|encounter_diagnosis|http://hl7.org/fhir/sid/icd-10-cm|I10"]) == "condition"


def test_source_applicability_classes():
    assert source_applicability(["OMIM:125853"], {"OMIM:125853"}) == "own_record_cited"
    assert source_applicability(["OMIM:613120", "PMID:1"], {"OMIM:125853"}) == "foreign_record_cited"
    assert source_applicability(["PMID:1"], {"ORPHA:5"}) == "literature_only_node_is_record"
    assert source_applicability(["PMID:1"], set()) == "literature_only_no_record"
    assert source_applicability(["Orphanet:5"], {"ORPHA:5"}) == "own_record_cited"


# ------------------------------------------------------------------ KG retrieval (increment 4)

def test_non_P_aspects_rejected_from_manifestation(tmp_path):
    rel, stats, e = engine(tmp_path, [dp("X", "P", aspect=("I",)), dp("Y", "P")], {"d": COND("X"), "f": COND("P", "PHE")})
    assert stats["rejected"].get("DIS-PHE:non_manifestation_aspect:I") == 1
    assert e.filter(pl.col("family") == "disease_manifestation").height == 1


def test_mendelian_transfer_blocked_own_record_admitted(tmp_path):
    rows = [dp("X", "P", refs=("OMIM:9",)), dp("Y", "P", refs=("OMIM:1",))]
    rel, _, _ = engine(tmp_path, rows, {"x": COND("X"), "y": COND("Y"), "f": COND("P", "PHE")}, records={"X": {"OMIM:1"}, "Y": {"OMIM:1"}})
    bx, by = rel.pair("x", "f"), rel.pair("y", "f")
    assert bx["status"] == "evidence_blocked_by_policy" and bx["n_paths_applicability_blocked"] == 1 and bx["r_kg"] is None
    assert by["status"] == "applicable_evidence_found" and by["r_kg"] == 1.0


def test_endpoint_incompatible_is_not_a_completed_search(tmp_path):
    rel, _, _ = engine(tmp_path, [dp("X", "P")], {"a": COND("P", "PHE"), "b": COND("PP", "PHE")})
    r = rel.pair("a", "b")
    assert r["feasible_families"] == "ontological_subsumption"      # PHE x PHE: only subsumption is feasible
    rel2, _, _ = engine(tmp_path, [ind("D1", "X")], {"m": MED(), "u": ct("condition", [], "unverified_mapping")})
    assert rel2.pair("m", "u")["status"] == "mapping_unavailable" and rel2.pair("m", "u")["n_paths_found"] == 0


def test_broader_endpoint_evidence_contextual_by_default(tmp_path):
    rows = [ind("D1", "X"), dp("X", "P")]
    concepts = {"m": MED(), "c": COND("X", "DIS", "broader"), "f": COND("P", "PHE")}
    rel, _, _ = engine(tmp_path, rows, concepts, records={"X": {"OMIM:1"}})
    for r in (rel.pair("m", "c"), rel.pair("c", "f")):
        assert r["status"] == "contextual_evidence_only" and r["r_kg"] is None


def test_broader_endpoint_sensitivity_target_side_scored_source_side_contextual(tmp_path):
    rows = [ind("D1", "X"), dp("X", "P")]
    concepts = {"m": MED(), "c": COND("X", "DIS", "broader"), "f": COND("P", "PHE")}
    rel, _, _ = engine(tmp_path, rows, concepts, records={"X": {"OMIM:1"}}, broader_scored=True)
    r = rel.pair("m", "c")                                   # drug indicated for the parent of the recorded concept
    assert r["status"] == "applicable_evidence_found" and r["r_kg"] == 0.5 and r["evidence_basis"] == "broader_endpoint"
    s = rel.pair("c", "f")                                   # the parent's manifestation is not transferred to the child
    assert s["status"] == "contextual_evidence_only" and s["r_kg"] is None


def test_broader_hop_counts_toward_length_and_hub(tmp_path):
    rows = [ind("D1", "XP"), parent("XP", "X")]
    rel, _, _ = engine(tmp_path, rows, {"m": MED(), "c": COND("X", "DIS", "broader")}, broader_scored=True)
    r = rel.pair("m", "c")                                   # bridged path (2) + broader step (1) = 3 > L
    assert r["status"] == "contextual_evidence_only" and r["n_paths_contextual"] == 1


def test_path_count_reconciliation(tmp_path):
    rows = [ind("D1", "HUB")] + [parent("HUB", f"K{i}") for i in range(30)] + [parent("HUB", "X"), ind("D1", "X")]
    rel, _, _ = engine(tmp_path, rows, {"m": MED(), "c": COND("X")})
    r = rel.pair("m", "c")
    assert r["n_paths_found"] == r["n_paths_applicable"] + r["n_paths_hub_blocked"] + r["n_paths_applicability_blocked"] + r["n_paths_contextual"]
    assert r["n_paths_hub_blocked"] == 1 and r["n_paths_applicable"] == 1


def test_pair_cache_symmetric(tmp_path):
    rel, _, _ = engine(tmp_path, [ind("D1", "X")], {"m": MED(), "c": COND("X")})
    assert rel.pair("m", "c")["r_kg"] == rel.pair("c", "m")["r_kg"] == 1.0 and len(rel.cache) == 1


# ------------------------------------------------------------------ empirical (increment 3)

def test_contingency_and_smoothing_by_hand():
    a, b, e = 0b1111, 0b0111, (1 << 10) - 1                # 10 patients; A in 4, B in 3, both in 3
    n11, n1, m1, n = emp.table(a, b, e)
    assert (n11, n1, m1, n) == (3, 4, 3, 10)
    s = emp.stats(n11, n1, m1, n)
    assert s["expected"] == pytest.approx(1.2) and s["lift"] == pytest.approx(2.5)
    assert s["smoothed_lift"] == pytest.approx(3.5 * 12 / (5 * 4))


def test_measurement_coverage_restricts_population():
    a, b = 0b1111, 0b0011
    measured = 0b0011                                       # only two patients measured the observable
    assert emp.table(a, b, measured) == (2, 2, 2, 2)


def test_fisher_and_bh():
    assert emp.fisher_greater(0, 5, 5, 20) == 1.0
    assert emp.fisher_greater(5, 5, 5, 20) == pytest.approx(1 / 15504, rel=1e-6)
    q = emp.bh([0.01, 0.04, 0.03, 0.5])
    assert q == pytest.approx([0.04, 0.16 / 3, 0.16 / 3, 0.5], rel=1e-9)


def test_bootstrap_deterministic():
    b1, b2 = emp.Bootstrap(20, 30, 7), emp.Bootstrap(20, 30, 7)
    a, b, e = 0b1111100000, 0b1111000000, (1 << 20) - 1
    assert b1.smoothed_lift_ci(a, b, e) == b2.smoothed_lift_ci(a, b, e)


def test_empirical_status_classes():
    c = CFG2["empirical_relevance"]
    s = emp.stats(9, 9, 10, 100)
    assert emp.classify(s, c, True, 0.001, 2.0) == "definitionally_dependent"
    assert emp.classify(emp.stats(90, 95, 92, 100), c, False, 0.001, 2.0) == "near_universal"
    assert emp.classify(emp.stats(2, 3, 3, 100), c, False, None, None) == "sparse"
    assert emp.classify(s, c, False, 0.001, 2.0) == "supported"
    assert emp.classify(s, c, False, 0.2, 2.0) == "weak"
    assert emp.classify(emp.stats(5, 5, 5, 10), c, False, 0.001, 2.0) == "unavailable_insufficient_population"


def test_definitional_dependency_rules():
    class R:
        @staticmethod
        def snomed_ancestors(s):
            return {"P"} if s == "C" else set()
    cc = {"sct": {"C"}, "anc": {"P"}, "phe": set(), "cui": set(), "interprets": set()}
    assert is_definitional(cc, {"sct": {"C"}, "phe": set(), "cui": set()}, R)
    assert is_definitional(cc, {"sct": {"P"}, "phe": set(), "cui": set()}, R)           # condition is-a derived finding
    assert is_definitional({**cc, "phe": {"HP_1"}}, {"sct": set(), "phe": {"HP_1"}, "cui": set()}, R)
    assert is_definitional({**cc, "interprets": {"obs"}}, {"sct": set(), "phe": set(), "cui": set(), "interprets": {"obs"}}, R)
    assert is_definitional(cc, {"sct": {"Z"}, "phe": set(), "cui": set()}, R) is None


# ------------------------------------------------------------------ connectivity and selection (increment 5)

def test_eq14_deduplicates_comparison_identities():
    cs = pl.DataFrame({"anchor_key": ["a"] * 4, "comparison_identity": ["EP:D1", "EP:D1", "EP:D2", "v4"],
                       "evaluation_status": ["applicable_evidence_found", "applicable_evidence_found", "no_admissible_path", "mapping_unavailable"],
                       "r_kg": [1.0, 1.0, None, None], "context_compatible": [True, False, True, False]})
    c = connectivity_v2(cs, 0.5, 0.2, {"a": {"status": "admissible"}}).row(0, named=True)
    assert c["comparison_ct_rows"] == 4 and c["qualifying_ct_rows"] == 2
    assert c["comparison_identities"] == 3 and c["qualifying"] == 1 and c["evaluated"] == 2 and c["unknown"] == 1
    assert c["c_kg"] == pytest.approx(1 / 3)
    assert c["comparison_identities_context"] == 2 and c["c_kg_contextual"] == pytest.approx(1 / 2)


def _cands(n_pos, n_zero, n_unk):
    rows = []
    for i in range(n_pos + n_zero + n_unk):
        rows.append({"anchor_key": f"k{i:02d}", "anchor_type": "T", "eligible": True, "support": 10 + i, "informativeness_bits": 1.0 / (i + 1),
                     "members": [], "semantic_type": "disease_or_condition"})
    cand = pl.DataFrame(rows)
    conn = pl.DataFrame({"anchor_key": [r["anchor_key"] for r in rows],
                         "c_kg": [0.1 + i / 100 for i in range(n_pos)] + [0.0] * n_zero + [None] * n_unk,
                         "c_kg_unavailable_reason": [None] * (n_pos + n_zero) + ["anchor mapping unverified_mapping"] * n_unk})
    return cand, conn


def test_selection_positive_only_no_forced_fill_and_labels():
    cand, conn = _cands(3, 4, 2)
    c = copy.deepcopy(CFG2)
    c["type_quota"]["default_k_t"] = 5
    df, summ = select_v2(cand, conn, {}, {"k05": 1}, c, RAW)
    sel = df.filter(pl.col("selected"))
    assert sel.height == 3 and (sel["c_kg"] > 0).all()                       # 2 quota slots stay empty
    assert summ["T"]["evidence_evaluated"]["unused_quota"] == 2
    tiers = dict(zip(df["anchor_key"], df["evidence_tier"]))
    assert tiers["k05"] == "empirical_provisional" and tiers["k04"] == "kg_evaluated_zero" and tiers["k07"] == "unresolved"
    assert df.filter(pl.col("candidate_label") == "KG-supported anchor candidate")["c_kg"].min() > 0


def test_ranking_deterministic():
    cand, conn = _cands(6, 0, 0)
    a, _ = select_v2(cand, conn, {}, {}, CFG2, RAW)
    b, _ = select_v2(cand.sample(fraction=1, shuffle=True, seed=1), conn, {}, {}, CFG2, RAW)
    assert a.sort("anchor_key")["rank_in_type"].to_list() == b.sort("anchor_key")["rank_in_type"].to_list()


# ------------------------------------------------------------------ real data

@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_corrected_stage5_outputs():
    run = REPO_ROOT / "runs" / "stage5_corrected" / "run"
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["all_checks_pass"], [c for c in rep["checks"] if not c["pass"]]
    assert rep["benchmarks"]["original_pairs_co_recorded_in_root_episode"] == 150646
    pa = pl.read_parquet(run / "patient_anchors.parquet")
    assert not {"r_kg", "r_emp", "path_ids"} & set(pa.columns)
    occ = pl.read_parquet(run / "context_pair_bindings.parquet")
    items = pl.read_parquet(run / "context_items.parquet")
    pk = items.select("patient_id", pl.col("item_key").alias("a")).unique()
    assert occ.join(pk, on=["patient_id", "a"], how="anti").height == 0
    pairs = pl.read_parquet(run / "clinical_relevance_pairs.parquet")
    assert (pairs["n_paths_found"] == pairs["n_paths_applicable"] + pairs["n_paths_hub_blocked"] + pairs["n_paths_applicability_blocked"] + pairs["n_paths_contextual"]).all()
    cand = pl.read_parquet(run / "anchor_candidates.parquet").filter(pl.col("selected"))
    assert (cand["c_kg"] > 0).all()
    et = pl.read_parquet(run / "empirical_relevance.parquet")
    assert ((et["n11"] <= et["n_a"]) & (et["n_a"] <= et["n_eligible"])).all()


# ================================================================== final correction (evidence_config_v3)

from semgen2.evidence.mapping_fix import clinical_role                                     # noqa: E402
from semgen2.evidence.stage5c import contextual_connectivity, increment3_universe, occurrence_support, select_v3   # noqa: E402

CFG3 = json.loads((RES / "evidence_config_v3.json").read_text())
I10, I9 = "http://hl7.org/fhir/sid/icd-10-cm", "http://hl7.org/fhir/sid/icd-9-cm"


def test_v2_config_unchanged_by_final_correction():
    assert not CFG2.get("final_correction") and CFG3["final_correction"]
    assert CFG2["evidence_admission"]["manifestation_source_applicability_admitted"] == ["own_record_cited", "literature_only_node_is_record"]


def test_clinical_role_classes_from_icd_structure():
    cases = {("Z85.3", I10): "historical_condition", ("Z80.0", I10): "family_history", ("V16.3", I9): "family_history",
             ("W19.XXXA", I10): "external_cause", ("E880.9", I9): "external_cause", ("Z51.5", I10): "administrative_or_workflow",
             ("Z79.01", I10): "clinical_status_or_contextual_factor", ("Z68.41", I10): "clinical_status_or_contextual_factor",
             ("V58.61", I9): "unresolved_clinical_role", ("V62.84", I9): "clinical_status_or_contextual_factor", ("V66.7", I9): "administrative_or_workflow", ("V10.3", I9): "historical_condition", ("Z59.0", I10): "clinical_status_or_contextual_factor"}
    for (code, sysm), want in cases.items():
        assert clinical_role(sysm, code, "clinical_finding", set())[0] == want, code
    assert clinical_role(I10, "N17.9", "disease_or_condition", set())[0] == "current_condition"
    assert clinical_role(I10, "R05", "clinical_finding", set())[0] == "clinical_finding"
    assert clinical_role(I10, "X99", None, set())[0] == "external_cause"
    # SNOMED CT context hierarchy: precedence for ordinary codes, must agree for supplementary codes
    assert clinical_role(I10, "I25.2", "disease_or_condition", {"417662000"})[0] == "historical_condition"
    assert clinical_role(I10, "Z85.3", "clinical_finding", {"416471007"})[0] == "unresolved_clinical_role"
    assert clinical_role(I10, "Z80.0", "clinical_finding", {"416471007"})[0] == "family_history"


def test_literature_only_annotation_not_counted_under_v3(tmp_path):
    rows = [dp("X", "P", refs=("PMID:1",))]
    concepts = {"D": COND("X"), "F": COND("P", "PHE")}
    rec = {"X": {"OMIM:181500"}}
    r2, _, _ = engine(tmp_path, rows, concepts, records=rec, c=CFG2)
    r3, _, _ = engine(tmp_path, rows, concepts, records=rec, c=CFG3)
    assert r2.pair("D", "F")["r_kg"] is not None                       # previous run: admitted
    p3 = r3.pair("D", "F")
    assert p3["r_kg"] is None and p3["n_paths_applicability_blocked"] == 1 and p3["status"] == "evidence_blocked_by_policy"
    r3o, _, _ = engine(tmp_path, [dp("X", "P", refs=("OMIM:181500",))], concepts, records=rec, c=CFG3)
    assert r3o.pair("D", "F")["r_kg"] is not None                      # own record cited: still admitted


def test_by_adjustment():
    q = emp.bh([0.01, 0.02, 0.03, 0.5])
    qb = emp.by_from_bh(q)
    cm = 1 + 1 / 2 + 1 / 3 + 1 / 4
    assert all(abs(b - min(1.0, a * cm)) < 1e-12 for a, b in zip(q, qb)) and all(b >= a for a, b in zip(q, qb))


def _universe(tmp_path):
    P = [f"p{i}" for i in range(10)]
    items = []

    def add(k, kind, pats):
        for p in pats:
            i = int(p[1:])
            items.append({"patient_id": p, "item_key": k, "item_kind": kind, "encounter_id": f"e{i}", "root_episode_id": f"r{i}"})
    add("C1", "condition", P[:5])
    add("C2", "condition", P[:1])                         # marginal 1 < 2: never testable
    add("M1", "medication_request", P[:5])                # perfectly co-recorded with C1
    add("M2", "medication_request", P[5:])                # never co-recorded with C1: zero joint support
    add("KBTA::obs|x::normative_state_at_max::above", "kbta_feature", P[:4])
    enc = pl.DataFrame({"patient_id": P, "root_id": [f"r{i}" for i in range(10)], "encounter_id": [f"e{i}" for i in range(10)],
                        "period_start": [f"2020-01-0{i}" if i < 10 else "" for i in range(10)]})
    mb = pl.DataFrame({"patient_id": P[:8] + P[8:], "episode_id": [f"r{i}" for i in range(10)], "observable_key": ["obs|x"] * 10,
                       "normative_state": ["above"] * 4 + ["within"] * 4 + ["unknown"] * 2, "observation_id": [f"o{i}" for i in range(10)]})
    (tmp_path / "s2").mkdir(exist_ok=True)
    mb.write_parquet(tmp_path / "s2" / "measurement_buckets.parquet")
    c = copy.deepcopy(CFG3)
    c["empirical_relevance"].update(min_joint_support=2, min_eligible_population=4, bootstrap_replicates=20)
    c["context"]["allowed_kind_pairs"] = [["condition", "medication_request"], ["condition", "kbta_feature"], ["medication_request", "kbta_feature"]]
    inc1 = {"items": pl.DataFrame(items), "encounters": enc}
    return increment3_universe(inc1, c, tmp_path / "s2", {}, {}, None, log=lambda *_: None)


def test_hypothesis_family_predefined_with_zero_joint(tmp_path):
    r = _universe(tmp_path)
    f, t = r["family"], r["table"]
    assert f["predefined_hypotheses"] == 8                      # 2x2 + 2x1 + 2x1
    assert f["tested"] == 5 and f["excluded_marginal_support_or_population"] == 3    # every pair with C2
    assert f["tested_zero_joint_support"] == 2 and f["multiplicity_denominator"] == t.filter(pl.col("tested")).height
    z = t.filter((pl.col("a") == "C1") & (pl.col("b") == "M2")).row(0, named=True)
    assert z["n11"] == 0 and z["p_fisher_greater"] == 1.0 and z["empirical_status"] == "weak_or_insufficient"
    k = t.filter(pl.col("b").str.starts_with("KBTA") & (pl.col("a") == "C1")).row(0, named=True)
    assert k["n_eligible"] == 8 and k["unmeasured_patients"] == 0 and k["measured_unknown_state_patients"] == 2    # coverage restriction
    assert k["n11"] == 4 and k["n_a"] == 5
    m = t.filter((pl.col("a") == "C1") & (pl.col("b") == "M1")).row(0, named=True)
    assert abs(m["p_fisher_greater"] - emp.fisher_greater(5, 5, 5, 10)) < 1e-12
    assert (t.filter(pl.col("tested"))["q_by"] >= t.filter(pl.col("tested"))["q_bh"]).all()


def test_hypothesis_family_deterministic(tmp_path):
    a, b = _universe(tmp_path)["table"], _universe(tmp_path)["table"]
    assert a.equals(b)


def test_contextual_connectivity_dedup_and_denominators():
    cs = pl.DataFrame({"anchor_key": ["A"] * 4, "comparison_key": ["v1", "v2", "v3", "v4"], "comparison_identity": ["EP:x", "EP:x", "v3", "v4"],
                       "evaluation_status": ["applicable_evidence_found", "applicable_evidence_found", "mapping_unavailable", "applicable_evidence_found"],
                       "r_kg": [1.0, 1.0, None, 1.0], "context_compatible": [True, True, True, False]})
    c = contextual_connectivity(cs, {("A", "v1")}, 0.5, 0.2).row(0, named=True)
    assert c["va_identities"] == 3 and c["ctx_comparisons"] == 2 and c["ctx_qualifying_kg"] == 1      # two products, one identity
    assert c["ctx_unknown"] == 1 and c["ctx_empirical_supported"] == 1 and c["ctx_both"] == 1
    assert abs(c["c_kg_ctx"] - 1 / 3) < 1e-12 and abs(c["c_kg_ctx_ratio"] - 1 / 2) < 1e-12           # numerator within V_a
    low = contextual_connectivity(cs.with_columns(pl.lit("mapping_unavailable").alias("evaluation_status")), set(), 0.5, 0.2).row(0, named=True)
    assert low["c_kg_ctx"] is None and low["c_kg_ctx_unavailable_reason"]                                # unknown, not zero


def _sel_inputs(n_kg, n_prov, n_rest):
    n = n_kg + n_prov + n_rest
    keys = [f"k{i:02d}" for i in range(n)]
    cand = pl.DataFrame({"anchor_key": keys, "anchor_type": ["T"] * n, "eligible": [True] * n, "support": [10 + i for i in range(n)],
                         "informativeness_bits": [1.0 / (i + 1) for i in range(n)], "members": [[] for _ in range(n)], "semantic_type": ["disease_or_condition"] * n})
    conn = pl.DataFrame({"anchor_key": keys, "c_kg": [0.1] * n, "c_kg_unavailable_reason": [None] * n, "contextual_only_identities": [0] * n})
    ctxc = pl.DataFrame({"anchor_key": keys, "c_kg_ctx": [0.05 + i / 100 for i in range(n_kg)] + [0.0] * (n - n_kg), "c_kg_ctx_unavailable_reason": [None] * n})
    per = {k: (10, 1 + i) for i, k in enumerate(keys[n_kg:n_kg + n_prov])}
    return cand, conn, ctxc, per


def test_select_v3_tiers_free_slots_and_no_fill():
    c = copy.deepcopy(CFG3)
    c["type_quota"]["default_k_t"] = 4
    df, s = select_v3(*_sel_inputs(2, 3, 2)[:3], {}, _sel_inputs(2, 3, 2)[3], c, RAW)
    t = dict(zip(df["anchor_key"], df["evidence_tier"]))
    sel = set(df.filter(pl.col("selected"))["anchor_key"])
    assert {k for k, v in t.items() if v == "kg_supported"} <= sel and len(sel) == 4                    # 2 KG + 2 provisional in the 2 free slots
    assert sum(t[k] == "empirical_provisional" for k in sel) == 2 and s["T"]["free_slots_after_kg"] == 2
    assert df.filter(pl.col("evidence_tier") == "unresolved_relevance")["selected"].not_().all()
    df2, s2 = select_v3(*_sel_inputs(5, 3, 0)[:3], {}, _sel_inputs(5, 3, 0)[3], c, RAW)
    assert df2.filter(pl.col("selected") & (pl.col("evidence_tier") == "empirical_provisional")).height == 0     # no free slot
    df3, s3 = select_v3(*_sel_inputs(1, 0, 4)[:3], {}, {}, c, RAW)
    assert df3.filter(pl.col("selected")).height == 1 and s3["T"]["unused_quota"] == 3                            # quota is a maximum


def test_occurrence_support_is_per_patient_episode():
    pa = pl.DataFrame({"patient_id": ["p1", "p2", "p3"], "root_episode_id": ["r1", "r2", None], "anchor_key": ["A", "A", "A"],
                       "concept_instance_id": ["i1", "i2", "i3"]})
    occ = pl.DataFrame({"a": ["A", "A"], "b": ["V", "W"], "patient_id": ["p1", "p2"], "root_episode_id": ["r1", "r2"]})
    x = occurrence_support(pa, occ, {("A", "V")}, set())
    st = dict(zip(x["patient_id"], x["occurrence_evidence_status"]))
    assert st == {"p1": "contextually_supported_kg", "p2": "unresolved_seed", "p3": "unresolved_seed_no_episode"}
    # the same partner recorded for another patient never supports this occurrence
    x2 = occurrence_support(pa.filter(pl.col("patient_id") == "p2"), occ.with_columns(pl.lit("V").alias("b")).filter(pl.col("patient_id") == "p1"), {("A", "V")}, set())
    assert x2["occurrence_evidence_status"].to_list() == ["unresolved_seed"]


@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_final_stage5_outputs():
    run = REPO_ROOT / "runs" / "stage5_final" / "run"
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["all_checks_pass"], [c for c in rep["checks"] if not c["pass"]]
    assert rep["benchmarks"]["original_qualifying_pairs"] == 796
    f = rep["empirical_family"]
    assert f["tested_zero_joint_support"] > 0 and f["multiplicity_denominator"] == f["tested"]
    et = pl.read_parquet(run / "empirical_relevance.parquet")
    assert et.filter(pl.col("tested")).height == f["tested"]
    sup = et.filter(pl.col("empirical_status") == "supported")
    assert (sup["q_bh"] <= CFG3["empirical_relevance"]["fdr_q"]).all() and (sup["n11"] >= CFG3["empirical_relevance"]["min_joint_support"]).all()
    cand = pl.read_parquet(run / "anchor_candidates.parquet").filter(pl.col("eligible"))
    assert (cand.filter(pl.col("selected") & pl.col("evidence_tier").str.starts_with("kg"))["c_kg_ctx"] > 0).all()
    assert cand.filter(pl.col("evidence_tier") == "unresolved_relevance")["selected"].not_().all()
    pa = pl.read_parquet(run / "patient_anchors.parquet")
    assert not {"r_kg", "r_emp", "path_ids"} & set(pa.columns)
    assert pa.filter(pl.col("root_episode_id").is_null())["occurrence_evidence_status"].str.starts_with("unresolved").all()
    paths = pl.read_parquet(run / "evidence_paths.parquet")
    man = paths.filter((pl.col("family") == "disease_manifestation") & (pl.col("path_class") == "applicable"))
    assert man.is_empty() or man["source_applicability"].str.split(";").explode().is_in(["own_record_cited"]).all()

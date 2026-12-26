"""Stage 5: mapping safeguards, typed OptimusKG path retrieval, Eq. 17, Eq. 14 connectivity, Eq. 15 scoring."""
from __future__ import annotations

import copy
import json
import os

import polars as pl
import pytest

from semgen2.evidence.kg import ClinicalRelevance, build_path_index, eq17, load_edges
from semgen2.evidence.stage5 import (admissibility, aggregate_discrepancy, apply_ht, connectivity, ht_review, qualifies,
                                     score_and_select)
from semgen2.settings import REPO_ROOT

RES = REPO_ROOT / "src" / "semgen2" / "resources"
CFG = json.loads((RES / "evidence_config_v1.json").read_text())
REG = json.loads((RES / "relation_registry_v1.json").read_text())
LABEL = {"D1": "DRG", "D2": "DRG", "X": "DIS", "XP": "DIS", "XC": "DIS", "Y": "DIS", "P": "PHE", "PP": "PHE", "PC": "PHE", "HUB": "DIS"}
LABEL.update({f"K{i}": "DIS" for i in range(40)})


def edge(f, t, label, relation, **props):
    return {"from": f, "to": t, "label": label, "relation": relation, "undirected": True, "properties": json.dumps(props)}


def ind(f, t, src="DRUG_CENTRAL", phase=None, conflict=False, extra=()):
    ra = [{"source": src, "relation": "INDICATION"}] + list(extra)
    return edge(f, t, "DRG-DIS", "INDICATION", sources={"direct": [src]}, highest_clinical_trial_phase=phase,
                relation_assertions=ra, relation_conflict=conflict, reference_ids=[])


def parent(p, c, lab="DIS-DIS"):
    return edge(p, c, lab, "PARENT", sources={"direct": ["X"]})


def write(tmp_path, rows):
    p = tmp_path / "edges.parquet"
    pl.DataFrame(rows).write_parquet(p)
    return p


def cfg(**kw):
    c = copy.deepcopy(CFG)
    for k, v in kw.items():
        if k in ("max_path_length", "hub_max_children", "max_bridge_expansions_per_node"):
            c["path_search"][k]["value"] = v
        else:
            c[k]["value"] = v
    return c


def engine(tmp_path, rows, concepts, c=None):
    c = c or cfg()
    e, stats = load_edges(write(tmp_path, rows), LABEL, log=lambda *_: None)
    drugs = {n for v in concepts.values() for n, t, _ in v["endpoints"] if t == "DRG"}
    conds = {n for v in concepts.values() for n, t, _ in v["endpoints"] if t in ("DIS", "PHE")}
    ix = build_path_index(e, drugs, conds, LABEL, c, REG, log=lambda *_: None)
    return ClinicalRelevance(concepts, ix, REG, c), stats


def ct(sem, role, eps, adm="admissible"):
    return {"semantic_type": sem, "role": role, "admissibility": adm, "endpoints": eps}


MED = lambda n="D1": ct("medication_request", "medication_requested", [(n, "DRG", "ingredient_level")])
DIS = lambda n="X": ct("disease_or_condition", "encounter_diagnosis", [(n, "DIS", "exact_identity")])
FND = lambda n="P": ct("clinical_finding", "encounter_diagnosis", [(n, "PHE", "exact_identity")])


# ------------------------------------------------------------------ Eq. 17

def test_eq17_product_decay_and_max():
    assert eq17([(1, [0.8])], 0.5) == pytest.approx(0.8)
    assert eq17([(2, [0.8, 0.5])], 0.5) == pytest.approx(0.5 * 0.4)
    assert eq17([(2, [1.0, 1.0]), (1, [0.3])], 0.5) == pytest.approx(0.5)
    assert eq17([], 0.5) is None                              # no path: unknown, not zero


def test_eq17_rejects_invalid_reliability():
    with pytest.raises(ValueError):
        eq17([(1, [1.2])], 0.5)
    with pytest.raises(ValueError):
        eq17([(2, [1.0])], 0.5)


# ------------------------------------------------------------------ edge admission and typed paths

def test_approved_indication_counted_direct(tmp_path):
    rel, _ = engine(tmp_path, [ind("D1", "X")], {"m": MED(), "d": DIS()})
    r = rel.pair("m", "d")
    assert r["status"] == "valid_computed" and r["r_kg"] == 1.0 and r["paths"][0]["edge_ids"] == ["okg:edges.parquet#0"]
    assert r["paths"][0]["relations"] == ["INDICATION"] and r["path_orientation"] == "a_to_v"


def test_investigational_indication_stored_not_counted(tmp_path):
    rel, _ = engine(tmp_path, [ind("D1", "X", src="OPEN_TARGETS", phase=2.0)], {"m": MED(), "d": DIS()})
    r = rel.pair("m", "d")
    assert r["status"] == "no_admissible_path" and r["r_kg"] is None
    assert r["paths"][0]["family"] == "investigational_indication"


def test_open_targets_phase4_counts_as_approved(tmp_path):
    rel, _ = engine(tmp_path, [ind("D1", "X", src="OPEN_TARGETS", phase=4.0)], {"m": MED(), "d": DIS()})
    assert rel.pair("m", "d")["r_kg"] == 1.0


def test_conflicting_assertions_rejected(tmp_path):
    rows = [ind("D1", "X", conflict=True, extra=[{"source": "DRUG_CENTRAL", "relation": "CONTRAINDICATION"}])]
    rel, stats = engine(tmp_path, rows, {"m": MED(), "d": DIS()})
    assert rel.pair("m", "d")["status"] == "no_admissible_path"
    assert stats["rejected"]["DRG-DIS:relation_conflict"] == 1


def test_nonspecific_association_rejected(tmp_path):
    rows = [edge("D1", "P", "DRG-PHE", "ASSOCIATED_WITH", relation_assertions=[{"source": "OPEN_TARGETS", "relation": "ASSOCIATED_WITH"}])]
    rel, stats = engine(tmp_path, rows, {"m": MED(), "f": FND()})
    assert rel.pair("m", "f")["n_paths_found"] == 0
    assert any("family_not_admissible" in k for k in stats["rejected"])


def test_contraindication_is_not_treatment_relevance(tmp_path):
    rows = [edge("D1", "X", "DRG-DIS", "CONTRAINDICATION", relation_assertions=[{"source": "DRUG_CENTRAL", "relation": "CONTRAINDICATION"}])]
    rel, _ = engine(tmp_path, rows, {"m": MED(), "d": DIS()})
    r = rel.pair("m", "d")
    assert r["r_kg"] is None and r["r_by_family"] == {"contraindication": 1.0} and r["direct_counted_ci"]


def test_bridge_only_in_documented_direction(tmp_path):
    # indicated for parent XP of the recorded X: admitted (parent_of_target); indicated for child XC of X: not admitted
    rows = [ind("D1", "XP"), parent("XP", "X"), ind("D2", "XC"), parent("X", "XC")]
    rel, _ = engine(tmp_path, rows, {"m1": MED("D1"), "m2": MED("D2"), "d": DIS()})
    assert rel.pair("m1", "d")["r_kg"] == pytest.approx(CFG["rho"]["value"])
    assert rel.pair("m2", "d")["status"] == "no_admissible_path"


def test_negated_and_zero_frequency_manifestation_rejected(tmp_path):
    rows = [edge("X", "P", "DIS-PHE", "PHENOTYPE_ABSENT", qualifier_not=True, frequency=[]),
            edge("Y", "P", "DIS-PHE", "PHENOTYPE_PRESENT", qualifier_not=False, frequency=["0/12"]),
            edge("X", "PC", "DIS-PHE", "PHENOTYPE_PRESENT", qualifier_not=False, frequency=["3/5"]), parent("P", "PC", "PHE-PHE")]
    rel, stats = engine(tmp_path, rows, {"d": DIS(), "y": DIS("Y"), "f": FND()})
    assert stats["rejected"]["DIS-PHE:negated"] == 1 and stats["rejected"]["DIS-PHE:zero_frequency"] == 1
    assert rel.pair("y", "f")["status"] == "no_admissible_path"
    r = rel.pair("d", "f")                                    # X has child phenotype PC of the recorded P (true-path rule)
    assert r["r_kg"] == pytest.approx(0.5) and r["paths"][0]["directions"] == ["forward", "reverse"]


def test_path_length_bound(tmp_path):
    rows = [ind("D1", "XP"), parent("XP", "X")]
    rel, _ = engine(tmp_path, rows, {"m": MED(), "d": DIS()}, cfg(max_path_length=1))
    assert rel.pair("m", "d")["status"] == "no_admissible_path"


def test_hub_intermediate_restricted(tmp_path):
    rows = [ind("D1", "HUB"), parent("HUB", "X")] + [parent("HUB", f"K{i}") for i in range(30)]
    rel, _ = engine(tmp_path, rows, {"m": MED(), "d": DIS()}, cfg(hub_max_children=25))
    r = rel.pair("m", "d")
    assert r["status"] == "no_admissible_path" and r["min_bridge_hub_counted"] == 31


def test_no_cycles_and_endpoint_type_mismatch_rejected(tmp_path):
    rows = [ind("D1", "X"), parent("X", "X"), parent("P", "X")]   # self-loop and a DIS-DIS row starting at a PHE node
    rel, stats = engine(tmp_path, rows, {"m": MED(), "d": DIS()})
    assert all(len(set(p["nodes"])) == len(p["nodes"]) for p in rel.pair("m", "d")["paths"])
    assert stats["rejected"]["DIS-DIS:endpoint_type_mismatch"] == 1


def test_budget_exhaustion_distinguished(tmp_path):
    rows = [ind("D1", "XP"), parent("XP", "X")]
    rel, _ = engine(tmp_path, rows, {"m": MED(), "d": DIS()}, cfg(max_bridge_expansions_per_node=0))
    r = rel.pair("m", "d")
    assert r["status"] == "search_budget_exhausted" and r["search_complete"] is False


def test_unmapped_ambiguous_unverified_never_searched(tmp_path):
    rel, _ = engine(tmp_path, [ind("D1", "X")], {"m": MED(), "d": DIS(), "amb": ct("medication_request", "medication_requested", [], "ambiguous_mapping"),
                                                 "unv": ct("disease_or_condition", "encounter_diagnosis", [], "unverified_mapping")})
    assert rel.pair("amb", "d")["status"] == "ambiguous_mapping" and rel.pair("amb", "d")["n_paths_found"] == 0
    assert rel.pair("m", "unv")["status"] == "unverified_mapping"


def test_incompatible_types_and_symmetric_cached(tmp_path):
    rel, _ = engine(tmp_path, [ind("D1", "X")], {"m": MED(), "m2": MED("D2"), "d": DIS()})
    assert rel.pair("m", "m2")["status"] == "incompatible_clinical_types"
    a, b = rel.pair("m", "d"), rel.pair("d", "m")
    assert a["r_kg"] == b["r_kg"] and a["path_orientation"] == "a_to_v" and b["path_orientation"] == "v_to_a"
    assert len(rel.cache) == 2


# ------------------------------------------------------------------ mapping safeguards

def _dict_rows():
    base = {"domain": "condition", "resource_type": "Condition", "clinical_role": "encounter_diagnosis", "semantic_type": "disease_or_condition",
            "canonical_relation": "exact", "okg_mapping_status": "validated", "patients": 3, "source_label": "x"}
    return pl.DataFrame([
        {**base, "source_system": "icd10", "source_code": "N18.3", "umls_cui": "C1", "canonical_ct_id": "UMLS:C1", "canonical_label": "a",
         "canonical_status": "exact_umls_synonymy", "canonical_source": "ICD10CM N18.3 hierarchical term (code has no PT in this release) in C1"},
        {**base, "source_system": "icd10", "source_code": "I24.8", "umls_cui": "C2", "canonical_ct_id": "UMLS:C2", "canonical_label": "b",
         "canonical_status": "exact_umls_synonymy", "canonical_source": "ICD10CM I24.8 hierarchical term (code has no PT in this release) in C2"},
        {**base, "source_system": "icd10", "source_code": "I10", "umls_cui": "C3", "canonical_ct_id": "UMLS:C3", "canonical_label": "c",
         "canonical_status": "exact_umls_synonymy", "canonical_source": "ICD10CM I10 preferred term in C3"}])


CONSO = pl.DataFrame({"cui": ["C1", "C2", "C3"], "sab": ["ICD9CM", "ICD10CM", "ICD9CM"], "code": ["585.3", "I24.8", "401.9"],
                      "tty": ["PT", "HT", "PT"], "suppress": ["N", "N", "N"]})


def test_ht_fallback_is_not_automatically_exact():
    rv = ht_review(_dict_rows(), CONSO, None)
    dec = dict(zip(rv["source_code"], rv["decision"]))
    assert dec == {"N18.3": "exact_preserved_corroborated", "I24.8": "reverted_to_source_identity"}
    d = apply_ht(_dict_rows(), rv)
    row = d.filter(pl.col("source_code") == "I24.8").row(0, named=True)
    assert row["canonical_ct_id"] is None and row["canonical_status"] == "unresolved_ht_uncorroborated"
    assert d.filter(pl.col("source_code") == "I10")["canonical_ct_id"][0] == "UMLS:C3"


def _okg(rows):
    cols = {"resource_type": "Condition", "clinical_role": "encounter_diagnosis", "source_system": "icd10", "okg_node_name": "n",
            "mapping_source": "s", "ambiguous": False}
    return pl.DataFrame([{**cols, **r} for r in rows])


def _ident(dct, okg):
    return admissibility(dct, okg, CFG)


def test_unverified_ambiguous_and_dual_type_admissibility():
    d = apply_ht(_dict_rows(), ht_review(_dict_rows(), CONSO, None))
    okg = _okg([
        {"source_code": "I10", "okg_node_id": "M1", "okg_node_type": "DIS", "mapping_relation": "exact", "validation_status": "validated", "evidence": "cui"},
        {"source_code": "I10", "okg_node_id": "H1", "okg_node_type": "PHE", "mapping_relation": "exact", "validation_status": "validated", "evidence": "hpo"},
        {"source_code": "N18.3", "okg_node_id": "M2", "okg_node_type": "DIS", "mapping_relation": "exact", "validation_status": "validated", "evidence": "cui"},
        {"source_code": "N18.3", "okg_node_id": "M3", "okg_node_type": "DIS", "mapping_relation": "exact", "validation_status": "validated", "evidence": "cui"},
        {"source_code": "I24.8", "okg_node_id": "M4", "okg_node_type": "DIS", "mapping_relation": "exact", "validation_status": "validated", "evidence": "cui"}])
    rows, ident = _ident(d, okg)
    k = lambda c: ("Condition", "encounter_diagnosis", "icd10", c)
    assert ident[k("I10")]["status"] == "admissible" and {t for _, t, _ in ident[k("I10")]["endpoints"]} == {"DIS", "PHE"}
    assert ident[k("N18.3")]["status"] == "ambiguous_mapping" and ident[k("N18.3")]["endpoints"] == []
    assert ident[k("I24.8")]["status"] == "unsupported_mapping_relation"     # HT reverted: CUI link not exact


def test_unverified_candidate_and_broader_not_admitted():
    d = _dict_rows().filter(pl.col("source_code") == "I10")
    for rel, val, want in (("related_unverified", "unverified", "unverified_mapping"), ("broader", "validated", "unsupported_mapping_relation")):
        okg = _okg([{"source_code": "I10", "okg_node_id": "M1", "okg_node_type": "DIS", "mapping_relation": rel, "validation_status": val, "evidence": "e"}])
        _, ident = _ident(d, okg)
        assert ident[("Condition", "encounter_diagnosis", "icd10", "I10")]["status"] == want


def test_ingredient_level_and_ambiguous_ingredient():
    med = pl.DataFrame([{"domain": "medication", "resource_type": "MedicationRequest", "clinical_role": "medication_requested", "source_system": "f",
                         "source_code": c, "semantic_type": "medication_request", "canonical_status": "broader_only", "okg_mapping_status": "validated",
                         "canonical_source": None, "patients": 2, "source_label": c} for c in ("HEP", "CYAN")])
    okg = pl.DataFrame([{"resource_type": "MedicationRequest", "clinical_role": "medication_requested", "source_system": "f", "source_code": c,
                         "okg_node_id": n, "okg_node_type": "DRG", "okg_node_name": n, "mapping_relation": "has_ingredient", "validation_status": "validated",
                         "mapping_source": "s", "ambiguous": False, "evidence": f"RxNorm x -> ingredients; ingredient {i} (y) CUI C = DrugBank"}
                        for c, n, i in (("HEP", "DB1", "5224"), ("CYAN", "DB2", "11248"), ("CYAN", "DB3", "11248"))])
    rows, ident = admissibility(med, okg, CFG)
    hep = ident[("MedicationRequest", "medication_requested", "f", "HEP")]
    assert hep["status"] == "admissible" and hep["endpoints"][0][2] == "ingredient_level"
    assert ident[("MedicationRequest", "medication_requested", "f", "CYAN")]["status"] == "ambiguous_mapping"


def test_aggregate_status_cannot_override_detail():
    base = pl.DataFrame({"anchor_key": ["A"], "label": ["a"], "support": [3], "eligible": [True], "okg_mapping_status": ["validated"],
                         "source_anchor_keys": ["Condition|encounter_diagnosis|icd10|N18.3"]})
    out = aggregate_discrepancy(base, {("Condition", "encounter_diagnosis", "icd10", "N18.3"): {"status": "ambiguous_mapping"}})
    assert out.height == 1 and out["decision"][0] == "not admitted for evidence retrieval"


# ------------------------------------------------------------------ Eq. 14 / 15

def _cs(rows):
    return pl.DataFrame([{"anchor_key": a, "comparison_key": v, "anchor_mapping": am, "evaluation_status": st, "direct_counted": dc,
                          "min_bridge_hub_counted": hb, "direct_counted_ci": dc, "min_bridge_hub_counted_ci": hb}
                         for a, v, am, st, dc, hb in rows])


def test_connectivity_counts_and_coverage():
    cs = _cs([("A", "v1", "admissible", "valid_computed", True, None), ("A", "v2", "admissible", "valid_computed", False, 5),
              ("A", "v3", "admissible", "no_admissible_path", False, None), ("A", "v4", "admissible", "missing_mapping", False, None),
              ("B", "v1", "missing_mapping", "missing_mapping", False, None), ("B", "v2", "missing_mapping", "missing_mapping", False, None)])
    c = {r["anchor_key"]: r for r in connectivity(cs, 0.5, 2, 0.5, 25, 0.2).to_dicts()}
    a = c["A"]
    assert (a["comparison_total"], a["comparison_evaluated"], a["comparison_qualifying"], a["comparison_unmapped_or_unknown"]) == (4, 3, 2, 1)
    assert a["c_kg"] == pytest.approx(2 / 4) and a["c_kg_evaluated_subset"] == pytest.approx(2 / 3) and a["evidence_coverage"] == pytest.approx(0.75)
    assert c["B"]["c_kg"] is None and c["B"]["c_kg_unavailable_reason"].startswith("anchor mapping")   # unknown, not zero
    low = {r["anchor_key"]: r for r in connectivity(cs, 0.5, 2, 0.5, 25, 0.9).to_dicts()}
    assert low["A"]["c_kg"] is None and "coverage" in low["A"]["c_kg_unavailable_reason"]


def test_valid_zero_distinct_from_unavailable():
    cs = _cs([("A", "v1", "admissible", "no_admissible_path", False, None), ("A", "v2", "admissible", "no_admissible_path", False, None)])
    a = connectivity(cs, 0.5, 2, 0.5, 25, 0.2).row(0, named=True)
    assert a["c_kg"] == 0.0 and a["c_kg_unavailable_reason"] is None


def test_qualifies_threshold_semantics():
    assert qualifies(True, None, 1, 0.5, 1.0, 25)
    assert not qualifies(False, 3, 2, 0.5, 1.0, 25)          # tau above rho: bridged evidence does not qualify
    assert qualifies(False, 3, 2, 0.5, 0.5, 25) and not qualifies(False, 30, 2, 0.5, 0.5, 25)


def _cands(n=4):
    return pl.DataFrame([{"anchor_key": f"k{i}", "anchor_type": "T", "semantic_type": "disease_or_condition", "eligible": True, "support": 10 - i,
                          "informativeness_bits": float(i) + 0.1, "members": ["x"]} for i in range(n)])


def test_scoring_tiers_weights_and_selection():
    conn = pl.DataFrame({"anchor_key": ["k0", "k1", "k2"], "c_kg": [0.1, 0.3, 0.0], "c_kg_unavailable_reason": [None, None, None]})
    rows, summ = score_and_select(_cands(), conn, 2, ["score_desc", "support_desc", "anchor_key_asc"], {})
    by = {r["anchor_key"]: r for r in rows}
    assert by["k3"]["evidence_tier"] == "partial" and not by["k3"]["selected"] and by["k3"]["weight_evidence_connectivity"] is None
    ev = [r for r in rows if r["evidence_tier"] == "evidence_evaluated"]
    assert all(abs(sum((r[f"weight_{c}"] or 0) for c in ("informativeness", "support", "query_relevance", "evidence_connectivity")) - 1) < 1e-12 for r in ev)
    assert [r["anchor_key"] for r in ev if r["selected"]] == ["k1", "k0"]
    rows2, _ = score_and_select(_cands().sample(fraction=1.0, shuffle=True, seed=3), conn, 2, ["score_desc", "support_desc", "anchor_key_asc"], {})
    assert [(r["anchor_key"], r["rank_in_type"]) for r in rows] == [(r["anchor_key"], r["rank_in_type"]) for r in rows2] or \
        sorted((r["anchor_key"], r["rank_in_type"]) for r in rows) == sorted((r["anchor_key"], r["rank_in_type"]) for r in rows2)


def test_no_artificial_variation_when_connectivity_constant():
    conn = pl.DataFrame({"anchor_key": ["k0", "k1", "k2", "k3"], "c_kg": [0.0] * 4, "c_kg_unavailable_reason": [None] * 4})
    rows, summ = score_and_select(_cands(), conn, None, ["score_desc", "support_desc", "anchor_key_asc"], {})
    assert summ["T"]["evidence_evaluated"]["score_distinct_values"] == 1
    assert summ["T"]["evidence_evaluated"]["components"]["evidence_connectivity"]["status"] == "constant_within_type"


# ------------------------------------------------------------------ real data

@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_stage5_outputs():
    run = REPO_ROOT / "runs" / "stage5"
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["all_checks_pass"] and rep["run"]["patients"] == 100
    pa = pl.read_parquet(run / "patient_anchors.parquet")
    cc = pl.read_parquet(REPO_ROOT / "runs" / "stage4" / "clinical_concepts.parquet", columns=["concept_instance_id", "resource_id"])
    assert pa.join(cc, on=["concept_instance_id", "resource_id"], how="anti").is_empty()
    c = pl.read_parquet(run / "anchor_candidates.parquet")
    assert c.filter(pl.col("mapping_admissibility") != "admissible")["c_kg"].is_null().all()
    assert not c.filter(pl.col("evidence_tier") == "partial")["selected"].any()
    paths = pl.read_parquet(run / "evidence_paths.parquet")
    assert paths["edge_ids"].explode().str.starts_with("okg:edges.parquet#").all()
    for f in ["mapping_admissibility.parquet", "mapping_safeguard_report.csv", "relation_registry.json", "clinical_relevance_pairs.parquet",
              "anchor_comparison_sets.parquet", "anchor_connectivity.parquet", "anchor_inventory.csv", "patient_summary.csv",
              "evidence_config.json", "stage5_validation.md"]:
        assert (run / f).exists(), f

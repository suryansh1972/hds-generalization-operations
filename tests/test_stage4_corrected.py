"""Stage 4.1: semantic eligibility, CT dictionary (canonical identity), OptimusKG mapping validation, corrected candidates.

Synthetic terminology resources stand in for UMLS / RxNorm / SNOMED / OptimusKG so every rule is tested in isolation;
the real-data test (SEMGEN2_REAL_DATA=1) checks the produced runs/stage4_corrected outputs.
"""
from __future__ import annotations

import json
import os

import polars as pl
import pytest

from semgen2.anchors.correction import annotate, candidate_input
from semgen2.anchors.pipeline import CONCEPT_SCHEMA, bind, build_candidates, candidates_frame
from semgen2.settings import REPO_ROOT
from semgen2.terminology.ctdict import RXNORM, Resources, build_dictionary, semantic_type

RES_DIR = REPO_ROOT / "src" / "semgen2" / "resources"
RAW = json.loads((RES_DIR / "anchor_config_v1.json").read_text())
POLICY = json.loads((RES_DIR / "semantic_policy_v1.json").read_text())
REGISTRY = json.loads((RES_DIR / "semantic_registry_v1.json").read_text())
ICD9, ICD10, SCT = "http://hl7.org/fhir/sid/icd-9-cm", "http://hl7.org/fhir/sid/icd-10-cm", "http://snomed.info/sct"
ORG = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-microbiology-organism"
DITEMS = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-d-items"
ICU = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-icu"
FORM = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-formulary-drug-cd"


def res() -> Resources:
    pref = pl.DataFrame({"sab": ["ICD9CM", "ICD10CM", "ICD10CM", "ICD9CM", "ICD10CM", "ICD10CM", "ICD10CM", "ICD9CM"],
                         "code": ["401.9", "I10", "E11.9", "250.00", "Z99.9", "R50.9", "N18.3", "585.3"],
                         "cui": ["C0085580", "C0085580", "C0494290", "C0375113", "C9999999", "C0015967", "C1561640", "C1561640"],
                         "term_type": ["PT", "PT", "PT", "PT", "PT", "PT", "HT", "PT"]})
    return Resources(
        umls_pref=pref,
        tuis={"C1561640": {"T047"}, "C0085580": {"T047"}, "C0494290": {"T047"}, "C0375113": {"T047"}, "C9999999": {"T170"}, "C0015967": {"T184"}},
        snomed_parents={"386478007": ["386053000"], "386053000": ["71388002"], "999001": ["14734007"], "14734007": ["71388002"]},
        snomed_fsn={"386478007": "Triage: emergency center (procedure)", "59621000": "Essential hypertension (disorder)"},
        cui_snomed={"C0085580": ["59621000"]}, hpo_by_cui={"C0015967": ["HP:0001945"]}, drugbank_by_cui={"C0019134": ["DB01109"]},
        rx_tty={"5224": {"IN"}, "855332": {"SCD"}, "855334": {"SCD"}}, rx_name={"5224": "heparin", "855332": "warfarin 5 MG Oral Tablet",
                                                                                 "855334": "warfarin 1 MG Oral Tablet"},
        rx_cui={"5224": "C0019134"}, rx_edges=pl.DataFrame({"x1": [], "rela": [], "x2": []}, schema={"x1": pl.Utf8, "rela": pl.Utf8, "x2": pl.Utf8}),
        okg_dis_by_cui={"C0085580": ["MONDO_0001134"]},
        okg_node={"MONDO_0001134": {"namespace": "MONDO", "label": "DIS", "name": "essential hypertension"},
                  "HP_0001945": {"namespace": "HP", "label": "PHE", "name": "Fever"},
                  "DRUGBANK:DB01109": {"namespace": "DRUGBANK", "label": "DRG", "name": "Heparin"},
                  "EFO_X": {"namespace": "EFO", "label": "DIS", "name": "diabetes"}},
        okg_by_drugbank={"DB01109": ["DRUGBANK:DB01109"]}, okg_snomed={},
        d_items={("inputevents", "226452"): ("Fluids/Intake", "PO Intake"), ("inputevents", "225943"): ("Fluids/Intake", "Solution"),
                 ("procedureevents", "224275"): ("Access Lines - Peripheral", "20 Gauge"),
                 ("inputevents", "221906"): ("Medications", "Norepinephrine")},
        versions={"umls_release": "test", "rxnorm_release": "test", "snomed_rf2": "test"})


def rx(code):
    return json.dumps([{"code": code, "display": "x", "origin": "source", "system": RXNORM}])


N = [0]


def inst(pid, rt, role, system, code, label=None, ver=None, valid=True, codings=None, s1=None, enc=None):
    N[0] += 1
    return {"concept_instance_id": f"ci{N[0]:05d}", "patient_id": pid, "resource_type": rt, "clinical_role": role,
            "clinical_semantic_type": None, "source_system": system, "source_code": code, "label": label or code,
            "source_identity_key": f"{system}|{code}", "anchor_key": f"{rt}|{role}|{system}|{code}",
            "instance_valid": valid, "instance_exclusion_reason": None if valid else "status_invalid",
            "verification_status": ver, "source_codings_json": codings, "hds_stage1_ids_json": s1,
            "encounter_id": enc or f"enc-{pid}", "root_episode_id": enc or f"enc-{pid}", "resource_id": f"r{N[0]}",
            "record_id": f"rec{N[0]}"}


def frame(rows):
    return pl.DataFrame(rows, schema=CONCEPT_SCHEMA, orient="row") if isinstance(rows[0], tuple) else \
        pl.DataFrame([{k: r.get(k) for k in CONCEPT_SCHEMA} for r in rows], schema=CONCEPT_SCHEMA)


def run(rows):
    c0 = frame(rows)
    dd = build_dictionary(c0, res(), POLICY, REGISTRY)
    c = annotate(c0, dd["dictionary"], RAW, POLICY)
    pids = sorted(set(c0["patient_id"]))
    ci = candidate_input(c)
    rows_ = build_candidates(ci, pids, RAW)[0]
    cands = candidates_frame(rows_) if rows_ else None
    return c0, dd, c, ci, cands, pids


def ident(rt, role, system, code, cui=None, tuis=()):
    return {"resource_type": rt, "clinical_role": role, "system": system, "code": code, "cui": cui, "tuis": set(tuis)}


REG = {(e["system"], e["code"]): e for e in REGISTRY["entries"]}


# ------------------------------------------------------------------ semantic eligibility

def test_cancelled_is_workflow_status_not_organism():
    st, rule, ev = semantic_type(ident("Observation", "organism_identified", ORG, "90760"), res(), POLICY, REG)
    assert st == "laboratory_workflow_or_result_status" and rule == "REGISTRY" and ev
    st2, _, _ = semantic_type(ident("Observation", "organism_identified", ORG, "80002"), res(), POLICY, REG)
    assert st2 == "identified_organism"


def test_registry_entries_carry_authoritative_evidence():
    for e in REGISTRY["entries"]:
        assert e["evidence"] and e["review_status"] and e["semantic_type"] in POLICY["semantic_types"]


def test_fluid_intake_and_device_descriptor_from_d_items_category():
    r = res()
    assert semantic_type(ident("MedicationAdministration", "medication_administered", ICU, "226452"), r, POLICY, REG)[0] == "fluid_or_intake"
    assert semantic_type(ident("MedicationAdministration", "medication_administered", ICU, "225943"), r, POLICY, REG)[0] == "fluid_or_intake"
    assert semantic_type(ident("MedicationAdministration", "medication_administered", ICU, "221906"), r, POLICY, REG)[0] == "medication_administration"
    assert semantic_type(ident("Procedure", "procedure_performed", DITEMS, "224275"), r, POLICY, REG)[0] == "device_or_equipment_descriptor"
    assert semantic_type(ident("Procedure", "procedure_performed", DITEMS, "000000"), r, POLICY, REG)[0] == "unresolved"


def test_triage_is_clinical_procedure_by_snomed_hierarchy_admin_is_not():
    r = res()
    st, rule, ev = semantic_type(ident("Procedure", "procedure_performed", SCT, "386478007"), r, POLICY, REG)
    assert st == "clinical_procedure" and rule == "SNOMED_ISA" and "386053000" in ev
    assert semantic_type(ident("Procedure", "procedure_performed", SCT, "999001"), r, POLICY, REG)[0] == "administrative_or_workflow"


def test_condition_semantics_from_umls_tui_not_from_label():
    r = res()
    assert semantic_type(ident("Condition", "encounter_diagnosis", ICD10, "I10", "C0085580", {"T047"}), r, POLICY, REG)[0] == "disease_or_condition"
    assert semantic_type(ident("Condition", "encounter_diagnosis", ICD10, "R50.9", "C0015967", {"T184"}), r, POLICY, REG)[0] == "clinical_finding"
    assert semantic_type(ident("Condition", "encounter_diagnosis", ICD10, "Z99.9", "C9999999", {"T170"}), r, POLICY, REG)[0] == "unresolved"
    assert semantic_type(ident("Condition", "encounter_diagnosis", ICD10, "X00", None), r, POLICY, REG)[0] == "unresolved"


def test_ineligible_semantics_excluded_but_instances_preserved_and_valid():
    rows = [inst(p, "Observation", "organism_identified", ORG, "90760", "CANCELLED") for p in ("P1", "P2", "P3")]
    rows += [inst(p, "MedicationAdministration", "medication_administered", ICU, "226452", "PO Intake") for p in ("P1", "P2")]
    rows += [inst(p, "Condition", "encounter_diagnosis", ICD10, "I10") for p in ("P1", "P2")]
    c0, dd, c, ci, cands, _ = run(rows)
    assert c.height == c0.height and c["record_valid"].all()
    r = dict(zip(c["source_code"], c["anchor_eligibility_reason"]))
    assert r["90760"] == "semantic_type_not_eligible:laboratory_workflow_or_result_status"
    assert r["226452"] == "semantic_type_not_eligible:fluid_or_intake" and r["I10"] is None
    assert set(cands["anchor_key"]) == {"Condition|encounter_diagnosis|UMLS:C0085580"}


def test_missing_verification_status_is_not_confirmed():
    rows = [inst("P1", "Condition", "encounter_diagnosis", ICD10, "I10"),
            inst("P2", "Condition", "encounter_diagnosis", ICD10, "I10", ver="confirmed")]
    _, _, c, _, _, _ = run(rows)
    got = dict(zip(c["patient_id"], c["assertion_status"]))
    assert got == {"P1": "not_recorded", "P2": "confirmed"}
    assert c.filter(pl.col("patient_id") == "P1")["verification_status_missing"].all()


def test_record_invalid_reason_takes_precedence():
    rows = [inst("P1", "Observation", "organism_identified", ORG, "90760", valid=False)]
    _, _, c, _, _, _ = run(rows)
    assert c["anchor_eligibility_reason"][0].startswith("record_invalid:")


# ------------------------------------------------------------------ canonical identity

def test_icd9_icd10_synonyms_merge_and_support_is_union_not_sum():
    rows = [inst(p, "Condition", "encounter_diagnosis", ICD9, "401.9") for p in ("P1", "P2", "P3")]
    rows += [inst(p, "Condition", "encounter_diagnosis", ICD10, "I10") for p in ("P3", "P4")]
    _, dd, c, ci, cands, pids = run(rows)
    row = cands.filter(pl.col("anchor_key") == "Condition|encounter_diagnosis|UMLS:C0085580")
    assert row["support"][0] == 4 and row["instance_count"][0] == 5   # |{P1,P2,P3} u {P3,P4}| = 4, not 3 + 2
    assert row["label"][0] == "Essential hypertension (disorder)"
    assert set(c["source_anchor_key"]) == {f"Condition|encounter_diagnosis|{ICD9}|401.9", f"Condition|encounter_diagnosis|{ICD10}|I10"}
    pa = bind(ci, cands)
    assert pa.height == 5


def test_merge_lifts_singletons_above_kmin():
    rows = [inst("P1", "Condition", "encounter_diagnosis", ICD9, "401.9"), inst("P2", "Condition", "encounter_diagnosis", ICD10, "I10")]
    _, _, _, _, cands, _ = run(rows)
    assert cands.filter(pl.col("eligible"))["support"].to_list() == [2]


def test_header_code_resolved_through_its_own_hierarchical_term():
    # ICD-10-CM N18.3 is a non-billable header in the current release (HT only); ICD-9 585.3 PT is in the same CUI
    rows = [inst("P1", "Condition", "encounter_diagnosis", ICD10, "N18.3"), inst("P2", "Condition", "encounter_diagnosis", ICD9, "585.3")]
    _, dd, _, _, cands, _ = run(rows)
    d = dd["dictionary"].filter(pl.col("source_code") == "N18.3")
    assert d["canonical_ct_id"][0] == "UMLS:C1561640" and "hierarchical term" in d["canonical_source"][0]
    assert cands.filter(pl.col("eligible"))["support"].to_list() == [2]


def test_related_concepts_kept_separate():
    # same clinical neighbourhood, different UMLS concepts -> never merged
    rows = [inst(p, "Condition", "encounter_diagnosis", ICD10, "E11.9") for p in ("P1", "P2")]
    rows += [inst(p, "Condition", "encounter_diagnosis", ICD9, "250.00") for p in ("P1", "P2")]
    _, _, _, _, cands, _ = run(rows)
    assert set(cands["anchor_key"]) == {"Condition|encounter_diagnosis|UMLS:C0494290", "Condition|encounter_diagnosis|UMLS:C0375113"}


def test_shared_okg_candidate_does_not_merge():
    s1 = json.dumps(["EFO_X"])
    rows = [inst(p, "Condition", "encounter_diagnosis", ICD10, "E11.9", s1=s1) for p in ("P1", "P2")]
    rows += [inst(p, "Condition", "encounter_diagnosis", ICD9, "250.00", s1=s1) for p in ("P1", "P2")]
    _, dd, _, _, cands, _ = run(rows)
    assert cands.height == 2
    o = dd["okg"].filter(pl.col("okg_node_id") == "EFO_X")
    assert set(o["validation_status"]) == {"unverified"}


def test_medication_strength_preserved_and_ingredient_cocoding_is_broader_only():
    rows = [inst(p, "MedicationRequest", "medication_requested", FORM, "WARF5", codings=rx("855332")) for p in ("P1", "P2")]
    rows += [inst(p, "MedicationRequest", "medication_requested", FORM, "WARF1", codings=rx("855334")) for p in ("P1", "P2")]
    rows += [inst(p, "MedicationRequest", "medication_requested", FORM, "HEPA5I", codings=rx("5224")) for p in ("P1", "P2")]
    rows += [inst(p, "MedicationRequest", "medication_requested", FORM, "HEPA25", codings=rx("5224")) for p in ("P1", "P2")]
    _, dd, _, _, cands, _ = run(rows)
    d = dict(zip(dd["dictionary"]["source_code"], dd["dictionary"]["canonical_status"]))
    assert d == {"WARF5": "exact_rxnorm_product", "WARF1": "exact_rxnorm_product", "HEPA5I": "broader_only", "HEPA25": "broader_only"}
    keys = set(cands["anchor_key"])
    assert "MedicationRequest|medication_requested|RXNORM:855332" in keys and "MedicationRequest|medication_requested|RXNORM:855334" in keys
    # shared ingredient (heparin) never merges the two heparin products
    assert f"MedicationRequest|medication_requested|{FORM}|HEPA5I" in keys and f"MedicationRequest|medication_requested|{FORM}|HEPA25" in keys


def test_conflicting_rxnorm_cocodings_are_ambiguous_not_merged():
    rows = [inst("P1", "MedicationRequest", "medication_requested", FORM, "W", codings=rx("855332")),
            inst("P2", "MedicationRequest", "medication_requested", FORM, "W", codings=rx("855334"))]
    _, dd, c, _, _, _ = run(rows)
    assert dd["dictionary"]["canonical_status"][0] == "ambiguous"
    assert c["canonical_concept_id"].is_null().all()


def test_roles_preserved_after_canonicalisation():
    rows = [inst(p, "MedicationRequest", "medication_requested", FORM, "WARF5", codings=rx("855332")) for p in ("P1", "P2")]
    rows += [inst(p, "MedicationAdministration", "medication_administered", FORM, "WARF5", codings=rx("855332")) for p in ("P1", "P2")]
    _, _, _, _, cands, _ = run(rows)
    assert set(cands["anchor_key"]) == {"MedicationRequest|medication_requested|RXNORM:855332",
                                        "MedicationAdministration|medication_administered|RXNORM:855332"}


def test_unresolved_code_keeps_source_identity():
    rows = [inst(p, "Condition", "encounter_diagnosis", ICD10, "Q99.99") for p in ("P1", "P2")]
    _, dd, c, _, cands, _ = run(rows)
    assert dd["dictionary"]["canonical_status"][0] == "unresolved"
    assert c["anchor_eligibility_reason"][0] == "semantic_type_not_eligible:unresolved"


# ------------------------------------------------------------------ OptimusKG mappings

def test_okg_disease_validated_by_cui_crossref_and_finding_by_hpo():
    rows = [inst("P1", "Condition", "encounter_diagnosis", ICD10, "I10"), inst("P1", "Condition", "encounter_diagnosis", ICD10, "R50.9")]
    _, dd, _, _, _, _ = run(rows)
    o = dd["okg"]
    assert o.filter(pl.col("source_code") == "I10").select("okg_node_id", "mapping_relation", "validation_status").row(0) == ("MONDO_0001134", "exact", "validated")
    assert o.filter(pl.col("source_code") == "R50.9")["okg_node_id"].to_list() == ["HP_0001945"]


def test_okg_drug_through_rxnorm_ingredient_is_has_ingredient_not_exact():
    rows = [inst("P1", "MedicationRequest", "medication_requested", FORM, "HEPA5I", codings=rx("5224"))]
    _, dd, _, _, _, _ = run(rows)
    o = dd["okg"]
    assert o.select("okg_node_id", "mapping_relation", "validation_status").row(0) == ("DRUGBANK:DB01109", "has_ingredient", "validated")


def test_procedure_and_organism_have_no_compatible_okg_type():
    rows = [inst("P1", "Procedure", "procedure_performed", SCT, "386478007"), inst("P1", "Observation", "organism_identified", ORG, "80002")]
    _, dd, _, _, _, _ = run(rows)
    assert set(dd["dictionary"]["okg_mapping_status"]) == {"no_compatible_node_type"}


# ------------------------------------------------------------------ scoring unchanged

def test_unavailable_components_stay_null_and_score_not_forced_to_vary():
    rows = [inst(p, "Condition", "encounter_diagnosis", ICD10, "I10") for p in ("P1", "P2", "P3")]
    rows += [inst(p, "Condition", "encounter_diagnosis", ICD10, "R50.9") for p in ("P1", "P2")]
    _, _, _, _, cands, _ = run(rows)
    e = cands.filter(pl.col("eligible"))
    assert e["query_relevance"].is_null().all() and e["evidence_connectivity"].is_null().all()
    assert e["score"].n_unique() == 1


def test_deterministic_under_shuffle():
    rows = [inst(p, "Condition", "encounter_diagnosis", s, c) for p in ("P1", "P2", "P3") for s, c in ((ICD9, "401.9"), (ICD10, "I10"))]
    c0 = frame(rows)
    d = build_dictionary(c0, res(), POLICY, REGISTRY)["dictionary"]
    a = candidates_frame(build_candidates(candidate_input(annotate(c0, d, RAW, POLICY)), ["P1", "P2", "P3"], RAW)[0])
    sh = c0.sample(fraction=1.0, shuffle=True, seed=11)
    b = candidates_frame(build_candidates(candidate_input(annotate(sh, d, RAW, POLICY)), ["P3", "P2", "P1"], RAW)[0])
    assert a.equals(b)


# ------------------------------------------------------------------ real data

@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_stage4_corrected_outputs():
    run_dir = REPO_ROOT / "runs" / "stage4_corrected"
    rep = json.loads((run_dir / "validation_report.json").read_text())
    assert rep["all_checks_pass"] and rep["run"]["patients"] == 100
    c = pl.read_parquet(run_dir / "clinical_concepts.parquet", columns=["source_code", "resource_type", "semantic_type", "anchor_eligible_semantics", "canonical_ct_id"])
    assert c.height == 916434
    assert not c.filter(pl.col("source_code") == "90760")["anchor_eligible_semantics"].any()
    assert not c.filter(pl.col("source_code").is_in(["226452", "225943", "224275"]))["anchor_eligible_semantics"].any()
    cands = pl.read_parquet(run_dir / "anchor_candidates.parquet")
    htn = cands.filter(pl.col("anchor_key") == "Condition|encounter_diagnosis|UMLS:C0085580")
    assert htn["support"][0] == 55 and htn["source_identities_merged"][0] == 2
    for f in ["ct_dictionary.parquet", "terminology_mappings.parquet", "optimuskg_mappings.parquet", "mapping_review_queue.csv",
              "semantic_eligibility_inventory.csv", "anchor_inventory.csv", "anchor_exclusions.csv", "patient_anchors.parquet",
              "patient_summary.csv", "anchor_config.json", "stage4_correction_report.md"]:
        assert (run_dir / f).exists(), f

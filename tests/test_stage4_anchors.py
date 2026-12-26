"""Stage 4: recorded clinical concept instances, anchor scoring (Eq. 11-15), selection and patient bindings."""
from __future__ import annotations

import json
import math
import os

import polars as pl
import pytest

from fhirkit import PID, bundle, encounter, hds_coded
from semgen2.anchors.concepts import Config, choose_identity, event_instances, references
from semgen2.anchors.pipeline import CONCEPT_SCHEMA, bind, build_candidates, candidates_frame, patient_table
from semgen2.anchors.scoring import (Scored, informativeness, percentile_ranks, rank_and_select, score_type,
                                     support, support_bitsets)
from semgen2.fhir.bundle import index_bundle
from semgen2.observations.context import resolve_encounters
from semgen2.settings import REPO_ROOT

RAW = json.loads((REPO_ROOT / "src" / "semgen2" / "resources" / "anchor_config_v1.json").read_text())
CFG = Config.from_json(RAW)
ICD10 = "http://hl7.org/fhir/sid/icd-10-cm"
FORM = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-formulary-drug-cd"
UNAVAILABLE = {"query_relevance": "no workload", "evidence_connectivity": "no validated R_KG"}


def cond(cid, code="I10", enc="e1", pid=PID, ver=None, hds=False, cat="encounter-diagnosis"):
    cc = {"coding": [{"system": ICD10, "code": code, "display": f"dx {code}"}]}
    r = {"resourceType": "Condition", "id": cid, "code": hds_coded(cc, "http://snomed.info/sct", "38341003") if hds else cc,
         "subject": {"reference": f"Patient/{pid}"},
         "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-category", "code": cat}]}]}
    if enc:
        r["encounter"] = {"reference": f"Encounter/{enc}"}
    if ver:
        r["verificationStatus"] = {"coding": [{"code": ver}]}
    return r


def med(mid, form="ACET325"):
    return {"resourceType": "Medication", "id": mid, "identifier": [{"system": FORM, "value": form}],
            "code": {"coding": [{"system": "http://hl7.org/fhir/sid/ndc", "code": "000" + form}]}}


def mreq(rid, mid="m1", enc="e1", status="completed"):
    return {"resourceType": "MedicationRequest", "id": rid, "status": status, "intent": "order",
            "medicationReference": {"reference": f"Medication/{mid}"}, "subject": {"reference": f"Patient/{PID}"},
            "encounter": {"reference": f"Encounter/{enc}"}, "authoredOn": "2100-01-01T10:00:00+00:00"}


def madm(aid, form="ACET325", enc="e1", req=None):
    r = {"resourceType": "MedicationAdministration", "id": aid, "status": "completed",
         "medicationCodeableConcept": {"coding": [{"system": FORM, "code": form}]},
         "subject": {"reference": f"Patient/{PID}"}, "effectiveDateTime": "2100-01-01T12:00:00+00:00"}
    if enc:
        r["context"] = {"reference": f"Encounter/{enc}"}
    if req:
        r["request"] = {"reference": f"MedicationRequest/{req}"}
    return r


def proc(pid_, code="225469", cat="Procedures"):
    return {"resourceType": "Procedure", "id": pid_, "status": "completed", "subject": {"reference": f"Patient/{PID}"},
            "encounter": {"reference": "Encounter/e1"},
            "category": {"coding": [{"system": "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-procedure-category", "code": cat}]},
            "code": {"coding": [{"system": "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-d-items", "code": code}]},
            "performedDateTime": "2100-01-02T00:00:00+00:00"}


def instances(b, pid="P1"):
    idx = index_bundle(pid, b)
    return event_instances(idx, resolve_encounters(idx), CFG, {"X:1"}, "m", "sha", "v"), references(idx, CFG)


def frame(rows):
    return pl.DataFrame(rows, schema=CONCEPT_SCHEMA, orient="row")


# ------------------------------------------------------------------ concept preparation

def test_extraction_roles_and_original_codes():
    rows, _ = instances(bundle(encounter("e1"), cond("c1"), med("m1"), mreq("r1"), madm("a1", req="r1"), proc("p1")))
    by = {r["resource_type"]: r for r in rows}
    assert set(by) == {"Condition", "MedicationRequest", "MedicationAdministration", "Procedure"}
    assert by["Condition"]["clinical_role"] == "encounter_diagnosis" and by["Condition"]["source_code"] == "I10"
    assert by["MedicationRequest"]["clinical_role"] == "medication_requested"
    assert by["MedicationAdministration"]["clinical_role"] == "medication_administered"
    assert by["MedicationAdministration"]["request_id"] == "r1"
    assert by["Procedure"]["event_time_raw"] == "2100-01-02T00:00:00+00:00"
    assert all(r["instance_valid"] for r in rows)


def test_request_identity_from_referenced_medication_matches_administration():
    rows, _ = instances(bundle(encounter("e1"), med("m1"), mreq("r1"), madm("a1")))
    by = {r["resource_type"]: r for r in rows}
    assert by["MedicationRequest"]["source_identity_key"] == by["MedicationAdministration"]["source_identity_key"] == f"{FORM}|ACET325"
    assert by["MedicationRequest"]["medication_resource_id"] == "m1"
    assert by["MedicationRequest"]["anchor_key"] != by["MedicationAdministration"]["anchor_key"]   # roles stay distinct


def test_hds_replaced_codings_recovered_and_never_canonical():
    rows, _ = instances(bundle(encounter("e1"), cond("c1", hds=True)))
    r = rows[0]
    assert r["source_system"] == ICD10 and r["source_code"] == "I10"
    assert r["canonical_concept_id"] is None
    assert r["canonical_mapping_status"] == "unresolved_hds_candidate_unverified" and r["mapping_relation"] == "unverified"
    assert "38341003" in r["hds_candidate_codings_json"] and r["optimuskg_candidate_ids_json"] == '["X:1"]'
    plain, _ = instances(bundle(encounter("e1"), cond("c2")))
    assert plain[0]["canonical_mapping_status"] == "unresolved_no_candidate" and plain[0]["hds_candidate_codings_json"] is None


def test_identity_priority_and_fallback():
    c = [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "1"}, {"system": FORM, "code": "X"}]
    assert choose_identity(c, CFG.priority)["code"] == "X"
    assert choose_identity([{"system": "urn:z", "code": "b"}, {"system": "urn:a", "code": "c"}], CFG.priority)["system"] == "urn:a"
    assert choose_identity([{"system": "urn:a", "code": None}], CFG.priority) is None


def test_references_recorded_only_and_allow_list():
    b = bundle(encounter("e1"), cond("c1"), med("m1"), mreq("r1"), madm("a1", req="r1"))
    _, refs = instances(b)
    edges = {(r["source_type"], r["path"], r["target_type"]) for r in refs}
    assert ("MedicationAdministration", "request", "MedicationRequest") in edges
    assert ("MedicationRequest", "medicationReference", "Medication") in edges
    # sharing an encounter creates no medication -> condition edge
    assert not any(r["source_type"].startswith("Medication") and r["target_type"] == "Condition" for r in refs)
    allow = {(r["source_type"], r["path"]): r["allow_listed"] for r in refs}
    assert allow[("Condition", "encounter")] and allow[("MedicationAdministration", "context")]
    assert all(r["resolved"] for r in refs)


def test_patient_and_encounter_isolation():
    other = cond("c9", enc="enc-of-other-patient")
    rows, refs = instances(bundle(encounter("e1"), other))
    assert rows[0]["encounter_ref_status"] == "unresolved" and not rows[0]["instance_valid"]
    assert rows[0]["instance_exclusion_reason"] == "encounter_reference_unresolved"
    wrong = cond("c8", pid="someone-else")
    rows, _ = instances(bundle(encounter("e1"), wrong))
    assert rows[0]["instance_exclusion_reason"] == "subject_not_bundle_patient"


def test_unbound_instance_preserved_and_valid():
    rows, _ = instances(bundle(encounter("e1"), madm("a1", enc=None)))
    assert rows[0]["instance_valid"] and rows[0]["encounter_id"] is None and rows[0]["encounter_ref_status"] == "absent"


def test_root_episode_binding():
    rows, _ = instances(bundle(encounter("root"), encounter("icu", part_of="root"), madm("a1", enc="icu")))
    assert rows[0]["encounter_id"] == "icu" and rows[0]["root_episode_id"] == "root"


def test_suspected_refuted_and_administrative():
    rows, _ = instances(bundle(encounter("e1"), cond("c1", ver="provisional"), cond("c2", ver="refuted"),
                               proc("p1", cat="Communication"), proc("p2")))
    by = {r["resource_id"]: r for r in rows}
    assert by["c1"]["clinical_role"] == "encounter_diagnosis_suspected" and by["c1"]["instance_valid"]
    assert by["c2"]["instance_exclusion_reason"] == "invalid_verification_status"
    assert by["p1"]["instance_exclusion_reason"] == "administrative_category" and by["p2"]["instance_valid"]


# ------------------------------------------------------------------ anchor calculations

def test_support_counts_each_patient_once():
    bits = support_bitsets([("a", "p1"), ("a", "p1"), ("a", "p1"), ("a", "p2"), ("b", "p2")], {"p1": 0, "p2": 1})
    assert support(bits["a"]) == 2 and support(bits["b"]) == 1


def test_informativeness_eq12():
    assert informativeness(25, 100) == 2.0
    assert informativeness(100, 100) == 0.0 and math.copysign(1, informativeness(100, 100)) == 1
    assert informativeness(1, 64) == 6.0
    with pytest.raises(ValueError):
        informativeness(0, 100)


def test_percentile_ranks_ties_and_constant():
    assert percentile_ranks([1, 2, 2, 3]) == [0.0, 0.5, 0.5, 1.0]
    assert percentile_ranks([4, 4, 4]) is None and percentile_ranks([7]) is None


def test_equal_weights_unavailable_not_zero_and_degenerate_partial_score():
    rows = [Scored(k, {"informativeness": informativeness(s, 10), "support": float(s), "query_relevance": None,
                       "evidence_connectivity": None}) for k, s in (("a", 1), ("b", 3), ("c", 3), ("d", 9))]
    summ = score_type(rows, UNAVAILABLE)
    assert summ["effective_weights"] == {"informativeness": 0.5, "support": 0.5, "query_relevance": None, "evidence_connectivity": None}
    assert all(r.normalized["query_relevance"] is None and r.status["evidence_connectivity"] == "unavailable" for r in rows)
    # informativeness is a decreasing function of support: percentile ranks mirror, the partial score is constant
    assert {r.score for r in rows} == {0.5} and summ["score_discriminative"] is False


def test_weight_renormalisation_when_a_component_is_available():
    rows = [Scored(k, {"informativeness": informativeness(s, 10), "support": float(s), "query_relevance": q,
                       "evidence_connectivity": None}) for k, s, q in (("a", 2, 1.0), ("b", 5, 0.0), ("c", 8, 0.5))]
    summ = score_type(rows, {"evidence_connectivity": "x"})
    assert summ["effective_weights"]["query_relevance"] == pytest.approx(1 / 3)
    assert sum(v for v in summ["effective_weights"].values() if v) == pytest.approx(1)
    assert summ["score_discriminative"] and all(0 <= r.score <= 1 for r in rows)


def test_constant_component_excluded_within_type():
    rows = [Scored(k, {"informativeness": 1.0, "support": 5.0, "query_relevance": q, "evidence_connectivity": None})
            for k, q in (("a", 0.2), ("b", 0.9))]
    summ = score_type(rows, {"evidence_connectivity": "x"})
    assert summ["components"]["support"]["status"] == "constant_within_type"
    assert summ["effective_weights"]["query_relevance"] == 1.0 and [r.score for r in rows] == [0.0, 1.0]


def test_rank_and_select_deterministic_top_k():
    rows = [{"anchor_key": k, "support": s, "score": 0.5} for k, s in (("z", 3), ("a", 3), ("m", 9), ("b", 1))]
    r1 = rank_and_select([dict(r) for r in rows], 2, ["score_desc", "support_desc", "anchor_key_asc"])
    r2 = rank_and_select([dict(r) for r in reversed(rows)], 2, ["score_desc", "support_desc", "anchor_key_asc"])
    assert [r["anchor_key"] for r in r1] == [r["anchor_key"] for r in r2] == ["m", "a", "z", "b"]
    assert [r["selected"] for r in r1] == [True, True, False, False]
    assert all(r["selected"] for r in rank_and_select([dict(r) for r in rows], None, ["score_desc"]))


# ------------------------------------------------------------------ candidates, binding, residual coverage

def _cohort():
    """p1, p2: I10 (p1 twice, two encounters); p1: rare R1; p3: only an observable identity; ACET in p1, p2."""
    rows = []
    for pid, b in {
        "p1": bundle(encounter("e1"), encounter("e2", start="2100-02-01T00:00:00+00:00"), cond("c1", enc="e1"),
                     cond("c2", enc="e2"), cond("c3", code="R1"), madm("a1")),
        "p2": bundle(encounter("e1"), cond("c1"), madm("a1", enc=None)),
        "p3": bundle(encounter("e1")),
    }.items():
        rows += instances(b, pid)[0]
    df = frame(rows)
    obs = df.head(1).with_columns(pl.lit("p3").alias("patient_id"), pl.lit("Observation").alias("resource_type"),
                                  pl.lit("observable_recorded").alias("clinical_role"),
                                  pl.lit("Observation|observable_recorded|urn:lab|k").alias("anchor_key"),
                                  pl.lit("Observation/o1").alias("concept_instance_id"))
    return pl.concat([df, obs]), ["p1", "p2", "p3"]


def test_candidates_support_kmin_and_role_gating():
    df, pts = _cohort()
    rows, summ, excl = build_candidates(df, pts, RAW)
    c = {r["anchor_key"].split("|")[-1]: r for r in rows}
    assert c["I10"]["support"] == 2 and c["I10"]["eligible"] and c["I10"]["instance_count"] == 3
    assert c["R1"]["eligibility_reason"] == "below_min_support" and not c["R1"]["selected"]
    assert c["ACET325"]["support"] == 2 and c["ACET325"]["unbound_instance_count"] == 1
    assert c["I10"]["informativeness_bits"] == pytest.approx(-math.log2(2 / 3))
    assert [e["eligibility_reason"] for e in excl] == ["role_not_enabled"]          # observable identity, not an anchor
    assert not any(r["resource_type"] in ("Patient", "Encounter") for r in rows)


def test_binding_traceable_and_residual_patient_kept(tmp_path):
    df, pts = _cohort()
    rows, _, _ = build_candidates(df, pts, RAW)
    cands = candidates_frame(rows)
    pa = bind(df, cands)
    assert set(pa["concept_instance_id"]) <= set(df["concept_instance_id"])
    i10 = pa.filter(pl.col("source_code") == "I10")
    assert i10.height == 3 and i10["patient_id"].n_unique() == 2 and set(i10["support"]) == {2}
    assert set(i10.filter(pl.col("patient_id") == "p1")["encounter_id"]) == {"e1", "e2"}       # not merged
    assert pa.filter(pl.col("source_code") == "R1").is_empty()
    assert not pa["resource_type"].is_in(["Observation"]).any()
    for d, f in (("s2", "vertical_features.parquet"), ("s3", "temporal_features.parquet")):
        (tmp_path / d).mkdir()
        pl.DataFrame({"patient_id": ["p1"]}).write_parquet(tmp_path / d / f)
    enc = pl.DataFrame({"patient_id": ["p1", "p1", "p2", "p3"], "encounter_id": ["e1", "e2", "e1", "e1"]})
    ps = patient_table(df, pa, pts, enc, tmp_path / "s2", tmp_path / "s3")
    assert ps.height == 3
    assert ps.filter(pl.col("patient_id") == "p3")["residual_no_anchor"].item() is True


def test_deterministic_under_shuffled_rows():
    df, pts = _cohort()
    a = candidates_frame(build_candidates(df, pts, RAW)[0])
    b = candidates_frame(build_candidates(df.sample(fraction=1.0, shuffle=True, seed=3), list(reversed(pts)), RAW)[0])
    assert a.equals(b)


# ------------------------------------------------------------------ real data

@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_stage4_outputs():
    run = REPO_ROOT / "runs" / "stage4"
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["all_checks_pass"] and rep["reconciliation"]["all_match"]
    cands = pl.read_parquet(run / "anchor_candidates.parquet")
    pa = pl.read_parquet(run / "patient_anchors.parquet")
    cc = pl.read_parquet(run / "clinical_concepts.parquet", columns=["concept_instance_id", "patient_id", "anchor_key", "instance_valid"])
    n = rep["run"]["patients"]
    assert n == 100 and cands["support"].max() <= n
    assert pa.join(cc, on=["concept_instance_id", "patient_id", "anchor_key"], how="anti").is_empty()
    assert pa.group_by("anchor_key").agg(pl.col("patient_id").n_unique() == pl.col("support").first()).to_series(1).all()
    assert cands.filter(pl.col("selected"))["query_relevance"].is_null().all()
    assert set(pa["resource_type"]) <= {"Condition", "Procedure", "MedicationRequest", "MedicationAdministration", "Observation"}

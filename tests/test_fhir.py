"""FHIR ingestion of the HDS coded build (semgen.ingestion.coded_build, semgen.ingestion.fhir) and the normative-bucketing adapter."""
import gzip
import json
import shutil
import zipfile

import pytest

from semgen.bucketing.normative import bucket
from semgen.ingestion.fhir import CodedBuild, FhirError, load_record
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def fhir(tmp_path_factory):
    derived = {"SYN-1": [D.derived_fact("given on more than one day", D.SCT, D.MET, "E1", "CHEMBL_MET"),
                         D.derived_fact("dose raised", None, None, None, words="k phos")]}
    return D.write_fhir(tmp_path_factory.mktemp("fhir"), derived=derived)


def record(fhir, pid="SYN-1"):
    return load_record(CodedBuild(fhir), pid)


def test_original_codes_are_recovered_from_the_build_and_hds_codes_stay_apart(fhir):
    f = {x.fact_id: x for x in record(fhir).facts}
    c1 = f["Condition/c1"]
    assert [(c.system, c.code) for c in c1.raw_codings] == [(D.ICD10, "E11.9")]    # from replaced-codings
    assert [(a.code, a.stage1_ids, a.rule) for a in c1.added] == [(D.T2DM, ("MONDO_T2DM",), "synthetic rule")]
    assert [(c.system, c.code) for c in f["Condition/c5"].raw_codings] == [(D.ICD10, "N18.9"), (D.SCT, D.CKD)]  # untouched
    assert not f["Condition/c5"].added
    assert len([x for x in record(fhir).facts if x.source_ref == "Condition/c1"]) == 1   # one event, several codings
    o1 = f["Observation/o1"]
    assert (o1.value.value, o1.value.unit, o1.reference_range.low, o1.reference_range.high) == (250, "mg/dL", 70, 100)
    assert f["Condition/c3"].encounter_id == "E1b" and f["Condition/c3"].stay_id == "E1"   # partOf followed to the root
    assert f["Observation/o3"].stay_id is None and f["Observation/o3"].encounter_id is None
    finding = f["Observation/o1#finding/http://purl.obolibrary.org/obo/hp.owl|HP:HYPERGLY"]
    assert finding.kind == "finding" and finding.layer == "hds_derived" and finding.source_ref == "Observation/o1"
    assert set(record(fhir).source_sha256) == {"bundle", "derived"}


def test_every_derived_fact_is_read_including_words_only(fhir):
    d = record(fhir).derived
    assert [(x.kind, x.system, x.code, x.words_only, x.stay_id) for x in d] == [
        ("given on more than one day", D.SCT, D.MET, False, "E1"), ("dose raised", None, None, True, None)]
    assert d[1].concept == "words:k phos" and d[0].derived_id != d[1].derived_id
    assert record(fhir, "SYN-2").derived == ()


def test_unresolved_references_are_reported_not_invented(fhir):
    r = record(fhir, "SYN-3")
    assert ("Condition/g1", "encounter", "Encounter/MISSING not in bundle") in r.unresolved
    g1 = next(f for f in r.facts if f.fact_id == "Condition/g1")
    assert g1.stay_id is None and g1.encounter_id == "MISSING"
    assert "Condition/x1" not in {f.fact_id for f in r.facts}                   # another subject: not a fact


def test_a_zip_archive_reads_like_the_directory(fhir, tmp_path):
    archive = tmp_path / "build.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for p in sorted(fhir.rglob("*")):
            if p.is_file():
                z.write(p, f"HDS_build/{p.relative_to(fhir)}")
        z.writestr("__MACOSX/HDS_build/._SHA256SUMS.txt", "x")
    z_build, d_build = CodedBuild(archive), CodedBuild(fhir)
    assert z_build.patient_ids() == d_build.patient_ids() == ["SYN-1", "SYN-2", "SYN-3", "SYN-4"]
    assert z_build.verify() == d_build.verify()
    assert load_record(z_build, "SYN-1") == load_record(d_build, "SYN-1")


def test_every_listed_file_is_verified_and_failures_are_reported(fhir, tmp_path):
    assert CodedBuild(fhir).verify()["files_verified"] == 8
    bad = tmp_path / "coded"
    shutil.copytree(fhir, bad)
    (bad / "bundles" / "SYN-2.json.gz").write_bytes(b"x")
    (bad / "derived" / "SYN-3.json.gz").unlink()
    (bad / "derived" / "SYN-9.json.gz").write_bytes(gzip.compress(json.dumps({"patient": "SYN-9", "facts": []}).encode()))
    with pytest.raises(FhirError) as e:
        CodedBuild(bad).verify()
    msg = str(e.value)
    assert "bundles/SYN-2.json.gz (checksum mismatch)" in msg and "derived/SYN-3.json.gz (missing)" in msg
    assert "derived/SYN-9.json.gz (not listed)" in msg


def test_patient_ids_and_invalid_ids(fhir, tmp_path):
    assert CodedBuild(fhir).patient_ids() == ["SYN-1", "SYN-2", "SYN-3", "SYN-4"]
    with pytest.raises(FhirError):
        load_record(CodedBuild(fhir), "../x")
    with pytest.raises(FhirError, match="not found"):
        CodedBuild(tmp_path / "nope")


def test_bucketing_uses_the_lab_range_and_never_changes_the_fact(fhir):
    f = {x.fact_id: x for x in record(fhir).facts}
    o1, o2 = f["Observation/o1"], f["Observation/o2"]
    b1 = bucket(o1)
    assert b1.bucket == "above_reference_interval" and b1.range_source == "result" and b1.prov == "derived"
    assert bucket(o2).bucket == "within_reference_interval"
    assert o1.value.value == 250                                                 # source value preserved


def test_bucketing_blocks_without_range_or_on_unit_mismatch(fhir):
    from dataclasses import replace

    from semgen.ingestion.fhir import Range
    o1 = next(x for x in record(fhir).facts if x.fact_id == "Observation/o1")
    assert bucket(replace(o1, reference_range=None)).blocked_reason == "mayo_unavailable"   # no guessed range
    mism = replace(o1, reference_range=Range(70, 100, "mmol/L", "mmol/L"))
    assert bucket(mism).blocked_reason == "result_range_unverified"                         # no unit conversion


def test_unitless_value_with_unitless_laboratory_range_is_bucketed(fhir):
    from dataclasses import replace

    from semgen.ingestion.fhir import Quantity, Range
    o1 = next(x for x in record(fhir).facts if x.fact_id == "Observation/o1")
    inr = replace(o1, value=Quantity(1.6, None), reference_range=Range(0.9, 1.1, None, None), category=("laboratory",))
    b = bucket(inr)
    assert (b.status, b.bucket, b.range_source) == ("bucketed", "above_reference_interval", "result")
    assert b.interval["unit"] == ""
    # a unit on one side only is never equal: refused, not converted
    one_sided = replace(inr, value=Quantity(1.6, "s"))
    b = bucket(one_sided)
    assert (b.status, b.blocked_reason, b.blocked_detail["check"]) == (
        "unsupported_measurement", "result_range_unverified", "unit")
    assert bucket(replace(inr, reference_range=Range(0.9, 1.1, "s", None))).status == "unsupported_measurement"


def test_bucket_status_distinguishes_why_there_is_no_bucket(fhir):
    from dataclasses import replace
    o1 = next(x for x in record(fhir).facts if x.fact_id == "Observation/o1")
    lab = replace(o1, reference_range=None, category=("laboratory",))
    charted = replace(o1, reference_range=None, category=("Routine Vital Signs",))
    assert bucket(lab).status == "reference_source_unavailable"       # laboratory result, no fallback configured
    assert bucket(charted).status == "ineligible_observation_type"    # no laboratory reference source applies
    assert bucket(lab).blocked_reason == bucket(charted).blocked_reason == "mayo_unavailable"   # algorithm unchanged


def test_record_view_states_the_original_record_only(fhir):
    from semgen.ingestion.record_view import record_summary
    r = record_summary(record(fhir))
    assert r["patient_id"] == "SYN-1" and r["hds_derived_findings"] > 0          # HDS findings are counted, never listed
    assert {c["fact_id"] for c in r["conditions"]} >= {"Condition/c1", "Condition/c5"}
    assert all(c["time"] for c in r["conditions"] if c["stay_id"])               # a diagnosis takes its stay's time
    labs = {o["label"]: o for o in r["observations"]}
    assert sum(o["events"] for o in r["observations"]) == r["counts"]["observation"]      # grouped, none dropped
    assert [(o["units"], o["min"], o["max"]) for o in labs.values()] == [(["mg/dL"], 90.0, 300.0)]
    refs = r["references"]                                                       # the record's own FHIR references
    paths = {(x["path"], x["target_type"]): x["count"] for x in refs["by_path"]}
    assert paths[("Condition.subject", "Patient")] == r["counts"]["condition"]
    assert paths[("Encounter.partOf", "Encounter")] == 1
    assert refs["between_records"] == [] and refs["unresolved"] == []

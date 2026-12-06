"""FHIR ingestion (semgen.fhir) and the normative-bucketing adapter (semgen.bucketing)."""
import gzip
import json

import pytest

from semgen.bucketing import bucket
from semgen.fhir import FhirError, load_record, patient_ids, verify_coded_build
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def fhir(tmp_path_factory):
    return D.write_fhir(tmp_path_factory.mktemp("fhir"))


def test_record_keeps_raw_codes_values_ranges_and_stays(fhir):
    raw, coded = fhir
    r = load_record(raw, "SYN-1", coded)
    f = {x.fact_id: x for x in r.facts}
    c1 = f["Condition/c1"]
    assert [(c.system, c.code) for c in c1.raw_codings] == [(D.ICD10, "E11.9")]    # raw is the record
    assert [(a.code, a.stage1_ids) for a in c1.added] == [(D.T2DM, ("MONDO_T2DM",))]   # HDS reading kept apart
    o1 = f["Observation/o1"]
    assert (o1.value.value, o1.value.unit, o1.reference_range.low, o1.reference_range.high) == (250, "mg/dL", 70, 100)
    assert f["Condition/c3"].encounter_id == "E1b" and f["Condition/c3"].stay_id == "E1"   # partOf followed to the root
    assert f["Observation/o3"].stay_id is None and f["Observation/o3"].encounter_id is None
    finding = f["Observation/o1#finding/http://purl.obolibrary.org/obo/hp.owl|HP:HYPERGLY"]
    assert finding.kind == "finding" and finding.layer == "coded" and finding.source_ref == "Observation/o1"
    assert set(r.source_sha256) == {"raw", "coded"}


def test_raw_only_has_no_hds_readings(fhir):
    r = load_record(fhir[0], "SYN-1")
    assert all(not f.added for f in r.facts) and not r.of_kind("finding")


def test_unresolved_references_are_reported_not_invented(fhir):
    r = load_record(fhir[0], "SYN-3", fhir[1])
    assert ("Condition/g1", "encounter", "Encounter/MISSING not in bundle") in r.unresolved
    g1 = next(f for f in r.facts if f.fact_id == "Condition/g1")
    assert g1.stay_id is None and g1.encounter_id == "MISSING"
    assert "Condition/x1" not in {f.fact_id for f in r.facts}                   # another subject: not a fact


def test_overlay_must_match_the_raw_bundle(fhir, tmp_path):
    raw, coded = fhir
    b = json.loads(gzip.decompress((coded / "bundles" / "SYN-2.json.gz").read_bytes()))
    b["entry"].reverse()
    bad = tmp_path / "coded"
    (bad / "bundles").mkdir(parents=True)
    (bad / "bundles" / "SYN-2.json.gz").write_bytes(gzip.compress(json.dumps(b).encode()))
    with pytest.raises(FhirError, match="does not list the raw bundle's resources in order"):
        load_record(raw, "SYN-2", bad)


def test_coded_checksums_verified(fhir):
    raw, coded = fhir
    assert verify_coded_build(coded)["files_verified"] == 3
    p = coded / "bundles" / "SYN-2.json.gz"
    keep = p.read_bytes()
    p.write_bytes(keep + b"x")
    try:
        with pytest.raises(FhirError, match="checksum mismatch"):
            verify_coded_build(coded)
    finally:
        p.write_bytes(keep)


def test_patient_ids_and_invalid_ids(fhir):
    assert patient_ids(fhir[0]) == ["SYN-1", "SYN-2", "SYN-3"]
    with pytest.raises(FhirError):
        load_record(fhir[0], "../x")


def test_bucketing_uses_the_lab_range_and_never_changes_the_fact(fhir):
    f = {x.fact_id: x for x in load_record(fhir[0], "SYN-1").facts}
    o1, o2 = f["Observation/o1"], f["Observation/o2"]
    b1 = bucket(o1)
    assert b1.bucket == "above_reference_interval" and b1.range_source == "result" and b1.prov == "derived"
    assert bucket(o2).bucket == "within_reference_interval"
    assert o1.value.value == 250                                                 # source value preserved


def test_bucketing_blocks_without_range_or_on_unit_mismatch(fhir):
    from dataclasses import replace

    from semgen.fhir import Range
    o1 = next(x for x in load_record(fhir[0], "SYN-1").facts if x.fact_id == "Observation/o1")
    assert bucket(replace(o1, reference_range=None)).blocked_reason == "mayo_unavailable"   # no guessed range
    mism = replace(o1, reference_range=Range(70, 100, "mmol/L", "mmol/L"))
    assert bucket(mism).blocked_reason == "result_range_unverified"                         # no unit conversion


def test_unitless_value_with_unitless_laboratory_range_is_bucketed(fhir):
    from dataclasses import replace

    from semgen.fhir import Quantity, Range
    o1 = next(x for x in load_record(fhir[0], "SYN-1").facts if x.fact_id == "Observation/o1")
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
    o1 = next(x for x in load_record(fhir[0], "SYN-1").facts if x.fact_id == "Observation/o1")
    lab = replace(o1, reference_range=None, category=("laboratory",))
    charted = replace(o1, reference_range=None, category=("Routine Vital Signs",))
    assert bucket(lab).status == "reference_source_unavailable"       # laboratory result, no fallback configured
    assert bucket(charted).status == "ineligible_observation_type"    # no laboratory reference source applies
    assert bucket(lab).blocked_reason == bucket(charted).blocked_reason == "mayo_unavailable"   # algorithm unchanged

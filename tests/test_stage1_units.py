"""Unit tests: value types, composites, encounter hierarchy, coding provenance, time parsing."""
import json

from fhirkit import LOCAL, bundle, encounter, hds_coded, obs, qty, specimen

from semgen2.fhir.bundle import index_bundle
from semgen2.fhir.coding import (HDS_ADDED_ALONGSIDE, HDS_ADDED_NO_SOURCE, HDS_REPLACED_SOURCE, NO_CODING,
                                 SOURCE_ONLY, canonical_form, restore_original, split_concept)
from semgen2.observations.context import resolve_encounters
from semgen2.observations.records import SourceInfo, build_records
from semgen2.observations.timefmt import parse_fhir_datetime
from semgen2.observations.values import extract_value

SRC = SourceInfo("test", "bundles/pat-1.json.gz", "0" * 64)


def records_of(*resources):
    idx = index_bundle("P1", bundle(*resources))
    return build_records(idx, resolve_encounters(idx), SRC)


# ---- value types -------------------------------------------------------------------------------------------------

def test_quantity_value_kept_with_unit_and_comparator():
    v = extract_value({"valueQuantity": {"value": 5, "unit": "mg/dL", "system": "s", "code": "mg/dL",
                                         "comparator": "<"}})
    assert (v.value_type, v.value_num, v.unit, v.unit_code, v.comparator) == ("quantity", 5.0, "mg/dL", "mg/dL", "<")


def test_quantity_without_value_is_flagged_not_dropped():
    v = extract_value({"valueQuantity": {"unit": "mg/dL"}})
    assert v.value_type == "quantity" and v.value_num is None and v.issue == "quantity without numeric value"


def test_numeric_looking_string_is_not_parsed():
    v = extract_value({"valueString": "12"})
    assert v.value_type == "string" and v.value_string == "12" and v.value_num is None


def test_integer_boolean_datetime_codeable():
    assert extract_value({"valueInteger": 3}).value_num == 3.0
    assert extract_value({"valueBoolean": True}).value_bool is True
    assert extract_value({"valueBoolean": True}).value_num is None
    assert extract_value({"valueDateTime": "2100-01-01"}).value_datetime_raw == "2100-01-01"
    cc = extract_value({"valueCodeableConcept": {"coding": [{"system": "s", "code": "R", "display": "Resistant"}]}})
    assert cc.value_type == "codeable_concept" and cc.value_string == "Resistant"
    assert json.loads(cc.value_codings_json)["source"][0]["code"] == "R"


def test_absent_missing_unsupported_invalid():
    assert extract_value({"dataAbsentReason": {"coding": [{"code": "unknown"}]}}).data_absent_reason == "unknown"
    assert extract_value({}).value_type == "missing"
    assert extract_value({}, has_components=True).value_type == "composite"
    u = extract_value({"valueRatio": {"numerator": {"value": 1}}})
    assert u.value_type == "unsupported" and u.issue == "unsupported valueRatio" and "numerator" in u.value_raw_json
    assert extract_value({"valueString": "a", "valueInteger": 1}).value_type == "invalid"
    assert extract_value({"valueBoolean": 1}).value_type == "invalid"   # 1 is not a JSON boolean


# ---- composite ---------------------------------------------------------------------------------------------------

def test_composite_observation_yields_parent_and_component_records():
    bp = obs("bp", "panel", value={"component": [
        {"code": {"coding": [{"system": LOCAL, "code": "sys", "display": "Systolic"}]},
         "valueQuantity": qty(120, "mm[Hg]"), "referenceRange": [{"high": qty(140, "mm[Hg]")}]},
        {"code": {"coding": [{"system": LOCAL, "code": "dia", "display": "Diastolic"}]},
         "dataAbsentReason": {"coding": [{"code": "not-performed"}]}}]})
    rows = records_of(encounter("e1"), bp)
    assert [r["record_id"] for r in rows] == ["bp", "bp#component/0", "bp#component/1"]
    parent, sysr, dia = rows
    assert parent["value_type"] == "composite" and parent["component_count"] == 2
    assert parent["series_exclusion_reason"] == "composite_parent_values_in_components"
    assert sysr["observable_key"] == f"{LOCAL}|sys" and sysr["parent_observable_key"] == f"{LOCAL}|panel"
    assert sysr["value_num"] == 120 and sysr["rr_high"] == 140 and sysr["series_eligible"]
    assert sysr["encounter_id"] == "e1" and sysr["effective_raw"] == parent["effective_raw"]
    assert dia["value_type"] == "data_absent" and not dia["series_eligible"]


# ---- encounter hierarchy -----------------------------------------------------------------------------------------

def test_part_of_chain_resolves_to_root_episode():
    idx = index_bundle("P1", bundle(encounter("hosp"), encounter("icu", part_of="hosp"),
                                    encounter("sub", part_of="icu")))
    nodes = resolve_encounters(idx)
    assert nodes["sub"].root_id == "hosp" and nodes["sub"].depth == 2 and nodes["sub"].chain == ("sub", "icu", "hosp")
    assert nodes["hosp"].root_id == "hosp" and nodes["hosp"].part_of_status == "none"


def test_unresolved_parent_and_cycle_are_flagged_not_guessed():
    idx = index_bundle("P1", bundle(encounter("a", part_of="missing"), encounter("x", part_of="y"),
                                    encounter("y", part_of="x")))
    nodes = resolve_encounters(idx)
    assert nodes["a"].root_id == "a" and nodes["a"].hierarchy_issue == "parent_unresolved"
    assert nodes["x"].root_id is None and nodes["x"].hierarchy_issue == "cycle"


def test_observation_keeps_original_encounter_and_root_episode():
    rows = records_of(encounter("hosp"), encounter("icu", part_of="hosp"), obs("o", value={"valueQuantity": qty(1)},
                                                                                enc="icu"))
    assert rows[0]["encounter_id"] == "icu" and rows[0]["episode_id"] == "hosp" and rows[0]["encounter_depth"] == 1


# ---- missing / unresolved encounter --------------------------------------------------------------------------------

def test_missing_encounter_is_kept_without_inference():
    rows = records_of(encounter("e1"), obs("o", value={"valueQuantity": qty(1)}, enc=None))
    r = rows[0]
    assert r["encounter_ref_status"] == "absent" and r["encounter_id"] is None and r["episode_id"] is None
    assert r["series_eligible"]          # goes to an 'unbound' series, never to e1


def test_unresolved_encounter_reference_excluded_from_series():
    rows = records_of(obs("o", value={"valueQuantity": qty(1)}, enc="ghost"))
    assert rows[0]["encounter_ref_status"] == "unresolved" and rows[0]["encounter_ref"] == "Encounter/ghost"
    assert rows[0]["series_exclusion_reason"] == "encounter_reference_unresolved"


# ---- mapping provenance --------------------------------------------------------------------------------------------

def test_hds_replacement_recovers_source_and_keeps_candidate_canonical():
    cc = hds_coded({"coding": [{"system": LOCAL, "code": "50983", "display": "Sodium"}]}, new_code="2951-2")
    s = split_concept(cc)
    assert s.mapping_status == HDS_REPLACED_SOURCE
    assert [(c.system, c.code, c.origin) for c in s.source] == [(LOCAL, "50983", "replaced_codings")]
    assert s.canonical[0].code == "2951-2" and s.canonical[0].rule == "test rule" and s.canonical[0].stage1_ids == ("X:1",)
    assert s.observable_key == f"{LOCAL}|50983" and s.label == "Sodium"   # identity = source, not HDS


def test_mapping_statuses():
    added = {"system": "S", "code": "1", "extension": [{"url": "urn:hds:fhir:coding-added"}]}
    assert split_concept({"coding": [{"system": "a", "code": "b"}]}).mapping_status == SOURCE_ONLY
    assert split_concept({"coding": [added, {"system": "a", "code": "b"}]}).mapping_status == HDS_ADDED_ALONGSIDE
    assert split_concept({"coding": [added]}).mapping_status == HDS_ADDED_NO_SOURCE
    assert split_concept({"text": "x"}).mapping_status == NO_CODING
    assert split_concept({"text": "x"}).observable_key == "text|x"


def test_restore_original_reverses_hds_build():
    original = obs("o", "50983", value={"valueQuantity": qty(124)})
    coded = json.loads(json.dumps(original))
    coded["code"] = hds_coded(original["code"])
    coded["extension"] = [{"url": "urn:hds:fhir:derived-finding", "valueCodeableConcept": {"coding": []}}]
    assert canonical_form(restore_original(coded)) == canonical_form(original)


def test_records_carry_mapping_provenance_and_ignore_derived_findings():
    o = obs("o", "50983", value={"valueQuantity": qty(124)})
    o["code"] = hds_coded(o["code"], new_code="2951-2")
    o["extension"] = [{"url": "urn:hds:fhir:derived-finding", "valueCodeableConcept": {"coding": []}},
                      {"url": "urn:other", "valueString": "STAT"}]
    r = records_of(encounter("e1"), o)[0]
    assert r["source_code"] == "50983" and r["canonical_code"] == "2951-2" and r["canonical_equivalence"] == "unverified"
    assert r["mapping_status"] == HDS_REPLACED_SOURCE and r["canonical_rule"] == "test rule"
    assert r["hds_derived_findings_ignored"] == 1 and "urn:other" in r["other_extensions_json"]


# ---- traceability, specimen, time, status, duplicates ------------------------------------------------------------

def test_record_traceability_fields():
    r = records_of(encounter("e1"), specimen("s1", "BLOOD"),
                   obs("o", value={"valueQuantity": qty(1)}, spec="s1"))[0]
    assert (r["patient_id"], r["observation_id"], r["record_id"]) == ("P1", "o", "o")
    assert r["source_member"] == SRC.member and r["source_sha256"] == SRC.sha256
    assert r["specimen_id"] == "s1" and r["specimen_type_key"] == "urn:spec|BLOOD"
    assert json.loads(r["source_codings_json"])[0]["code"] == "k"


def test_time_parsing_requires_instant():
    assert parse_fhir_datetime("2100-01-01T08:00:00-04:00").utc.hour == 12
    assert parse_fhir_datetime("2100-01-01").precision == "day"
    assert parse_fhir_datetime("2100-01-01T08:00:00").utc is None
    rows = records_of(encounter("e1"), obs("a", value={"valueQuantity": qty(1)}, time=None),
                      obs("b", value={"valueQuantity": qty(1)}, time="2100-01-01"))
    assert rows[0]["series_exclusion_reason"] == "missing_effective_time"
    assert rows[1]["series_exclusion_reason"] == "effective_time_not_an_instant:day"


def test_entered_in_error_and_subject_mismatch_excluded():
    rows = records_of(encounter("e1"), obs("a", value={"valueQuantity": qty(1)}, status="entered-in-error"),
                      obs("b", value={"valueQuantity": qty(1)}, subject="someone-else"))
    assert rows[0]["series_exclusion_reason"] == "status:entered-in-error"
    assert rows[1]["series_exclusion_reason"] == "subject_not_bundle_patient"


def test_duplicate_only_on_established_event_identity():
    rows = records_of(encounter("e1"),
                      obs("a", value={"valueQuantity": qty(1)}, identifier="L1"),
                      obs("b", value={"valueQuantity": qty(1)}, identifier="L1"),     # same business identifier
                      obs("c", value={"valueQuantity": qty(1)}, identifier="L2"))     # same time+value, new identity
    assert [r["series_exclusion_reason"] for r in rows] == [None, "duplicate_event_identity", None]
    assert rows[1]["duplicate_of"] == "a"


def test_reference_range_unit_consistency():
    r = records_of(encounter("e1"), obs("a", value={"valueQuantity": qty(1, "mg/dL")},
                                        rr=[{"low": qty(0, "mg/dL"), "high": qty(2, "mmol/L")}]))[0]
    assert r["rr_low"] == 0 and r["rr_high"] == 2 and r["rr_unit_consistent"] is False

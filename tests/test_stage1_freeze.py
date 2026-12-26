"""Stage 1 freeze: coverage gaps (unbound eligibility, preservation in series, traceability, isolation)."""
import json

import polars as pl
from fhirkit import LOCAL, bundle, encounter, hds_coded, obs, qty, specimen

from semgen2.fhir.bundle import index_bundle
from semgen2.observations.context import resolve_encounters
from semgen2.observations.records import SourceInfo, build_records, polars_schema
from semgen2.observations.series import build_series, check_series
from semgen2.observations.verify import verify_patient, verify_series

SRC = SourceInfo("test", "m", "0" * 64)


def frame(pid, *resources):
    idx = index_bundle(pid, bundle(*resources))
    return pl.DataFrame(build_records(idx, resolve_encounters(idx), SRC), schema=polars_schema())


def test_unbound_series_not_temporal_eligible_but_bucketing_eligible():
    s = build_series(frame("P1", encounter("e1"),
                           obs("a", value={"valueQuantity": qty(1)}, enc=None, time="2100-01-01T00:00:00+00:00"),
                           obs("b", value={"valueQuantity": qty(2)}, enc=None, time="2104-06-01T00:00:00+00:00"),
                           obs("c", value={"valueQuantity": qty(3)}, enc="e1")))
    u = s.filter(pl.col("series_context") == "unbound")
    e = s.filter(pl.col("series_context") == "encounter")
    assert u.height == 2 and u["series_id"].n_unique() == 1 and u["encounter_id"].null_count() == 2
    assert not u["temporal_inference_eligible"].any()
    assert set(u["temporal_inference_restriction"]) == {"unbound_no_encounter_context"}
    assert e["temporal_inference_eligible"].all() and e["temporal_inference_restriction"].null_count() == e.height
    assert s["measurement_bucketing_eligible"].all()
    inv = check_series(s)
    assert inv["unbound_series_marked_temporal_eligible"] == 0 and inv["encounter_series_marked_temporal_ineligible"] == 0


def test_comparator_missing_unit_and_incomplete_range_preserved_in_series():
    lt = qty(5, "mg/dL"); lt["comparator"] = "<"
    ge = qty(16, "mg/dL"); ge["comparator"] = ">="
    s = build_series(frame("P1", encounter("e1"),
                           obs("a", value={"valueQuantity": lt}, rr=[{"high": qty(10, "mg/dL")}]),
                           obs("b", value={"valueQuantity": ge}, time="2100-01-02T00:00:00+00:00"),
                           obs("c", value={"valueQuantity": qty(3, None)})))
    a = s.filter(pl.col("record_id") == "a").row(0, named=True)
    b = s.filter(pl.col("record_id") == "b").row(0, named=True)
    c = s.filter(pl.col("record_id") == "c").row(0, named=True)
    assert (a["value_num"], a["comparator"], b["comparator"]) == (5.0, "<", ">=")
    assert a["rr_low"] is None and a["rr_high"] == 10 and json.loads(a["reference_ranges_json"]) == [
        {"high": qty(10, "mg/dL")}]
    assert c["unit"] is None and c["unit_key"] is None and c["unit_normalized_key"] is None and c["value_num"] == 3
    assert c["series_id"] != a["series_id"]          # no unit is not compatible with mg/dL


def test_composite_components_traceable_from_series():
    bp = obs("bp", "panel", value={"component": [
        {"code": {"coding": [{"system": LOCAL, "code": "sys"}]}, "valueQuantity": qty(120, "mm[Hg]")},
        {"code": {"coding": [{"system": LOCAL, "code": "dia"}]}, "valueQuantity": qty(80, "mm[Hg]")}]})
    s = build_series(frame("P1", encounter("e1"), bp)).sort("component_index")
    assert s["record_id"].to_list() == ["bp#component/0", "bp#component/1"]
    assert s["observation_id"].to_list() == ["bp", "bp"] and s["component_index"].to_list() == [0, 1]
    assert set(s["parent_observable_key"]) == {f"{LOCAL}|panel"} and s["series_id"].n_unique() == 2


def test_no_cross_patient_aggregation_with_identical_ids():
    r = pl.concat([frame("P1", encounter("e1"), obs("a", value={"valueQuantity": qty(1)})),
                   frame("P2", encounter("e1"), obs("a", value={"valueQuantity": qty(2)}))])
    s = build_series(r)
    assert s["series_id"].n_unique() == 2 and check_series(s)["series_spanning_more_than_one_patient"] == 0


def test_partial_hds_coding_keeps_one_source_identity():
    coded = obs("a", "50983", value={"valueQuantity": qty(124)})
    coded["code"] = hds_coded(coded["code"], new_code="2951-2")
    plain = obs("b", "50983", value={"valueQuantity": qty(140)}, time="2100-01-02T00:00:00+00:00")
    s = build_series(frame("P1", encounter("e1"), coded, plain)).sort("series_seq")
    assert s["series_id"].n_unique() == 1 and set(s["observable_key"]) == {f"{LOCAL}|50983"}
    assert s["canonical_code"].to_list() == ["2951-2", None]
    assert s["mapping_status"].to_list() == ["hds_replaced_source", "source_only"]
    assert s["canonical_rule"].to_list() == ["test rule", None]


def test_verify_detects_preservation_and_tampering():
    b = bundle(encounter("h"), encounter("i", part_of="h"), specimen("s1", "BLOOD"),
               obs("a", value={"valueQuantity": qty(1)}, enc="i", spec="s1", rr=[{"low": qty(0)}]),
               obs("b", value={"valueString": "x"}, enc=None))
    idx = index_bundle("P1", b)
    r = pl.DataFrame(build_records(idx, resolve_encounters(idx), SRC), schema=polars_schema())
    res = verify_patient(b, r)
    assert not [k for k, v in res.items() if k.startswith("mismatch:") and v]
    s = build_series(r)
    assert verify_series(r, s)["fields_differing_from_record"] == {}
    tampered = r.with_columns(value_num=pl.when(pl.col("record_id") == "a").then(9.0).otherwise(pl.col("value_num")))
    assert verify_patient(b, tampered)["mismatch:value_num"] == 1
    assert verify_series(tampered, s)["fields_differing_from_record"] == {"value_num": 1}

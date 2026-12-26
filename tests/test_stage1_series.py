"""Series construction and an end-to-end run over a synthetic zip; optional real-data integration test."""
import json
import os

import polars as pl
import pytest
from fhirkit import bundle, encounter, obs, qty, specimen, write_zip

from semgen2.fhir.bundle import index_bundle
from semgen2.fhir.source import BundleSource
from semgen2.observations.context import resolve_encounters
from semgen2.observations.pipeline import run_stage1
from semgen2.observations.records import SourceInfo, build_records, polars_schema
from semgen2.observations.series import build_series, check_series

SRC = SourceInfo("test", "m", "0" * 64)


def series_of(*resources) -> pl.DataFrame:
    idx = index_bundle("P1", bundle(*resources))
    rows = build_records(idx, resolve_encounters(idx), SRC)
    return build_series(pl.DataFrame(rows, schema=polars_schema()))


def test_chronological_order_uses_instant_not_text():
    s = series_of(encounter("e1"),
                  obs("late", value={"valueQuantity": qty(3)}, time="2100-01-01T10:00:00-05:00"),   # 15:00Z
                  obs("early", value={"valueQuantity": qty(1)}, time="2100-01-01T11:00:00+00:00"),  # 11:00Z
                  obs("mid", value={"valueQuantity": qty(2)}, time="2100-01-01T09:00:00-04:00"))    # 13:00Z
    assert s["record_id"].to_list() == ["early", "mid", "late"]
    assert s["series_seq"].to_list() == [1, 2, 3] and s["series_size"].to_list() == [3, 3, 3]


def test_no_cross_encounter_aggregation_even_within_one_episode():
    s = series_of(encounter("hosp"), encounter("icu", part_of="hosp"),
                  obs("a", value={"valueQuantity": qty(1)}, enc="hosp"),
                  obs("b", value={"valueQuantity": qty(2)}, enc="icu"),
                  obs("c", value={"valueQuantity": qty(3)}, enc=None))
    assert s["series_id"].n_unique() == 3
    assert sorted(s["series_context"].to_list()) == ["encounter", "encounter", "unbound"]
    assert check_series(s)["series_spanning_more_than_one_encounter"] == 0


def test_units_and_specimens_split_series_and_no_conversion_is_guessed():
    s = series_of(encounter("e1"), specimen("s1", "BLOOD"), specimen("s2", "URINE"),
                  obs("a", value={"valueQuantity": qty(1, "g/dL")}, spec="s1"),
                  obs("b", value={"valueQuantity": qty(30, "%")}, spec="s1"),
                  obs("c", value={"valueQuantity": qty(1, "g/dL")}, spec="s2"),
                  obs("d", value={"valueQuantity": qty(5, None)}, spec="s1"),
                  obs("e", value={"valueQuantity": qty(2, "g/dL")}, spec="s1"))
    groups = {tuple(g) for g in s.group_by("series_id").agg(pl.col("record_id").sort())["record_id"].to_list()}
    assert groups == {("a", "e"), ("b",), ("c",), ("d",)}
    assert s["unit_conversion_id"].null_count() == s.height
    assert s.filter(pl.col("record_id") == "b")["value_num"].item() == 30.0   # original value preserved


def test_distinct_observables_never_merged():
    s = series_of(encounter("e1"), obs("a", "x", value={"valueQuantity": qty(1)}),
                  obs("b", "y", value={"valueQuantity": qty(1)}))
    assert s["series_id"].n_unique() == 2


def test_repeated_measurements_kept_and_flagged():
    s = series_of(encounter("e1"), obs("a", value={"valueQuantity": qty(1)}), obs("b", value={"valueQuantity": qty(1)}))
    assert s.height == 2 and s["same_time_and_value_as_previous"].to_list() == [False, True]


def test_end_to_end_on_synthetic_zip(tmp_path):
    b1 = bundle(encounter("e1"), obs("o1", value={"valueQuantity": qty(1)}),
                obs("o2", value={"valueString": "pos"}), obs("o3", value={"valueQuantity": qty(2)}, enc=None))
    coded = BundleSource(write_zip(tmp_path / "c.zip", {"P1": b1, "P2": bundle(encounter("e9"))}), folder="bundles")
    original = BundleSource(write_zip(tmp_path / "o.zip", {"P1": b1, "P2": bundle(encounter("e9"))},
                                      folder="orig", with_sums=False))
    report = run_stage1(coded, tmp_path / "out", original=original,
                        expected={"observation_resources": 3, "encounters": 2}, log=lambda *_: None)
    assert report["run"]["patients_processed"] == 2 and not report["run"]["failures"]
    assert report["reconciliation"]["all_match"]
    assert report["run"]["traceability_vs_original"]["observations_identical_after_reversal"] == 3
    assert report["exclusions_from_series"]["by_reason"] == {"non_numeric_value:string": 1}
    for f in ("observations.parquet", "observation_series.parquet", "observable_inventory.csv",
              "validation_report.json", "encounters.parquet"):
        assert (tmp_path / "out" / f).is_file()
    assert json.loads((tmp_path / "out" / "validation_report.json").read_text())["series"]["series_count"] == 2


@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1 to run on MIMIC")
def test_real_data_two_patients(tmp_path):
    from semgen2.settings import data_path
    coded = BundleSource(data_path("SEMGEN_FHIR_CODED_DIR"), folder="bundles")
    original = BundleSource(data_path("SEMGEN_FHIR_ORIGINAL_DIR"))
    pids = coded.patient_ids()[:2]
    r = run_stage1(coded, tmp_path, original=original, patients=pids, verify=False, log=lambda *_: None)
    t = r["run"]["traceability_vs_original"]
    assert t["mismatch_count"] == 0 and t["observations_identical_after_reversal"] == t["observations_original"]
    assert all(v == 0 for v in r["series"]["invariants"].values())

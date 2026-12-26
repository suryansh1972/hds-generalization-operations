"""Stage 3: context restriction, summaries, horizontal inference, Theil-Sen, persistence, interpolation, patterns."""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from semgen2.temporal.mechanisms import (change_occurrences, classify_trend, persistence, repeated_runs, state_points,
                                         summarize, theil_sen, transitions)
from semgen2.temporal.pipeline import Rules, SeriesEvaluator
from semgen2.vertical.registry import DEFAULT_REGISTRY

T0 = datetime(2150, 1, 1, tzinfo=timezone.utc)
REF = ("RRP-LAB-1", 135.0, 145.0, "u")


def h(hours):
    return T0 + timedelta(hours=hours)


def m(i, hours, value, state="unknown", ref=REF, comparator=None, bucket=None, bucket_set=None, bucket_index=None):
    return {"record_id": f"r{i:03d}", "observation_id": f"o{i}", "t": h(hours), "value_num": value, "comparator": comparator,
            "state": state, "ref": ref if state != "unknown" else None, "bucket": bucket, "bucket_set": bucket_set,
            "bucket_index": bucket_index}


@pytest.fixture(scope="module")
def raw():
    return json.loads(DEFAULT_REGISTRY.read_text())


# -- summaries --------------------------------------------------------------------------------------------------------
def test_single_measurement_series():
    s = summarize([m(1, 0, 5.0)], "value")
    assert s["n_distinct_times"] == 1 and s["min_value"] == s["max_value"] == 5.0 and s["gap_median_hours"] is None
    assert theil_sen([m(1, 0, 5.0)]) == (None, 0, "insufficient_distinct_times")


def test_repeated_timestamps_and_conflicting_latest():
    ms = [m(1, 0, 1.0), m(2, 5, 2.0), m(3, 5, 3.0)]
    s = summarize(ms, "value")
    assert s["n_measurements"] == 3 and s["n_distinct_times"] == 2 and s["n_repeated_time_records"] == 1
    assert s["last_ambiguous"] and s["last_value"] is None
    same = summarize([m(1, 0, 1.0), m(2, 5, 2.0), m(3, 5, 2.0)], "value")
    assert not same["last_ambiguous"] and same["last_value"] == 2.0


def test_min_max_and_censored():
    ms = [m(1, 0, 4.0), m(2, 1, 9.0), m(3, 2, 6.0)]
    s = summarize(ms, "value")
    assert (s["min_value"], s["max_value"]) == (4.0, 9.0) and s["min_records"] == ["r001"]
    c = summarize(ms + [m(4, 3, 9.0, comparator=">")], "value")
    assert c["max_value"] is None and c["max_status"] == "censored_value_may_be_higher" and c["min_value"] == 4.0
    c2 = summarize(ms + [m(4, 3, 5.0, comparator=">")], "value")     # >5 cannot exceed 9? it can: unbounded above
    assert c2["max_value"] is None or c2["max_value"] == 9.0
    only = summarize([m(1, 0, 3.0, comparator="<")], "value")
    assert only["min_status"] == "no_exact_values"


def test_count_only_semantics_have_no_values():
    s = summarize([m(1, 0, 1.0), m(2, 1, 1.0)], "count")
    assert "min_value" not in s and "first_value" not in s and s["n_distinct_times"] == 2


# -- Theil-Sen --------------------------------------------------------------------------------------------------------
def test_theil_sen_increasing_decreasing_irregular_units():
    inc = [m(i, hrs, v) for i, (hrs, v) in enumerate([(0, 1.0), (24, 2.0), (36, 2.5), (96, 5.0)])]
    slope, pairs, why = theil_sen(inc)
    assert why is None and pairs == 6 and abs(slope - 1.0) < 1e-9          # per day
    dec = [m(i, 24 * i, 10.0 - i) for i in range(4)]
    assert abs(theil_sen(dec)[0] + 1.0) < 1e-9
    robust = [m(i, 24 * i, v) for i, v in enumerate([1.0, 2.0, 3.0, 100.0, 5.0])]
    assert abs(theil_sen(robust)[0] - 1.0) < 1e-9


def test_theil_sen_equal_timestamps_and_censored():
    ms = [m(1, 0, 1.0), m(2, 0, 3.0), m(3, 24, 2.0)]
    slope, pairs, _ = theil_sen(ms)
    assert pairs == 2 and abs(slope - 0.0) < 1e-9                         # (2-1)/1, (2-3)/1 -> median 0
    assert theil_sen([m(1, 0, 1.0), m(2, 24, 5.0, comparator=">")])[2] == "insufficient_distinct_times"


def test_trend_classification_rules():
    rule = {"rule_id": "X", "slope_threshold_per_day": 0.5, "min_distinct_times": 3, "min_span_hours": 24}
    assert classify_trend(1.0, 4, 48, None) == (None, "missing_trend_threshold")
    assert classify_trend(1.0, 2, 48, rule) == (None, "insufficient_distinct_times")
    assert classify_trend(1.0, 4, 12, rule) == (None, "insufficient_observation_span")
    assert classify_trend(0.51, 4, 48, rule)[0] == "increasing"
    assert classify_trend(-0.51, 4, 48, rule)[0] == "decreasing"
    assert classify_trend(0.5, 4, 48, rule)[0] == "stable"               # |beta| <= tau is stable (boundary)
    assert classify_trend(-0.5, 4, 48, rule)[0] == "stable"
    assert classify_trend(None, 1, 0, rule) == (None, "insufficient_distinct_times")


# -- horizontal inference -------------------------------------------------------------------------------------------
def test_repeated_states_and_example_series():
    vals = [(128, "below"), (125, "below"), (129, "below"), (133, "below"), (136, "within")]
    ms = [m(i, 24 * i, v, s) for i, (v, s) in enumerate(vals)]
    runs = repeated_runs(state_points(ms, "normative"), 2)
    assert len(runs) == 1 and runs[0][0]["state"] == "below" and len(runs[0]) == 4
    assert [r for p in runs[0] for r in p["records"]] == ["r000", "r001", "r002", "r003"]
    found, _ = transitions(state_points(ms, "normative"))
    assert [(a["state"], b["state"]) for a, b in found] == [("below", "within")]


def test_unknown_intervening_and_incompatible_reference():
    ms = [m(1, 0, 130, "below"), m(2, 1, 131), m(3, 2, 129, "below")]
    pts = state_points(ms, "normative")
    assert repeated_runs(pts, 2) == []                                    # unknown is never bridged
    ms2 = [m(1, 0, 130, "below"), m(2, 1, 150), m(3, 2, 140, "within")]
    found, rej = transitions(state_points(ms2, "normative"))
    assert found == [] and rej["unknown_or_conflict_between"] == 1
    other = ("RRP-LAB-1", 133.0, 146.0, "u")
    ms3 = [m(1, 0, 130, "below"), m(2, 1, 134, "below", ref=other)]
    assert repeated_runs(state_points(ms3, "normative"), 2) == []
    ms4 = [m(1, 0, 130, "below"), m(2, 1, 140, "within", ref=other)]
    found, rej = transitions(state_points(ms4, "normative"))
    assert found == [] and rej["incompatible_reference_definition"] == 1


def test_minimum_observations_and_same_time_conflict():
    ms = [m(1, 0, 130, "below")]
    assert repeated_runs(state_points(ms, "normative"), 2) == []
    conflict = [m(1, 0, 130, "below"), m(2, 0, 140, "within"), m(3, 1, 130, "below")]
    pts = state_points(conflict, "normative")
    assert pts[0]["state"] == "conflict" and repeated_runs(pts, 2) == []


# -- persistence and interpolation ----------------------------------------------------------------------------------
def _run(gaps):
    t, ms = 0, []
    for i, g in enumerate([0] + gaps):
        t += g
        ms.append(m(i, t, 130, "below"))
    return repeated_runs(state_points(ms, "normative"), 2)[0]


RULE = {"rule_id": "P1", "min_samples": 3, "max_gap_hours": 12, "min_duration_hours": 20, "allow_interpolation": True}


def test_persistence_conditions():
    assert persistence(_run([10, 10]), None) == (None, "unsupported_temporal_rule")       # default: no rule
    assert persistence(_run([10]), RULE)[1] == "insufficient_samples"
    assert persistence(_run([10, 13]), RULE)[1] == "excessive_gap"
    assert persistence(_run([5, 5]), RULE)[1] == "insufficient_duration"
    ok, why = persistence(_run([10, 10]), RULE)
    assert why == "sustained" and ok["continuity"] == "inferred_by_rule" and ok["end"] == h(20)   # no extrapolation
    assert persistence(_run([10, 10]), {**RULE, "allow_interpolation": False})[1] == "continuity_not_permitted"


def test_interpolation_disabled_by_default_and_no_synthetic_values(raw):
    assert raw["temporal"]["interpolation_default"] is False and raw["temporal"]["persistence_rules"] == []
    rules = Rules(raw)
    assert rules.persist == {}
    ok, _ = persistence(_run([10, 10]), RULE)
    assert set(ok) == {"start", "end", "continuity", "rule_id", "max_gap_bridged_hours"}      # no values invented
    bad = copy.deepcopy(raw)
    bad["temporal"]["persistence_rules"] = [{"rule_id": "P", "observable_key": "x", "state": "below", "min_samples": 2,
                                             "max_gap_hours": 1, "min_duration_hours": 1, "source": "S",
                                             "allow_interpolation": True}]
    with pytest.raises(ValueError):
        Rules(bad)                                                        # interpolation needs its own source


# -- patterns -------------------------------------------------------------------------------------------------------
def test_transitions_order_multiple_and_identity():
    ms = [m(1, 0, 130, "below"), m(2, 5, 140, "within"), m(3, 10, 150, "above"), m(4, 15, 140, "within")]
    found, _ = transitions(state_points(ms, "normative"))
    assert [(a["state"], b["state"]) for a, b in found] == [("below", "within"), ("within", "above"), ("above", "within")]
    rev = transitions(state_points(list(reversed(ms)), "normative"))[0]  # input order is irrelevant: time decides
    assert [(a["records"], b["records"]) for a, b in rev] == [(a["records"], b["records"]) for a, b in found]
    # two occurrences of the same pattern stay distinct
    ms2 = [m(1, 0, 130, "below"), m(2, 5, 140, "within"), m(3, 10, 130, "below"), m(4, 15, 140, "within")]
    f2 = [(a, b) for a, b in transitions(state_points(ms2, "normative"))[0] if a["state"] == "below"]
    assert len(f2) == 2 and f2[0][0]["records"] != f2[1][0]["records"]


# -- KDIGO change rule ------------------------------------------------------------------------------------------------
def test_change_rule_kdigo_window_and_boundary(raw):
    rule = raw["temporal"]["change_rules"][0]
    ms = [m(1, 0, 0.9), m(2, 24, 1.2), m(3, 60, 1.0)]
    occ = change_occurrences(ms, rule)
    assert [o["record"]["record_id"] for o in occ] == ["r002"] and occ[0]["difference"] == 0.3   # 1.2-0.9 floats
    assert change_occurrences([m(1, 0, 0.9), m(2, 49, 1.5)], rule) == []                          # outside 48 h
    assert change_occurrences([m(1, 0, 0.9), m(2, 0, 1.5)], rule) == []                           # same time: no pair
    assert change_occurrences([m(1, 0, 0.9, comparator="<"), m(2, 10, 1.5)], rule) == []          # censored baseline


# -- series evaluator (integration on synthetic rows) ---------------------------------------------------------------
ENC = {("P", "E1"): {"period_start": "2150-01-01T00:00:00+00:00", "period_end": "2150-01-05T00:00:00+00:00", "klass": "IMP"},
       ("P", "E2"): {"period_start": "2150-02-01T00:00:00+00:00", "period_end": None, "klass": "IMP"}}


def srow(i, hours, value, enc="E1", state="unknown", src="fhir_recorded", status="final", comparator=None, sem="quantitative",
         series="S1", patient="P"):
    return {"series_id": series, "series_seq": i, "series_context": "encounter" if enc else "unbound",
            "temporal_inference_eligible": enc is not None, "patient_id": patient, "encounter_id": enc, "episode_id": "EP",
            "encounter_identifier_system": "x", "observable_key": "lab|1", "observable_label": "Lab", "specimen_type_key": "Blood",
            "unit_normalized_key": "u|mg/dL", "record_id": f"r{i:03d}", "observation_id": f"o{i}", "component_index": None,
            "status": status, "effective_start_utc": h(hours), "value_num": value, "comparator": comparator, "unit": "mg/dL",
            "semantics": sem, "normative_state": state, "normative_reason": None if state != "unknown" else "missing_reference_interval",
            "reference_source_kind": src if state != "unknown" else "none", "reference_rule_id": "RRP-LAB-1" if state != "unknown" else None,
            "reference_low": 1.0, "reference_high": 2.0, "reference_unit": "u|mg/dL", "bucket_set_id": None, "bucket_label": None}


def test_context_window_reference_time_and_episode(raw):
    se = SeriesEvaluator(Rules(raw), ENC)
    rows = [srow(1, -1, 1.5), srow(2, 10, 1.5, state="within"), srow(3, 96, 1.6, state="within"), srow(4, 97, 3.0, state="above")]
    ev, feats = se.evaluate(rows)
    assert ev["n_before_window"] == 1 and ev["n_after_window"] == 1 and ev["n_in_window"] == 2   # inclusive end
    assert ev["reference_time"] == h(96) and ev["episode_id"] == "EP" and ev["encounter_id"] == "E1"
    assert all(i in ("r002", "r003") for f in feats for i in f["supporting_record_ids"])
    assert not any(f["abstraction_value"] == "above" for f in feats)


def test_missing_reference_time_and_unbound(raw):
    se = SeriesEvaluator(Rules(raw), ENC)
    ev, feats = se.evaluate([srow(1, 800, 1.0, enc="E2")])
    assert ev["context_reason"] == "missing_reference_time" and feats == []
    ev, feats = se.evaluate([srow(1, 1, 1.0, enc=None, state="within"), srow(2, 2, 1.0, enc=None, state="within")])
    assert ev["context_status"] == "ineligible" and ev["context_reason"] == "unbound_no_encounter_context" and feats == []
    ev, _ = se.evaluate([srow(1, 1, 1.0, enc="E9")])
    assert ev["context_reason"] == "encounter_not_found"                  # never inferred


def test_unknown_states_do_not_block_numeric_summaries(raw):
    se = SeriesEvaluator(Rules(raw), ENC)
    ev, feats = se.evaluate([srow(1, 1, 1.0), srow(2, 25, 2.0), srow(3, 49, 3.0)])
    assert ev["min_value"] == 1.0 and abs(ev["slope_per_day"] - 1.0) < 1e-9 and ev["trend"] is None
    assert ev["trend_reason"] == "missing_trend_threshold" and feats == []


def test_unauthorized_vertical_source_and_semantics(raw):
    se = SeriesEvaluator(Rules(raw), ENC)
    ev, feats = se.evaluate([srow(1, 1, 3.0, state="above", src="mayo"), srow(2, 2, 3.0, state="above", src="mayo")])
    assert feats == [] and ev["normative_time_points"] == {"unknown": 2}
    ev, feats = se.evaluate([srow(1, 1, 1.0, sem="encoded_categorical_state"), srow(2, 2, 1.0, sem="encoded_categorical_state")])
    assert ev["summary_mode"] == "count" and ev["slope_per_day"] is None and "min_value" not in ev
    ev, _ = se.evaluate([srow(1, 1, 3.0, sem="ordinal_score"), srow(2, 30, 4.0, sem="ordinal_score")])
    assert ev["summary_mode"] == "order" and ev["slope_reason"] == "slope_not_applicable_for_semantics"


def test_status_and_identity(raw):
    se = SeriesEvaluator(Rules(raw), ENC)
    ev, _ = se.evaluate([srow(1, 1, 1.0, status="preliminary"), srow(2, 2, 1.0)])
    assert ev["n_status_excluded"] == 1 and ev["n_in_window"] == 1
    mixed = [srow(1, 1, 1.0), srow(2, 2, 1.0, patient="Q")]
    ev, _ = se.evaluate(mixed)
    assert ev["identity_consistent"] is False


def test_feature_occurrence_identity(raw):
    se = SeriesEvaluator(Rules(raw), ENC)
    rows = [srow(1, 1, 0.5, state="below"), srow(2, 2, 1.5, state="within"), srow(3, 3, 0.5, state="below"),
            srow(4, 4, 1.5, state="within")]
    _, feats = se.evaluate(rows)
    tr = [f for f in feats if f["abstraction_type"] == "observed_normative_transition" and f["abstraction_value"] == "below -> within"]
    assert len(tr) == 2 and len({f["temporal_occurrence_id"] for f in tr}) == 2
    assert len({f["temporal_feature_id"] for f in tr}) == 1
    assert all(f["supporting_stage2_occurrences"][0].endswith("|normative_state") for f in tr)
    _, again = se.evaluate(list(reversed(rows)))
    assert sorted(f["temporal_occurrence_id"] for f in feats) == sorted(f["temporal_occurrence_id"] for f in again)


# -- real data --------------------------------------------------------------------------------------------------------
@pytest.mark.skipif(not os.environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_stage3_outputs():
    import polars as pl
    from semgen2.settings import REPO_ROOT
    run = REPO_ROOT / "runs" / "stage3"
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["software_pass"] and all(rep["checks"].values())
    ev = pl.read_parquet(run / "series_evaluation.parquet")
    ft = pl.read_parquet(run / "temporal_features.parquet")
    s1 = pl.read_parquet(REPO_ROOT / "runs" / "stage1" / "observation_series.parquet",
                         columns=["series_id", "series_context", "temporal_inference_eligible"]).unique()
    assert ev.height == s1.height == 36_506
    unb = ev.filter(pl.col("series_context") == "unbound")
    assert unb.height == 4_292 and (unb["context_reason"] == "unbound_no_encounter_context").all()
    assert ft.join(unb.select("series_id"), on="series_id", how="semi").height == 0
    assert ft["temporal_occurrence_id"].n_unique() == ft.height
    assert ft.filter(pl.col("abstraction_type").is_in(["trend", "sustained_normative_state"])).height == 0
    assert (ft["support_end"] <= ft["reference_time"]).all() and (ft["support_start"] >= ft["window_start"]).all()
    assert int(ev["n_records"].sum()) == 368_827

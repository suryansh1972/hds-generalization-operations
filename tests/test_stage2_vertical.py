"""Stage 2: registry, units, reference priority, normative state, censored values, magnitude buckets."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from semgen2.vertical.engine import Demographics, Evaluator, EVALUATOR_INPUT
from semgen2.vertical.intervals import Span, constraint, magnitude, normative, validate_buckets
from semgen2.vertical.registry import DEFAULT_REGISTRY, REASONS, Registry, RegistryError, load_registry, validate

DI = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-chartevents-d-items"
LAB = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-d-labitems"
MU = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-units"
LABCAT = json.dumps([{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "laboratory"}]}])
T = datetime(2150, 6, 1, 12, tzinfo=timezone.utc)


def mayo_row(mn, an, low, high, unit, sex="any", amin=365, amax=None, conf="high", lo_op=">=", hi_op="<=",
             age_text="> or =1 year", page=1):
    return {"mnemonic": mn, "analyte": an, "sex": sex, "age_text": age_text, "age_min_days": amin, "age_max_days": amax,
            "condition": None, "category": "reference", "low_op": lo_op, "low": low, "high_op": hi_op, "high": high,
            "unit": unit, "confidence": conf, "source_section": "reference_values", "pdf_page": page, "raw": "test"}


@pytest.fixture(scope="module")
def reg() -> Registry:
    r = load_registry()          # no dictionaries/refrange: synthetic values injected below
    r.dictionaries["d_items"] = {"999": {"itemid": "999", "param_type": "Numeric"},
                                 "998": {"itemid": "998", "param_type": "Checkbox"},
                                 "997": {"itemid": "997", "param_type": "Text"}}
    # rows equal to the registry's source-verified rows (values, operators, age text, page)
    r.mayo_rows[("NAS", "Sodium")] = [mayo_row("NAS", "Sodium", 135.0, 145.0, "mmol/L", page=5095)]
    r.mayo_rows[("KS", "Potassium")] = [mayo_row("KS", "Potassium", 3.6, 5.2, "mmol/L", page=4548)]
    r.mayo_rows[("CRTS1", "Creatinine")] = [
        mayo_row("CRTS1", "Creatinine", 0.74, 1.35, "mg/dL", "male", 15 * 365, age_text="> or =15 years", page=1683),
        mayo_row("CRTS1", "Creatinine", 0.59, 1.04, "mg/dL", "female", 16 * 365, age_text="> or =16 years", page=1683),
        mayo_row("CRTS1", "Creatinine", 0.35, 0.86, "mg/dL", "male", 11 * 365, 15 * 365, age_text="11-14 years", page=1683)]
    r.mayo_rows[("CL", "Chloride")] = []
    r.mayo_rows[("HCO3", "Bicarbonate")] = [mayo_row("HCO3", "Bicarbonate", 22, 29, "mmol/L", conf="medium")]
    return r


def ev(reg, sex="male", birth="2100-01-01"):
    return Evaluator(reg, {"P": Demographics(sex, birth)})


def row(code, value, unit=None, system=DI, comparator=None, ranges=None, category=None, ukey="auto", specimen=None):
    if ukey == "auto":
        ukey = f"{MU}|{unit}" if unit else None
    return {"patient_id": "P", "record_id": "r1", "observable_key": f"{system}|{code}", "source_system": system,
            "source_code": code, "category_json": category, "value_num": value, "comparator": comparator, "unit": unit,
            "unit_key": ukey, "reference_ranges_json": json.dumps(ranges) if ranges else None,
            "effective_start_utc": T, "specimen_type_key": specimen}


def rng(low, high, unit="mg/dL"):
    r = {}
    if low is not None:
        r["low"] = {"value": low, "system": MU, "code": unit, "unit": unit}
    if high is not None:
        r["high"] = {"value": high, "system": MU, "code": unit, "unit": unit}
    return r


# -- Eq. 9 normative bounds -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("x,state", [(9.99, "below_range"), (10, "within_range"), (15, "within_range"),
                                     (20, "within_range"), (20.01, "above_range")])
def test_inclusive_bounds(x, state):
    assert normative(Span(x, x), 10, 20) == (state, None)


def test_invalid_missing_and_incomplete_intervals():
    assert normative(Span(5, 5), None, None) == (None, "invalid_reference_interval")
    assert normative(Span(5, 5), 20, 10) == (None, "invalid_reference_interval")
    # incomplete (only high): above is definitive, below the high is not
    assert normative(Span(25, 25), None, 20) == ("above_range", None)
    assert normative(Span(5, 5), None, 20) == (None, "incomplete_reference_interval")
    # explicitly one-sided: values on the bounded side are within
    assert normative(Span(5, 5), None, 20, explicit_one_sided=True) == ("within_range", None)
    assert normative(Span(25, 25), None, 20, explicit_one_sided=True) == ("above_range", None)


# -- comparators ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmp,x,low,high,state,reason", [
    (">", 300, 0, 0, "above_range", None),                         # urine protein >300 with range 0-0
    (">", 50, 0, 5, "above_range", None),                          # WBC >50 with range 0-5
    (">=", 1.035, 1.001, 1.035, None, "ambiguous_censored_value"),  # SG >=1.035 may equal the high bound
    (">", 1.035, 1.001, 1.035, "above_range", None),
    ("<", 3, 3, 10, "below_range", None),
    ("<=", 3, 3, 10, None, "ambiguous_censored_value"),
    ("<", 8, 3, 10, None, "ambiguous_censored_value"),
])
def test_comparator_constraints(cmp, x, low, high, state, reason):
    assert normative(constraint(x, cmp), low, high) == (state, reason)


def test_comparator_below_definitive_and_unsupported():
    assert normative(constraint(3, "<"), 3, 10) == ("below_range", None)
    assert normative(constraint(3, "<="), 3, 10) == (None, "ambiguous_censored_value")
    assert constraint(3, "ad") is None


def test_comparator_crossing_bucket_boundary(reg):
    b = reg.bucket_sets["NEWS2-PULSE"]["buckets"]
    assert magnitude(constraint(30, "<"), b)[0]["label"] == "<=40"
    assert magnitude(constraint(45, "<"), b) == (None, "ambiguous_censored_value")
    assert magnitude(constraint(131, ">="), b)[0]["label"] == ">=131"
    assert magnitude(constraint(130, ">"), b) == (None, "ambiguous_censored_value")  # 130.5 between bands


# -- buckets ----------------------------------------------------------------------------------------------------------
def test_bucket_half_open_and_written_resolution():
    b = [{"label": "a", "min": None, "max": 10}, {"label": "b", "min": 10, "max": 20}, {"label": "c", "min": 20, "max": 30}]
    assert magnitude(Span(10, 10), b)[0]["label"] == "b"        # inclusive lower
    assert magnitude(Span(19.999, 19.999), b)[0]["label"] == "b"
    assert magnitude(Span(20, 20), b)[0]["label"] == "c"        # exclusive upper
    assert magnitude(Span(30, 30), b) == (None, "value_outside_defined_buckets")
    w = [{"label": "36.1-38.0", "min": 36.1, "max": 38.1, "written_upper": 38.0}, {"label": "38.1-39.0", "min": 38.1, "max": 39.1}]
    assert magnitude(Span(38.0, 38.0), w)[0]["label"] == "36.1-38.0"
    assert magnitude(Span(38.05, 38.05), w) == (None, "value_between_source_bands")


def test_bucket_overlap_validation(reg):
    assert validate_buckets([{"min": None, "max": 10}, {"min": 9, "max": 20}])
    assert validate_buckets([{"min": 0, "max": 10}, {"min": 10, "max": None}, {"min": 20, "max": 30}])
    assert not validate_buckets([{"min": None, "max": 10}, {"min": 10, "max": None}])
    raw = copy.deepcopy(reg.raw)
    raw["bucket_sets"]["NEWS2-RESP"]["buckets"][1]["min"] = 8
    assert any("overlaps" in e for e in validate(raw))
    for sid, bs in reg.bucket_sets.items():
        assert not validate_buckets(bs["buckets"]), sid


def test_bucket_independent_of_normative(reg):
    # heart rate: normative unknown (resting state never recorded) while the NEWS2 band is still assigned
    e = ev(reg)
    a = e.evaluate(row("220045", 95, "bpm"))
    b = e.evaluate(row("220045", 105, "bpm"))
    assert a["normative"]["state"] is None and b["normative"]["state"] is None
    assert a["magnitude"]["bucket"] == b["magnitude"]["bucket"] == "91-110"


def test_resting_heart_rate_rule_needs_recorded_context(reg):
    for code, unit, system, ukey in (("220045", "bpm", DI, "auto"),
                                      ("8867-4", "/min", "http://loinc.org", "http://unitsofmeasure.org|/min")):
        r = ev(reg).evaluate(row(code, 120, unit, system=system, ukey=ukey))
        assert r["normative"]["state"] is None and r["normative"]["reason"] == "missing_measurement_context"
        assert r["normative"]["source_kind"] == "none"
        assert any(a.get("rule_id") == "RI-AHA-HR-ADULT-1" and a["reason"] == "missing_measurement_context"
                   for a in r["normative_attempts"])
    assert reg.raw["measurement_context_sources"]["resting_state"]["sources"] == []
    for o in reg.observables.values():
        for ri in o.get("reference_intervals", []):
            assert not ri.get("assumptions")          # no unsupported context assumption anywhere
    raw = copy.deepcopy(reg.raw)                       # declaring a context source is rejected, not silently used
    raw["measurement_context_sources"]["resting_state"]["sources"] = ["x"]
    assert validate(raw)


def test_mayo_requires_verified_row(reg):
    e = ev(reg)
    assert e.evaluate(row("220645", 140, "mEq/L"))["normative"]["state"] == "within_range"
    # adolescent: the applicable row (11-14 years) exists but was not verified -> unknown
    teen = ev(reg, "male", "2137-01-01").evaluate(row("220615", 0.5, "mg/dL"))
    assert teen["normative"]["reason"] == "unverified_reference_rule"
    # a codified row that differs from the verified boundary cannot classify
    r2 = copy.copy(reg)
    r2.mayo_rows = dict(reg.mayo_rows)
    r2.mayo_rows[("NAS", "Sodium")] = [mayo_row("NAS", "Sodium", 136.0, 145.0, "mmol/L", page=5095)]
    assert ev(r2).evaluate(row("220645", 140, "mEq/L"))["normative"]["reason"] == "unverified_reference_rule"
    # a mapping without a verification block cannot classify
    r3 = copy.copy(reg)
    r3.observables = copy.deepcopy(reg.observables)
    for c in r3.observables[f"{DI}|220645"]["mayo"]:
        c.pop("verification")
    assert ev(r3).evaluate(row("220645", 140, "mEq/L"))["normative"]["reason"] == "unverified_reference_rule"
    # incompatible specimen still fails before verification
    assert e.evaluate(row("227464", 4.0, "mEq/L"))["normative"]["reason"] == "incompatible_specimen"


def test_active_mayo_mappings_have_verification(reg):
    active = {(k, c["mnemonic"]) for k, o in reg.observables.items() for c in o.get("mayo", [])
              if (c.get("verification") or {}).get("status") == "source_verified"}
    assert {m for _, m in active} == {"NAS", "KS", "HCO3", "CRTS1", "GLURA"}
    for k, o in reg.observables.items():
        for c in o.get("mayo", []):
            v = c.get("verification")
            if v:
                assert o.get("specimen") == c["specimen"]
                assert v["rows"] and all(r["pdf_page"] and r["unit"] for r in v["rows"])


# -- units ------------------------------------------------------------------------------------------------------------
def test_unit_compatible_conversion_and_bounds(reg):
    e = ev(reg)
    r = e.evaluate(row("220645", 140, "mEq/L"))
    assert r["unit_status"] == "compatible" and r["normative"]["state"] == "within_range"
    assert r["normative"]["conversion_id"] == "CONV-MEQ-MMOL-MONOVALENT"
    f = e.evaluate(row("223761", 100.4, "°F"))      # 38.0 Cel exactly -> 36.1-38.0
    assert f["magnitude"]["conversion_id"] == "CONV-DEGF-CEL" and f["magnitude"]["bucket"] == "36.1-38.0"
    f2 = e.evaluate(row("223761", 95.0, "°F"))      # 35.0 Cel -> <=35.0
    assert f2["magnitude"]["bucket"] == "<=35.0"
    hb = reg.conversion("g/dL", "g/L", ["mass_concentration"])
    assert hb["factor"] == 10
    assert reg.conversion("meq/L", "mmol/L", ["mass_concentration"]) is None   # scope enforced


def test_unit_incompatible_missing_required_and_dimensionless(reg):
    e = ev(reg)
    assert e.evaluate(row("220645", 140, "mg/dL"))["normative"]["reason"] == "incompatible_unit"
    assert e.evaluate(row("220645", 140, None))["normative"]["reason"] == "missing_required_unit"
    assert e.evaluate(row("225664", 120, "mg/dL"))["normative"]["reason"] == "incompatible_unit"
    inr = e.evaluate(row("51237", 1.0, None, system=LAB, category=LABCAT,
                         ranges=[{"low": {"value": 0.9, "system": MU}, "high": {"value": 1.1, "system": MU}}]))
    assert inr["unit_status"] == "acceptable_missing" and inr["normative"]["state"] == "within_range"
    # generic lab without unit -> missing required unit, even with a range
    assert e.evaluate(row("50000", 1.0, None, system=LAB, category=LABCAT, ranges=[rng(0, 2)])
                      )["normative"]["reason"] == "missing_required_unit"
    assert e.evaluate(row("8310-5", 98.6, "[degF]", system="http://loinc.org",
                          ukey="http://unitsofmeasure.org|[degF]"))["normative"]["reason"] == "unit_unverifiable"


def test_semantics_ordinal_encoded_unknown(reg):
    e = ev(reg)
    g = e.evaluate(row("223901", 6, None))
    assert g["semantics"] == "ordinal_score" and g["normative"]["reason"] == "not_applicable_for_semantics"
    assert e.evaluate(row("223901", 7, None))["normative"]["reason"] == "invalid_measurement"
    assert e.evaluate(row("998", 1, None))["semantics"] == "encoded_categorical_state"
    assert e.evaluate(row("997", 3, None))["normative"]["reason"] == "unknown_measurement_semantics"
    assert e.evaluate(row("12345", 3, None, system="urn:other"))["normative"]["reason"] == "unsupported_observable"
    assert e.evaluate(row("999", 3, "x"))["semantics"] == "quantitative"


# -- reference priority ----------------------------------------------------------------------------------------------
def test_recorded_lab_range_has_priority(reg):
    e = ev(reg)
    r = e.evaluate(row("50912", 2.0, "mg/dL", system=LAB, category=LABCAT, ranges=[rng(0.5, 1.5)]))
    assert r["normative"]["state"] == "above_range" and r["normative"]["source_kind"] == "fhir_recorded"


def test_recorded_range_unit_mismatch_and_multiple(reg):
    e = ev(reg)
    r = e.evaluate(row("50912", 2.0, "mg/dL", system=LAB, category=LABCAT, ranges=[rng(40, 130, "umol/L")]))
    assert r["normative"]["reason"] == "incompatible_unit"
    two = e.evaluate(row("50912", 1.0, "mg/dL", system=LAB, category=LABCAT, ranges=[rng(0.5, 1.5), rng(0.6, 1.2)]))
    assert two["normative"]["reason"] == "ambiguous_reference_interval"
    same = e.evaluate(row("50912", 1.0, "mg/dL", system=LAB, category=LABCAT, ranges=[rng(0.5, 1.5), rng(0.5, 1.5)]))
    assert same["normative"]["state"] == "within_range"
    cond = e.evaluate(row("50912", 1.0, "mg/dL", system=LAB, category=LABCAT,
                          ranges=[{**rng(0.5, 1.5), "appliesTo": [{"text": "pregnant"}]}]))
    assert cond["normative"]["state"] is None


def test_ditems_recorded_range_rejected_then_external(reg):
    e = ev(reg)
    r = e.evaluate(row("220645", 150, "mEq/L", ranges=[rng(120, 160, "mEq/L")]))
    assert r["normative"]["source_kind"] == "mayo" and r["normative"]["state"] == "above_range"
    assert r["normative_attempts"][0]["reason"] == "recorded_range_not_population_interval"
    assert r["normative"]["provenance"]["pdf_page"] == 5095


def test_external_only_when_curated(reg):
    # an uncurated d_items numeric item with a recorded range: rejected, no external fallback
    r = ev(reg).evaluate(row("999", 5, "x", ranges=[rng(1, 10, "x")]))
    assert r["normative"]["state"] is None and r["normative"]["reason"] == "recorded_range_not_population_interval"


def test_specimen_mismatch_and_unestablished(reg):
    e = ev(reg)
    assert e.evaluate(row("227464", 4.0, "mEq/L"))["normative"]["reason"] == "incompatible_specimen"
    assert e.evaluate(row("220635", 2.0, "mg/dL"))["normative"]["reason"] == "unestablished_specimen"


def test_age_sex_population(reg):
    m = ev(reg, "male").evaluate(row("220615", 1.2, "mg/dL"))
    f = ev(reg, "female").evaluate(row("220615", 1.2, "mg/dL"))
    assert m["normative"]["state"] == "within_range" and f["normative"]["state"] == "above_range"
    assert ev(reg, None).evaluate(row("220615", 1.2, "mg/dL"))["normative"]["reason"] == "insufficient_population_context"
    assert ev(reg, "male", None).evaluate(row("220615", 1.2, "mg/dL"))["normative"]["reason"] == "insufficient_population_context"
    child = ev(reg, "male", "2147-01-01").evaluate(row("220615", 1.2, "mg/dL"))
    assert child["normative"]["reason"] == "not_applicable_population"
    # NEWS2 requires not-pregnant: unknown for females
    assert ev(reg, "female").evaluate(row("220045", 80, "bpm"))["magnitude"]["reason"] == "insufficient_population_context"
    # WHO Hb always lacks smoking/elevation
    hb = ev(reg, "male").evaluate(row("51222", 12, "g/dL", system=LAB, category=LABCAT))
    assert hb["magnitude"]["reason"] == "insufficient_population_context"


def test_method_and_mayo_gaps(reg):
    e = ev(reg)
    spo2 = e.evaluate(row("2708-6", 97, "%", system="http://loinc.org", ukey="http://unitsofmeasure.org|%"))
    assert spo2["magnitude"]["reason"] == "incompatible_method"
    assert e.evaluate(row("220602", 100, "mEq/L"))["normative"]["reason"] == "missing_reference_interval"
    assert e.evaluate(row("227443", 25, "mEq/L"))["normative"]["reason"] == "missing_reference_interval"  # medium conf


def test_mayo_ambiguity(reg):
    r2 = copy.copy(reg)
    r2.mayo_rows = dict(reg.mayo_rows)
    r2.mayo_rows[("KS", "Potassium")] = [mayo_row("KS", "Potassium", 3.6, 5.2, "mmol/L"),
                                         mayo_row("KS", "Potassium", 3.5, 5.0, "mmol/L")]
    assert ev(r2).evaluate(row("227442", 4, "mEq/L"))["normative"]["reason"] == "ambiguous_reference_interval"


def test_hds_columns_not_evaluator_inputs():
    assert not {"canonical_code", "canonical_system", "mapping_status", "canonical_codings_json"} & set(EVALUATOR_INPUT)


def test_reason_codes_documented(reg):
    seen = set()
    for sex in ("male", "female", None):
        e = ev(reg, sex)
        for r in [row("220045", 80, "bpm"), row("220645", 140, None), row("223901", 9, None), row("997", 1, None),
                  row("12", 1, None, system="urn:x"), row("227464", 4, "mEq/L"), row("220635", 2, "mg/dL"),
                  row("220602", 100, "mEq/L"), row("51222", 12, "g/dL", system=LAB, category=LABCAT),
                  row("220645", 140, "mg/dL"), row("220045", 45, "bpm", comparator="<")]:
            res = e.evaluate(r)
            seen |= {res["normative"].get("reason"), res["magnitude"].get("reason")}
    assert seen - {None} <= set(REASONS)


def test_registry_loads_and_rejects_bad(reg, tmp_path):
    assert reg.version == "1.2.0"
    raw = json.loads(Path(DEFAULT_REGISTRY).read_text())
    raw["observables"].append(dict(raw["observables"][0]))
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(raw))
    with pytest.raises(RegistryError):
        load_registry(p)


def test_deterministic(reg):
    e1, e2 = ev(reg), ev(reg)
    rows = [row("220045", v, "bpm") for v in (40, 41, 90.5, 130, 131)] + [row("220645", 140, "mEq/L")]
    assert [e1.evaluate(r) for r in rows] == [e2.evaluate(r) for r in reversed(rows)][::-1]


@pytest.mark.skipif(not __import__("os").environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_stage2_outputs():
    import polars as pl
    from semgen2.settings import REPO_ROOT
    run = REPO_ROOT / "runs" / "stage2"
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["software_pass"] and all(rep["checks"].values())
    df = pl.read_parquet(run / "measurement_buckets.parquet")
    s1 = pl.read_parquet(REPO_ROOT / "runs" / "stage1" / "observation_series.parquet",
                         columns=["record_id", "series_context", "temporal_inference_eligible"])
    assert df.height == 368_827 and df["record_id"].n_unique() == df.height
    unb = df.filter(pl.col("series_context") == "unbound")
    assert unb.height == 23_350 and unb["encounter_id"].null_count() == unb.height        # no encounter inferred
    assert not unb["temporal_inference_eligible"].any()
    j = df.join(s1, on="record_id", suffix="_s1")
    assert (j["temporal_inference_eligible"] == j["temporal_inference_eligible_s1"]).all()
    f = pl.read_parquet(run / "vertical_features.parquet")
    assert f.join(df, on="record_id", how="anti").height == 0
    assert f["rule_id"].null_count() == 0 and f["source_id"].null_count() == 0
    comp = df.filter(pl.col("component_index").is_not_null())
    assert comp["record_id"].str.contains("#component/").all()                              # component provenance


@pytest.mark.skipif(not __import__("os").environ.get("SEMGEN2_REAL_DATA"), reason="set SEMGEN2_REAL_DATA=1")
def test_real_feature_occurrences_and_corrections():
    import polars as pl
    from semgen2.settings import REPO_ROOT
    run = REPO_ROOT / "runs" / "stage2"
    df = pl.read_parquet(run / "measurement_buckets.parquet")
    f = pl.read_parquet(run / "vertical_features.parquet")
    # repeated feature concepts stay attached to distinct measurements
    assert f.select("record_id", "feature_kind").is_unique().all()
    g = f.group_by("feature_id").agg(n=pl.len(), recs=pl.col("record_id").n_unique())
    assert g.filter(pl.col("n") > 1).height > 0 and (g["n"] == g["recs"]).all()
    assert f.height == (df["normative_state"] != "unknown").sum() + df["bucket_label"].is_not_null().sum()
    # resting heart-rate rule never classifies; NEWS2 pulse bands remain
    hr = df.filter(pl.col("observable_key").str.ends_with("|220045") | pl.col("observable_key").str.ends_with("|8867-4"))
    assert (hr["normative_state"] == "unknown").all() and hr["bucket_label"].is_not_null().sum() > 0
    assert df.filter(pl.col("reference_rule_id") == "RI-AHA-HR-ADULT-1").height == 0
    # Mayo results only from verified mappings, each with a page reference
    mv = pl.read_csv(run / "mayo_verification.csv")
    active = set(mv.filter(pl.col("mapping_status") == "active")["observable_key"])
    mayo = df.filter(pl.col("reference_source_kind") == "mayo")
    assert set(mayo["observable_key"]) <= active and mayo["reference_provenance_json"].null_count() == 0
    # unknowns always carry a reason; originals and timestamps preserved (checked in the report)
    assert df.filter((pl.col("normative_state") == "unknown") & pl.col("normative_reason").is_null()).height == 0
    rep = json.loads((run / "validation_report.json").read_text())
    assert rep["preservation"]["original_column_differences"] == {k: 0 for k in rep["preservation"]["original_column_differences"]}

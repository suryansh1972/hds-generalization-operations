"""Stage 2 run: Stage 1 numeric measurements -> normative state + magnitude bucket per measurement, and validation.

Reads Stage 1 outputs read-only; demographics (Patient.gender, Patient.birthDate) are read from the coded bundles.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.fhir.source import BundleSource
from semgen2.vertical import STAGE2_VERSION
from semgen2.vertical.engine import EVALUATOR_INPUT, Demographics, Evaluator
from semgen2.vertical.intervals import Span, contains
from semgen2.vertical.registry import REASONS, Registry

STATE_LABEL = {"below_range": "below", "within_range": "within", "above_range": "above", None: "unknown"}
HDS_COLUMNS = ("canonical_codings_json", "canonical_system", "canonical_code", "canonical_rule",
               "canonical_equivalence", "mapping_status")
ORIGINAL_COLUMNS = ("value_num", "comparator", "unit", "unit_system", "unit_code", "unit_key",
                    "reference_ranges_json", "effective_raw", "observable_key", "source_system", "source_code")

BUCKET_SCHEMA = {
    "record_id": pl.Utf8, "patient_id": pl.Utf8, "observation_id": pl.Utf8, "component_index": pl.Int32,
    "series_id": pl.Utf8, "series_context": pl.Utf8, "encounter_id": pl.Utf8, "episode_id": pl.Utf8,
    "temporal_inference_eligible": pl.Boolean, "measurement_bucketing_eligible": pl.Boolean,
    "observable_key": pl.Utf8, "observable_label": pl.Utf8, "source_system": pl.Utf8, "source_code": pl.Utf8,
    "profile": pl.Utf8, "specimen_type_key": pl.Utf8,
    "effective_raw": pl.Utf8, "effective_start_utc": pl.Datetime("us", "UTC"),
    "value_num": pl.Float64, "comparator": pl.Utf8, "unit": pl.Utf8, "unit_system": pl.Utf8, "unit_code": pl.Utf8,
    "unit_key": pl.Utf8, "reference_ranges_json": pl.Utf8,
    "semantics": pl.Utf8, "semantics_rule": pl.Utf8, "unit_status": pl.Utf8, "unit_ucum": pl.Utf8,
    "age_years_at_measurement": pl.Float64, "sex": pl.Utf8,
    "normative_state": pl.Utf8, "normative_reason": pl.Utf8, "reference_source_kind": pl.Utf8,
    "reference_source_id": pl.Utf8, "reference_rule_id": pl.Utf8, "reference_low": pl.Float64,
    "reference_high": pl.Float64, "reference_unit": pl.Utf8, "reference_sidedness": pl.Utf8,
    "reference_conversion_id": pl.Utf8, "value_in_reference_unit": pl.Float64, "reference_provenance_json": pl.Utf8,
    "reference_assumptions_json": pl.Utf8, "normative_attempts_json": pl.Utf8,
    "bucket_set_id": pl.Utf8, "bucket_label": pl.Utf8, "bucket_min": pl.Float64, "bucket_max": pl.Float64,
    "bucket_unit": pl.Utf8, "bucket_source_id": pl.Utf8, "bucket_threshold_kind": pl.Utf8,
    "bucket_conversion_id": pl.Utf8, "value_in_bucket_unit": pl.Float64, "magnitude_reason": pl.Utf8,
    "registry_id": pl.Utf8, "registry_version": pl.Utf8, "registry_sha256": pl.Utf8, "stage2_version": pl.Utf8,
    "source_member": pl.Utf8, "source_sha256": pl.Utf8,
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_demographics(coded: BundleSource, pids: list[str]) -> dict[str, Demographics]:
    out = {}
    for pid in pids:
        bundle, _ = coded.load(pid)
        pats = [e["resource"] for e in bundle.get("entry", []) if e["resource"].get("resourceType") == "Patient"]
        p = pats[0] if len(pats) == 1 else {}
        out[pid] = Demographics(sex=p.get("gender"), birth_date=p.get("birthDate"))
    return out


def _flat(row: dict, res: dict, reg: Registry) -> dict:
    n, m = res["normative"], res["magnitude"]
    out = {k: row.get(k) for k in BUCKET_SCHEMA if k in row}
    out.update(
        semantics=res["semantics"], semantics_rule=res["semantics_rule"], unit_status=res["unit_status"],
        unit_ucum=res["unit_ucum"], age_years_at_measurement=res["age_years"], sex=res["sex"],
        normative_state=STATE_LABEL[n.get("state")], normative_reason=n.get("reason"),
        reference_source_kind=n.get("source_kind"), reference_source_id=n.get("source_id"),
        reference_rule_id=n.get("rule_id"), reference_low=n.get("low"), reference_high=n.get("high"),
        reference_unit=n.get("unit"), reference_sidedness=n.get("sidedness"),
        reference_conversion_id=n.get("conversion_id"), value_in_reference_unit=n.get("value_in_interval_unit"),
        reference_provenance_json=json.dumps(n["provenance"], sort_keys=True) if n.get("provenance") else None,
        reference_assumptions_json=json.dumps(n["assumptions"]) if n.get("assumptions") else None,
        normative_attempts_json=json.dumps(res["normative_attempts"], sort_keys=True) if res["normative_attempts"] else None,
        bucket_set_id=m.get("set_id"), bucket_label=m.get("bucket"),
        bucket_min=m.get("min") if m.get("bucket") else None, bucket_max=m.get("max") if m.get("bucket") else None,
        bucket_unit=m.get("unit"), bucket_source_id=m.get("source_id"), bucket_threshold_kind=m.get("threshold_kind"),
        bucket_conversion_id=m.get("conversion_id"), value_in_bucket_unit=m.get("value_in_bucket_unit"),
        magnitude_reason=m.get("reason"),
        registry_id=reg.raw["registry_id"], registry_version=reg.version, registry_sha256=reg.sha256,
        stage2_version=STAGE2_VERSION,
    )
    if out["normative_state"] != "unknown":
        out["normative_reason"] = None
    for k in ("reference_low", "reference_high", "bucket_min", "bucket_max"):
        out[k] = None if out[k] is None else float(out[k])
    return out


def evaluate_frame(meas: pl.DataFrame, ev: Evaluator, reg: Registry) -> pl.DataFrame:
    rows = []
    for row in meas.iter_rows(named=True):
        res = ev.evaluate({k: row[k] for k in EVALUATOR_INPUT})
        rows.append(_flat(row, res, reg))
    return pl.DataFrame(rows, schema=BUCKET_SCHEMA, orient="row").sort("record_id")


def _content_hash(df: pl.DataFrame) -> str:
    h = hashlib.sha256()
    for r in df.sort("record_id").iter_rows():
        h.update(repr(r).encode())
    return h.hexdigest()


RESULT_COLUMNS = [c for c in BUCKET_SCHEMA if c not in ORIGINAL_COLUMNS and c not in (
    "record_id", "patient_id", "observation_id", "component_index", "series_id", "series_context", "encounter_id",
    "episode_id", "temporal_inference_eligible", "measurement_bucketing_eligible", "observable_label", "profile",
    "specimen_type_key", "effective_start_utc", "unit_system", "unit_code", "source_member", "source_sha256")]


def hds_independence(meas: pl.DataFrame, ev: Evaluator, reg: Registry, base: pl.DataFrame) -> dict:
    """Re-evaluate HDS-coded measurements with every HDS mapping column replaced (nulled, and permuted between rows)
    and passed in whole rows; results must be identical."""
    coded = meas.filter(pl.col("canonical_code").is_not_null())
    rng = random.Random(20261226)
    perm = list(range(coded.height))
    rng.shuffle(perm)
    variants = {
        "nulled": coded.with_columns([pl.lit(None, dtype=coded.schema[c]).alias(c) for c in HDS_COLUMNS]),
        "permuted": coded.with_columns([coded[c].gather(perm).alias(c) for c in HDS_COLUMNS]),
    }
    ref = base.filter(pl.col("record_id").is_in(coded["record_id"].implode())).select(["record_id", *RESULT_COLUMNS])
    out = {"records_with_hds_code": coded.height,
           "evaluator_inputs_include_hds_columns": bool(set(EVALUATOR_INPUT) & set(HDS_COLUMNS))}
    for name, v in variants.items():
        rows = []
        for row in v.iter_rows(named=True):
            rows.append(_flat(row, ev.evaluate({k: row[k] for k in EVALUATOR_INPUT}), reg))
        got = pl.DataFrame(rows, schema=BUCKET_SCHEMA, orient="row").sort("record_id").select(["record_id", *RESULT_COLUMNS])
        out[f"{name}_differences"] = int((got.hash_rows(seed=1) != ref.hash_rows(seed=1)).sum()) if got.height == ref.height else -1
        out[f"{name}_identical"] = got.equals(ref)
    return out


def recheck(df: pl.DataFrame) -> dict:
    """Independent invariants over the output (no engine code): buckets half-open, exact states consistent with the
    stated interval, censored values only definitive when the whole constraint lies in one region."""
    v = Counter()
    for r in df.filter(pl.col("bucket_label").is_not_null()).iter_rows(named=True):
        x = r["value_in_bucket_unit"]
        if r["comparator"] is None:
            if x is None or (r["bucket_min"] is not None and x < r["bucket_min"] - 1e-9) or \
               (r["bucket_max"] is not None and x >= r["bucket_max"]):
                v["bucket_value_outside_half_open_bucket"] += 1
    for r in df.filter(pl.col("normative_state") != "unknown").iter_rows(named=True):
        x = r["value_in_reference_unit"] if r["value_in_reference_unit"] is not None else r["value_num"]
        lo, hi, st = r["reference_low"], r["reference_high"], r["normative_state"]
        if r["comparator"] is None:
            exp = "below" if lo is not None and x < lo - 1e-9 else "above" if hi is not None and x > hi + 1e-9 else "within"
            if exp != st:
                v["state_inconsistent_with_interval"] += 1
        else:
            c = {"<": Span(None, x, False, False), "<=": Span(None, x, False, True), ">": Span(x, None, False, False),
                 ">=": Span(x, None, True, False)}[r["comparator"]]
            region = {"below": Span(None, lo, False, False), "above": Span(hi, None, False, False),
                      "within": Span(lo, hi)}[st]
            if not contains(region, c):
                v["censored_state_not_entailed"] += 1
    unknown_no_reason = df.filter((pl.col("normative_state") == "unknown") & pl.col("normative_reason").is_null()).height
    bucket_no_reason = df.filter(pl.col("bucket_label").is_null() & pl.col("magnitude_reason").is_null()).height
    undocumented = sorted((set(df["normative_reason"].drop_nulls()) | set(df["magnitude_reason"].drop_nulls())) - set(REASONS))
    return {"violations": dict(v), "unknown_without_reason": unknown_no_reason,
            "no_bucket_without_reason": bucket_no_reason, "undocumented_reason_codes": undocumented}


def build_features(df: pl.DataFrame) -> pl.DataFrame:
    """Sparse vertical features: one row per definitive normative state or magnitude bucket.

    Identity: ``feature_id`` (observable::kind::value) names a reusable abstraction *concept* and repeats across
    measurements and patients. A feature *occurrence* is identified by ``(record_id, feature_kind)``, which is unique.
    Consumers must never deduplicate occurrences on ``feature_id`` alone."""
    keep = ["patient_id", "record_id", "series_id", "series_context", "encounter_id", "observable_key",
            "effective_start_utc", "value_num", "comparator", "unit"]
    norm = df.filter(pl.col("normative_state") != "unknown").select(
        *keep, feature_kind=pl.lit("normative_state"), feature_value=pl.col("normative_state"),
        rule_id=pl.col("reference_rule_id"), source_id=pl.col("reference_source_id"),
        source_kind=pl.col("reference_source_kind"))
    mag = df.filter(pl.col("bucket_label").is_not_null()).select(
        *keep, feature_kind=pl.lit("magnitude_bucket"), feature_value=pl.col("bucket_label"),
        rule_id=pl.col("bucket_set_id"), source_id=pl.col("bucket_source_id"),
        source_kind=pl.col("bucket_threshold_kind"))
    f = pl.concat([norm, mag]).with_columns(
        feature_id=pl.concat_str([pl.col("observable_key"), pl.col("feature_kind"), pl.col("feature_value")], separator="::"))
    return f.sort(["record_id", "feature_kind"])


def coverage_table(df: pl.DataFrame) -> pl.DataFrame:
    g = df.group_by("observable_key").agg(
        observable_label=pl.col("observable_label").first(), semantics=pl.col("semantics").first(),
        measurements=pl.len(), unbound=(pl.col("series_context") == "unbound").sum(),
        normative_definitive=(pl.col("normative_state") != "unknown").sum(),
        below=(pl.col("normative_state") == "below").sum(), within=(pl.col("normative_state") == "within").sum(),
        above=(pl.col("normative_state") == "above").sum(),
        reference_sources=pl.col("reference_source_kind").filter(pl.col("normative_state") != "unknown").unique().sort().str.join(";"),
        top_normative_reason=pl.col("normative_reason").drop_nulls().mode().sort().first(),
        magnitude_definitive=pl.col("bucket_label").is_not_null().sum(),
        bucket_sets=pl.col("bucket_set_id").drop_nulls().unique().sort().str.join(";"),
        top_magnitude_reason=pl.col("magnitude_reason").drop_nulls().mode().sort().first(),
    )
    return g.with_columns(normative_coverage=(pl.col("normative_definitive") / pl.col("measurements")).round(4),
                          magnitude_coverage=(pl.col("magnitude_definitive") / pl.col("measurements")).round(4)
                          ).sort(["measurements", "observable_key"], descending=[True, False])


def patient_table(df: pl.DataFrame) -> pl.DataFrame:
    return df.group_by("patient_id").agg(
        sex=pl.col("sex").first(), age_years_first=pl.col("age_years_at_measurement").min(),
        measurements=pl.len(), bound=(pl.col("series_context") != "unbound").sum(),
        unbound=(pl.col("series_context") == "unbound").sum(),
        normative_definitive=(pl.col("normative_state") != "unknown").sum(),
        below=(pl.col("normative_state") == "below").sum(), within=(pl.col("normative_state") == "within").sum(),
        above=(pl.col("normative_state") == "above").sum(), magnitude_definitive=pl.col("bucket_label").is_not_null().sum(),
        observables=pl.col("observable_key").n_unique(),
    ).sort("patient_id")


def _dist(s: pl.Series) -> dict:
    return {str(k): int(v) for k, v in sorted(Counter(s.to_list()).items(), key=lambda kv: (-kv[1], str(kv[0])))}


MAYO_VERIFICATION_COLUMNS = ["observable_key", "observable_name", "mnemonic", "analyte", "verification_status",
                             "verified_date", "verified_rows", "handbook_pdf_pages", "specimen_compatibility",
                             "method_compatibility", "population_applicability", "boundary_verification",
                             "mapping_status", "limitations", "measurements_classified"]


def mayo_verification(reg: Registry, df: pl.DataFrame) -> pl.DataFrame:
    """One row per Mayo candidate mapping in the registry: verification record and its effect in this run."""
    used = Counter(df.filter(pl.col("reference_source_kind") == "mayo")["observable_key"].to_list())
    rows = []
    for key, o in reg.observables.items():
        for c in o.get("mayo", []):
            v = c.get("verification") or {}
            vr = v.get("rows", [])
            active = v.get("status") == "source_verified"
            blocked = None if active else ("incompatible_specimen" if o.get("specimen") and o["specimen"] != c["specimen"]
                                           else "unestablished_specimen" if o.get("specimen") is None
                                           else "no numeric reference row in the codified data"
                                           if not reg.mayo_rows.get((c["mnemonic"], c["analyte"])) else "not verified")
            rows.append({
                "observable_key": key, "observable_name": o["name"], "mnemonic": c["mnemonic"], "analyte": c["analyte"],
                "verification_status": v.get("status", "not_verified"), "verified_date": v.get("verified_date"),
                "verified_rows": "; ".join(f"{r['sex']} {r['age_text']}: {r['low']}-{r['high']} {r['unit']}" for r in vr) or None,
                "handbook_pdf_pages": ";".join(sorted({str(r["pdf_page"]) for r in vr})) or None,
                "specimen_compatibility": v.get("specimen") or f"not active ({blocked})",
                "method_compatibility": v.get("method_compatibility"),
                "population_applicability": "age and sex at measurement matched to the verified rows; other rows yield unverified_reference_rule" if active else None,
                "boundary_verification": "matches handbook page (values and inclusive operators)" if active else None,
                "mapping_status": "active" if active else f"inactive: {blocked}",
                "limitations": v.get("limitations"), "measurements_classified": used.get(key, 0) if active else 0,
            })
    return pl.DataFrame(rows, schema={k: (pl.Int64 if k == "measurements_classified" else pl.Utf8)
                                      for k in MAYO_VERIFICATION_COLUMNS}).sort(["observable_key", "mnemonic"])


def compare_runs(prev_dir: Path, df: pl.DataFrame, feats: pl.DataFrame) -> dict:
    """Record-level comparison with a previous Stage 2 run; every change is grouped by (old -> new) state and reason."""
    prev = pl.read_parquet(prev_dir / "measurement_buckets.parquet")
    cols = ["record_id", "normative_state", "normative_reason", "reference_rule_id", "bucket_label", "magnitude_reason"]
    j = prev.select(cols).join(df.select(cols), on="record_id", how="full", suffix="_new", coalesce=True)
    norm_changed = j.filter(~pl.col("normative_state").eq_missing(pl.col("normative_state_new"))
                            | ~pl.col("reference_rule_id").eq_missing(pl.col("reference_rule_id_new")))
    reason_changed = j.filter(~pl.col("normative_reason").eq_missing(pl.col("normative_reason_new")))
    mag_changed = j.filter(~pl.col("bucket_label").eq_missing(pl.col("bucket_label_new"))
                           | ~pl.col("magnitude_reason").eq_missing(pl.col("magnitude_reason_new")))
    pf = pl.read_parquet(prev_dir / "vertical_features.parquet")
    key = ["record_id", "feature_kind", "feature_value"]
    return {
        "previous_dir": str(prev_dir),
        "records_previous": prev.height, "records_current": df.height,
        "records_missing_now": j.filter(pl.col("normative_state_new").is_null()).height,
        "normative_state_previous": _dist(prev["normative_state"]), "normative_state_current": _dist(df["normative_state"]),
        "reference_source_previous": _dist(prev.filter(pl.col("normative_state") != "unknown")["reference_source_kind"]),
        "reference_source_current": _dist(df.filter(pl.col("normative_state") != "unknown")["reference_source_kind"]),
        "magnitude_definitive_previous": int(prev["bucket_label"].is_not_null().sum()),
        "magnitude_definitive_current": int(df["bucket_label"].is_not_null().sum()),
        "normative_reason_previous": _dist(prev["normative_reason"].drop_nulls()),
        "normative_reason_current": _dist(df["normative_reason"].drop_nulls()),
        "normative_changes": norm_changed.height,
        "normative_change_groups": [
            {"from_rule": r["reference_rule_id"], "from_state": r["normative_state"], "to_state": r["normative_state_new"],
             "to_reason": r["normative_reason_new"], "n": r["len"]}
            for r in norm_changed.group_by("reference_rule_id", "normative_state", "normative_state_new",
                                           "normative_reason_new").len().sort("len", descending=True).iter_rows(named=True)],
        "normative_reason_changes": reason_changed.height,
        "magnitude_changes": mag_changed.height,
        "features_previous": pf.height, "features_current": feats.height,
        "features_removed": pf.select(key).join(feats.select(key), on=key, how="anti").height,
        "features_added": feats.select(key).join(pf.select(key), on=key, how="anti").height,
        "features_removed_by_rule": _dist(pf.join(feats.select(key), on=key, how="anti")["rule_id"]),
    }


def run_stage2(stage1_dir: Path, out_dir: Path, reg: Registry, coded: BundleSource, log=print,
               previous_dir: Path | None = None) -> dict:
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    stage1_files = sorted(p for p in stage1_dir.iterdir() if p.is_file())
    hashes_before = {p.name: _sha(p) for p in stage1_files}

    obs = pl.read_parquet(stage1_dir / "observations.parquet")
    series = pl.read_parquet(stage1_dir / "observation_series.parquet", columns=[
        "record_id", "series_id", "series_context", "temporal_inference_eligible", "measurement_bucketing_eligible"])
    numeric = obs.filter(pl.col("value_type").is_in(["quantity", "integer"]))
    meas = numeric.join(series, on="record_id", how="left")
    pids = sorted(meas["patient_id"].unique().to_list())
    log(f"stage 2: {meas.height:,} numeric measurements, {len(pids)} patients")
    demo = load_demographics(coded, pids)
    ev = Evaluator(reg, demo)
    t1 = time.time()
    df = evaluate_frame(meas, ev, reg)
    log(f"evaluated in {time.time() - t1:.1f}s")
    df2 = evaluate_frame(meas.sample(fraction=1.0, shuffle=True, seed=7), Evaluator(reg, demo), reg)
    determinism = {"content_hash_run1": _content_hash(df), "content_hash_run2_shuffled_input": _content_hash(df2)}
    determinism["identical"] = determinism["content_hash_run1"] == determinism["content_hash_run2_shuffled_input"]
    hds = hds_independence(meas, ev, reg, df)

    feats = build_features(df)
    cov = coverage_table(df)
    pts = patient_table(df)
    df.write_parquet(out_dir / "measurement_buckets.parquet")
    feats.write_parquet(out_dir / "vertical_features.parquet")
    cov.write_csv(out_dir / "bucketing_coverage.csv")
    pts.write_csv(out_dir / "patient_summary.csv")
    reg_out = {**reg.raw, "_resolved": {
        "registry_file": str(reg.path.name), "registry_sha256": reg.sha256,
        "mayo_rows_applied": {f"{k[0]}|{k[1]}": [{c: r[c] for c in ("sex", "age_text", "age_min_days", "age_max_days",
                                                               "low_op", "low", "high_op", "high", "unit", "confidence",
                                                               "pdf_page")} for r in v]
                              for k, v in sorted(reg.mayo_rows.items())},
        "mayo_tests": reg.mayo_tests, "reason_codes": REASONS,
        "note": "Mayo rows are listed as resolved values with page references only; the raw handbook text is not copied."}}
    (out_dir / "observable_registry.json").write_text(json.dumps(reg_out, indent=2, sort_keys=False))

    # -- checks ---------------------------------------------------------------------------------------------------
    stage1_ids = numeric["record_id"]
    originals = numeric.select(["record_id", *ORIGINAL_COLUMNS]).sort("record_id")
    preserved = df.select(["record_id", *ORIGINAL_COLUMNS]).sort("record_id")
    orig_diff = {c: int((~originals[c].eq_missing(preserved[c])).sum())
                 for c in ORIGINAL_COLUMNS}
    bound_flags = df.join(series, on="record_id", suffix="_s1").select(
        diff=((pl.col("temporal_inference_eligible") != pl.col("temporal_inference_eligible_s1"))
              | (pl.col("series_context") != pl.col("series_context_s1"))).sum()).item()
    hashes_after = {p.name: _sha(p) for p in stage1_files}
    feat_trace = feats.join(df.select("record_id"), on="record_id", how="anti").height
    occ_unique = feats.select("record_id", "feature_kind").is_unique().all()
    occ_count = feats.height == int((df["normative_state"] != "unknown").sum()) + int(df["bucket_label"].is_not_null().sum())
    repeated = feats.group_by("feature_id").agg(n=pl.len(), records=pl.col("record_id").n_unique()).filter(pl.col("n") > 1)
    feature_identity = {
        "feature_rows": feats.height, "distinct_feature_ids": feats["feature_id"].n_unique(),
        "occurrence_key": "(record_id, feature_kind)", "occurrence_key_unique": bool(occ_unique),
        "rows_equal_definitive_results": bool(occ_count),
        "repeated_feature_ids": repeated.height,
        "repeated_feature_ids_with_fewer_records_than_rows": repeated.filter(pl.col("records") < pl.col("n")).height,
        "note": "feature_id is a reusable concept identity; (record_id, feature_kind) is the occurrence identity. "
                "Do not deduplicate occurrences on feature_id."}
    mv = mayo_verification(reg, df)
    mv.write_csv(out_dir / "mayo_verification.csv")
    mayo_ok = df.filter(pl.col("reference_source_kind") == "mayo").join(
        mv.filter(pl.col("mapping_status") == "active").select("observable_key"), on="observable_key", how="anti").height == 0
    rc = recheck(df)
    unbound = df.filter(pl.col("series_context") == "unbound")
    checks = {
        "one_row_per_numeric_measurement": df.height == numeric.height and df["record_id"].n_unique() == df.height
                                           and set(df["record_id"].to_list()) == set(stage1_ids.to_list()),
        "original_values_unchanged": all(v == 0 for v in orig_diff.values()),
        "stage1_flags_unchanged": bound_flags == 0,
        "stage1_artifacts_unchanged": hashes_before == hashes_after,
        "features_traceable_to_measurements": feat_trace == 0,
        "feature_occurrences_preserved": occ_unique and occ_count
                                         and feature_identity["repeated_feature_ids_with_fewer_records_than_rows"] == 0,
        "mayo_classifications_only_from_verified_mappings": mayo_ok,
        "no_temporal_columns": not any(k in BUCKET_SCHEMA for k in ("trend", "duration", "rate", "slope", "interval_hours")),
        "hds_independent": hds["nulled_identical"] and hds["permuted_identical"] and not hds["evaluator_inputs_include_hds_columns"],
        "deterministic": determinism["identical"],
        "independent_recheck_clean": not rc["violations"] and rc["unknown_without_reason"] == 0
                                     and rc["no_bucket_without_reason"] == 0 and not rc["undocumented_reason_codes"],
        "all_unbound_evaluated": unbound.height == series.filter(pl.col("series_context") == "unbound").height,
    }
    by_ctx = {ctx[0]: {"measurements": g.height, "normative": _dist(g["normative_state"]),
                    "normative_definitive": int((g["normative_state"] != "unknown").sum()),
                    "magnitude_definitive": int(g["bucket_label"].is_not_null().sum())}
              for ctx, g in sorted(df.group_by("series_context"), key=lambda t: str(t[0]))}
    report = {
        "stage": "stage2-observable-registry-and-normative-bucketing", "stage2_version": STAGE2_VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": {"stage1_dir": str(stage1_dir), "stage1_sha256": hashes_before,
                   "registry": {"id": reg.raw["registry_id"], "version": reg.version, "sha256": reg.sha256,
                                "review_status": reg.raw["review_status"]},
                   "dictionaries": {k: reg.sources[v["source"]].get("sha256") for k, v in reg.raw["dictionaries"].items()},
                   "refrange_sha256": reg.sources["SRC-MAYO-HANDBOOK-2026"]["sha256"]},
        "counts": {"patients": len(pids), "numeric_measurements": df.height, "features": feats.height,
                   "observables": df["observable_key"].n_unique(),
                   "registry_observables": len(reg.observables),
                   "measurements_of_registry_observables": int(df["observable_key"].is_in(list(reg.observables)).sum())},
        "semantics": _dist(df["semantics"]), "semantics_rule": _dist(df["semantics_rule"]),
        "unit_status": _dist(df["unit_status"]),
        "conversions_applied": {"reference": _dist(df["reference_conversion_id"].drop_nulls()),
                                "bucket": _dist(df["bucket_conversion_id"].drop_nulls())},
        "normative_state": _dist(df["normative_state"]),
        "normative_reason": _dist(df["normative_reason"].drop_nulls()),
        "reference_source_kind": _dist(df.filter(pl.col("normative_state") != "unknown")["reference_source_kind"]),
        "reference_rule_id_top": dict(list(_dist(df.filter(pl.col("normative_state") != "unknown")["reference_rule_id"]).items())[:20]),
        "magnitude": {"definitive": int(df["bucket_label"].is_not_null().sum()),
                      "by_set": _dist(df["bucket_set_id"].filter(df["bucket_label"].is_not_null())),
                      "by_bucket": _dist(df.filter(pl.col("bucket_label").is_not_null()).select(
                          pl.concat_str(["bucket_set_id", "bucket_label"], separator=" ")).to_series()),
                      "reason": _dist(df["magnitude_reason"].drop_nulls())},
        "comparators": df.filter(pl.col("comparator").is_not_null()).select(
            "record_id", "observable_label", "comparator", "value_num", "unit", "reference_low", "reference_high",
            "normative_state", "normative_reason").to_dicts(),
        "bound_vs_unbound": by_ctx,
        "population_context": {"sex": _dist(pl.Series([d.sex for d in demo.values()])),
                               "patients_missing_birth_date": sum(1 for d in demo.values() if not d.birth_date)},
        "preservation": {"original_column_differences": orig_diff, "stage1_flag_differences": int(bound_flags),
                         "stage1_hashes_unchanged": hashes_before == hashes_after},
        "hds_independence": hds, "determinism": determinism, "recheck": rc,
        "checks": checks, "software_pass": all(checks.values()),
        "feature_identity": feature_identity,
        "mayo_verification": mv.to_dicts(),
        "measurement_context_rules": {"resting_state_sources": reg.raw["measurement_context_sources"]["resting_state"]["sources"],
                                      "missing_measurement_context": int((df["normative_attempts_json"].fill_null("")
                                                                          .str.contains("missing_measurement_context")).sum())},
        "runtime_seconds": round(time.time() - t0, 1),
    }
    if previous_dir is not None and (previous_dir / "measurement_buckets.parquet").is_file():
        report["comparison_to_previous"] = compare_runs(previous_dir, df, feats)
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    (out_dir / "stage2_validation.md").write_text(render_markdown(report, cov))
    return report


def render_markdown(r: dict, cov: pl.DataFrame) -> str:
    def tbl(d: dict, head=("value", "count")) -> str:
        lines = [f"| {head[0]} | {head[1]} |", "|---|---:|"]
        lines += [f"| {k} | {v:,} |" for k, v in d.items()]
        return "\n".join(lines)
    c = r["counts"]
    n = c["numeric_measurements"]
    definitive = n - r["normative_state"].get("unknown", 0)
    out = [f"# Stage 2 validation — {r['stage2_version']}", "",
           f"Generated {r['generated_utc']}. Registry {r['inputs']['registry']['id']} v{r['inputs']['registry']['version']} "
           f"({r['inputs']['registry']['review_status']}).", "",
           f"**Software checks: {'PASS' if r['software_pass'] else 'FAIL'}**", "",
           "| check | result |", "|---|---|"]
    out += [f"| {k} | {'pass' if v else 'FAIL'} |" for k, v in r["checks"].items()]
    out += ["", "## Coverage", "",
            f"- numeric measurements: {n:,} across {c['patients']} patients and {c['observables']:,} observables",
            f"- definitive normative state: {definitive:,} ({definitive / n:.1%})",
            f"- definitive magnitude bucket: {r['magnitude']['definitive']:,} ({r['magnitude']['definitive'] / n:.1%})",
            f"- registry-curated observables: {c['registry_observables']} covering {c['measurements_of_registry_observables']:,} measurements",
            "", "### Normative state", "", tbl(r["normative_state"]),
            "", "### Reference source (definitive states)", "", tbl(r["reference_source_kind"]),
            "", "### Unknown normative reasons", "", tbl(r["normative_reason"]),
            "", "### Magnitude buckets", "", tbl(r["magnitude"]["by_bucket"]),
            "", "### Magnitude reasons (no bucket)", "", tbl(r["magnitude"]["reason"]),
            "", "### Semantics", "", tbl(r["semantics"]),
            "", "### Unit handling", "", tbl(r["unit_status"]),
            "", "### Bound vs unbound", "", "| context | measurements | normative definitive | magnitude definitive |",
            "|---|---:|---:|---:|"]
    out += [f"| {k} | {v['measurements']:,} | {v['normative_definitive']:,} | {v['magnitude_definitive']:,} |"
            for k, v in r["bound_vs_unbound"].items()]
    out += ["", "### Top observables", "", "| observable | n | normative | magnitude | sources | top unknown reason |",
            "|---|---:|---:|---:|---|---|"]
    for row in cov.head(40).iter_rows(named=True):
        out.append(f"| {row['observable_label']} | {row['measurements']:,} | {row['normative_coverage']:.0%} | "
                   f"{row['magnitude_coverage']:.0%} | {row['reference_sources'] or ''} | {row['top_normative_reason'] or ''} |")
    fi = r["feature_identity"]
    out += ["", "### Feature identity", "",
            f"- {fi['feature_rows']:,} feature occurrences, {fi['distinct_feature_ids']:,} distinct feature concepts.",
            "- `feature_id` (observable::kind::value) is a reusable concept identity and repeats across measurements.",
            f"- `(record_id, feature_kind)` is the occurrence identity (unique: {fi['occurrence_key_unique']}). "
            "Never deduplicate occurrences on `feature_id` alone.",
            "", "### Mayo mapping verification", "",
            "| observable | mnemonic | pages | status | classified |", "|---|---|---|---|---:|"]
    out += [f"| {m['observable_name']} | {m['mnemonic']} | {m['handbook_pdf_pages'] or ''} | {m['mapping_status']} | "
            f"{m['measurements_classified']:,} |" for m in r["mayo_verification"]]
    out += ["", "Source verification (range matches the handbook page) is not formal clinical review."]
    if r.get("comparison_to_previous"):
        c2 = r["comparison_to_previous"]
        out += ["", "### Change from previous run", "",
                f"- normative: {c2['normative_state_previous']} -> {c2['normative_state_current']}",
                f"- magnitude definitive: {c2['magnitude_definitive_previous']:,} -> {c2['magnitude_definitive_current']:,}",
                f"- features: {c2['features_previous']:,} -> {c2['features_current']:,} (removed {c2['features_removed']:,}, "
                f"added {c2['features_added']:,}; removed by rule {c2['features_removed_by_rule']})"]
        out += [f"- {g['n']:,}: {g['from_rule']} {g['from_state']} -> {g['to_state']} ({g['to_reason']})"
                for g in c2["normative_change_groups"]]
    out += ["", "Software correctness (the checks above) is separate from clinical coverage: coverage is limited by "
            "the evidence the registry holds, and unknown results are reported, never filled."]
    return "\n".join(out) + "\n"

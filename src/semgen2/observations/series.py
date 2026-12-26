"""Observation series: compatible numeric records grouped and ordered in time. Nothing is computed over them.

Series key: patient, context, observable identity (source codes), specimen type and (normalised) unit key. The
context is the record's **own** encounter: never its episode, never a neighbouring encounter. Records with no
encounter reference form separate ``unbound`` series per patient, flagged as such; they are never attached to an
encounter. An unbound series can span years and is not a clinical episode: ``temporal_inference_eligible`` is False
for it (encounter-based temporal inference must not run on it by default), while each of its measurements stays
eligible for individual-measurement bucketing (``measurement_bucketing_eligible``). Order: effective instant, then issued instant, then record id (deterministic). No record is dropped.
"""
from __future__ import annotations

import hashlib

import polars as pl

UNBOUND = "UNBOUND"
NONE = "(none)"
KEY_COLUMNS = ("patient_id", "series_context_id", "observable_key", "specimen_type_key_s", "unit_key_s")

SERIES_COLUMNS = [
    "series_id", "series_seq", "series_size", "series_context", "temporal_inference_eligible",
    "temporal_inference_restriction", "measurement_bucketing_eligible", "patient_id", "encounter_id", "episode_id",
    "encounter_identifier_system", "observable_key", "observable_label", "specimen_type_key", "unit_key",
    "unit_normalized_key", "record_id", "observation_id", "component_index", "profile", "status",
    "effective_raw", "effective_start_utc", "issued_utc", "value_num", "comparator", "unit", "value_normalized",
    "unit_conversion_id", "unit_system", "unit_code", "rr_low", "rr_high", "rr_low_unit_key", "rr_high_unit_key",
    "rr_text", "reference_range_count", "reference_ranges_json", "specimen_id", "specimen_type_display",
    "specimen_collected_raw", "source_system", "source_code", "source_codings_json", "parent_observable_key",
    "canonical_system", "canonical_code", "canonical_rule", "canonical_codings_json", "canonical_equivalence",
    "mapping_status", "same_time_as_previous", "same_time_and_value_as_previous", "source_member",
]


def _series_id(key: str) -> str:
    return "S-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def build_series(records: pl.DataFrame) -> pl.DataFrame:
    df = (records.filter(pl.col("series_eligible"))
          .with_columns(
              series_context=pl.when(pl.col("encounter_id").is_null()).then(pl.lit("unbound"))
                               .otherwise(pl.lit("encounter")),
              series_context_id=pl.col("encounter_id").fill_null(UNBOUND),
              temporal_inference_eligible=pl.col("encounter_id").is_not_null(),
              temporal_inference_restriction=pl.when(pl.col("encounter_id").is_null())
                                              .then(pl.lit("unbound_no_encounter_context")),
              measurement_bucketing_eligible=pl.lit(True),
              specimen_type_key_s=pl.col("specimen_type_key").fill_null(NONE),
              unit_key_s=pl.col("unit_normalized_key").fill_null(NONE)))
    df = df.with_columns(
        series_key=pl.concat_str([pl.col(c) for c in KEY_COLUMNS], separator=" ¦ "))
    df = df.with_columns(series_id=pl.col("series_key").map_elements(_series_id, return_dtype=pl.Utf8))
    df = df.sort(["series_id", "effective_start_utc", "issued_utc", "record_id"], nulls_last=True)
    df = df.with_columns(
        series_seq=pl.int_range(pl.len()).over("series_id").cast(pl.Int32) + 1,
        series_size=pl.len().over("series_id").cast(pl.Int32),
        same_time_as_previous=(pl.col("effective_start_utc") == pl.col("effective_start_utc").shift(1)
                               ).over("series_id").fill_null(False),
        same_time_and_value_as_previous=((pl.col("effective_start_utc") == pl.col("effective_start_utc").shift(1))
                                         & (pl.col("value_num") == pl.col("value_num").shift(1))
                                         ).over("series_id").fill_null(False))
    return df.select(SERIES_COLUMNS).sort(["patient_id", "series_id", "series_seq"])


def check_series(series: pl.DataFrame) -> dict:
    """Invariants: one context / observable / specimen / unit per series; strictly ordered; sequence complete."""
    per = series.group_by("series_id").agg(
        n_encounters=pl.col("encounter_id").n_unique(),
        n_contexts=pl.col("series_context").n_unique(),
        n_patients=pl.col("patient_id").n_unique(),
        n_observables=pl.col("observable_key").n_unique(),
        n_specimen=pl.col("specimen_type_key").fill_null(NONE).n_unique(),
        n_units=pl.col("unit_normalized_key").fill_null(NONE).n_unique(),
        ordered=(pl.col("effective_start_utc").diff().dt.total_microseconds().fill_null(0) >= 0).all(),
        seq_ok=(pl.col("series_seq").sort() == pl.int_range(1, pl.len() + 1)).all(),
    )
    return {
        "series_spanning_more_than_one_encounter": per.filter(pl.col("n_encounters") > 1).height,
        "series_mixing_bound_and_unbound": per.filter(pl.col("n_contexts") > 1).height,
        "series_spanning_more_than_one_patient": per.filter(pl.col("n_patients") > 1).height,
        "series_mixing_observables": per.filter(pl.col("n_observables") > 1).height,
        "series_mixing_specimen_types": per.filter(pl.col("n_specimen") > 1).height,
        "series_mixing_units": per.filter(pl.col("n_units") > 1).height,
        "series_not_chronological": per.filter(~pl.col("ordered")).height,
        "series_with_broken_sequence": per.filter(~pl.col("seq_ok")).height,
        "unbound_series_marked_temporal_eligible": series.filter(
            (pl.col("series_context") == "unbound") & pl.col("temporal_inference_eligible")).height,
        "encounter_series_marked_temporal_ineligible": series.filter(
            (pl.col("series_context") == "encounter") & ~pl.col("temporal_inference_eligible")).height,
        "records_not_bucketing_eligible": series.filter(~pl.col("measurement_bucketing_eligible")).height,
    }

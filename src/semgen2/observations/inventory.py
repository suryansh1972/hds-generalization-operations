"""Observable inventory: one row per observable identity (source codes) and record kind."""
from __future__ import annotations

import json

import polars as pl


def _counts(df: pl.DataFrame, key: str, col: str, name: str) -> pl.DataFrame:
    c = (df.group_by([key, col]).len()
         .sort([key, "len", col], descending=[False, True, False], nulls_last=True)   # ties broken by value
         .group_by(key, maintain_order=True)
         .agg(pl.struct([col, "len"]).alias("_s")))
    return c.with_columns(pl.col("_s").map_elements(
        lambda s: json.dumps({str(x[col]): x["len"] for x in s}, ensure_ascii=False), return_dtype=pl.Utf8
    ).alias(name)).drop("_s")


def build_inventory(records: pl.DataFrame, series: pl.DataFrame) -> pl.DataFrame:
    r = records.with_columns(
        okey=pl.concat_str([pl.col("observable_key").fill_null("(no identity)"), pl.col("record_kind")],
                           separator=" @ "),
        canon=pl.when(pl.col("canonical_code").is_not_null())
               .then(pl.concat_str([pl.col("canonical_system"), pl.col("canonical_code")], separator="|")))
    numeric = pl.col("value_type").is_in(["quantity", "integer"])
    base = r.group_by("okey").agg(
        observable_key=pl.col("observable_key").first(),
        record_kind=pl.col("record_kind").first(),
        observable_label=pl.col("observable_label").drop_nulls().mode().sort().first(),
        source_system=pl.col("source_system").first(),
        parent_observable_keys=pl.col("parent_observable_key").drop_nulls().unique().sort().str.join(" ; "),
        n_records=pl.len(),
        n_patients=pl.col("patient_id").n_unique(),
        n_encounters=pl.col("encounter_id").drop_nulls().n_unique(),
        n_numeric=numeric.sum(),
        n_numeric_missing_unit=(numeric & pl.col("unit_key").is_null()).sum(),
        n_with_reference_range=(pl.col("reference_range_count") > 0).sum(),
        n_without_encounter=(pl.col("encounter_ref_status") == "absent").sum(),
        n_series_eligible=pl.col("series_eligible").sum(),
        n_distinct_units=pl.col("unit_key").drop_nulls().n_unique(),
        n_distinct_canonical=pl.col("canon").drop_nulls().n_unique(),
    )
    for col, name in (("profile", "profiles"), ("value_type", "value_types"), ("unit_key", "units"),
                      ("specimen_type_key", "specimen_types"), ("canon", "canonical_codes"),
                      ("mapping_status", "mapping_statuses"), ("series_exclusion_reason", "exclusion_reasons")):
        base = base.join(_counts(r, "okey", col, name), on="okey", how="left")
    ser = (series.with_columns(okey=pl.concat_str([pl.col("observable_key"),
                                                   pl.when(pl.col("component_index").is_null())
                                                   .then(pl.lit("observation")).otherwise(pl.lit("component"))],
                                                  separator=" @ "))
           .group_by("okey").agg(n_series=pl.col("series_id").n_unique()))
    base = base.join(ser, on="okey", how="left").with_columns(pl.col("n_series").fill_null(0))
    # Other observables that share an HDS canonical code: what merging by the HDS code would combine (not done).
    shared = (r.filter(pl.col("canon").is_not_null()).select("canon", "okey").unique()
              .join(r.filter(pl.col("canon").is_not_null()).select("canon", "okey").unique(), on="canon")
              .filter(pl.col("okey") != pl.col("okey_right"))
              .group_by("okey").agg(shares_canonical_code_with=pl.col("okey_right").unique().sort().str.join(" ; ")))
    base = base.join(shared, on="okey", how="left")
    return base.drop("okey").sort(["n_records", "observable_key"], descending=[True, False])

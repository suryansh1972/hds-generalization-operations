"""Validation report for a Stage 1 run. Expected counts (e.g. from a dataset audit) are an optional input used only
for reconciliation; they never influence processing."""
from __future__ import annotations

import polars as pl

from semgen2.observations.series import check_series
from semgen2.observations.units import CONVERSIONS, UNIT_REGISTRY_VERSION


def _vc(df: pl.DataFrame, *cols: str, top: int | None = None) -> dict:
    c = df.group_by(list(cols)).len().sort("len", descending=True)
    if top:
        c = c.head(top)
    out = {}
    for row in c.iter_rows(named=True):
        key = " | ".join(str(row[k]) for k in cols)
        out[key] = row["len"]
    return out


def _pct(a: int, b: int) -> float | None:
    return round(100 * a / b, 2) if b else None


def _dist(s: pl.Series) -> dict:
    if s.len() == 0:
        return {}
    return {"min": int(s.min()), "median": float(s.median()), "max": int(s.max()), "mean": round(float(s.mean()), 2)}


def _partial(df: pl.DataFrame, cond: pl.Expr) -> dict:
    """Observables where ``cond`` holds for some records but not all."""
    g = df.group_by("observable_key").agg(k=cond.sum(), n=pl.len(), label=pl.col("observable_label").first())
    part = g.filter((pl.col("k") > 0) & (pl.col("k") < pl.col("n"))).sort("n", descending=True)
    return {"count": part.height, "of_observables": g.height,
            "examples": [f"{r['label']} [{r['observable_key'].rsplit('/', 1)[-1]}] {r['k']}/{r['n']}"
                         for r in part.head(15).iter_rows(named=True)]}


def build_report(records: pl.DataFrame, series: pl.DataFrame, encounters: pl.DataFrame, inventory: pl.DataFrame,
                 run_info: dict, expected: dict | None) -> dict:
    obs = records.filter(pl.col("record_kind") == "observation")
    comp = records.filter(pl.col("record_kind") == "component")
    numeric = records.filter(pl.col("value_type").is_in(["quantity", "integer"]))
    series_sizes = series.group_by("series_id").agg(n=pl.len(), ctx=pl.col("series_context").first())

    observed = {
        "patients": run_info["patients_processed"],
        "observation_resources": obs.height,
        "encounters": encounters.height,
        "observation_resources_by_profile": _vc(obs, "profile"),
        "encounters_by_identifier_system": _vc(encounters, "identifier_system"),
        "observations_with_encounter_reference": obs.filter(pl.col("encounter_ref_status") != "absent").height,
        "observations_with_encounter_reference_by_profile": _vc(obs.filter(pl.col("encounter_ref_status") != "absent"),
                                                                "profile"),
        "observations_with_reference_range_by_profile": _vc(obs.filter(pl.col("reference_range_count") > 0), "profile"),
        "encounter_part_of_links": encounters.filter(pl.col("part_of_status") != "none").height,
    }
    reconciliation = None
    if expected:
        reconciliation = {"source": expected.get("_source"), "items": {}}
        for k, exp in expected.items():
            if k.startswith("_"):
                continue
            got = observed.get(k)
            if isinstance(exp, dict):
                got = got or {}
                items = {sk: {"expected": sv, "observed": next((v for gk, v in got.items() if gk.rsplit("/", 1)[-1] == sk), None)}
                         for sk, sv in exp.items()}
                for v in items.values():
                    v["match"] = v["expected"] == v["observed"]
                reconciliation["items"][k] = {"match": all(v["match"] for v in items.values()), "detail": items}
            else:
                reconciliation["items"][k] = {"expected": exp, "observed": got, "match": exp == got}
        reconciliation["all_match"] = all(v["match"] for v in reconciliation["items"].values())

    multi_unit = inventory.filter(pl.col("n_distinct_units") > 1).select(
        "observable_key", "record_kind", "observable_label", "units").to_dicts()

    return {
        "run": run_info,
        "counts": {
            "records_total": records.height,
            "observation_records": obs.height,
            "component_records": comp.height,
            "composite_observations": obs.filter(pl.col("value_type") == "composite").height,
            "observations_with_components": obs.filter(pl.col("component_count") > 0).height,
            "value_type_observation_level": _vc(obs, "value_type"),
            "value_type_component_level": _vc(comp, "value_type"),
            "value_type_by_profile": _vc(records, "profile", "record_kind", "value_type"),
            "value_issues": _vc(records.filter(pl.col("value_issue").is_not_null()), "value_issue"),
            "data_absent_reasons": _vc(records.filter(pl.col("data_absent_reason").is_not_null()),
                                       "profile", "data_absent_reason"),
            "quantity_comparators": _vc(records.filter(pl.col("comparator").is_not_null()), "comparator"),
            "status": _vc(obs, "status"),
        },
        "observables": {
            "unique_observable_keys_observation_level": obs.select("observable_key").n_unique(),
            "unique_observable_keys_component_level": comp.select("observable_key").n_unique(),
            "unique_by_profile": {p: n for p, n in obs.group_by("profile").agg(n=pl.col("observable_key").n_unique())
                                  .sort("n", descending=True).iter_rows()},
            "records_without_observable_identity": records.filter(pl.col("observable_key").is_null()).height,
            "source_coding_count": _vc(records, "source_coding_count"),
            "source_code_systems": _vc(records, "source_system"),
            "observables_sharing_an_hds_canonical_code": inventory.filter(
                pl.col("shares_canonical_code_with").is_not_null()).height,
        },
        "mapping": {
            "note": "Canonical (HDS) codes are carried as unverified candidates; observable identity uses source codes.",
            "by_status": _vc(records, "mapping_status"),
            "by_profile_and_status": _vc(records, "profile", "mapping_status"),
            "records_with_canonical_code": records.filter(pl.col("canonical_code").is_not_null()).height,
            "canonical_coverage_pct": _pct(records.filter(pl.col("canonical_code").is_not_null()).height,
                                           records.height),
            "canonical_code_systems": _vc(records, "canonical_system"),
            "canonical_rules": _vc(records.filter(pl.col("canonical_rule").is_not_null()), "canonical_rule"),
            "hds_derived_findings_ignored": int(records.filter(pl.col("record_kind") == "observation")
                                                ["hds_derived_findings_ignored"].sum()),
            "hds_derived_json_files_read": 0,
            "observables_with_partial_hds_coding": _partial(records, pl.col("canonical_code").is_not_null()),
            "numeric_with_range_by_hds_coded_and_outside_range": _vc(
                numeric.filter(pl.col("rr_low").is_not_null() | pl.col("rr_high").is_not_null()).with_columns(
                    hds_coded=pl.col("canonical_code").is_not_null(),
                    outside_range=(pl.col("value_num") < pl.col("rr_low")).fill_null(False)
                    | (pl.col("value_num") > pl.col("rr_high")).fill_null(False)),
                "hds_coded", "outside_range"),
            "warning": ("HDS codes are present per record, not per observable. Check numeric_with_range_by_hds_coded_"
                        "and_outside_range: if coding follows abnormality, mapping status must not be used as a "
                        "feature or as observable identity."),
        },
        "reference_ranges": {
            "records_with_range": records.filter(pl.col("reference_range_count") > 0).height,
            "numeric_records_with_range": numeric.filter(pl.col("reference_range_count") > 0).height,
            "numeric_records": numeric.height,
            "numeric_coverage_pct": _pct(numeric.filter(pl.col("reference_range_count") > 0).height, numeric.height),
            "numeric_coverage_by_profile": {
                p: {"numeric": n, "with_range": w, "pct": _pct(w, n)}
                for p, n, w in numeric.group_by("profile").agg(
                    n=pl.len(), w=(pl.col("reference_range_count") > 0).sum()).sort("n", descending=True).iter_rows()},
            "records_with_more_than_one_range": records.filter(pl.col("reference_range_count") > 1).height,
            "range_unit_differs_from_value_unit": records.filter(pl.col("rr_unit_consistent") == False).height,  # noqa: E712
            "range_without_low": records.filter((pl.col("reference_range_count") > 0) & pl.col("rr_low").is_null()).height,
            "range_without_high": records.filter((pl.col("reference_range_count") > 0) & pl.col("rr_high").is_null()).height,
        },
        "units": {
            "registry_version": UNIT_REGISTRY_VERSION,
            "validated_conversions": len(CONVERSIONS),
            "records_converted": records.filter(pl.col("unit_conversion_id").is_not_null()).height,
            "numeric_records_missing_unit": numeric.filter(pl.col("unit_key").is_null()).height,
            "numeric_missing_unit_by_profile": _vc(numeric.filter(pl.col("unit_key").is_null()), "profile"),
            "numeric_missing_unit_top_observables": _vc(numeric.filter(pl.col("unit_key").is_null()),
                                                         "observable_label", top=25),
            "observables_with_more_than_one_unit": multi_unit,
            "observables_with_some_numeric_records_missing_unit": _partial(
                numeric, pl.col("unit_key").is_not_null()),
        },
        "time": {
            "effective_kind": _vc(obs, "effective_kind"),
            "effective_precision": _vc(obs, "effective_precision"),
            "observations_missing_effective_time": obs.filter(pl.col("effective_raw").is_null()).height,
            "observations_without_instant": obs.filter(pl.col("effective_start_utc").is_null()).height,
        },
        "context": {
            "encounter_ref_status_observation_level": _vc(obs, "encounter_ref_status"),
            "missing_encounter_reference_by_profile": _vc(obs.filter(pl.col("encounter_ref_status") == "absent"),
                                                          "profile"),
            "encounter_bound_by_encounter_kind": _vc(obs.filter(pl.col("encounter_ref_status") == "resolved"),
                                                     "encounter_identifier_system"),
            "encounters": encounters.height,
            "encounters_by_depth": _vc(encounters, "depth"),
            "encounters_part_of_status": _vc(encounters, "part_of_status"),
            "encounter_hierarchy_issues": _vc(encounters.filter(pl.col("hierarchy_issue").is_not_null()),
                                              "hierarchy_issue"),
            "episodes": encounters.select("root_id").drop_nulls().n_unique(),
            "observations_whose_encounter_differs_from_episode": obs.filter(
                pl.col("encounter_id") != pl.col("episode_id")).height,
            "specimen_ref_status": _vc(obs, "specimen_ref_status"),
            "specimen_type_present_by_profile": _vc(
                obs.filter(pl.col("specimen_ref_status") == "resolved").with_columns(
                    has_type=pl.col("specimen_type_key").is_not_null()), "profile", "has_type"),
        },
        "series": {
            "series_count": series_sizes.height,
            "series_by_context": _vc(series_sizes, "ctx"),
            "records_by_context": _vc(series, "series_context"),
            "temporal_inference_eligible_series": series.filter(pl.col("temporal_inference_eligible"))
                                                       ["series_id"].n_unique(),
            "temporal_inference_ineligible_series": series.filter(~pl.col("temporal_inference_eligible"))
                                                         ["series_id"].n_unique(),
            "unbound_series_span_days": _dist(series.filter(pl.col("series_context") == "unbound")
                                              .group_by("series_id").agg(
                d=(pl.col("effective_start_utc").max() - pl.col("effective_start_utc").min()).dt.total_days())["d"]),
            "records_in_series": series.height,
            "series_size": _dist(series_sizes["n"]),
            "single_record_series": series_sizes.filter(pl.col("n") == 1).height,
            "invariants": check_series(series),
            "records_in_series_sharing_timestamp_with_previous": series.filter(pl.col("same_time_as_previous")).height,
            "records_in_series_sharing_timestamp_and_value_with_previous_kept": series.filter(
                pl.col("same_time_and_value_as_previous")).height,
            "duplicate_event_identity_removed": records.filter(
                pl.col("series_exclusion_reason") == "duplicate_event_identity").height,
        },
        "exclusions_from_series": {
            "records_not_in_series": records.filter(~pl.col("series_eligible")).height,
            "by_reason": _vc(records.filter(~pl.col("series_eligible")), "series_exclusion_reason"),
        },
        "reconciliation": reconciliation,
    }

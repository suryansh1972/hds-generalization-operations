"""Measurement-preservation checks, independent of the record builder.

``verify_patient`` re-reads every Observation (and component) straight from the raw Bundle JSON and compares it,
field by field, with the normalised record. ``verify_series`` checks that every series row is an unchanged copy of
its observation record and that every eligible record is in exactly one series. Nothing here changes any output.
"""
from __future__ import annotations

import json
from collections import Counter

import polars as pl

ADDED = "urn:hds:fhir:coding-added"
REPLACED = "urn:hds:fhir:replaced-codings"

# Columns a series row copies from its observation record (record_id joins them).
SERIES_COPIED = [
    "patient_id", "encounter_id", "episode_id", "encounter_identifier_system", "observable_key", "observable_label",
    "specimen_type_key", "unit_key", "unit_normalized_key", "observation_id", "component_index", "profile", "status",
    "effective_raw", "effective_start_utc", "issued_utc", "value_num", "comparator", "unit", "value_normalized",
    "unit_conversion_id", "unit_system", "unit_code", "rr_low", "rr_high", "rr_low_unit_key", "rr_high_unit_key",
    "rr_text", "reference_range_count", "reference_ranges_json", "specimen_id", "specimen_type_display",
    "specimen_collected_raw", "source_system", "source_code", "source_codings_json", "parent_observable_key",
    "canonical_system", "canonical_code", "canonical_rule", "canonical_codings_json", "canonical_equivalence",
    "mapping_status", "source_member",
]


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _raw_codes(cc: dict | None) -> tuple[set, set]:
    cc = cc or {}
    src, added = set(), set()
    for c in cc.get("coding", []) or []:
        marks = [x for x in c.get("extension", []) or [] if x.get("url") == ADDED]
        if marks:
            rule = next((s.get("valueString") for m in marks for s in m.get("extension", []) or []
                         if s.get("url") == "rule"), None)
            added.add((c.get("system"), c.get("code"), rule))
        else:
            src.add((c.get("system"), c.get("code"), c.get("display")))
    for x in cc.get("extension", []) or []:
        if x.get("url") == REPLACED:
            for c in (x.get("valueCodeableConcept") or {}).get("coding", []) or []:
                src.add((c.get("system"), c.get("code"), c.get("display")))
    return src, added


def _root(enc_by_id: dict, eid: str) -> str | None:
    seen = [eid]
    while True:
        ref = ((enc_by_id.get(seen[-1]) or {}).get("partOf") or {}).get("reference")
        pid = ref.rsplit("/", 1)[-1] if ref else None
        if pid is None or pid not in enc_by_id:
            return seen[-1]
        if pid in seen:
            return None
        seen.append(pid)


def verify_patient(bundle: dict, records: pl.DataFrame) -> Counter:
    """Counter of checked fields and of mismatches (keys ``mismatch:<field>``) for one patient."""
    res = [e["resource"] for e in bundle.get("entry", [])]
    obs = {r["id"]: r for r in res if r["resourceType"] == "Observation"}
    enc = {r["id"]: r for r in res if r["resourceType"] == "Encounter"}
    out: Counter = Counter()
    seen = set()
    for row in records.iter_rows(named=True):
        o = obs.get(row["observation_id"])
        if o is None:
            out["mismatch:record_without_resource"] += 1
            continue
        ci = row["component_index"]
        el = o if ci is None else (o.get("component") or [])[ci]
        seen.add((row["observation_id"], ci))
        q = el.get("valueQuantity") or {}
        rr = el.get("referenceRange") or []
        r0 = rr[0] if rr else {}
        enc_ref = (o.get("encounter") or {}).get("reference")
        eid = enc_ref.rsplit("/", 1)[-1] if enc_ref else None
        src, added = _raw_codes(el.get("code"))
        rec_src = {(c["system"], c["code"], c["display"]) for c in json.loads(row["source_codings_json"])}
        rec_add = {(c["system"], c["code"], c["rule"]) for c in json.loads(row["canonical_codings_json"] or "[]")}
        checks = {
            "value_num": row["value_num"] == (_num(q.get("value")) if "valueQuantity" in el
                                              else _num(el.get("valueInteger"))),
            "comparator": row["comparator"] == q.get("comparator"),
            "unit": (row["unit"], row["unit_system"], row["unit_code"]) == (q.get("unit"), q.get("system"),
                                                                             q.get("code")),
            "missing_unit_not_guessed": (row["unit_key"] is None) == (not q.get("code") and not q.get("unit")),
            "reference_ranges_json": (json.loads(row["reference_ranges_json"]) if row["reference_ranges_json"]
                                      else []) == rr,
            "rr_low": row["rr_low"] == _num((r0.get("low") or {}).get("value")),
            "rr_high": row["rr_high"] == _num((r0.get("high") or {}).get("value")),
            "effective_raw": row["effective_raw"] == o.get("effectiveDateTime", o.get("effectiveInstant",
                                                                                         row["effective_raw"])),
            "specimen_ref": row["specimen_ref"] == (o.get("specimen") or {}).get("reference"),
            "encounter_id": row["encounter_id"] == (eid if eid in enc else None),
            "episode_id": row["episode_id"] == (_root(enc, eid) if eid in enc else None),
            "source_codes": rec_src == src,
            "hds_candidates_and_rule": rec_add == added,
            "record_id": row["record_id"] == (o["id"] if ci is None else f"{o['id']}#component/{ci}"),
        }
        for k, ok in checks.items():
            out[f"checked:{k}"] += 1
            if not ok:
                out[f"mismatch:{k}"] += 1
    expected = {(oid, None) for oid in obs} | {(oid, i) for oid, o in obs.items()
                                               for i in range(len(o.get("component") or []))}
    out["mismatch:resource_or_component_without_record"] += len(expected - seen)
    out["elements_in_bundle"] += len(expected)
    return out


def verify_series(records: pl.DataFrame, series: pl.DataFrame) -> dict:
    joined = series.select(["record_id", *SERIES_COPIED]).join(
        records.select(["record_id", *SERIES_COPIED]), on="record_id", how="left", suffix="__rec")
    diffs = {}
    for c in SERIES_COPIED:
        bad = joined.filter(~pl.col(c).eq_missing(pl.col(f"{c}__rec"))).height
        if bad:
            diffs[c] = bad
    eligible = records.filter(pl.col("series_eligible")).select("record_id")
    return {
        "series_rows": series.height,
        "series_rows_without_record": joined.filter(pl.col("observation_id__rec").is_null()).height,
        "series_rows_duplicated": series.height - series["record_id"].n_unique(),
        "eligible_records": eligible.height,
        "eligible_records_missing_from_series": eligible.join(series.select("record_id"), on="record_id",
                                                              how="anti").height,
        "ineligible_records_in_series": series.join(records.filter(~pl.col("series_eligible")).select("record_id"),
                                                    on="record_id", how="semi").height,
        "fields_differing_from_record": diffs,
        "fields_compared": len(SERIES_COPIED),
    }

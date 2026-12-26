"""Stage 1 run: every patient of a bundle source -> observations, series, inventory and validation report."""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.fhir.bundle import index_bundle
from semgen2.fhir.coding import canonical_form, restore_original
from semgen2.fhir.source import BundleSource
from semgen2.observations import STAGE1_VERSION
from semgen2.observations.context import resolve_encounters
from semgen2.observations.inventory import build_inventory
from semgen2.observations.records import SourceInfo, build_records, patient_summary, polars_schema
from semgen2.observations.report import build_report
from semgen2.observations.series import build_series
from semgen2.observations.verify import verify_patient, verify_series

ENCOUNTER_SCHEMA = {
    "patient_id": pl.Utf8, "encounter_id": pl.Utf8, "part_of_id": pl.Utf8, "part_of_status": pl.Utf8,
    "root_id": pl.Utf8, "depth": pl.Int32, "chain": pl.List(pl.Utf8), "hierarchy_issue": pl.Utf8,
    "identifier_system": pl.Utf8, "identifier_value": pl.Utf8, "klass": pl.Utf8, "status": pl.Utf8,
    "period_start": pl.Utf8, "period_end": pl.Utf8,
}


def _ignored(src: BundleSource) -> dict:
    """Archive members that are not patient bundles (never read). HDS ``derived/`` facts are deliberately not used."""
    macosx = [m for m in src.ignored if "__MACOSX" in m]
    derived = [m for m in src.ignored if "/derived/" in m]
    other = [m for m in src.ignored if m not in macosx and m not in derived]
    return {"count": len(src.ignored), "macosx_metadata": len(macosx), "hds_derived_facts_not_read": len(derived),
            "other": other}


def trace_against_original(coded: dict, original: dict) -> dict:
    """Compare one patient's coded bundle with the original export: same resources in the same order, and every
    Observation identical to the original once the HDS build is reversed."""
    ce = [e["resource"] for e in coded.get("entry", [])]
    oe = [e["resource"] for e in original.get("entry", [])]
    same_order = [(r["resourceType"], r["id"]) for r in ce] == [(r["resourceType"], r["id"]) for r in oe]
    orig_obs = {r["id"]: r for r in oe if r["resourceType"] == "Observation"}
    matched = restored_equal = 0
    mismatches: list[str] = []
    for r in ce:
        if r["resourceType"] != "Observation":
            continue
        o = orig_obs.get(r["id"])
        if o is None:
            mismatches.append(f"{r['id']} (not in original)")
            continue
        matched += 1
        if canonical_form(restore_original(r)) == canonical_form(o):
            restored_equal += 1
        else:
            mismatches.append(r["id"])
    return {"same_resources_same_order": same_order, "observations_coded": sum(1 for r in ce if r["resourceType"] == "Observation"),
            "observations_original": len(orig_obs), "observations_matched_by_id": matched,
            "observations_identical_after_reversal": restored_equal, "mismatch_ids": mismatches[:20],
            "mismatch_count": len(mismatches)}


def run_stage1(coded: BundleSource, out_dir: Path, *, original: BundleSource | None = None,
               expected: dict | None = None, patients: list[str] | None = None, verify: bool = True,
               log=print) -> dict:
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    integrity = coded.verify_checksums() if verify else {"skipped": True}
    pids = patients or coded.patient_ids()
    schema = polars_schema()
    frames, enc_rows, summaries, failures = [], [], [], []
    resource_types: Counter = Counter()
    preservation: Counter = Counter()
    duplicate_refs, patient_issues = [], []
    trace = {"patients_checked": 0, "same_resources_same_order": 0, "observations_matched_by_id": 0,
             "observations_identical_after_reversal": 0, "observations_original": 0, "mismatch_count": 0,
             "mismatches": {}}
    for n, pid in enumerate(pids, 1):
        try:
            bundle, sha = coded.load(pid)
            idx = index_bundle(pid, bundle)
            if idx.patient_issue:
                patient_issues.append({"patient_id": pid, "issue": idx.patient_issue})
            duplicate_refs += [{"patient_id": pid, "ref": r} for r in idx.duplicate_refs]
            for rt, items in idx.by_type.items():
                resource_types[rt] += len(items)
            encounters = resolve_encounters(idx)
            rows = build_records(idx, encounters, SourceInfo("hds_coded", coded.member(pid), sha))
            frame = pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)
            frames.append(frame)
            preservation.update(verify_patient(bundle, frame))
            enc_rows += [{"patient_id": pid, **asdict(e), "chain": list(e.chain)} for e in encounters.values()]
            summaries.append(patient_summary(pid, idx, encounters, rows))
            if original is not None:
                obundle, _ = original.load(pid)
                t = trace_against_original(bundle, obundle)
                trace["patients_checked"] += 1
                trace["same_resources_same_order"] += int(t["same_resources_same_order"])
                for k in ("observations_matched_by_id", "observations_identical_after_reversal",
                          "observations_original", "mismatch_count"):
                    trace[k] += t[k]
                if t["mismatch_count"] or not t["same_resources_same_order"]:
                    trace["mismatches"][pid] = t["mismatch_ids"]
        except Exception as e:  # one bad bundle is reported, not fatal
            failures.append({"patient_id": pid, "error": f"{type(e).__name__}: {e}"})
        if n % 10 == 0 or n == len(pids):
            log(f"  {n}/{len(pids)} patients ({time.time() - t0:.0f}s)")

    records = pl.concat(frames, how="vertical") if frames else pl.DataFrame(schema=schema)
    encounters_df = pl.DataFrame(enc_rows, schema=ENCOUNTER_SCHEMA) if enc_rows else pl.DataFrame(schema=ENCOUNTER_SCHEMA)
    series = build_series(records)
    inventory = build_inventory(records, series)
    summary_df = pl.DataFrame(summaries)

    records.write_parquet(out_dir / "observations.parquet")
    series.write_parquet(out_dir / "observation_series.parquet")
    encounters_df.write_parquet(out_dir / "encounters.parquet")
    inventory.write_csv(out_dir / "observable_inventory.csv")
    summary_df.write_csv(out_dir / "patient_summary.csv")

    run_info = {
        "stage": STAGE1_VERSION, "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(time.time() - t0, 1),
        "inputs": {"coded_build": coded.name, "coded_integrity": integrity,
                   "coded_ignored_members": _ignored(coded),
                   "original_build": original.name if original else None,
                   "original_ignored_members": _ignored(original) if original else None},
        "patients_requested": len(pids), "patients_processed": len(summaries), "failures": failures,
        "resource_counts": dict(sorted(resource_types.items())),
        "duplicate_resource_refs": duplicate_refs, "patient_issues": patient_issues,
        "traceability_vs_original": trace if original is not None else None,
    }
    mism = {k.split(":", 1)[1]: v for k, v in preservation.items() if k.startswith("mismatch:") and v}
    run_info["measurement_preservation"] = {
        "vs_raw_fhir": {"elements_in_bundles": preservation["elements_in_bundle"],
                        "fields_checked": {k.split(":", 1)[1]: v for k, v in sorted(preservation.items())
                                           if k.startswith("checked:")},
                        "mismatches": mism, "pass": not mism},
        "series_vs_records": verify_series(records, series)}
    sv = run_info["measurement_preservation"]["series_vs_records"]
    sv["pass"] = not sv["fields_differing_from_record"] and not any(
        sv[k] for k in ("series_rows_without_record", "series_rows_duplicated",
                        "eligible_records_missing_from_series", "ineligible_records_in_series"))
    report = build_report(records, series, encounters_df, inventory, run_info, expected)
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return report

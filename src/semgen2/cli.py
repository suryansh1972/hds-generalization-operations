"""semgen2 command line.

    semgen2 run [--root DIR] [--from STAGE] [--to STAGE] [--link STAGE=DIR ...]   (end-to-end pipeline)
    semgen2 stages                                                        (registered stages)
    semgen2 prepare-observations [--out DIR] [--patients P ...] [--no-original] [--expected FILE]
    semgen2 series PATIENT [--run DIR] [--observable TEXT] [--encounter ID] [--series ID] [--limit N]
    semgen2 observation PATIENT OBSERVATION_ID [--run DIR]
    semgen2 bucket [--stage1 DIR] [--out DIR] [--registry FILE]          (Stage 2)
    semgen2 temporal [--out DIR]                                          (Stage 3)
    semgen2 timeline PATIENT --observable TEXT [--encounter ID] [--run DIR] [--limit N]
    semgen2 buckets PATIENT [--run DIR] [--observable TEXT] [--state S] [--reason R] [--unbound] [--limit N]
    semgen2 anchors [--out DIR] [--config FILE]                           (Stage 4)
    semgen2 patient-anchors PATIENT [--run DIR] [--all] [--type T]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from semgen2.settings import REPO_ROOT, data_path

DEFAULT_RUN = REPO_ROOT / "runs" / "stage1"
DEFAULT_STAGE2 = REPO_ROOT / "runs" / "stage2"
DEFAULT_STAGE3 = REPO_ROOT / "runs" / "stage3"
DEFAULT_STAGE4 = REPO_ROOT / "runs" / "stage4"
DEFAULT_ANCHOR_CONFIG = REPO_ROOT / "src" / "semgen2" / "resources" / "anchor_config_v1.json"
DEFAULT_EXPECTED = REPO_ROOT / "docs" / "audit_expected_2026-12-26.json"


def _prepare(args) -> int:
    from semgen2.fhir.source import BundleSource
    from semgen2.observations.pipeline import run_stage1
    coded = BundleSource(data_path("SEMGEN_FHIR_CODED_DIR"), folder="bundles", label="coded build")
    original = None if args.no_original else BundleSource(data_path("SEMGEN_FHIR_ORIGINAL_DIR"), label="original")
    expected = json.loads(Path(args.expected).read_text()) if args.expected else None
    print(f"Stage 1 over {len(args.patients or coded.patient_ids())} patients -> {args.out}")
    report = run_stage1(coded, Path(args.out), original=original, expected=expected, patients=args.patients)
    c, s = report["counts"], report["series"]
    print(f"records {c['records_total']:,} (observations {c['observation_records']:,}, "
          f"components {c['component_records']:,}); series {s['series_count']:,} "
          f"holding {s['records_in_series']:,} records; failures {len(report['run']['failures'])}")
    if report.get("reconciliation"):
        print("reconciliation with audit:", "all match" if report["reconciliation"]["all_match"] else "MISMATCH")
    return 0 if not report["run"]["failures"] else 1


def _fmt(v, width=None) -> str:
    s = "" if v is None else (f"{v:g}" if isinstance(v, float) else str(v))
    return s if width is None else s[:width].ljust(width)


def _series(args) -> int:
    import polars as pl
    run = Path(args.run)
    df = pl.read_parquet(run / "observation_series.parquet").filter(pl.col("patient_id") == args.patient)
    if args.encounter:
        df = df.filter(pl.col("encounter_id").fill_null("UNBOUND").str.starts_with(args.encounter))
    if args.observable:
        t = args.observable.lower()
        df = df.filter(pl.col("observable_label").str.to_lowercase().str.contains(t, literal=True)
                       | pl.col("observable_key").str.to_lowercase().str.contains(t, literal=True))
    if args.series:
        df = df.filter(pl.col("series_id") == args.series)
    if df.is_empty():
        print("no series match")
        return 1
    if not args.series:
        summary = (df.group_by("series_id").agg(
            pl.col("series_context").first(), pl.col("encounter_identifier_system").first(),
            pl.col("encounter_id").first(), pl.col("observable_label").first(), pl.col("unit_key").first(),
            pl.col("specimen_type_key").first(), n=pl.len(), first=pl.col("effective_raw").first(),
            last=pl.col("effective_raw").last()).sort(["encounter_id", "observable_label", "first"]))
        print(f"{args.patient}: {summary.height} series (use --series ID for the values)")
        print(f"{'series_id':20} {'context':28} {'n':>5}  {'observable':34} {'unit':22} first -> last")
        for r in summary.head(args.limit).iter_rows(named=True):
            ctx = "unbound" if r["series_context"] == "unbound" else \
                f"{(r['encounter_identifier_system'] or '').rsplit('/', 1)[-1]}:{r['encounter_id'][:8]}"
            print(f"{r['series_id']:20} {ctx:28} {r['n']:>5}  {_fmt(r['observable_label'], 34)} "
                  f"{_fmt((r['unit_key'] or '-').rsplit('|', 1)[-1], 22)} {r['first']} -> {r['last']}")
        if summary.height > args.limit:
            print(f"... {summary.height - args.limit} more (--limit)")
        return 0
    first = df.row(0, named=True)
    print(f"series {first['series_id']}  patient {first['patient_id']}  context {first['series_context']}")
    print(f"  observable  {first['observable_label']}  [{first['observable_key']}]")
    canon = df.group_by("canonical_code", "mapping_status").len().sort("len", descending=True)
    print("  canonical   " + ", ".join(f"{r['canonical_code'] or '-'} ({r['mapping_status']}) x{r['len']}"
                                       for r in canon.iter_rows(named=True)) + "   [HDS candidates, unverified]")
    print(f"  encounter   {first['encounter_id']}  ({first['encounter_identifier_system']})  episode {first['episode_id']}")
    print(f"  specimen    {first['specimen_type_key'] or '(no specimen type)'}   unit {first['unit_key'] or '(no unit)'}")
    print(f"  {'#':>3} {'effective':25} {'value':>10} {'unit':10} {'range':16} {'specimen id':12} {'hds code':9} record id")
    for r in df.head(args.limit).iter_rows(named=True):
        rng = f"{_fmt(r['rr_low'])}-{_fmt(r['rr_high'])}" if r["reference_range_count"] else ""
        val = f"{r['comparator'] or ''}{_fmt(r['value_num'])}"
        flag = " =t" if r["same_time_as_previous"] else ""
        print(f"  {r['series_seq']:>3} {r['effective_raw']:25} {val:>10} {_fmt(r['unit'], 10)} {rng:16} "
              f"{_fmt((r['specimen_id'] or '')[:8], 12)} {_fmt(r['canonical_code'] or '-', 9)} {r['record_id']}{flag}")
    return 0


def _observation(args) -> int:
    import polars as pl
    df = pl.read_parquet(Path(args.run) / "observations.parquet").filter(
        (pl.col("patient_id") == args.patient) & (pl.col("observation_id") == args.observation_id)
    ).sort("component_index", nulls_last=False)
    if df.is_empty():
        print("not found")
        return 1
    keep = ["record_id", "record_kind", "profile", "observable_label", "observable_key", "mapping_status",
            "canonical_system", "canonical_code", "canonical_rule", "value_type", "value_num", "value_string",
            "value_raw_json", "unit", "unit_key", "data_absent_reason", "effective_raw", "encounter_id",
            "encounter_identifier_system", "episode_id", "specimen_id", "specimen_type_key", "reference_ranges_json",
            "status", "series_eligible", "series_exclusion_reason", "source_member", "source_codings_json"]
    for r in df.select(keep).iter_rows(named=True):
        print("-" * 80)
        for k, v in r.items():
            if v is not None:
                print(f"  {k:28} {v}")
    return 0


def _bucket(args) -> int:
    from semgen2.fhir.source import BundleSource
    from semgen2.vertical.pipeline import run_stage2
    from semgen2.vertical.registry import load_registry
    reg = load_registry(args.registry, dict_dir=data_path("SEMGEN_MIMIC_DICT_DIR"),
                        refrange_db=data_path("SEMGEN_REFRANGE_DB"))
    coded = BundleSource(data_path("SEMGEN_FHIR_CODED_DIR"), folder="bundles", label="coded build")
    r = run_stage2(Path(args.stage1), Path(args.out), reg, coded,
                   previous_dir=Path(args.compare) if args.compare else None)
    n = r["counts"]["numeric_measurements"]
    print(f"measurements {n:,}; normative {r['normative_state']}; buckets {r['magnitude']['definitive']:,}")
    for k, v in r["checks"].items():
        print(f"  {'pass' if v else 'FAIL'}  {k}")
    print("software checks:", "PASS" if r["software_pass"] else "FAIL")
    return 0 if r["software_pass"] else 1


def _buckets(args) -> int:
    import polars as pl
    df = pl.read_parquet(Path(args.run) / "measurement_buckets.parquet").filter(pl.col("patient_id") == args.patient)
    if args.observable:
        t = args.observable.lower()
        df = df.filter(pl.col("observable_label").str.to_lowercase().str.contains(t, literal=True)
                       | pl.col("observable_key").str.to_lowercase().str.contains(t, literal=True))
    if args.state:
        df = df.filter(pl.col("normative_state") == args.state)
    if args.reason:
        df = df.filter((pl.col("normative_reason") == args.reason) | (pl.col("magnitude_reason") == args.reason))
    if args.unbound:
        df = df.filter(pl.col("series_context") == "unbound")
    if args.with_bucket:
        df = df.filter(pl.col("bucket_label").is_not_null())
    if args.comparator:
        df = df.filter(pl.col("comparator").is_not_null())
    if df.is_empty():
        print("no measurements match")
        return 1
    df = df.sort(["effective_start_utc", "record_id"])
    print(f"{args.patient}: {df.height} measurements")
    for r in df.head(args.limit).iter_rows(named=True):
        val = f"{r['comparator'] or ''}{_fmt(r['value_num'])} {r['unit'] or '(no unit)'}"
        ref = ""
        if r["normative_state"] != "unknown":
            ref = f"[{_fmt(r['reference_low']) or '-inf'}, {_fmt(r['reference_high']) or '+inf'}] {r['reference_unit'] or ''}".strip()
            if r["value_in_reference_unit"] is not None and r["reference_conversion_id"]:
                ref += f" (value {_fmt(r['value_in_reference_unit'])} via {r['reference_conversion_id']})"
        norm = r["normative_state"] if r["normative_state"] != "unknown" else f"unknown:{r['normative_reason']}"
        mag = f"{r['bucket_set_id']} {r['bucket_label']}" if r["bucket_label"] else f"-:{r['magnitude_reason']}"
        ctx = "unbound" if r["series_context"] == "unbound" else "bound"
        print(f"- {r['effective_raw']}  {r['observable_label']}  {val}  [{ctx}]")
        print(f"    normative {norm}  source {r['reference_source_kind']} {r['reference_rule_id'] or ''} {ref}")
        if r["reference_provenance_json"]:
            pv = json.loads(r["reference_provenance_json"])
            print(f"    provenance Mayo {pv['mnemonic']} {pv['sex']} {pv['age_text']} p.{pv['pdf_page']} (age {r['age_years_at_measurement']}, sex {r['sex']})")
        print(f"    magnitude {mag}   semantics {r['semantics']} ({r['semantics_rule']})  unit {r['unit_status']}  record {r['record_id']}")
    return 0


def _temporal(args) -> int:
    import hashlib
    from semgen2.temporal.pipeline import run_stage3
    from semgen2.vertical.registry import DEFAULT_REGISTRY
    data = DEFAULT_REGISTRY.read_bytes()
    r = run_stage3(Path(args.stage1), Path(args.stage2), Path(args.out), json.loads(data), hashlib.sha256(data).hexdigest())
    c = r["counts"]
    print(f"series {c['series_total']:,} (eligible {c['context_eligible']:,}); features {c['temporal_feature_occurrences']:,}")
    for k, v in r["checks"].items():
        print(f"  {'pass' if v else 'FAIL'}  {k}")
    print("software checks:", "PASS" if r["software_pass"] else "FAIL")
    return 0 if r["software_pass"] else 1


def _timeline(args) -> int:
    import polars as pl
    run = Path(args.run)
    ev = pl.read_parquet(run / "series_evaluation.parquet").filter(pl.col("patient_id") == args.patient)
    t = args.observable.lower()
    ev = ev.filter(pl.col("observable_label").str.to_lowercase().str.contains(t, literal=True)
                   | pl.col("observable_key").str.to_lowercase().str.contains(t, literal=True))
    if args.encounter:
        ev = ev.filter(pl.col("encounter_id").fill_null("UNBOUND").str.starts_with(args.encounter))
    if args.series:
        ev = ev.filter(pl.col("series_id") == args.series)
    if ev.is_empty():
        print("no series match")
        return 1
    b = pl.read_parquet(Path(args.stage2) / "measurement_buckets.parquet").filter(pl.col("series_id").is_in(ev["series_id"].implode()))
    ft = pl.read_parquet(run / "temporal_features.parquet").filter(pl.col("series_id").is_in(ev["series_id"].implode()))
    for e in ev.sort("window_start", nulls_last=True).head(args.limit).iter_rows(named=True):
        print("=" * 100)
        print(f"{e['patient_id']}  {e['observable_label']}  [{e['observable_key'].rsplit('/', 1)[-1]}]  series {e['series_id']}")
        print(f"  context {e['context_status']} {e['context_reason'] or ''}  encounter {e['encounter_id']} ({e.get('encounter_class') or '-'})  episode {e['episode_id']}")
        if e["context_status"] == "eligible":
            print(f"  window {e['window_start']} .. {e['window_end']} (reference time = encounter end)  in-window {e['n_in_window']}  "
                  f"before {e['n_before_window']}  after {e['n_after_window']}")
            print(f"  summary [{e['summary_mode']}] n={e.get('n_measurements')} times={e.get('n_distinct_times')} "
                  f"first={e.get('first_value')} last={e.get('last_value')} min={e.get('min_value')} max={e.get('max_value')} "
                  f"span={e.get('span_hours')}h gap(median)={e.get('gap_median_hours')}h")
            print(f"  slope {e['slope_per_day']} {e['slope_unit'] or ''} ({e['slope_reason'] or 'ok'})  trend {e['trend'] or '-'} ({e['trend_reason'] or ''})")
            print(f"  rejections {e['rejections']}  change rules {e['change_rules_evaluated']}")
        rows = b.filter(pl.col("series_id") == e["series_id"]).sort(["effective_start_utc", "record_id"])
        print(f"  {'effective':26} {'value':>10} {'unit':10} {'normative':10} {'reason/source':34} {'bucket':16} record")
        for r in rows.head(args.rows).iter_rows(named=True):
            st = r["normative_state"] if r["normative_state"] != "unknown" else "unknown"
            why = r["reference_source_kind"] if st != "unknown" else (r["normative_reason"] or "")
            print(f"  {r['effective_raw']:26} {(r['comparator'] or '') + _fmt(r['value_num']):>10} {_fmt(r['unit'], 10)} "
                  f"{st:10} {_fmt(why, 34)} {_fmt(r['bucket_label'] or '-', 16)} {r['record_id'][:8]}")
        if rows.height > args.rows:
            print(f"  ... {rows.height - args.rows} more measurements (--rows)")
        fs = ft.filter(pl.col("series_id") == e["series_id"]).sort(["support_start", "abstraction_type"])
        print(f"  temporal features ({fs.height}):")
        for f in fs.iter_rows(named=True):
            print(f"   - {f['abstraction_type']:32} {f['abstraction_value']:28} {f['support_start']} .. {f['support_end']}  "
                  f"n={f['n_supporting_measurements']} times={f['n_supporting_times']}  {f['rule_id']} ({f['rule_kind']}, {f['evidence']})"
                  + (f"  {f['detail_json']}" if f['abstraction_type'] in ('meaningful_change', 'observed_normative_transition', 'observed_magnitude_transition') else ""))
    return 0


def _anchors(args) -> int:
    import hashlib
    from semgen2.anchors.pipeline import run_stage4
    from semgen2.fhir.source import BundleSource
    from semgen2.settings import setting
    data = Path(args.config).read_bytes()
    coded = BundleSource(data_path("SEMGEN_FHIR_CODED_DIR"), folder="bundles", label="coded build")
    kg = setting("SEMGEN_OPTIMUSKG_DIR")
    r = run_stage4(coded, Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.out), json.loads(data),
                   hashlib.sha256(data).hexdigest(), Path(kg) / "nodes.parquet" if kg else None, args.patients)
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    s = r["selection"]
    print(f"selected concepts {s['selected_concepts']:,}; anchor occurrences {s['anchor_occurrences']:,}; "
          f"patients with anchor {s['patients_with_anchor']}/{r['run']['patients']}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _patient_anchors(args) -> int:
    import polars as pl
    run = Path(args.run)
    c = pl.read_parquet(run / "clinical_concepts.parquet").filter(pl.col("patient_id") == args.patient)
    if c.is_empty():
        print("no such patient in the run")
        return 1
    cand = pl.read_parquet(run / "anchor_candidates.parquet")
    pa = pl.read_parquet(run / "patient_anchors.parquet").filter(pl.col("patient_id") == args.patient)
    if args.type:
        c = c.filter(pl.col("resource_type") == args.type)
        pa = pa.filter(pl.col("resource_type") == args.type)
    print(f"{args.patient}: {c.height:,} recorded concept instances")
    print(c.group_by("resource_type", "clinical_role").agg(pl.len().alias("instances"), pl.col("instance_valid").sum().alias("valid"),
          pl.col("anchor_key").n_unique().alias("identities")).sort("resource_type"))
    mine = c.filter(pl.col("instance_valid")).group_by("anchor_key").agg(pl.len().alias("n_here")).join(cand, on="anchor_key")
    print(f"eligible candidate concepts: {mine.filter(pl.col('eligible')).height}; selected: {mine.filter(pl.col('selected')).height}; "
          f"not eligible (below k_min): {mine.filter(~pl.col('eligible')).height}")
    print("selected anchors and their recorded instances:")
    for (key,), g in pa.sort(["anchor_type", "rank_in_type", "event_time_utc"], nulls_last=True).group_by(["anchor_key"], maintain_order=True):
        r = g.row(0, named=True)
        print(f"  [{r['anchor_type']}] {r['label']}  ({r['source_system'].rsplit('/', 1)[-1]}|{r['source_code']})  "
              f"K={r['support']} I={r['informativeness_bits']:.2f} score={r['score']} rank={r['rank_in_type']}  instances={g.height}")
        for i in g.head(args.limit).iter_rows(named=True):
            print(f"      {i['concept_instance_id']:60} enc {(i['encounter_id'] or 'UNBOUND')[:8]} episode {(i['root_episode_id'] or '-')[:8]} "
                  f"{i['event_time_raw'] or 'no event time'}")
        if g.height > args.limit:
            print(f"      ... {g.height - args.limit} more")
    if args.all:
        print("not selected / not eligible concepts:")
        for r in mine.filter(~pl.col("selected")).sort("anchor_key").iter_rows(named=True):
            print(f"  {r['anchor_type']:40} {r['label'][:60]:60} K={r['support']} {r['selection_status']}")
    if pa.is_empty():
        print("  (none: patient is retained for residual coverage)")
    return 0


def _anchors_correct(args) -> int:
    import hashlib
    from semgen2.anchors.correction import run_correction
    from semgen2.settings import setting
    res = REPO_ROOT / "src" / "semgen2" / "resources"
    files = {"anchor_config": Path(args.config), "semantic_policy": res / "semantic_policy_v1.json",
             "semantic_registry": res / "semantic_registry_v1.json"}
    raw = {k: p.read_bytes() for k, p in files.items()}
    paths = {"umls_index": data_path("SEMGEN_UMLS_INDEX"), "rxnorm_index": data_path("SEMGEN_RXNORM_INDEX"),
             "rf2": data_path("SEMGEN_RF2_DIR"), "optimus_nodes": data_path("SEMGEN_OPTIMUSKG_DIR") / "nodes.parquet",
             "d_items": data_path("SEMGEN_MIMIC_DICT_DIR") / "d_items.csv.gz"}
    r = run_correction(Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.stage4), Path(args.out),
                       json.loads(raw["anchor_config"]), json.loads(raw["semantic_policy"]), json.loads(raw["semantic_registry"]),
                       paths, {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()})
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    a = r["comparison"]["anchors"]
    print(f"eligible {a['eligible_before']:,} -> {a['eligible_after']:,}; occurrences {a['occurrences_before']:,} -> {a['occurrences_after']:,}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _evidence(args) -> int:
    import hashlib
    import polars as pl
    from semgen2.evidence.stage5 import run_stage5
    res = REPO_ROOT / "src" / "semgen2" / "resources"
    files = {"anchor_config": Path(args.config), "semantic_policy": res / "semantic_policy_v1.json",
             "evidence_config": res / "evidence_config_v1.json", "relation_registry": res / "relation_registry_v1.json"}
    raw = {k: p.read_bytes() for k, p in files.items()}
    okg = data_path("SEMGEN_OPTIMUSKG_DIR")
    paths = {"umls_index": data_path("SEMGEN_UMLS_INDEX"), "optimus_nodes": okg / "nodes.parquet", "optimus_edges": okg / "edges.parquet"}
    out = Path(args.out)
    atoms = out / "ht_umls_atoms.parquet"
    if not atoms.exists() and args.umls_zip:
        from semgen2.terminology.umls_atoms import extract
        d = pl.read_parquet(Path(args.stage41) / "ct_dictionary.parquet").filter(
            pl.col("canonical_source").str.contains("hierarchical term", literal=True))
        print(f"extracting UMLS strings for {d.height} hierarchical-term identities (review evidence) ...")
        extract(Path(args.umls_zip), set(d["umls_cui"]), set(d["source_code"]), atoms)
    r = run_stage5(Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.stage4), Path(args.stage41), out,
                   json.loads(raw["anchor_config"]), json.loads(raw["semantic_policy"]), json.loads(raw["evidence_config"]),
                   json.loads(raw["relation_registry"]), paths, {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()},
                   ht_atoms=atoms if atoms.exists() else None)
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _evidence_correct(args) -> int:
    import hashlib
    from semgen2.evidence.stage5c import run_stage5_corrected
    from semgen2.fhir.source import BundleSource
    res = REPO_ROOT / "src" / "semgen2" / "resources"
    files = {"anchor_config": Path(args.config), "semantic_policy": res / "semantic_policy_v1.json",
             "evidence_config": Path(args.evidence_config) if args.evidence_config else res / "evidence_config_v2.json",
             "relation_registry": res / "relation_registry_v2.json"}
    raw = {k: p.read_bytes() for k, p in files.items()}
    okg = data_path("SEMGEN_OPTIMUSKG_DIR")
    paths = {"umls_index": data_path("SEMGEN_UMLS_INDEX"), "rxnorm_index": data_path("SEMGEN_RXNORM_INDEX"), "rf2": data_path("SEMGEN_RF2_DIR"),
             "optimus_nodes": okg / "nodes.parquet", "optimus_edges": okg / "edges.parquet",
             "d_items": data_path("SEMGEN_MIMIC_DICT_DIR") / "d_items.csv.gz"}
    out = Path(args.out)
    if out.exists() and any(out.glob("*.parquet")) and not args.overwrite:
        print(f"{out} already holds a run; pass --overwrite or choose another --out")
        return 2
    source = BundleSource(data_path("SEMGEN_FHIR_CODED_DIR"), folder="bundles", label="coded build")
    r = run_stage5_corrected(Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.stage4), Path(args.stage41), Path(args.stage5), out,
                             json.loads(raw["anchor_config"]), json.loads(raw["semantic_policy"]), json.loads(raw["evidence_config"]),
                             json.loads(raw["relation_registry"]), paths, {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()}, source=source,
                             prev=Path(args.prev) if args.prev else None)
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _motifs(args) -> int:
    import hashlib
    from semgen2.motifs.stage6 import run_stage6
    cfgp = Path(args.motif_config)
    raw = cfgp.read_bytes()
    out = Path(args.out)
    if out.exists() and any(out.glob("*.parquet")) and not args.overwrite:
        print(f"{out} already holds a run; pass --overwrite or choose another --out")
        return 2
    r = run_stage6(Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.stage4), Path(args.stage41), Path(args.stage5), out,
                   json.loads(raw), {"motif_config": hashlib.sha256(raw).hexdigest()}, baseline=Path(args.baseline) if args.baseline else None)
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _motif_inspect(args) -> int:
    import polars as pl
    d = Path(args.run)
    occ = pl.read_parquet(d / "motif_occurrences.parquet").filter(pl.col("config").str.starts_with(args.config))
    mot = pl.read_parquet(d / "motifs.parquet")
    if args.motif:
        m = mot.filter(pl.col("pattern_id") == args.motif).to_dicts()
        if not m:
            print("no such pattern")
            return 1
        m = m[0]
        print(f"{m['pattern_id']}  roles={m['n_clinical_roles']} connectors={m['n_connectors']} edges={m['n_edges']} configs={m['configs']}")
        labs, edges = json.loads(m["canonical_code"])
        for i, l in enumerate(labs):
            print(f"  [{i}] {l}" + (f"  ({m['role_labels'][m['clinical_roles'].index(l)]})" if l in m["clinical_roles"] else ""))
        for s, p, t in edges:
            print(f"  [{s}] -{p}-> [{t}]")
        o = occ.filter(pl.col("pattern_id") == args.motif)
        print(f"occurrences: {o.height} in {o['patient_id'].n_unique()} patients")
        for r in o.head(args.limit).iter_rows(named=True):
            print(f"  {r['occurrence_id']} {r['patient_id']} bases={r['extension_bases']} coverage={r['group_evidence_coverage']} seeds={r['n_seed_discoveries']}")
        return 0
    if args.patient:
        o = occ.filter(pl.col("patient_id") == args.patient).join(mot.select("pattern_id", "role_labels"), on="pattern_id").sort("config", "n_roles", descending=[False, True])
        print(f"{args.patient}: {o.height} motif occurrences")
        for r in o.head(args.limit).iter_rows(named=True):
            print(f"  [{r['config'][:1]}] {r['category']:<26} {r['pattern_id']} n={r['n_roles']} bases={','.join(r['extension_bases']) or '-'} cov={r['group_evidence_coverage']}")
            print(f"      {' | '.join(x or '?' for x in r['role_labels'])}")
        return 0
    s = json.loads((d / "validation_report.json").read_text())["summary"]
    for k, v in s.items():
        if k.startswith(args.config):
            print(f"{k}: occurrences={v['occurrences']} multi_role={v['multi_role_occurrences']} patterns={v['distinct_multi_role_patterns']} patients={v['patients_with_expanded_motif']}")
    return 0


def _physio(args) -> int:
    from semgen2.physio.stage7 import run_stage7
    out = Path(args.out)
    if out.exists() and any(out.glob("*.parquet")) and not args.overwrite:
        print(f"{out} already holds a run; pass --overwrite or choose another --out")
        return 2
    r = run_stage7(Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.stage4), Path(args.stage41), Path(args.stage5), Path(args.stage6), out)
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _physio_anchors(args) -> int:
    from semgen2.physio.stage7_1 import run_stage7_1
    out = Path(args.out)
    if out.exists() and any(out.glob("*.parquet")) and not args.overwrite:
        print(f"{out} already holds a run; pass --overwrite or choose another --out")
        return 2
    r = run_stage7_1(Path(args.stage1), Path(args.stage2), Path(args.stage3), Path(args.stage4), Path(args.stage41), Path(args.stage5), Path(args.stage6),
                     Path(args.stage7), out)
    for c in r["checks"]:
        print(f"  {'pass' if c['pass'] else 'FAIL'}  {c['check']}")
    print("software checks:", "PASS" if r["all_checks_pass"] else "FAIL")
    return 0 if r["all_checks_pass"] else 1


def _motif_profile(args) -> int:
    """Read-only: one patient's structural motifs (G_m) and their physiological profiles (P_m), shown separately."""
    import polars as pl
    d, s6, s5 = Path(args.run), Path(args.stage6), Path(args.stage5)
    lab = dict(pl.read_parquet(s5 / "anchor_candidates.parquet").select("anchor_key", "label").iter_rows())
    summ = pl.read_parquet(d / "motif_feature_summary.parquet").filter(pl.col("patient_id") == args.patient)
    if args.occurrence:
        summ = summ.filter(pl.col("occurrence_id") == args.occurrence)
    var = pl.read_parquet(d / "motif_feature_variables.parquet").filter(pl.col("patient_id") == args.patient)
    assoc = pl.read_parquet(d / "motif_feature_associations.parquet").filter(pl.col("patient_id") == args.patient)
    ev = {r["evidence_id"]: r for r in pl.read_parquet(d / "feature_relevance_evidence.parquet").iter_rows(named=True)}
    occ = pl.read_parquet(s6 / "motif_occurrences.parquet").filter((pl.col("config") == "F_corrected_clinical") & (pl.col("patient_id") == args.patient))
    bind = pl.read_parquet(s6 / "motif_occurrence_bindings.parquet").filter((pl.col("config") == "F_corrected_clinical") & (pl.col("patient_id") == args.patient))
    edges = pl.read_parquet(s6 / "motif_edges.parquet")
    ctx = pl.read_parquet(d / "motif_contextual_candidates.parquet").filter(pl.col("occurrence_id").is_in(summ["occurrence_id"].to_list()))
    ps = pl.read_parquet(d / "patient_motif_summary.parquet").filter(pl.col("patient_id") == args.patient).to_dicts()
    print(f"{args.patient}: {ps[0] if ps else 'not in cohort'}")
    print(f"F occurrences by category: {dict(occ.group_by('category').len().iter_rows())}")
    summ = summ.sort(pl.col("variables_with_values"), pl.col("selected_variables"), "occurrence_id", descending=[True, True, False])
    print(f"\n##### Section A: expanded structural motifs (Stage 7; {summ.height} occurrences, showing {min(summ.height, args.limit)})")
    print("      evidence categories: A condition-anchor empirical | B medication-anchor empirical | C knowledge (unavailable) | D query (unavailable) | E contextual-only")
    for s in summ.head(args.limit).iter_rows(named=True):
        o = occ.filter(pl.col("occurrence_id") == s["occurrence_id"]).row(0, named=True)
        print(f"\n=== {s['occurrence_id']}  pattern {s['pattern_id']}  root episode {s['root_episode_id']}")
        print(f"[G_m] structural motif (immutable, Stage 6 F): {s['n_roles']} roles; KG evidence {s['structural_evidence_status']} "
              f"(pairs: {s['direct_pairs']} direct, {s['inherited_pairs']} inherited, {s['bridged_other_pairs']} other)")
        b = bind.filter(pl.col("occurrence_id") == s["occurrence_id"]).sort("node_index")
        for r in b.iter_rows(named=True):
            tag = "anchor" if r["role"] in o["anchor_roles"] else ("member" if r["resource_type"] != "Encounter" else "connector")
            print(f"   [{r['node_index']}] {tag:<9} {r['resource_type']:<24} {lab.get(r['role'], r['role'] if r['resource_type'] == 'Encounter' else r['role'].split('|')[-1])}"
                  f"  ({r['bound_node']}; encounter {r['encounter_id']}; time {r['event_time_utc']})")
        for r in edges.filter(pl.col("pattern_id") == s["pattern_id"]).sort("source_index", "target_index").iter_rows(named=True):
            print(f"   edge [{r['source_index']}] -{r['predicate']}-> [{r['target_index']}]  (recorded FHIR reference)")
        print(f"   member basis: {o['member_basis_json']}")
        v = var.filter(pl.col("occurrence_id") == s["occurrence_id"])
        ctx_only = ctx.filter((pl.col("occurrence_id") == s["occurrence_id"]) & ~pl.col("selected")).height
        print(f"[P_m] physiological profile: {v.height} selected variables, {ctx_only} E. contextual-only candidate variables "
              f"({s['candidates_exact_encounter']} exact-encounter / {s['candidates_root_episode']} root-episode candidate occurrences); basis {s['temporal_basis']}")
        if v.height == 0:
            print("   no supported physiological variable (unresolved relevance; structural motif retained unchanged)")
        for r in v.iter_rows(named=True):
            print(f"   * {r['observable_key'].split('|')[-1]} {r['abstraction_type']}  [{r['availability_status']}]  scope={r['evidence_scope']}")
            for e in r["evidence_reference_ids"]:
                x = ev[e]
                print(f"       why: {_evidence_category(x)}: anchor '{lab.get(x['anchor_key'], x['anchor_key'])}' ~ state '{x['evidence_state']}' "
                      f"(smoothed lift {x.get('smoothed_lift'):.2f}, n11={x.get('n_joint')}, q_BH={x.get('q_bh'):.4f}, BY={x.get('supported_under_by')}, "
                      f"measured {x.get('measured_patients')}/unknown {x.get('measured_unknown_state_patients')}/unmeasured {x.get('unmeasured_patients')})")
            for a in assoc.filter((pl.col("occurrence_id") == s["occurrence_id"]) & (pl.col("feature_variable_id") == r["feature_variable_id"])).iter_rows(named=True):
                print(f"       value: {a['actual_feature_value']!r} (evidence state: {a['value_is_evidence_supported_state']})  {a['context_match_type']} "
                      f"enc {a['feature_encounter_id']}  t_ref {a['reference_time']}  support [{a['support_start']} .. {a['support_end']}]  "
                      f"rule {a['rule_id']}  obs {a['source_observation_ids']}  matched {a['matched_member_nodes']}")
    ext = Path(args.extended)
    if not (ext / "anchor_profile_summary.parquet").exists():
        print(f"\n(no Stage 7.1 anchor profiles at {ext})")
        return 0
    ap = pl.read_parquet(ext / "anchor_profile_summary.parquet").filter(pl.col("patient_id") == args.patient).sort("root_episode_id", "anchor_profile_id")
    av = pl.read_parquet(ext / "anchor_feature_variables.parquet").filter(pl.col("patient_id") == args.patient)
    aa = pl.read_parquet(ext / "anchor_feature_associations.parquet").filter(pl.col("patient_id") == args.patient)
    print(f"\n##### Section B: recorded disease anchor profiles (Stage 7.1; {ap.height}). ANCHOR-LEVEL PROFILES, NOT EXPANDED STRUCTURAL MOTIFS")
    for s in ap.head(args.limit).iter_rows(named=True):
        print(f"\n=== {s['anchor_profile_id']}  {s['anchor_label']}  ({s['bound_node']}; concept instance {s['concept_instance_id']})")
        print(f"   original Stage 6 status: {s['stage6_categories']} occurrences {s['stage6_occurrence_ids']} (unchanged; not a motif)")
        print(f"   recorded context: encounter {s['encounter_id']}  root episode {s['root_episode_id']}  role {s['clinical_role']}  "
              f"clinical/verification status {s['clinical_status']}/{s['verification_status']}  basis {s['temporal_basis']}")
        print(f"   {s['selected_variables']} selected variables; {s['contextual_only_variables']} E. contextual-only candidate variables "
              f"({s['candidates_exact_encounter']} exact / {s['candidates_root_episode']} root-episode candidate occurrences)")
        for r in av.filter(pl.col("anchor_profile_id") == s["anchor_profile_id"]).iter_rows(named=True):
            print(f"   * {r['observable_label']} {r['abstraction_type']}  [{r['availability_status']}]  scope={r['evidence_scope']}")
            for e in r["evidence_reference_ids"]:
                x = ev[e]
                print(f"       why: {_evidence_category(x)}: '{lab.get(x['anchor_key'], x['anchor_key'])}' ~ state '{x['evidence_state']}' (smoothed lift {x['smoothed_lift']:.2f}, "
                      f"n11={x['n_joint']}/n_anchor={x['n_anchor']}/n_feature={x['n_feature']}/n={x['n_eligible']}, q_BH={x['q_bh']:.4f}, BY={x['supported_under_by']}, "
                      f"measured {x['measured_patients']}/unknown {x['measured_unknown_state_patients']}/unmeasured {x['unmeasured_patients']})")
            for a in aa.filter((pl.col("anchor_profile_id") == s["anchor_profile_id"]) & (pl.col("feature_variable_id") == r["feature_variable_id"])).iter_rows(named=True):
                print(f"       value: {a['actual_feature_value']!r} (evidence state: {a['value_is_evidence_supported_state']})  {a['context_match_type']} enc {a['feature_encounter_id']}  "
                      f"t_ref {a['reference_time']}  support [{a['support_start']} .. {a['support_end']}]  rule {a['rule_id']}  obs {a['source_observation_ids']}")
    return 0


def _evidence_category(x: dict) -> str:
    if x["route"] == "empirical_anchor_supported":
        return "A. condition-anchor empirical" if x.get("anchor_kind") == "condition" else "B. medication-anchor empirical"
    return {"knowledge_supported": "C. knowledge-supported", "query_relevant": "D. query-supported"}.get(x["route"], x["route"])


def _kv(items: list[str] | None) -> dict[str, str]:
    out = {}
    for it in items or []:
        k, _, v = it.partition("=")
        if not v:
            raise SystemExit(f"expected NAME=VALUE, got {it!r}")
        out[k] = v
    return out


def _pipeline_run(args) -> int:
    from semgen2.pipeline.runner import load_config, run
    over: dict[str, dict] = {}
    for k, v in _kv(args.set).items():
        stage, _, key = k.partition(".")
        try:
            v = json.loads(v)
        except ValueError:
            pass
        over.setdefault(stage, {})[key] = v
    m = run(load_config(args.config), args.root, start=args.start, stop=args.stop, only=args.only, force=args.force,
            links=_kv(args.link), overrides=over)
    print(f"pipeline {'PASS' if m['passed'] else 'FAIL'}; manifest {Path(args.root) / 'pipeline_manifest.json'}")
    return 0 if m["passed"] else 1


def _pipeline_stages(args) -> int:
    from semgen2.pipeline.runner import load_config, plan, stage_dirs
    cfg = load_config(args.config)
    _, allst = plan(cfg)
    dirs = stage_dirs(cfg, Path(args.root))
    for n, st in allst.items():
        print(f"{n:18} {st.title:62} needs: {', '.join(st.requires) or '-'}  -> {dirs[n]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="semgen2")
    sub = p.add_subparsers(dest="cmd", required=True)
    rn = sub.add_parser("run", help="run the end-to-end pipeline (Stage 1 -> 7.1) from a pipeline config")
    rn.add_argument("--root", default=str(REPO_ROOT / "runs" / "pipeline"), help="directory that receives one sub-directory per stage")
    rn.add_argument("--config", help="pipeline config JSON (default: resources/pipeline_default.json)")
    rn.add_argument("--from", dest="start", help="first stage to run")
    rn.add_argument("--to", dest="stop", help="last stage to run")
    rn.add_argument("--only", nargs="*", help="run only these stages")
    rn.add_argument("--force", action="store_true", help="re-run stages that already completed")
    rn.add_argument("--link", nargs="*", metavar="STAGE=DIR", help="use an existing run directory for a stage instead of computing it")
    rn.add_argument("--set", nargs="*", metavar="STAGE.PARAM=VALUE", help="override a stage parameter (JSON values allowed)")
    rn.set_defaults(fn=_pipeline_run)
    ls = sub.add_parser("stages", help="list the registered pipeline stages (built-in and plug-ins)")
    ls.add_argument("--config")
    ls.add_argument("--root", default=str(REPO_ROOT / "runs" / "pipeline"))
    ls.set_defaults(fn=_pipeline_stages)
    a = sub.add_parser("prepare-observations", help="Stage 1: observations, series, inventory, validation report")
    a.add_argument("--out", default=str(DEFAULT_RUN))
    a.add_argument("--patients", nargs="*")
    a.add_argument("--no-original", action="store_true", help="skip the cross-check against the original export")
    a.add_argument("--expected", default=str(DEFAULT_EXPECTED) if DEFAULT_EXPECTED.is_file() else None,
                   help="JSON of independently audited counts, for reconciliation only")
    a.set_defaults(fn=_prepare)
    s = sub.add_parser("series", help="inspect a patient's observation series")
    s.add_argument("patient")
    s.add_argument("--run", default=str(DEFAULT_RUN))
    s.add_argument("--observable")
    s.add_argument("--encounter", help="encounter id prefix, or UNBOUND")
    s.add_argument("--series")
    s.add_argument("--limit", type=int, default=60)
    s.set_defaults(fn=_series)
    o = sub.add_parser("observation", help="every record of one Observation (components included)")
    o.add_argument("patient")
    o.add_argument("observation_id")
    o.add_argument("--run", default=str(DEFAULT_RUN))
    o.set_defaults(fn=_observation)
    b = sub.add_parser("bucket", help="Stage 2: normative state and magnitude bucket per numeric measurement")
    b.add_argument("--stage1", default=str(DEFAULT_RUN))
    b.add_argument("--out", default=str(DEFAULT_STAGE2))
    b.add_argument("--registry", default=None)
    b.add_argument("--compare", help="previous Stage 2 run directory to compare against")
    b.set_defaults(fn=_bucket)
    bs = sub.add_parser("buckets", help="inspect a patient's Stage 2 results")
    bs.add_argument("patient")
    bs.add_argument("--run", default=str(DEFAULT_STAGE2))
    bs.add_argument("--observable")
    bs.add_argument("--state", choices=["below", "within", "above", "unknown"])
    bs.add_argument("--reason")
    bs.add_argument("--unbound", action="store_true")
    bs.add_argument("--with-bucket", action="store_true")
    bs.add_argument("--comparator", action="store_true")
    bs.add_argument("--limit", type=int, default=20)
    bs.set_defaults(fn=_buckets)
    t3 = sub.add_parser("temporal", help="Stage 3: knowledge-based temporal abstraction")
    t3.add_argument("--stage1", default=str(DEFAULT_RUN))
    t3.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    t3.add_argument("--out", default=str(DEFAULT_STAGE3))
    t3.set_defaults(fn=_temporal)
    tl = sub.add_parser("timeline", help="inspect a patient's observation history and temporal abstractions")
    tl.add_argument("patient")
    tl.add_argument("--observable", required=True)
    tl.add_argument("--encounter")
    tl.add_argument("--series")
    tl.add_argument("--run", default=str(DEFAULT_STAGE3))
    tl.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    tl.add_argument("--limit", type=int, default=3, help="series to show")
    tl.add_argument("--rows", type=int, default=25, help="measurements per series")
    tl.set_defaults(fn=_timeline)
    an = sub.add_parser("anchors", help="Stage 4: clinical anchor identification and selection")
    an.add_argument("--stage1", default=str(DEFAULT_RUN))
    an.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    an.add_argument("--stage3", default=str(DEFAULT_STAGE3))
    an.add_argument("--out", default=str(DEFAULT_STAGE4))
    an.add_argument("--config", default=str(DEFAULT_ANCHOR_CONFIG))
    an.add_argument("--patients", nargs="*")
    an.set_defaults(fn=_anchors)
    pa = sub.add_parser("patient-anchors", help="inspect one patient's recorded concepts and anchors")
    pa.add_argument("patient")
    pa.add_argument("--run", default=str(DEFAULT_STAGE4))
    pa.add_argument("--type", help="resource type filter, e.g. Condition")
    pa.add_argument("--all", action="store_true", help="also list concepts that are not selected")
    pa.add_argument("--limit", type=int, default=4, help="instances shown per anchor")
    pa.set_defaults(fn=_patient_anchors)
    ac = sub.add_parser("anchors-correct", help="Stage 4.1: semantic eligibility, CT dictionary, OptimusKG mappings")
    ac.add_argument("--stage1", default=str(DEFAULT_RUN))
    ac.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    ac.add_argument("--stage3", default=str(DEFAULT_STAGE3))
    ac.add_argument("--stage4", default=str(DEFAULT_STAGE4))
    ac.add_argument("--out", default=str(REPO_ROOT / "runs" / "stage4_corrected"))
    ac.add_argument("--config", default=str(DEFAULT_ANCHOR_CONFIG))
    ac.set_defaults(fn=_anchors_correct)
    ev = sub.add_parser("evidence", help="Stage 5: typed OptimusKG evidence relevance, anchor connectivity and scoring")
    ev.add_argument("--stage1", default=str(DEFAULT_RUN))
    ev.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    ev.add_argument("--stage3", default=str(DEFAULT_STAGE3))
    ev.add_argument("--stage4", default=str(DEFAULT_STAGE4))
    ev.add_argument("--stage41", default=str(REPO_ROOT / "runs" / "stage4_corrected"))
    ev.add_argument("--out", default=str(REPO_ROOT / "runs" / "stage5"))
    ev.add_argument("--config", default=str(DEFAULT_ANCHOR_CONFIG))
    ev.add_argument("--umls-zip", default=os.environ.get("SEMGEN_UMLS_ZIP"), help="UMLS full-release zip, only to extract review strings")
    ev.set_defaults(fn=_evidence)
    ec = sub.add_parser("evidence-correct", help="corrected Stage 5: context candidates, mapping/role corrections, empirical and KG relevance, selection")
    ec.add_argument("--stage1", default=str(DEFAULT_RUN))
    ec.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    ec.add_argument("--stage3", default=str(DEFAULT_STAGE3))
    ec.add_argument("--stage4", default=str(DEFAULT_STAGE4))
    ec.add_argument("--stage41", default=str(REPO_ROOT / "runs" / "stage4_corrected"))
    ec.add_argument("--stage5", default=str(REPO_ROOT / "runs" / "stage5"))
    ec.add_argument("--out", default=str(REPO_ROOT / "runs" / "stage5_corrected" / "run"))
    ec.add_argument("--config", default=str(DEFAULT_ANCHOR_CONFIG))
    ec.add_argument("--overwrite", action="store_true")
    ec.add_argument("--evidence-config", help="evidence config JSON (default: evidence_config_v2.json; final correction: evidence_config_v3.json)")
    ec.add_argument("--prev", help="previous corrected run directory, read only, for the before/after comparison")
    ec.set_defaults(fn=_evidence_correct)
    mo = sub.add_parser("motifs", help="Stage 6: context-constrained, evidence-guided motif identification and construction")
    mo.add_argument("--stage1", default=str(DEFAULT_RUN))
    mo.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    mo.add_argument("--stage3", default=str(DEFAULT_STAGE3))
    mo.add_argument("--stage4", default=str(DEFAULT_STAGE4))
    mo.add_argument("--stage41", default=str(REPO_ROOT / "runs" / "stage4_corrected"))
    mo.add_argument("--stage5", default=str(REPO_ROOT / "runs" / "stage5_final" / "run"))
    mo.add_argument("--out", default=str(REPO_ROOT / "runs" / "stage6" / "run"))
    mo.add_argument("--motif-config", default=str(REPO_ROOT / "src" / "semgen2" / "resources" / "motif_config_v1.json"))
    mo.add_argument("--overwrite", action="store_true")
    mo.add_argument("--baseline", help="Stage 6 baseline run (read only) for the Stage 6.1 correction audits, e.g. runs/stage6/run")
    mo.set_defaults(fn=_motifs)
    mi = sub.add_parser("motif", help="inspect Stage 6 motifs: summary, one pattern (--motif) or one patient (--patient)")
    mi.add_argument("--run", default=str(REPO_ROOT / "runs" / "stage6" / "run"))
    mi.add_argument("--config", default="D", help="config prefix (A, B, C, D, E)")
    mi.add_argument("--motif")
    mi.add_argument("--patient")
    mi.add_argument("--limit", type=int, default=20)
    mi.set_defaults(fn=_motif_inspect)
    ph = sub.add_parser("physio", help="Stage 7: evidence-guided physiological feature association with configuration F motifs")
    ph.add_argument("--stage1", default=str(DEFAULT_RUN))
    ph.add_argument("--stage2", default=str(DEFAULT_STAGE2))
    ph.add_argument("--stage3", default=str(DEFAULT_STAGE3))
    ph.add_argument("--stage4", default=str(DEFAULT_STAGE4))
    ph.add_argument("--stage41", default=str(REPO_ROOT / "runs" / "stage4_corrected"))
    ph.add_argument("--stage5", default=str(REPO_ROOT / "runs" / "stage5_final" / "run"))
    ph.add_argument("--stage6", default=str(REPO_ROOT / "runs" / "stage6_corrected" / "run"))
    ph.add_argument("--out", default=str(REPO_ROOT / "runs" / "stage7" / "run"))
    ph.add_argument("--overwrite", action="store_true")
    ph.set_defaults(fn=_physio)
    pa7 = sub.add_parser("physio-anchors", help="Stage 7.1: anchor-level physiological profiles for recorded disease anchors without expanded motifs")
    for k, v in (("stage1", DEFAULT_RUN), ("stage2", DEFAULT_STAGE2), ("stage3", DEFAULT_STAGE3), ("stage4", DEFAULT_STAGE4),
                 ("stage41", REPO_ROOT / "runs" / "stage4_corrected"), ("stage5", REPO_ROOT / "runs" / "stage5_final" / "run"),
                 ("stage6", REPO_ROOT / "runs" / "stage6_corrected" / "run"), ("stage7", REPO_ROOT / "runs" / "stage7" / "run"),
                 ("out", REPO_ROOT / "runs" / "stage7_extended" / "run")):
        pa7.add_argument(f"--{k}", default=str(v))
    pa7.add_argument("--overwrite", action="store_true")
    pa7.set_defaults(fn=_physio_anchors)
    mp = sub.add_parser("motif-profile", help="inspect one patient's structural motifs and physiological profiles (read only)")
    mp.add_argument("--patient", required=True)
    mp.add_argument("--occurrence")
    mp.add_argument("--run", default=str(REPO_ROOT / "runs" / "stage7" / "run"))
    mp.add_argument("--stage6", default=str(REPO_ROOT / "runs" / "stage6_corrected" / "run"))
    mp.add_argument("--stage5", default=str(REPO_ROOT / "runs" / "stage5_final" / "run"))
    mp.add_argument("--extended", default=str(REPO_ROOT / "runs" / "stage7_extended" / "run"))
    mp.add_argument("--limit", type=int, default=5)
    mp.set_defaults(fn=_motif_profile)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

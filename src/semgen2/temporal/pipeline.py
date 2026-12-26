"""Stage 3 run: Stage 1 series + Stage 2 measurement evaluations -> context-restricted temporal abstractions.

Reads Stage 1 and Stage 2 outputs read-only. Writes runs/stage3/. No temporal claim is made without the rule that
licenses it; unsupported abstractions are reported per series with a reason.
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

from semgen2.observations.timefmt import parse_fhir_datetime
from semgen2.temporal import STAGE3_VERSION
from semgen2.temporal.mechanisms import (change_occurrences, classify_trend, persistence, repeated_runs,
                                         state_points, summarize, theil_sen, time_points, transitions)

VALUE_MODES = {"quantitative": "value", "continuous_quantitative": "value", "dimensionless_quantitative": "value",
               "ordinal_score": "order"}
SLOPE_SEMANTICS = {"quantitative", "continuous_quantitative", "dimensionless_quantitative"}
STATE_LABELS = ("below", "within", "above")

SERIES_COLS = ["series_id", "series_seq", "series_context", "temporal_inference_eligible", "patient_id", "encounter_id",
               "episode_id", "encounter_identifier_system", "observable_key", "observable_label", "specimen_type_key",
               "unit_normalized_key", "record_id", "observation_id", "component_index", "status", "effective_start_utc",
               "value_num", "comparator", "unit"]
S2_COLS = ["record_id", "semantics", "normative_state", "normative_reason", "reference_source_kind", "reference_rule_id",
           "reference_low", "reference_high", "reference_unit", "bucket_set_id", "bucket_label"]

REASONS = {
    "unbound_no_encounter_context": "Stage 1 series has no encounter; temporal inference is not permitted",
    "encounter_not_found": "the series' encounter is not among the patient's encounters",
    "missing_reference_time": "the encounter has no usable end instant",
    "no_measurements_in_window": "no measurement of the series lies in the context window",
    "insufficient_distinct_times": "fewer distinct measurement times than the rule requires",
    "insufficient_observation_span": "the observed span is shorter than the rule requires",
    "missing_trend_threshold": "no sourced meaningful slope threshold for this observable",
    "slope_not_applicable_for_semantics": "slopes are computed only for quantitative semantics",
    "no_exact_values": "only censored values: no exact numeric input",
    "unsupported_temporal_rule": "no sourced persistence rule for this observable and state",
    "insufficient_samples": "fewer samples than the persistence rule requires",
    "excessive_gap": "a gap between supporting observations exceeds the rule's maximum",
    "insufficient_duration": "the supported duration is shorter than the rule's minimum",
    "continuity_not_permitted": "the rule does not permit interval continuity to be inferred",
    "unknown_or_conflict_between": "an unknown or conflicting time point lies between two states",
    "incompatible_reference_definition": "the two states were derived under different reference definitions",
    "vertical_source_not_authorized": "the Stage 2 state comes from a source not enabled for Stage 3",
    "conflicting_latest_values": "measurements at the latest time disagree",
    "extreme_not_established": "a censored value may lie beyond the exact minimum or maximum",
}

FEATURE_SCHEMA = {
    "temporal_occurrence_id": pl.Utf8, "temporal_feature_id": pl.Utf8, "patient_id": pl.Utf8, "series_id": pl.Utf8,
    "encounter_id": pl.Utf8, "episode_id": pl.Utf8, "observable_key": pl.Utf8, "observable_label": pl.Utf8,
    "semantics": pl.Utf8, "abstraction_type": pl.Utf8, "abstraction_value": pl.Utf8, "context_id": pl.Utf8,
    "reference_time": pl.Datetime("us", "UTC"), "window_start": pl.Datetime("us", "UTC"),
    "window_end": pl.Datetime("us", "UTC"), "support_start": pl.Datetime("us", "UTC"),
    "support_end": pl.Datetime("us", "UTC"), "n_supporting_measurements": pl.Int32, "n_supporting_times": pl.Int32,
    "window_distinct_times": pl.Int32, "coverage": pl.Float64, "rule_id": pl.Utf8, "rule_version": pl.Utf8,
    "rule_kind": pl.Utf8, "evidence_source": pl.Utf8, "evidence": pl.Utf8, "classification_status": pl.Utf8,
    "supporting_record_ids": pl.List(pl.Utf8), "supporting_stage2_occurrences": pl.List(pl.Utf8),
    "source_observation_ids": pl.List(pl.Utf8), "detail_json": pl.Utf8,
    "registry_version": pl.Utf8, "temporal_version": pl.Utf8, "stage3_version": pl.Utf8,
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _instant(raw: str | None) -> datetime | None:
    t = parse_fhir_datetime(raw)
    return t.utc if t.precision == "instant" else None


class Rules:
    """Resolved temporal section of the observable registry."""

    def __init__(self, raw_registry: dict):
        self.registry_version = raw_registry["version"]
        self.t = raw_registry["temporal"]
        self.version = self.t["version"]
        self.context = self.t["contexts"]["CTX-ENC-RETRO-1"]
        self.eligible_sources = set(self.t["eligible_vertical_sources"]["use"])
        self.comp = self.t["computational_rules"]
        self.change = self.t["change_rules"]
        self.trend = {r["observable_key"]: r for r in self.t["trend_thresholds"]}
        self.persist = {(r["observable_key"], r["state"]): r for r in self.t["persistence_rules"]}
        self.bucket_order = {sid: [b["label"] for b in bs["buckets"]] for sid, bs in raw_registry["bucket_sets"].items()}
        self.sources = raw_registry["sources"]
        for r in self.t["trend_thresholds"]:
            for k in ("rule_id", "observable_key", "unit_key", "slope_threshold_per_day", "min_distinct_times",
                      "min_span_hours", "source"):
                if k not in r:
                    raise ValueError(f"trend threshold {r.get('rule_id')} lacks {k}")
        for r in self.t["persistence_rules"]:
            for k in ("rule_id", "observable_key", "state", "min_samples", "max_gap_hours", "min_duration_hours", "source"):
                if k not in r:
                    raise ValueError(f"persistence rule {r.get('rule_id')} lacks {k}")
            if r.get("allow_interpolation") and not r.get("interpolation_source"):
                raise ValueError(f"persistence rule {r['rule_id']} permits interpolation without a source")


def _occ_id(*parts) -> str:
    return "TF-" + hashlib.sha1("\x1f".join(map(str, parts)).encode()).hexdigest()[:20]


class SeriesEvaluator:
    def __init__(self, rules: Rules, encounters: dict[tuple[str, str], dict]):
        self.r = rules
        self.enc = encounters

    def _measure(self, row: dict) -> dict:
        src_ok = row["reference_source_kind"] in self.r.eligible_sources
        state = row["normative_state"] if row["normative_state"] != "unknown" and src_ok else "unknown"
        if row["normative_state"] != "unknown" and not src_ok:
            reason = "vertical_source_not_authorized"
        else:
            reason = row["normative_reason"]
        ref = (row["reference_rule_id"], row["reference_low"], row["reference_high"], row["reference_unit"]) \
            if state != "unknown" else None
        order = self.r.bucket_order.get(row["bucket_set_id"] or "", [])
        return {"record_id": row["record_id"], "observation_id": row["observation_id"], "t": row["effective_start_utc"],
                "value_num": row["value_num"], "comparator": row["comparator"], "status": row["status"],
                "state": state, "state_reason": reason, "ref": ref, "bucket": row["bucket_label"],
                "bucket_set": row["bucket_set_id"],
                "bucket_index": order.index(row["bucket_label"]) if row["bucket_label"] in order else None}

    def evaluate(self, rows: list[dict]) -> tuple[dict, list[dict]]:
        rows = sorted(rows, key=lambda r: (r["effective_start_utc"], r["record_id"]))
        first = rows[0]
        ev = {k: first[k] for k in ("series_id", "patient_id", "encounter_id", "episode_id", "encounter_identifier_system",
                                    "observable_key", "observable_label", "specimen_type_key", "unit_normalized_key",
                                    "series_context")}
        ev["n_records"] = len(rows)
        ev["semantics"] = first["semantics"]
        ev["temporal_inference_eligible_stage1"] = first["temporal_inference_eligible"]
        identity = {(r["patient_id"], r["encounter_id"], r["observable_key"], r["specimen_type_key"],
                     r["unit_normalized_key"]) for r in rows}
        ev["identity_consistent"] = len(identity) == 1
        if not first["temporal_inference_eligible"] or first["encounter_id"] is None:
            ev.update(context_status="ineligible", context_reason="unbound_no_encounter_context")
            return ev, []
        enc = self.enc.get((first["patient_id"], first["encounter_id"]))
        if enc is None:
            ev.update(context_status="ineligible", context_reason="encounter_not_found")
            return ev, []
        start, end = _instant(enc["period_start"]), _instant(enc["period_end"])
        ev.update(reference_time=end, window_start=start, window_end=end, context_id="CTX-ENC-RETRO-1",
                  encounter_class=enc["klass"])
        if end is None or start is None:
            ev.update(context_status="ineligible", context_reason="missing_reference_time")
            return ev, []
        allowed = set(self.r.context["allowed_status"])
        meas, before, after, status_ex = [], 0, 0, 0
        for r in rows:
            if r["status"] not in allowed:
                status_ex += 1
            elif r["effective_start_utc"] < start:
                before += 1
            elif r["effective_start_utc"] > end:
                after += 1
            else:
                meas.append(self._measure(r))
        ev.update(n_in_window=len(meas), n_before_window=before, n_after_window=after, n_status_excluded=status_ex)
        if not meas:
            ev.update(context_status="eligible", context_reason="no_measurements_in_window")
            return ev, []
        ev.update(context_status="eligible", context_reason=None)
        return ev, self._abstract(ev, meas)

    # -- abstractions -------------------------------------------------------------------------------------------------
    def _feature(self, ev, meas_ids, atype, value, rule_id, rule_kind, source, evidence, n_window_times, detail=None,
                 stage2_kind=None, rule_version="1.0.0", occurrence_key=None) -> dict:
        by_id = {m["record_id"]: m for m in self._window}
        ms = sorted((by_id[i] for i in dict.fromkeys(meas_ids)), key=lambda m: (m["t"], m["record_id"]))
        times = sorted({m["t"] for m in ms})
        return {
            "temporal_occurrence_id": _occ_id(ev["series_id"], ev["context_id"], atype, value, rule_id,
                                              occurrence_key or (ms[0]["record_id"], ms[-1]["record_id"])),
            "temporal_feature_id": f"{ev['observable_key']}::{atype}::{value}",
            "patient_id": ev["patient_id"], "series_id": ev["series_id"], "encounter_id": ev["encounter_id"],
            "episode_id": ev["episode_id"], "observable_key": ev["observable_key"],
            "observable_label": ev["observable_label"], "semantics": ev["semantics"], "abstraction_type": atype,
            "abstraction_value": value, "context_id": ev["context_id"], "reference_time": ev["reference_time"],
            "window_start": ev["window_start"], "window_end": ev["window_end"], "support_start": times[0],
            "support_end": times[-1], "n_supporting_measurements": len(ms), "n_supporting_times": len(times),
            "window_distinct_times": n_window_times, "coverage": round(len(times) / n_window_times, 6),
            "rule_id": rule_id, "rule_version": rule_version, "rule_kind": rule_kind, "evidence_source": source,
            "evidence": evidence, "classification_status": "definitive",
            "supporting_record_ids": [m["record_id"] for m in ms],
            "supporting_stage2_occurrences": [f"{m['record_id']}|{stage2_kind}" for m in ms] if stage2_kind else [],
            "source_observation_ids": sorted({m["observation_id"] for m in ms}),
            "detail_json": json.dumps(detail, sort_keys=True, default=str) if detail else None,
            "registry_version": self.r.registry_version, "temporal_version": self.r.version,
            "stage3_version": STAGE3_VERSION,
        }

    def _abstract(self, ev: dict, meas: list[dict]) -> list[dict]:
        self._window = sorted(meas, key=lambda m: (m["t"], m["record_id"]))
        sem = ev["semantics"]
        mode = VALUE_MODES.get(sem, "count")
        s = summarize(meas, mode)
        ev.update({k: v for k, v in s.items() if not k.endswith("_records")})
        ev["summary_mode"] = mode
        nwt = s["n_distinct_times"]
        feats: list[dict] = []
        # trend (Theil-Sen descriptive slope; semantic class only with a sourced threshold)
        if sem in SLOPE_SEMANTICS:
            n_exact_times = len({m["t"] for m in meas if m["value_num"] is not None and m["comparator"] is None})
            slope, pairs, why = theil_sen(meas)
            if why and n_exact_times == 0:
                why = "no_exact_values"
            ev.update(slope_per_day=None if slope is None else round(slope, 9), slope_pairs=pairs, slope_reason=why,
                      slope_unit=f"{(ev['unit_normalized_key'] or '(no unit)').rsplit('|', 1)[-1]}/day")
            rule = self.r.trend.get(ev["observable_key"])
            trend, treason = classify_trend(slope, n_exact_times, s["span_hours"], rule)
            ev.update(trend=trend, trend_reason=treason, trend_rule=rule["rule_id"] if rule else None)
            if trend:
                feats.append(self._feature(ev, [m["record_id"] for m in meas if m["comparator"] is None],
                                           "trend", trend, rule["rule_id"], "clinical", rule["source"], "observed", nwt,
                                           {"slope_per_day": slope, "threshold": rule["slope_threshold_per_day"]}))
        else:
            ev.update(slope_per_day=None, slope_pairs=0, slope_unit=None, slope_reason="slope_not_applicable_for_semantics",
                      trend=None, trend_reason="slope_not_applicable_for_semantics", trend_rule=None)
        # window-level vertical abstraction: each measurement keeps its own Stage 2 state
        feats += self._window_vertical(ev, meas, s, nwt)
        # normative and magnitude sequences
        reasons = Counter()
        for kind, s2kind in (("normative", "normative_state"), ("magnitude", "magnitude_bucket")):
            pts = state_points(meas, kind)
            ev[f"{kind}_time_points"] = dict(Counter(p["state"] if kind == "normative" or p["state"] in ("unknown", "conflict")
                                                     else "bucket" for p in pts))
            for run in repeated_runs(pts, self.r.comp["HZ-REPEATED-1"]["min_distinct_times"]):
                ids = [i for p in run for i in p["records"]]
                st = run[0]["state"]
                feats.append(self._feature(ev, ids, f"repeated_observed_{kind}", st, "HZ-REPEATED-1", "computational",
                                           "computational definition", "observed", nwt,
                                           {"distinct_times": len(run), "reference": run[0]["ref"]}, s2kind))
                rule = self.r.persist.get((ev["observable_key"], st)) if kind == "normative" else None
                sustained, why = persistence(run, rule)
                reasons[f"persistence:{why}"] += 1
                if sustained:
                    feats.append(self._feature(ev, ids, "sustained_normative_state", st, rule["rule_id"], "clinical",
                                               rule["source"], "inferred_by_rule", nwt, sustained, s2kind,
                                               rule.get("rule_version", "1.0.0")))
            found, rej = transitions(pts)
            for k, v in rej.items():
                reasons[f"{kind}_transition:{k}"] += v
            for a, b in found:
                if kind == "magnitude":
                    direction = "up" if (b["bucket_index"] or 0) > (a["bucket_index"] or 0) else "down"
                    value = f"{a['state']} -> {b['state']}"
                    detail = {"bucket_set": a["ref"], "direction": direction}
                    rid = "PAT-MAG-TRANSITION-1"
                else:
                    value, detail, rid = f"{a['state']} -> {b['state']}", {"reference": a["ref"]}, "PAT-NORM-TRANSITION-1"
                detail["separation_hours"] = round((b["t"] - a["t"]).total_seconds() / 3600, 6)
                feats.append(self._feature(ev, a["records"] + b["records"], f"observed_{kind}_transition", value, rid,
                                           "computational", "computational definition", "observed", nwt, detail, s2kind,
                                           occurrence_key=(a["records"][0], b["records"][0])))
        # clinically sourced change rules
        ev["change_rules_evaluated"] = []
        for rule in self.r.change:
            if (rule["observable_key"], rule["specimen_type_key"], rule["unit_key"]) != \
                    (ev["observable_key"], ev["specimen_type_key"], ev["unit_normalized_key"]):
                continue
            occ = change_occurrences(meas, rule)
            ev["change_rules_evaluated"].append(f"{rule['rule_id']}:{len(occ)}")
            for o in occ:
                feats.append(self._feature(ev, [o["baseline"]["record_id"], o["record"]["record_id"]], "meaningful_change",
                                           rule["value_label"], rule["rule_id"], "clinical", rule["source"], "observed", nwt,
                                           {"baseline_value": o["baseline"]["value_num"], "value": o["record"]["value_num"],
                                            "difference": o["difference"], "threshold": rule["threshold"],
                                            "interval_hours": rule["interval_hours"]},
                                           rule_version=rule["rule_version"], occurrence_key=o["record"]["record_id"]))
        ev["rejections"] = dict(reasons)
        ev["n_features"] = len(feats)
        return feats

    def _window_vertical(self, ev, meas, s, nwt) -> list[dict]:
        out, why = [], {}
        tps = time_points(meas)
        last = tps[-1].records
        targets = {"latest": [m["record_id"] for m in last]}
        if s.get("last_ambiguous"):
            why["latest"] = "conflicting_latest_values"
            targets.pop("latest")
        if ev["summary_mode"] == "value":
            for k in ("min", "max"):
                if s.get(f"{k}_value") is None:
                    why[k] = "extreme_not_established" if s.get(f"{k}_status", "").startswith("censored") else s.get(f"{k}_status")
                else:
                    targets[k] = s[f"{k}_records"]
        by_id = {m["record_id"]: m for m in meas}
        for which, ids in targets.items():
            ms = [by_id[i] for i in ids]
            states = {(m["state"], m["ref"]) for m in ms}
            if len(states) == 1 and next(iter(states))[0] != "unknown":
                st = next(iter(states))[0]
                out.append(self._feature(ev, ids, f"normative_state_at_{which}", st, "WV-WINDOW-STATE-1", "computational",
                                         "computational definition", "observed", nwt, {"reference": ms[0]["ref"]},
                                         "normative_state"))
            buckets = {(m["bucket"], m["bucket_set"]) for m in ms}
            if len(buckets) == 1 and next(iter(buckets))[0] is not None:
                b, bs = next(iter(buckets))
                out.append(self._feature(ev, ids, f"magnitude_bucket_at_{which}", b, "WV-WINDOW-STATE-1", "computational",
                                         "computational definition", "observed", nwt, {"bucket_set": bs},
                                         "magnitude_bucket"))
        ev["window_vertical_unavailable"] = why or None
        return out


def _load(stage1: Path, stage2: Path) -> tuple[pl.DataFrame, dict]:
    s = pl.read_parquet(stage1 / "observation_series.parquet", columns=SERIES_COLS)
    b = pl.read_parquet(stage2 / "measurement_buckets.parquet", columns=S2_COLS)
    df = s.join(b, on="record_id", how="left")
    enc = {(r["patient_id"], r["encounter_id"]): r for r in pl.read_parquet(stage1 / "encounters.parquet").iter_rows(named=True)}
    return df, enc


def evaluate_all(df: pl.DataFrame, rules: Rules, enc: dict) -> tuple[list[dict], list[dict]]:
    se = SeriesEvaluator(rules, enc)
    evals, feats = [], []
    for part in df.sort(["series_id", "effective_start_utc", "record_id"]).partition_by("series_id", maintain_order=True):
        ev, fs = se.evaluate(part.to_dicts())
        evals.append(ev)
        feats += fs
    evals.sort(key=lambda e: e["series_id"])
    feats.sort(key=lambda f: f["temporal_occurrence_id"])
    return evals, feats


EVAL_JSON = ("rejections", "change_rules_evaluated", "window_vertical_unavailable", "normative_time_points",
             "magnitude_time_points")


def _eval_frame(evals: list[dict]) -> pl.DataFrame:
    rows = []
    for e in evals:
        r = dict(e)
        for k in EVAL_JSON:
            r[k] = json.dumps(r.get(k), sort_keys=True) if r.get(k) is not None else None
        rows.append(r)
    keys = sorted({k for r in rows for k in r})
    return pl.DataFrame([{k: r.get(k) for k in keys} for r in rows], infer_schema_length=None).select(
        ["series_id", *[k for k in keys if k != "series_id"]]).sort("series_id")


def _content_hash(evals, feats) -> str:
    h = hashlib.sha256()
    for e in evals:
        h.update(json.dumps(e, sort_keys=True, default=str).encode())
    for f in feats:
        h.update(json.dumps(f, sort_keys=True, default=str).encode())
    return h.hexdigest()


def _dist(values) -> dict:
    return {str(k): int(v) for k, v in sorted(Counter(values).items(), key=lambda kv: (-kv[1], str(kv[0])))}


def recheck_slopes(df: pl.DataFrame, ev: pl.DataFrame, n: int = 400) -> dict:
    """Independent Theil-Sen recheck (polars cross join) on a deterministic sample of series with slopes."""
    with_slope = ev.filter(pl.col("slope_per_day").is_not_null()).select("series_id", "slope_per_day", "window_start", "window_end")
    ids = sorted(with_slope["series_id"].to_list())
    random.Random(3).shuffle(ids)
    sample = with_slope.filter(pl.col("series_id").is_in(ids[:n]))
    m = df.filter(pl.col("series_id").is_in(ids[:n]) & pl.col("comparator").is_null() & pl.col("value_num").is_not_null()) \
          .join(sample.select("series_id", "window_start", "window_end"), on="series_id") \
          .filter((pl.col("effective_start_utc") >= pl.col("window_start")) & (pl.col("effective_start_utc") <= pl.col("window_end"))
                  & pl.col("status").is_in(["final", "amended", "corrected"])) \
          .select("series_id", t=pl.col("effective_start_utc").dt.epoch("us"), x="value_num")
    pairs = m.join(m, on="series_id", suffix="_k").filter(pl.col("t") > pl.col("t_k")) \
             .with_columns(s=(pl.col("x") - pl.col("x_k")) / ((pl.col("t") - pl.col("t_k")) / 86_400_000_000))
    med = pairs.group_by("series_id").agg(pl.col("s").median().alias("recheck"))
    j = sample.join(med, on="series_id", how="left")
    bad = j.filter((pl.col("recheck").is_null()) | ((pl.col("recheck") - pl.col("slope_per_day")).abs() > 1e-6))
    return {"series_checked": sample.height, "mismatches": bad.height}


def run_stage3(stage1: Path, stage2: Path, out_dir: Path, raw_registry: dict, registry_sha: str, log=print) -> dict:
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    watched = sorted(p for d in (stage1, stage2) for p in d.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    rules = Rules(raw_registry)
    df, enc = _load(stage1, stage2)
    log(f"stage 3: {df['series_id'].n_unique():,} series, {df.height:,} measurements")
    evals, feats = evaluate_all(df, rules, enc)
    shuffled = df.sample(fraction=1.0, shuffle=True, seed=11)
    evals2, feats2 = evaluate_all(shuffled, rules, enc)
    det = {"content_hash_run1": _content_hash(evals, feats), "content_hash_run2_shuffled_input": _content_hash(evals2, feats2)}
    det["identical"] = det["content_hash_run1"] == det["content_hash_run2_shuffled_input"]

    ev = _eval_frame(evals)
    ft = pl.DataFrame(feats, schema=FEATURE_SCHEMA, orient="row") if feats else pl.DataFrame(schema=FEATURE_SCHEMA)
    ev.write_parquet(out_dir / "series_evaluation.parquet")
    ft.write_parquet(out_dir / "temporal_features.parquet")
    (out_dir / "temporal_registry.json").write_text(json.dumps({
        "registry_id": raw_registry["registry_id"], "registry_version": raw_registry["version"], "registry_sha256": registry_sha,
        "equation_8_elements": raw_registry["equation_8_elements"], "temporal": raw_registry["temporal"],
        "sources": {k: v for k, v in raw_registry["sources"].items()
                    if k in {"SRC-KDIGO-AKI-2012", "SRC-MIMIC-CODE-KDIGO"}},
        "bucket_sets_used_for_magnitude_sequences": sorted(raw_registry["bucket_sets"]), "reason_codes": REASONS},
        indent=2))
    cov = coverage(ev, ft)
    cov.write_csv(out_dir / "temporal_coverage.csv")
    pts = patient_table(ev, ft)
    pts.write_csv(out_dir / "patient_summary.csv")

    # -- checks -------------------------------------------------------------------------------------------------------
    s1_series = df["series_id"].n_unique()
    elig = ev.filter(pl.col("context_status") == "eligible")
    unbound = ev.filter(pl.col("series_context") == "unbound")
    ft_series = ft.join(ev.select("series_id", "series_context"), on="series_id", how="left")
    exploded = ft.select("temporal_occurrence_id", "series_id", "support_start", "support_end", "window_start", "window_end",
                         "reference_time", "supporting_record_ids").explode("supporting_record_ids")
    trace = exploded.join(df.select(pl.col("record_id").alias("supporting_record_ids"), pl.col("series_id").alias("rec_series"),
                                    "effective_start_utc", "comparator"), on="supporting_record_ids", how="left")
    trace_bad = trace.filter(pl.col("rec_series").is_null() | (pl.col("rec_series") != pl.col("series_id"))).height
    window_bad = trace.filter((pl.col("effective_start_utc") < pl.col("window_start"))
                              | (pl.col("effective_start_utc") > pl.col("window_end"))
                              | (pl.col("effective_start_utc") > pl.col("reference_time"))).height
    censor_in_numeric = trace.join(ft.select("temporal_occurrence_id", "abstraction_type"), on="temporal_occurrence_id") \
        .filter(pl.col("abstraction_type").is_in(["meaningful_change", "trend"]) & pl.col("comparator").is_not_null()).height
    rule_ids = set(rules.comp) | set(raw_registry["temporal"]["patterns"]) | {r["rule_id"] for r in rules.change} \
        | {r["rule_id"] for r in raw_registry["temporal"]["trend_thresholds"]} | {r["rule_id"] for r in raw_registry["temporal"]["persistence_rules"]}
    after = {str(p): _sha(p) for p in watched}
    slope_check = recheck_slopes(df, ev)
    occ_unique = ft["temporal_occurrence_id"].n_unique() == ft.height
    records_total = int(ev["n_records"].sum())
    sustained = ft.filter(pl.col("abstraction_type") == "sustained_normative_state").height
    trend_feats = ft.filter(pl.col("abstraction_type") == "trend").height
    mayo_leak = ft.explode("supporting_record_ids").join(
        df.select(pl.col("record_id").alias("supporting_record_ids"), "reference_source_kind"), on="supporting_record_ids") \
        .filter(pl.col("abstraction_type").str.contains("normative") & (pl.col("reference_source_kind") == "mayo")).height
    checks = {
        "all_series_accounted": ev.height == s1_series,
        "all_records_accounted": records_total == df.height,
        "unbound_all_excluded": unbound.filter(pl.col("context_reason") != "unbound_no_encounter_context").height == 0
                                and unbound.height == df.filter(pl.col("series_context") == "unbound")["series_id"].n_unique(),
        "no_unbound_features": ft_series.filter(pl.col("series_context") == "unbound").height == 0,
        "no_cross_series_support": trace_bad == 0,
        "support_within_window_and_reference_time": window_bad == 0,
        "no_censored_in_numeric_abstractions": censor_in_numeric == 0,
        "slopes_recheck_independently": slope_check["mismatches"] == 0,
        "occurrence_ids_unique": occ_unique,
        "only_registered_rules": set(ft["rule_id"].unique().to_list()) <= rule_ids,
        "no_unsupported_trend_or_persistence": (trend_feats == 0 or bool(rules.trend)) and (sustained == 0 or bool(rules.persist)),
        "unauthorized_vertical_sources_not_used": mayo_leak == 0,
        "stage1_stage2_artifacts_unchanged": before == after,
        "deterministic": det["identical"],
        "identity_consistent": bool(ev["identity_consistent"].all()),
    }
    rej = Counter()
    for r in evals:
        for k, v in (r.get("rejections") or {}).items():
            rej[k] += v
    report = {
        "stage": "stage3-kbta", "stage3_version": STAGE3_VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": {"stage1_dir": str(stage1), "stage2_dir": str(stage2), "artifact_sha256": before,
                   "registry_version": raw_registry["version"], "temporal_version": rules.version, "registry_sha256": registry_sha,
                   "eligible_vertical_sources": sorted(rules.eligible_sources)},
        "counts": {
            "patients": df["patient_id"].n_unique(), "series_total": ev.height, "measurements_total": records_total,
            "context_eligible": elig.height, "context_ineligible": ev.height - elig.height,
            "context_reasons": _dist(ev["context_reason"].fill_null("eligible").to_list()),
            "eligible_with_measurements_in_window": elig.filter(pl.col("context_reason").is_null()).height,
            "measurements_in_window": int(elig["n_in_window"].fill_null(0).sum()),
            "measurements_before_window": int(elig["n_before_window"].fill_null(0).sum()),
            "measurements_after_window": int(elig["n_after_window"].fill_null(0).sum()),
            "measurements_status_excluded": int(elig["n_status_excluded"].fill_null(0).sum()),
            "series_with_numeric_summary": elig.filter(pl.col("summary_mode") == "value").height,
            "series_with_order_summary": elig.filter(pl.col("summary_mode") == "order").height,
            "series_count_only": elig.filter(pl.col("summary_mode") == "count").height,
            "series_with_descriptive_slope": elig.filter(pl.col("slope_per_day").is_not_null()).height,
            "series_with_semantic_trend": elig.filter(pl.col("trend").is_not_null()).height,
            "series_with_features": ft["series_id"].n_unique(),
            "series_eligible_without_features": elig.filter(pl.col("n_features").fill_null(0) == 0).height,
            "temporal_feature_occurrences": ft.height, "distinct_temporal_feature_concepts": ft["temporal_feature_id"].n_unique(),
        },
        "features_by_type": _dist(ft["abstraction_type"].to_list()),
        "series_by_feature_type": {t: g["series_id"].n_unique() for (t,), g in sorted(ft.group_by("abstraction_type"), key=lambda x: x[0])},
        "feature_values": {t: _dist(g["abstraction_value"].to_list()) for (t,), g in sorted(ft.group_by("abstraction_type"), key=lambda x: x[0])},
        "trend": {"slope_estimable": elig.filter(pl.col("slope_per_day").is_not_null()).height,
                  "trend_classes": _dist(elig["trend"].drop_nulls().to_list()),
                  "trend_reasons": _dist(elig["trend_reason"].drop_nulls().to_list()),
                  "slope_reasons": _dist(elig["slope_reason"].drop_nulls().to_list())},
        "rejections": dict(sorted(rej.items())),
        "change_rules": {r["rule_id"]: {"series_evaluated": int(elig["change_rules_evaluated"].fill_null("").str.contains(r["rule_id"]).sum()),
                                        "occurrences": ft.filter(pl.col("rule_id") == r["rule_id"]).height,
                                        "series_with_occurrence": ft.filter(pl.col("rule_id") == r["rule_id"])["series_id"].n_unique()}
                         for r in rules.change},
        "interpolation": {"active_rules": sum(1 for r in raw_registry["temporal"]["persistence_rules"] if r.get("allow_interpolation")),
                          "occurrences": sustained},
        "window_vertical_unavailable": _dist([k + ":" + v for e in evals for k, v in (e.get("window_vertical_unavailable") or {}).items()]),
        "slope_recheck": slope_check, "determinism": det, "checks": checks, "software_pass": all(checks.values()),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    (out_dir / "stage3_validation.md").write_text(render(report))
    return report


def coverage(ev: pl.DataFrame, ft: pl.DataFrame) -> pl.DataFrame:
    by_type = ft.group_by("observable_key", "abstraction_type").agg(pl.col("series_id").n_unique().alias("n")) \
        .pivot(on="abstraction_type", index="observable_key", values="n") if ft.height else pl.DataFrame({"observable_key": []})
    base = ev.group_by("observable_key").agg(
        observable_label=pl.col("observable_label").first(), semantics=pl.col("semantics").first(),
        series=pl.len(), measurements=pl.col("n_records").sum(),
        eligible_series=(pl.col("context_status") == "eligible").sum(),
        unbound_series=(pl.col("context_reason") == "unbound_no_encounter_context").sum(),
        summary_series=pl.col("summary_mode").is_not_null().sum(),
        slope_series=pl.col("slope_per_day").is_not_null().sum(),
        trend_series=pl.col("trend").is_not_null().sum(),
        top_trend_reason=pl.col("trend_reason").drop_nulls().mode().sort().first(),
        series_with_features=(pl.col("n_features").fill_null(0) > 0).sum(),
    )
    by_type = by_type.select(["observable_key", *sorted(c for c in by_type.columns if c != "observable_key")])
    return base.join(by_type, on="observable_key", how="left").sort(["measurements", "observable_key"], descending=[True, False])


def patient_table(ev: pl.DataFrame, ft: pl.DataFrame) -> pl.DataFrame:
    p = ev.group_by("patient_id").agg(
        encounter_bound_series=(pl.col("series_context") != "unbound").sum(),
        unbound_series=(pl.col("series_context") == "unbound").sum(),
        series_with_features=(pl.col("n_features").fill_null(0) > 0).sum())
    f = ft.group_by("patient_id").agg(temporal_feature_occurrences=pl.len(),
                                      repeated_states=pl.col("abstraction_type").str.starts_with("repeated").sum(),
                                      transitions=pl.col("abstraction_type").str.ends_with("transition").sum(),
                                      window_states=pl.col("abstraction_type").str.contains("_at_").sum(),
                                      meaningful_changes=(pl.col("abstraction_type") == "meaningful_change").sum(),
                                      trends=(pl.col("abstraction_type") == "trend").sum(),
                                      sustained=(pl.col("abstraction_type") == "sustained_normative_state").sum())
    return p.join(f, on="patient_id", how="left").fill_null(0).sort("patient_id")


def render(r: dict) -> str:
    c = r["counts"]

    def tbl(d):
        return "\n".join(["| value | n |", "|---|---:|"] + [f"| {k} | {v:,} |" for k, v in d.items()])
    out = [f"# Stage 3 validation — {r['stage3_version']}", "",
           f"Registry v{r['inputs']['registry_version']} (temporal v{r['inputs']['temporal_version']}); "
           f"eligible Stage 2 sources: {', '.join(r['inputs']['eligible_vertical_sources'])}.", "",
           f"**Software checks: {'PASS' if r['software_pass'] else 'FAIL'}**", "", "| check | result |", "|---|---|"]
    out += [f"| {k} | {'pass' if v else 'FAIL'} |" for k, v in r["checks"].items()]
    out += ["", "## Counts", "", tbl({k: v for k, v in c.items() if isinstance(v, int)}),
            "", "## Features by type", "", tbl(r["features_by_type"]),
            "", "## Trend", "", f"- slope estimable: {r['trend']['slope_estimable']:,}",
            f"- semantic trend classes: {r['trend']['trend_classes'] or 'none (no sourced threshold)'}",
            "", tbl(r["trend"]["trend_reasons"]),
            "", "## Rejections", "", tbl(r["rejections"]),
            "", "## Change rules", ""]
    out += [f"- {k}: {v}" for k, v in r["change_rules"].items()]
    out += ["", f"Interpolation: {r['interpolation']['active_rules']} active rules, {r['interpolation']['occurrences']} occurrences.",
            "", "Software correctness is separate from clinical-rule coverage: computational features describe recorded "
            "observations only; clinical temporal meaning exists only where a sourced rule is active."]
    return "\n".join(out) + "\n"

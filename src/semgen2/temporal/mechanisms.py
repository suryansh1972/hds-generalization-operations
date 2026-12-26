"""KBTA mechanisms over one series' in-window measurements (spec §3.4). Pure functions, no I/O.

A measurement is a dict with at least: record_id, t (aware datetime), value_num, comparator, and, for state-based
mechanisms, ``state`` (below|within|above|unknown), ``ref`` (reference-definition key or None), ``bucket``,
``bucket_set``, ``bucket_index``. Measurements sharing a timestamp form one *time point*: they are all kept, but
count once as a distinct time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

DAY = 86400.0
DEFINITIVE = ("below", "within", "above")


def exact(m: dict) -> bool:
    return m.get("value_num") is not None and m.get("comparator") is None


@dataclass
class TimePoint:
    t: datetime
    records: list[dict] = field(default_factory=list)


def time_points(meas: list[dict]) -> list[TimePoint]:
    pts: dict[datetime, TimePoint] = {}
    for m in sorted(meas, key=lambda m: (m["t"], m["record_id"])):
        pts.setdefault(m["t"], TimePoint(m["t"])).records.append(m)
    return [pts[t] for t in sorted(pts)]


# -- descriptive summaries --------------------------------------------------------------------------------------------
def _endpoint(tp: TimePoint) -> dict:
    """Value at a time point; ambiguous when records there disagree (no arbitrary choice)."""
    vals = {(m["comparator"], m["value_num"]) for m in tp.records}
    if len(vals) > 1:
        return {"value": None, "comparator": None, "ambiguous": True, "records": [m["record_id"] for m in tp.records]}
    (c, v), = vals
    return {"value": v, "comparator": c, "ambiguous": False, "records": [m["record_id"] for m in tp.records]}


def summarize(meas: list[dict], mode: str) -> dict:
    """mode: 'value' (quantitative), 'order' (ordinal: no gap-free arithmetic beyond order), 'count' (no values)."""
    pts = time_points(meas)
    out = {"n_measurements": len(meas), "n_valid_numeric": sum(1 for m in meas if m.get("value_num") is not None),
           "n_distinct_times": len(pts), "n_repeated_time_records": len(meas) - len(pts),
           "n_censored": sum(1 for m in meas if m.get("comparator")),
           "first_time": pts[0].t if pts else None, "last_time": pts[-1].t if pts else None,
           "span_hours": round((pts[-1].t - pts[0].t).total_seconds() / 3600, 6) if pts else None}
    gaps = [(b.t - a.t).total_seconds() / 3600 for a, b in zip(pts, pts[1:])]
    out.update(gap_min_hours=round(min(gaps), 6) if gaps else None, gap_max_hours=round(max(gaps), 6) if gaps else None,
               gap_median_hours=round(median(gaps), 6) if gaps else None)
    if mode == "count" or not pts:
        return out
    first, last = _endpoint(pts[0]), _endpoint(pts[-1])
    out.update(first_value=first["value"], first_comparator=first["comparator"], first_ambiguous=first["ambiguous"],
               last_value=last["value"], last_comparator=last["comparator"], last_ambiguous=last["ambiguous"])
    ex = [m for m in meas if exact(m)]
    if not ex:
        out.update(min_value=None, max_value=None, min_status="no_exact_values", max_status="no_exact_values")
        return out
    lo, hi = min(m["value_num"] for m in ex), max(m["value_num"] for m in ex)
    # a censored value may lie beyond the exact extremes: then that extreme is not established
    below = any(m["comparator"] in ("<", "<=") and m["value_num"] <= lo for m in meas if m.get("comparator"))
    above = any(m["comparator"] in (">", ">=") and m["value_num"] >= hi for m in meas if m.get("comparator"))
    out.update(min_value=None if below else lo, max_value=None if above else hi,
               min_status="censored_value_may_be_lower" if below else "exact",
               max_status="censored_value_may_be_higher" if above else "exact",
               min_records=[m["record_id"] for m in ex if m["value_num"] == lo],
               max_records=[m["record_id"] for m in ex if m["value_num"] == hi])
    return out


# -- Theil-Sen (Eq. 10) -----------------------------------------------------------------------------------------------
def theil_sen(meas: list[dict]) -> tuple[float | None, int, str | None]:
    """(slope per day, number of pairs, reason). Exact values only; pairs with equal timestamps are skipped."""
    pts = sorted(((m["t"], m["value_num"]) for m in meas if exact(m)), key=lambda p: p[0])
    if len({t for t, _ in pts}) < 2:
        return None, 0, "insufficient_distinct_times"
    slopes = []
    for j in range(len(pts)):
        tj, xj = pts[j]
        for k in range(j):
            tk, xk = pts[k]
            if tj > tk:
                slopes.append((xj - xk) / ((tj - tk).total_seconds() / DAY))
    return median(slopes), len(slopes), None


def classify_trend(slope: float | None, n_times: int, span_hours: float | None, rule: dict | None) -> tuple[str | None, str | None]:
    """(trend, reason). Clinical categories only under a sourced observable-specific threshold."""
    if slope is None:
        return None, "insufficient_distinct_times"
    if rule is None:
        return None, "missing_trend_threshold"
    if n_times < rule["min_distinct_times"]:
        return None, "insufficient_distinct_times"
    if span_hours is None or span_hours < rule["min_span_hours"]:
        return None, "insufficient_observation_span"
    tau = rule["slope_threshold_per_day"]
    s = round(slope, 9)
    if s > tau:
        return "increasing", None
    if s < -tau:
        return "decreasing", None
    return "stable", None


# -- state sequences --------------------------------------------------------------------------------------------------
def state_points(meas: list[dict], kind: str) -> list[dict]:
    """One entry per time point: its state and reference definition, or unknown / conflict.
    kind: 'normative' (state, ref) or 'magnitude' (bucket, bucket_set)."""
    out = []
    for tp in time_points(meas):
        if kind == "normative":
            keys = {(m["state"], m["ref"]) for m in tp.records}
            definitive = all(m["state"] in DEFINITIVE for m in tp.records)
        else:
            keys = {(m["bucket"], m["bucket_set"]) for m in tp.records}
            definitive = all(m["bucket"] is not None for m in tp.records)
        if not definitive:
            st, ref = "unknown", None
        elif len(keys) > 1:
            st, ref = "conflict", None
        else:
            (st, ref), = keys
        out.append({"t": tp.t, "state": st, "ref": ref, "records": [m["record_id"] for m in tp.records],
                    "bucket_index": tp.records[0].get("bucket_index") if kind == "magnitude" else None})
    return out


def _known(p: dict) -> bool:
    return p["state"] not in ("unknown", "conflict")


def repeated_runs(points: list[dict], min_times: int) -> list[list[dict]]:
    """Maximal runs of consecutive time points with the same definitive state under the same reference definition.
    Unknown, conflicting or differently-defined points end a run (never bridged)."""
    runs, cur = [], []
    for p in points:
        if _known(p) and cur and p["state"] == cur[-1]["state"] and p["ref"] == cur[-1]["ref"]:
            cur.append(p)
            continue
        if len(cur) >= min_times:
            runs.append(cur)
        cur = [p] if _known(p) else []
    if len(cur) >= min_times:
        runs.append(cur)
    return runs


def transitions(points: list[dict]) -> tuple[list[tuple[dict, dict]], dict]:
    """Directly observed transitions between consecutive time points, and counted rejections."""
    found, rejected = [], {"unknown_or_conflict_between": 0, "incompatible_reference_definition": 0}
    last_known = None
    gap_has_unknown = False
    for p in points:
        if not _known(p):
            if last_known is not None:
                gap_has_unknown = True
            continue
        if last_known is not None and p["state"] != last_known["state"]:
            if gap_has_unknown:
                rejected["unknown_or_conflict_between"] += 1
            elif p["ref"] != last_known["ref"]:
                rejected["incompatible_reference_definition"] += 1
            else:
                found.append((last_known, p))
        last_known, gap_has_unknown = p, False
    return found, rejected


def persistence(run: list[dict], rule: dict | None) -> tuple[dict | None, str]:
    """Sustained-interval abstraction for one repeated run. Requires an applicable rule that permits continuity."""
    if rule is None:
        return None, "unsupported_temporal_rule"
    if len(run) < rule["min_samples"]:
        return None, "insufficient_samples"
    gaps = [(b["t"] - a["t"]).total_seconds() / 3600 for a, b in zip(run, run[1:])]
    if any(g > rule["max_gap_hours"] for g in gaps):
        return None, "excessive_gap"
    if (run[-1]["t"] - run[0]["t"]).total_seconds() / 3600 < rule["min_duration_hours"]:
        return None, "insufficient_duration"
    if not rule.get("allow_interpolation", False):
        return None, "continuity_not_permitted"
    return {"start": run[0]["t"], "end": run[-1]["t"], "continuity": "inferred_by_rule", "rule_id": rule["rule_id"],
            "max_gap_bridged_hours": max(gaps) if gaps else 0.0}, "sustained"


def change_occurrences(meas: list[dict], rule: dict) -> list[dict]:
    """Absolute change within an interval: for each exact value, baseline = min exact value at strictly earlier
    times within the interval; an occurrence when the difference meets the threshold (rounded to 9 decimals)."""
    ex = sorted((m for m in meas if exact(m)), key=lambda m: (m["t"], m["record_id"]))
    win = timedelta(hours=rule["interval_hours"])
    out = []
    for m in ex:
        earlier = [k for k in ex if k["t"] < m["t"] and k["t"] >= m["t"] - win]
        if not earlier:
            continue
        base = min(earlier, key=lambda k: (k["value_num"], k["t"], k["record_id"]))
        diff = round(m["value_num"] - base["value_num"], 9)
        hit = diff >= rule["threshold"] if rule["direction"] == "increase" else -diff >= rule["threshold"]
        if hit:
            out.append({"record": m, "baseline": base, "difference": diff})
    return out

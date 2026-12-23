"""The patient's original record as the coded build states it, summarised for display (``patient_records.jsonl``).

This is what exists *before* any motif: demographics, stays, diagnoses, procedures, medications and measurements exactly as
recorded (record layer only, with the record's own codes). Nothing here is derived, mapped or bucketed. Repeated
measurements and medication events of the same item are grouped (count, first / last time, range) so a patient with
thousands of chart events stays readable; diagnoses and procedures are listed one by one. HDS-added readings
(``hds_derived`` findings) are not part of the original record and are only counted.

``references`` states the FHIR references of the record as written (``Fact.references``, ``Encounter.partOf``): how many
of each element path and target type, the references from one clinical record to another grouped by the two records'
labels, and the references whose target is not in the bundle. Nothing is inferred: a shared encounter or time is not a
reference.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from semgen.ingestion.fhir import Coding, Fact, Quantity, Record

MAX_VALUES = 6          # distinct dose / text values kept per grouped item


def _codes(f: Fact) -> list[dict]:
    return [{"system": c.system, "code": c.code, "display": c.display} for c in f.raw_codings]


MED_NAME = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-name"      # its code is the drug's name
MED_ICU = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-icu"


def _label(f: Fact) -> str:
    if f.kind == "medication":
        for c in f.raw_codings:
            if c.system == MED_NAME:
                return c.code
        for c in f.raw_codings:
            if c.system == MED_ICU and c.display:
                return c.display
    for c in f.raw_codings:
        if c.display:
            return c.display
    return f.text or (f.raw_codings[0].code if f.raw_codings else "(uncoded)")


def _qty(q: Quantity | None) -> str | None:
    return None if q is None else f"{q.value:g} {q.unit or ''}".strip()


def _item_key(f: Fact) -> tuple:
    if f.kind == "medication":       # one drug = one name, whatever other codes its events carry
        return ("medication", _label(f))
    c: Coding | None = f.raw_codings[0] if f.raw_codings else None
    return (c.system, c.code) if c else ("", f.text or "")


def _event(f: Fact) -> dict:
    return {"fact_id": f.fact_id, "stay_id": f.stay_id, "time": f.time, "end_time": f.end_time, "label": _label(f),
            "codes": _codes(f), "category": list(f.category), "status": f.status, "text": f.text,
            "resource_type": f.resource_type}


def _grouped(facts: list[Fact], numeric: bool) -> list[dict]:
    groups: dict[tuple, list[Fact]] = {}
    for f in facts:
        groups.setdefault(_item_key(f), []).append(f)
    rows = []
    for fs in groups.values():
        fs.sort(key=lambda f: (f.time or "", f.fact_id))
        times = [f.time for f in fs if f.time]
        row: dict[str, Any] = {
            "label": _label(fs[0]), "codes": _codes(fs[0]), "category": list(fs[0].category), "events": len(fs),
            "first_time": times[0] if times else None, "last_time": times[-1] if times else None,
            "stay_ids": sorted({f.stay_id for f in fs if f.stay_id}),
            "resource_types": sorted({f.resource_type for f in fs})}
        if numeric:
            nums = [f.value.value for f in fs if f.value is not None]
            units = sorted({f.value.unit or "" for f in fs if f.value is not None})
            texts = Counter(f.value_text for f in fs if f.value_text)
            ranges = {(r.low, r.high, r.low_unit or r.high_unit) for f in fs if (r := f.reference_range) is not None}
            row.update({
                "numeric_events": len(nums), "units": units,
                "min": min(nums) if nums else None, "max": max(nums) if nums else None,
                "last_value": next((f"{f.value.value:g} {f.value.unit or ''}".strip() for f in reversed(fs)
                                    if f.value is not None), None),
                "text_values": dict(texts.most_common(MAX_VALUES)),
                "recorded_ranges": [{"low": lo, "high": hi, "unit": u} for lo, hi, u in sorted(
                    ranges, key=lambda r: tuple("" if x is None else str(x) for x in r))][:3]})
        else:
            row.update({
                "doses": sorted({d for f in fs if (d := _qty(f.dose))})[:MAX_VALUES],
                "routes": sorted({f.route for f in fs if f.route})[:MAX_VALUES],
                "statuses": sorted({f.status for f in fs if f.status})})
        rows.append(row)
    rows.sort(key=lambda r: (r["first_time"] or "~", r["label"]))
    return rows


def _references(record: Record, own: list[Fact]) -> dict:
    """The record's FHIR references, as stated: per element path, between two clinical records, and unresolved."""
    by_id = {f.fact_id: f for f in own}
    by_path: Counter[tuple[str, str]] = Counter((p, t.split("/", 1)[0]) for f in own for p, t in f.references)
    parts = sum(1 for e in record.encounters.values() if e.parent is not None)
    if parts:
        by_path[("Encounter.partOf", "Encounter")] += parts
    between: Counter[tuple[str, str, str, str, str]] = Counter()
    for f in own:
        for p, t in f.references:
            if (g := by_id.get(t)) is not None:
                between[(p, f.resource_type, _label(f), g.resource_type, _label(g))] += 1
    return {
        "by_path": [{"path": p, "target_type": t, "count": n}
                    for (p, t), n in sorted(by_path.items(), key=lambda x: (-x[1], x[0]))],
        "between_records": [{"path": p, "source_type": st, "source": sl, "target_type": tt, "target": tl, "count": n}
                            for (p, st, sl, tt, tl), n in sorted(between.items(), key=lambda x: (-x[1], x[0]))],
        "unresolved": [{"resource": r, "field": f, "detail": d} for r, f, d in record.unresolved]}


def record_summary(record: Record) -> dict:
    """One patient's original record as plain JSON-ready data."""
    own = [f for f in record.facts if f.layer == "record"]
    by_kind: dict[str, list[Fact]] = {}
    for f in own:
        by_kind.setdefault(f.kind, []).append(f)
    stays: dict[str, dict] = {}
    for e in record.encounters.values():
        s = stays.setdefault(e.stay_id, {"stay_id": e.stay_id, "start": None, "end": None, "class": None,
                                         "encounters": 0, "facts": Counter()})
        s["encounters"] += 1
        if e.parent is None:
            s["start"], s["end"], s["class"] = e.start, e.end, e.klass
        else:
            s["start"] = s["start"] or e.start
            s["end"] = s["end"] or e.end
            s["class"] = s["class"] or e.klass
    for f in own:
        if f.stay_id in stays:
            stays[f.stay_id]["facts"][f.kind] += 1
    def stay_row(s: dict) -> dict:
        return {**s, "facts": dict(sorted(s["facts"].items()))}
    ordered = sorted((stay_row(s) for s in stays.values()), key=lambda s: (s["start"] or "~", s["stay_id"]))
    stay_start = {s["stay_id"]: s["start"] for s in ordered}

    def listed(kind: str) -> list[dict]:
        rows = [_event(f) for f in by_kind.get(kind, ())]
        for r in rows:       # a diagnosis carries the time of its stay when the resource names none
            r["time"] = r["time"] or stay_start.get(r["stay_id"])
        return sorted(rows, key=lambda r: (r["time"] or "~", r["label"], r["fact_id"]))

    return {
        "patient_id": record.patient_id, "gender": record.gender, "birth_date": record.birth_date,
        "counts": {k: len(v) for k, v in sorted(by_kind.items())},
        "hds_derived_findings": sum(1 for f in record.facts if f.layer != "record"),
        "no_stay_facts": sum(1 for f in own if f.stay_id not in stays),
        "stays": ordered,
        "conditions": listed("condition"),
        "procedures": listed("procedure"),
        "medications": _grouped(by_kind.get("medication", []), numeric=False),
        "observations": _grouped(by_kind.get("observation", []), numeric=True),
        "other": {k: len(v) for k, v in by_kind.items() if k not in ("condition", "procedure", "medication", "observation")},
        "references": _references(record, own),
    }

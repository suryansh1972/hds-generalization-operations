"""Normalised observation records: one row per Observation, plus one row per Observation.component.

A record keeps every identifier needed to trace it back to its FHIR resource (patient, observation id, component
index, source build member and its sha256), the original value and unit, the source codes (recovered from the HDS
``replaced-codings`` extension where needed) and, separately, any HDS code with its provenance. HDS derived findings
are not read as data; they are only counted.

Series eligibility is decided here and every ineligible record carries exactly one exclusion reason. The reasons
are FHIR-structural, never clinical.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass

from semgen2.fhir.bundle import BundleIndex, ref_id
from semgen2.fhir.coding import HDS_DERIVED_FINDING, HDS_URLS, split_concept
from semgen2.observations.context import EncounterNode
from semgen2.observations.timefmt import extract_effective, parse_fhir_datetime
from semgen2.observations.units import normalize, unit_key
from semgen2.observations.values import COMPOSITE, NUMERIC_VALUE_TYPES, extract_value

# FHIR statuses that say the observation must not be used as a measurement.
NON_RESULT_STATUSES = frozenset({"entered-in-error", "cancelled"})


@dataclass(frozen=True)
class SourceInfo:
    build: str          # e.g. "hds_coded"
    member: str         # archive member of the patient's bundle
    sha256: str         # sha256 of that member's stored bytes


def _json(v) -> str | None:
    return json.dumps(v, ensure_ascii=False) if v not in (None, [], {}) else None


def _refs(items) -> str | None:
    if not items:
        return None
    if isinstance(items, dict):
        items = [items]
    return _json([i.get("reference") for i in items if isinstance(i, dict)])


def _range_fields(ranges: list[dict], value_ukey: str | None) -> dict:
    out = {"reference_ranges_json": _json(ranges), "reference_range_count": len(ranges),
           "rr_low": None, "rr_high": None, "rr_low_unit_key": None, "rr_high_unit_key": None, "rr_text": None,
           "rr_unit_consistent": None}
    if not ranges:
        return out
    r = ranges[0]
    low, high = r.get("low") or {}, r.get("high") or {}
    out["rr_low"] = float(low["value"]) if isinstance(low.get("value"), (int, float)) else None
    out["rr_high"] = float(high["value"]) if isinstance(high.get("value"), (int, float)) else None
    out["rr_low_unit_key"] = unit_key(low.get("system"), low.get("code"), low.get("unit")) if low else None
    out["rr_high_unit_key"] = unit_key(high.get("system"), high.get("code"), high.get("unit")) if high else None
    out["rr_text"] = r.get("text")
    bound_units = {u for u in (out["rr_low_unit_key"], out["rr_high_unit_key"]) if u}
    if bound_units and value_ukey:
        out["rr_unit_consistent"] = bound_units == {value_ukey}
    return out


def _specimen(idx: BundleIndex, obs: dict) -> dict:
    ref = obs.get("specimen")
    out = {"specimen_ref": None, "specimen_id": None, "specimen_ref_status": "absent", "specimen_type_key": None,
           "specimen_type_display": None, "specimen_collected_raw": None}
    if not ref:
        return out
    key, target = idx.resolve(ref)
    out["specimen_ref"] = key
    if target is None or target.get("resourceType") != "Specimen":
        out["specimen_ref_status"] = "unresolved"
        return out
    out["specimen_ref_status"] = "resolved"
    out["specimen_id"] = target["id"]
    split = split_concept(target.get("type"))
    out["specimen_type_key"] = split.observable_key
    out["specimen_type_display"] = split.label
    coll = target.get("collection") or {}
    out["specimen_collected_raw"] = coll.get("collectedDateTime") or (coll.get("collectedPeriod") or {}).get("start")
    return out


def _encounter(idx: BundleIndex, obs: dict, encounters: dict[str, EncounterNode]) -> dict:
    ref = obs.get("encounter")
    out = {"encounter_ref": None, "encounter_id": None, "encounter_ref_status": "absent", "episode_id": None,
           "encounter_identifier_system": None, "encounter_class": None, "encounter_depth": None,
           "encounter_hierarchy_issue": None}
    if not ref:
        return out
    key, target = idx.resolve(ref)
    out["encounter_ref"] = key
    if target is None or target.get("resourceType") != "Encounter" or target["id"] not in encounters:
        out["encounter_ref_status"] = "unresolved"
        return out
    node = encounters[target["id"]]
    out.update(encounter_ref_status="resolved", encounter_id=node.encounter_id, episode_id=node.root_id,
               encounter_identifier_system=node.identifier_system, encounter_class=node.klass,
               encounter_depth=node.depth, encounter_hierarchy_issue=node.hierarchy_issue)
    return out


def _exclusion(row: dict, subject_ok: bool) -> str | None:
    vt = row["value_type"]
    if vt == COMPOSITE:
        return "composite_parent_values_in_components"
    if vt not in NUMERIC_VALUE_TYPES:
        return f"non_numeric_value:{vt}"
    if row["value_num"] is None:
        return "quantity_without_numeric_value"
    if not row["observable_key"]:
        return "no_observable_identity"
    if not subject_ok:
        return "subject_not_bundle_patient"
    if row["status"] in NON_RESULT_STATUSES:
        return f"status:{row['status']}"
    if row["effective_raw"] is None:
        return "missing_effective_time"
    if row["effective_start_utc"] is None:
        return f"effective_time_not_an_instant:{row['effective_precision']}"
    if row["encounter_ref_status"] == "unresolved":
        return "encounter_reference_unresolved"
    return None


def build_records(idx: BundleIndex, encounters: dict[str, EncounterNode], source: SourceInfo) -> list[dict]:
    rows: list[dict] = []
    patient_resource_id = ref_id(idx.patient_ref)
    seen_identity: dict[tuple, str] = {}
    for obs in idx.by_type.get("Observation", []):
        oid = obs["id"]
        subject_key, _ = idx.resolve(obs.get("subject"))
        subject_ok = idx.patient_ref is not None and subject_key == idx.patient_ref
        profile = ((obs.get("meta") or {}).get("profile") or [None])[0]
        eff = extract_effective(obs)
        split = split_concept(obs.get("code"))
        components = obs.get("component") or []
        ext = obs.get("extension") or []
        base = {
            "patient_id": idx.patient_key, "patient_resource_id": patient_resource_id, "observation_id": oid,
            "profile": profile, "status": obs.get("status"),
            "subject_matches_patient": subject_ok,
            **_encounter(idx, obs, encounters), **_specimen(idx, obs),
            "effective_kind": eff.kind, "effective_raw": eff.raw, "effective_precision": eff.start.precision,
            "effective_start_utc": eff.start.utc, "effective_end_utc": eff.end.utc, "issued_raw": obs.get("issued"),
            "issued_utc": parse_fhir_datetime(obs.get("issued")).utc,
            "category_json": _json(obs.get("category")), "part_of_json": _refs(obs.get("partOf")),
            "derived_from_json": _refs(obs.get("derivedFrom")), "has_member_json": _refs(obs.get("hasMember")),
            "identifier_json": _json(obs.get("identifier")), "note_count": len(obs.get("note") or []),
            "other_extensions_json": _json([x for x in ext if x.get("url") not in HDS_URLS]),
            "hds_derived_findings_ignored": sum(1 for x in ext if x.get("url") == HDS_DERIVED_FINDING),
            "source_build": source.build, "source_member": source.member, "source_sha256": source.sha256,
        }
        identity = tuple(sorted((i.get("system"), i.get("value")) for i in obs.get("identifier") or []))
        duplicate_of = None
        if identity:
            duplicate_of = seen_identity.get(identity)
            seen_identity.setdefault(identity, oid)

        parts: list[tuple[int | None, dict, object, str | None]] = [(None, obs, split, None)]
        parts += [(i, c, split_concept(c.get("code")), split.observable_key) for i, c in enumerate(components)]
        for comp_index, element, csplit, parent_key in parts:
            val = extract_value(element, has_components=bool(components) and comp_index is None)
            ukey = unit_key(val.unit_system, val.unit_code, val.unit)
            nval, nkey, conv = normalize(val.value_num, ukey, csplit.observable_key)
            row = {
                **base,
                "record_id": oid if comp_index is None else f"{oid}#component/{comp_index}",
                "record_kind": "observation" if comp_index is None else "component",
                "component_index": comp_index, "component_count": len(components) if comp_index is None else None,
                "source_codings_json": csplit.source_json(),
                "source_system": csplit.source[0].system if csplit.source else None,
                "source_code": csplit.source[0].code if csplit.source else None,
                "source_display": csplit.source[0].display if csplit.source else None,
                "source_coding_count": len(csplit.source),
                "observable_key": csplit.observable_key, "observable_label": csplit.label,
                "parent_observable_key": parent_key,
                "canonical_codings_json": csplit.canonical_json(),
                "canonical_system": csplit.canonical[0].system if csplit.canonical else None,
                "canonical_code": csplit.canonical[0].code if csplit.canonical else None,
                "canonical_rule": csplit.canonical[0].rule if csplit.canonical else None,
                "canonical_equivalence": "unverified" if csplit.canonical else None,
                "mapping_status": csplit.mapping_status,
                "value_type": val.value_type, "value_num": val.value_num, "value_string": val.value_string,
                "value_bool": val.value_bool, "value_datetime_raw": val.value_datetime_raw,
                "value_codings_json": val.value_codings_json, "value_raw_json": val.value_raw_json,
                "value_issue": val.issue, "comparator": val.comparator, "data_absent_reason": val.data_absent_reason,
                "unit": val.unit, "unit_system": val.unit_system, "unit_code": val.unit_code, "unit_key": ukey,
                "value_normalized": nval, "unit_normalized_key": nkey, "unit_conversion_id": conv,
                **_range_fields(element.get("referenceRange") or [], ukey),
                "duplicate_of": duplicate_of,
            }
            reason = _exclusion(row, subject_ok)
            if reason is None and duplicate_of is not None:
                reason = "duplicate_event_identity"
            row["series_eligible"] = reason is None
            row["series_exclusion_reason"] = reason
            rows.append(row)
    return rows


def patient_summary(patient_id: str, idx: BundleIndex, encounters: dict[str, EncounterNode], rows: list[dict]) -> dict:
    vt = Counter(r["value_type"] for r in rows)
    return {
        "patient_id": patient_id,
        "resources": len(idx.by_ref),
        "observations": len(idx.by_type.get("Observation", [])),
        "encounters": len(encounters),
        "episodes": len({n.root_id for n in encounters.values() if n.root_id}),
        "records": len(rows),
        "numeric_records": vt["quantity"] + vt["integer"],
        "series_eligible_records": sum(1 for r in rows if r["series_eligible"]),
        "records_without_encounter": sum(1 for r in rows if r["encounter_ref_status"] == "absent"),
        "distinct_observables": len({r["observable_key"] for r in rows}),
    }


_DT = "datetime"
_S, _F, _I, _B = "str", "float", "int", "bool"
RECORD_COLUMNS: dict[str, str] = {
    "patient_id": _S, "patient_resource_id": _S, "observation_id": _S, "record_id": _S, "record_kind": _S,
    "component_index": _I, "component_count": _I, "profile": _S, "status": _S, "subject_matches_patient": _B,
    "encounter_ref": _S, "encounter_id": _S, "encounter_ref_status": _S, "episode_id": _S,
    "encounter_identifier_system": _S, "encounter_class": _S, "encounter_depth": _I, "encounter_hierarchy_issue": _S,
    "source_codings_json": _S, "source_system": _S, "source_code": _S, "source_display": _S, "source_coding_count": _I,
    "observable_key": _S, "observable_label": _S, "parent_observable_key": _S,
    "canonical_codings_json": _S, "canonical_system": _S, "canonical_code": _S, "canonical_rule": _S,
    "canonical_equivalence": _S, "mapping_status": _S,
    "value_type": _S, "value_num": _F, "value_string": _S, "value_bool": _B, "value_datetime_raw": _S,
    "value_codings_json": _S, "value_raw_json": _S, "value_issue": _S, "comparator": _S, "data_absent_reason": _S,
    "unit": _S, "unit_system": _S, "unit_code": _S, "unit_key": _S,
    "value_normalized": _F, "unit_normalized_key": _S, "unit_conversion_id": _S,
    "specimen_ref": _S, "specimen_id": _S, "specimen_ref_status": _S, "specimen_type_key": _S,
    "specimen_type_display": _S, "specimen_collected_raw": _S,
    "effective_kind": _S, "effective_raw": _S, "effective_precision": _S, "effective_start_utc": _DT,
    "effective_end_utc": _DT, "issued_raw": _S, "issued_utc": _DT,
    "reference_ranges_json": _S, "reference_range_count": _I, "rr_low": _F, "rr_high": _F, "rr_low_unit_key": _S,
    "rr_high_unit_key": _S, "rr_text": _S, "rr_unit_consistent": _B,
    "category_json": _S, "part_of_json": _S, "derived_from_json": _S, "has_member_json": _S, "identifier_json": _S,
    "note_count": _I, "other_extensions_json": _S, "hds_derived_findings_ignored": _I,
    "duplicate_of": _S, "series_eligible": _B, "series_exclusion_reason": _S,
    "source_build": _S, "source_member": _S, "source_sha256": _S,
}


def polars_schema() -> dict:
    import polars as pl
    m = {_S: pl.Utf8, _F: pl.Float64, _I: pl.Int32, _B: pl.Boolean, _DT: pl.Datetime("us", "UTC")}
    return {k: m[v] for k, v in RECORD_COLUMNS.items()}

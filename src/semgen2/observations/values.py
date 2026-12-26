"""Classify and extract the actual FHIR value of an Observation or of one Observation.component.

Every value keeps its original form. Strings are never parsed into numbers; codes are never reinterpreted.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from semgen2.fhir.coding import split_concept

# value_type values
QUANTITY = "quantity"
INTEGER = "integer"
STRING = "string"
CODEABLE_CONCEPT = "codeable_concept"
BOOLEAN = "boolean"
DATETIME = "datetime"
COMPOSITE = "composite"            # no own value, has components (each component is its own record)
ABSENT = "data_absent"             # dataAbsentReason given
MISSING = "missing"                # no value, no components, no dataAbsentReason
UNSUPPORTED = "unsupported"        # valueRange, valueRatio, valueSampledData, valueTime, valuePeriod, ...
INVALID = "invalid"                # more than one value[x], or a value of the wrong JSON shape

NUMERIC_VALUE_TYPES = frozenset({QUANTITY, INTEGER})
_SUPPORTED = {"valueQuantity": QUANTITY, "valueInteger": INTEGER, "valueString": STRING,
              "valueCodeableConcept": CODEABLE_CONCEPT, "valueBoolean": BOOLEAN, "valueDateTime": DATETIME}


@dataclass(frozen=True)
class ExtractedValue:
    value_type: str
    value_num: float | None = None
    value_string: str | None = None
    value_bool: bool | None = None
    value_datetime_raw: str | None = None
    value_codings_json: str | None = None       # source + HDS codings of a coded value, separated
    value_raw_json: str | None = None           # the value element as recorded (always, when there is one)
    comparator: str | None = None
    unit: str | None = None
    unit_system: str | None = None
    unit_code: str | None = None
    data_absent_reason: str | None = None
    issue: str | None = None                    # why a value could not be read as its declared type


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def extract_value(element: dict, *, has_components: bool = False) -> ExtractedValue:
    keys = [k for k in element if k.startswith("value")]
    if len(keys) > 1:
        return ExtractedValue(INVALID, value_raw_json=json.dumps({k: element[k] for k in keys}),
                              issue="multiple value[x]")
    if not keys:
        dar = element.get("dataAbsentReason")
        if dar is not None:
            codes = [c.get("code") for c in dar.get("coding", []) or []]
            return ExtractedValue(ABSENT, data_absent_reason=",".join(c for c in codes if c) or dar.get("text"))
        return ExtractedValue(COMPOSITE if has_components else MISSING)
    key = keys[0]
    raw = element[key]
    raw_json = json.dumps(raw, ensure_ascii=False)
    vtype = _SUPPORTED.get(key)
    if vtype is None:
        return ExtractedValue(UNSUPPORTED, value_raw_json=raw_json, issue=f"unsupported {key}")
    if vtype == QUANTITY:
        if not isinstance(raw, dict):
            return ExtractedValue(INVALID, value_raw_json=raw_json, issue="valueQuantity is not an object")
        v = raw.get("value")
        return ExtractedValue(QUANTITY, value_num=float(v) if _is_number(v) else None, value_raw_json=raw_json,
                              comparator=raw.get("comparator"), unit=raw.get("unit"), unit_system=raw.get("system"),
                              unit_code=raw.get("code"),
                              issue=None if _is_number(v) else "quantity without numeric value")
    if vtype == INTEGER:
        if not _is_number(raw) or float(raw) != int(raw):
            return ExtractedValue(INVALID, value_raw_json=raw_json, issue="valueInteger is not an integer")
        return ExtractedValue(INTEGER, value_num=float(raw), value_raw_json=raw_json)
    if vtype == STRING:
        if not isinstance(raw, str):
            return ExtractedValue(INVALID, value_raw_json=raw_json, issue="valueString is not a string")
        return ExtractedValue(STRING, value_string=raw, value_raw_json=raw_json)
    if vtype == BOOLEAN:
        if not isinstance(raw, bool):
            return ExtractedValue(INVALID, value_raw_json=raw_json, issue="valueBoolean is not a boolean")
        return ExtractedValue(BOOLEAN, value_bool=raw, value_raw_json=raw_json)
    if vtype == DATETIME:
        return ExtractedValue(DATETIME, value_datetime_raw=raw if isinstance(raw, str) else None,
                              value_raw_json=raw_json)
    split = split_concept(raw)
    return ExtractedValue(CODEABLE_CONCEPT, value_raw_json=raw_json,
                          value_string=split.label,
                          value_codings_json=json.dumps({"source": json.loads(split.source_json()),
                                                         "canonical": json.loads(split.canonical_json() or "[]"),
                                                         "mapping_status": split.mapping_status}))

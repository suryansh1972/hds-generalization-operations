"""FHIR date/time parsing. A value is placed on the UTC timeline only when it has a time and a zone offset; partial
or zone-less values keep their raw text and precision and get no instant (they are never guessed)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

_YEAR = re.compile(r"^\d{4}$")
_MONTH = re.compile(r"^\d{4}-\d{2}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class FhirTime:
    raw: str | None
    utc: datetime | None
    precision: str | None      # year | month | day | datetime_no_zone | instant | unparseable


def parse_fhir_datetime(raw: str | None) -> FhirTime:
    if not raw or not isinstance(raw, str):
        return FhirTime(None, None, None)
    if _YEAR.match(raw):
        return FhirTime(raw, None, "year")
    if _MONTH.match(raw):
        return FhirTime(raw, None, "month")
    if _DAY.match(raw):
        return FhirTime(raw, None, "day")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return FhirTime(raw, None, "unparseable")
    if dt.tzinfo is None:
        return FhirTime(raw, None, "datetime_no_zone")
    return FhirTime(raw, dt.astimezone(timezone.utc), "instant")


@dataclass(frozen=True)
class Effective:
    kind: str | None           # effectiveDateTime | effectiveInstant | effectivePeriod | effectiveTiming | None
    raw: str | None
    start: FhirTime
    end: FhirTime


def extract_effective(resource: dict) -> Effective:
    none = FhirTime(None, None, None)
    for kind in ("effectiveDateTime", "effectiveInstant"):
        if kind in resource:
            t = parse_fhir_datetime(resource[kind])
            return Effective(kind, resource[kind], t, none)
    if "effectivePeriod" in resource:
        p = resource["effectivePeriod"] or {}
        s, e = parse_fhir_datetime(p.get("start")), parse_fhir_datetime(p.get("end"))
        return Effective("effectivePeriod", f"{p.get('start') or ''}/{p.get('end') or ''}", s, e)
    if "effectiveTiming" in resource:
        return Effective("effectiveTiming", None, FhirTime(None, None, "unsupported_timing"), none)
    return Effective(None, None, none, none)

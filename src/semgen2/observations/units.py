"""Unit identity and the registry of validated unit conversions.

A unit's identity is its coded form (``system|code``) when the quantity is coded, else its printed ``unit``. Two
quantities are compatible only when their unit keys are equal, or when the registry holds an explicit, validated
conversion between them. **The registry is empty in this version**: no conversion has been clinically validated, so
none is applied. Spelling variants of the same unit and clinically distinct units (e.g. a mass concentration reported
as a percentage) stay in separate series and are listed in the validation report for review.
"""
from __future__ import annotations

from dataclasses import dataclass

UNIT_REGISTRY_VERSION = "units-2026-12-26.0-empty"


@dataclass(frozen=True)
class Conversion:
    conversion_id: str
    from_key: str
    to_key: str
    factor: float
    offset: float = 0.0
    applies_to: frozenset[str] = frozenset()    # observable keys the conversion is validated for; empty = none
    justification: str = ""


CONVERSIONS: tuple[Conversion, ...] = ()


def unit_key(system: str | None, code: str | None, unit: str | None) -> str | None:
    if code:
        return f"{system or ''}|{code}"
    if unit:
        return f"unit|{unit}"
    return None


def normalize(value: float | None, ukey: str | None, observable_key: str | None,
              conversions: tuple[Conversion, ...] = CONVERSIONS) -> tuple[float | None, str | None, str | None]:
    """(normalised value, normalised unit key, conversion id). Identity when no validated conversion applies."""
    if value is None or ukey is None:
        return value, ukey, None
    for c in conversions:
        if c.from_key == ukey and observable_key in c.applies_to:
            return value * c.factor + c.offset, c.to_key, c.conversion_id
    return value, ukey, None

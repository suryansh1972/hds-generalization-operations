"""Frozen value types shared by the pipeline: the frozen base model and what normative bucketing reads.

``Node`` here is one measurement as the bucketing algorithm (``semgen.bucketing.refrange``) reads it: its value, the exact test
identity and the reference range reported with it. It is not a motif node (motifs are ``semgen.construction.construct``).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Self

from pydantic import BaseModel, ConfigDict, model_validator


class _Frozen(BaseModel):
    """Frozen base whose model_copy re-validates, so updates are type-checked."""

    model_config = ConfigDict(frozen=True)

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        current = {name: getattr(self, name) for name in type(self).model_fields}
        if update:
            current.update(update)
        return type(self).model_validate(current)


class Interval(_Frozen):
    lo: float | None
    hi: float | None
    lo_closed: bool = True
    hi_closed: bool = True
    unit: str

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            data = dict(data)
            if data.get("hi") is None:
                data["hi_closed"] = False
            if data.get("lo") is None:
                data["lo_closed"] = False
        return data

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.lo is not None and self.hi is not None:
            if self.lo > self.hi:
                raise ValueError(f"lo {self.lo} > hi {self.hi}")
            if self.lo == self.hi and not (self.lo_closed and self.hi_closed):
                raise ValueError("empty degenerate interval")
        return self

    @classmethod
    def point(cls, x: float, unit: str) -> Interval:
        return cls(lo=x, hi=x, unit=unit)

    @classmethod
    def closed(cls, lo: float, hi: float, unit: str) -> Interval:
        return cls(lo=lo, hi=hi, unit=unit)

    def contains_point(self, x: float) -> bool:
        if self.lo is not None and (x < self.lo or (x == self.lo and not self.lo_closed)):
            return False
        if self.hi is not None and (x > self.hi or (x == self.hi and not self.hi_closed)):
            return False
        return True

    def contains(self, other: Interval) -> bool:
        if self.unit != other.unit:
            return False
        if self.lo is not None:
            if other.lo is None or other.lo < self.lo:
                return False
            if other.lo == self.lo and other.lo_closed and not self.lo_closed:
                return False
        if self.hi is not None:
            if other.hi is None or other.hi > self.hi:
                return False
            if other.hi == self.hi and other.hi_closed and not self.hi_closed:
                return False
        return True

    def to_json(self) -> dict:
        return {"lo": self.lo, "hi": self.hi, "lo_closed": self.lo_closed,
                "hi_closed": self.hi_closed, "unit": self.unit}


class TestIdentity(_Frozen):
    """Exact identity of the test reported with a result (e.g. a LOINC or lab test code); never derived."""

    __test__: ClassVar[bool] = False   # not a pytest test class
    system: str
    code: str
    method: str | None = None
    specimen: str | None = None


class AppliesTo(_Frozen):
    """Patient partition a reference range was stated for: age_min inclusive, age_max exclusive, None = open."""

    sex: str | None = None
    age_min_days: int | None = None
    age_max_days: int | None = None


class ReferenceRange(_Frozen):
    """The range the performing laboratory reported with this result (evidence for bucketing, not a pattern)."""

    interval: Interval
    kind: str
    test: TestIdentity
    applies_to: AppliesTo = AppliesTo()
    source: str
    source_ref: str


class Node(_Frozen):
    """One measurement as the bucketing algorithm reads it."""

    id: str
    type: str = "Observation"
    role: str = "measurement"
    value: Interval | None = None
    test: TestIdentity | None = None
    reference_range: ReferenceRange | None = None


class Subject(_Frozen):
    """Range-selection context of the patient (sex, age in days)."""

    sex: str | None = None
    age_days: int | None = None


@dataclass(frozen=True)
class Blocked:
    """Why a deterministic step produced no result (the step, its target, a reason code and JSON-safe detail)."""

    op: str
    target: str
    reason: str
    detail: dict

    def to_json(self) -> dict:
        return {"op": self.op, "target": self.target, "reason": self.reason, "detail": self.detail}

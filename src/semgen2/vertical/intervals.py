"""Interval arithmetic for Eq. 9: normative state and magnitude buckets, with censored (comparator) values.

A measurement is a *span* of possible values: an exact value is a point; ``<v`` is (-inf, v), ``<=v`` (-inf, v],
``>v`` (v, +inf), ``>=v`` [v, +inf). A state or bucket is assigned only when the whole span lies inside it.
"""
from __future__ import annotations

from dataclasses import dataclass

EPS = 1e-9   # tolerance for converted values landing on a written boundary (e.g. 95.0 degF -> 35.0 Cel)

# normative states
BELOW, WITHIN, ABOVE = "below_range", "within_range", "above_range"


@dataclass(frozen=True)
class Span:
    lo: float | None        # None = -inf
    hi: float | None        # None = +inf
    lo_inc: bool = True
    hi_inc: bool = True

    @property
    def is_point(self) -> bool:
        return self.lo is not None and self.lo == self.hi


def constraint(value: float, comparator: str | None) -> Span | None:
    """The span of values consistent with a recorded quantity; None for an unsupported comparator (e.g. 'ad')."""
    if comparator is None:
        return Span(value, value)
    return {"<": Span(None, value, False, False), "<=": Span(None, value, False, True),
            ">": Span(value, None, False, False), ">=": Span(value, None, True, False)}.get(comparator)


def scale(span: Span, factor: float, pre_offset: float) -> Span:
    """Apply x -> (x + pre_offset) * factor (factor > 0), rounding to 9 decimals."""
    f = (lambda v: None if v is None else round((v + pre_offset) * factor, 9))
    return Span(f(span.lo), f(span.hi), span.lo_inc, span.hi_inc)


def contains(outer: Span, inner: Span) -> bool:
    if outer.lo is not None:
        if inner.lo is None or inner.lo < outer.lo - EPS:
            return False
        if abs(inner.lo - outer.lo) <= EPS and not outer.lo_inc and inner.lo_inc:
            return False
    if outer.hi is not None:
        if inner.hi is None or inner.hi > outer.hi + EPS:
            return False
        if abs(inner.hi - outer.hi) <= EPS and not outer.hi_inc and inner.hi_inc:
            return False
    return True


def normative(c: Span, low: float | None, high: float | None, *, low_inc: bool = True, high_inc: bool = True,
              explicit_one_sided: bool = False) -> tuple[str | None, str | None]:
    """(state, reason). Closed interval [lo, hi] by default (Eq. 9). A missing bound is *incomplete* unless the
    source defines the interval as one-sided (``explicit_one_sided``), in which case values on the bounded side are
    within range."""
    if low is None and high is None:
        return None, "invalid_reference_interval"
    if low is not None and high is not None and low > high:
        return None, "invalid_reference_interval"
    regions: list[tuple[str, Span]] = []
    if low is not None:
        regions.append((BELOW, Span(None, low, False, not low_inc)))
    if high is not None:
        regions.append((ABOVE, Span(high, None, not high_inc, False)))
    if low is not None and high is not None:
        regions.append((WITHIN, Span(low, high, low_inc, high_inc)))
    elif explicit_one_sided:
        regions.append((WITHIN, Span(low, None, low_inc, False) if high is None else Span(None, high, False, high_inc)))
    for state, region in regions:
        if contains(region, c):
            return state, None
    if (low is None) != (high is None):
        unbounded_side = Span(None, high, False, high_inc) if low is None else Span(low, None, low_inc, False)
        if contains(unbounded_side, c):
            return None, "incomplete_reference_interval"
    if not c.is_point:
        return None, "ambiguous_censored_value"
    return None, "incomplete_reference_interval"


def magnitude(c: Span, buckets: list[dict]) -> tuple[dict | None, str | None]:
    """(bucket, reason). Bucket j covers [min_j, max_j) (Eq. 9). When the source writes a band as a closed range at a
    stated resolution (``written_upper``), values between ``written_upper`` and ``max`` are between source bands."""
    for b in buckets:
        if b.get("written_upper") is not None:
            region = Span(b["min"], b["written_upper"], True, True)
        else:
            region = Span(b["min"], b["max"], True, False)
        if contains(region, c):
            return b, None
    if not c.is_point:
        return None, "ambiguous_censored_value"
    x = c.lo
    for b in buckets:
        if contains(Span(b["min"], b["max"], True, False), Span(x, x)):
            return None, "value_between_source_bands"
    return None, "value_outside_defined_buckets"


def validate_buckets(buckets: list[dict]) -> list[str]:
    """Errors in a bucket definition: ordering, overlap, empty or open-ended interior buckets."""
    errors = []
    for i, b in enumerate(buckets):
        lo, hi = b.get("min"), b.get("max")
        if lo is None and i != 0:
            errors.append(f"bucket {i} has an open lower bound but is not first")
        if hi is None and i != len(buckets) - 1:
            errors.append(f"bucket {i} has an open upper bound but is not last")
        if lo is not None and hi is not None and not lo < hi:
            errors.append(f"bucket {i} is empty or inverted ({lo}, {hi})")
        w = b.get("written_upper")
        if w is not None and not ((lo is None or w >= lo) and (hi is None or w < hi)):
            errors.append(f"bucket {i} written_upper {w} outside [{lo}, {hi})")
        if i:
            prev = buckets[i - 1].get("max")
            if prev is None or lo is None or lo < prev:
                errors.append(f"bucket {i} overlaps bucket {i - 1}")
    return errors

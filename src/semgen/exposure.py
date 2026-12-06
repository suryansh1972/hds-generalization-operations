"""Whether two drugs were recorded as administered at overlapping times, from the record only.

Exposure evidence is an actual ``MedicationAdministration`` (a point in time, or a recorded period). Orders,
dispenses and statements are not exposure. No duration is invented: a point is an instant, a period is its recorded
start and end, and no washout or window is assumed.

* ``overlap``: some administration of one drug coincides with, or lies inside the recorded period of, one of the other;
* ``non_overlapping``: none does, and every pair is known to be apart: in different admissions, or both periods
  that do not intersect;
* ``unknown``: no administration record for one of the drugs, an undated record, or a point and another record in
  the same admission that do not coincide (its duration is not recorded).
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

Event = tuple[str, str | None, str | None]      # start, end (None: a point in time), stay


def _dt(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def exposure_overlap(a: Sequence[Event], b: Sequence[Event]) -> tuple[str, str]:
    """``(state, basis)`` for the administrations of two drugs."""
    if not a or not b:
        return "unknown", "no_administration_record"
    ev: list[tuple[datetime, datetime, int, str | None, bool]] = []
    for side, events in ((0, a), (1, b)):
        for start, end, stay in events:
            s, e = _dt(start), _dt(end)
            if s is None:
                return "unknown", "undated_administration"
            if e is not None and e < s:
                e = None
            ev.append((s, e or s, side, stay, e is not None))
    try:
        ev.sort(key=lambda x: (x[0], x[2]))
        reach: list[datetime | None] = [None, None]          # the latest end seen so far, per drug
        for s, e, side, _stay, _period in ev:
            other = reach[1 - side]
            if other is not None and other >= s:
                return "overlap", "recorded_administrations_coincide"
            mine = reach[side]
            reach[side] = e if mine is None or e > mine else mine
    except TypeError:                 # naive and aware times cannot be compared
        return "unknown", "times_not_comparable"
    if any(x[3] is None for x in ev):
        return "unknown", "administration_without_a_stay"
    stays: dict[str | None, list[list[bool]]] = defaultdict(lambda: [[], []])
    for _s, _e, side, stay, period in ev:
        stays[stay][side].append(period)
    for pa, pb in stays.values():
        if pa and pb and not all(pa + pb):
            return "unknown", "administrations_in_one_admission_without_a_recorded_period"
    return "non_overlapping", "administrations_in_different_admissions_or_disjoint_periods"

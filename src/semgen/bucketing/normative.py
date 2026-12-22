"""Stage 2, normative bucketing: a numerical abstraction that classifies a recorded measurement as below, within or
above its applicable reference interval, while preserving the original observation.

That is all it does. It does not name what a below- or above-range value means (no "hyponatremia", no phenotype
concept), resolve clinical concepts, infer diseases, read knowledge sources or decide motif membership; those belong
to terminology reconciliation (stage 3) and motif identification (stage 4), which may later read the bucket beside
verified concepts. The data provider's own findings about a result are not produced here either; they are validated
against the bucket in ``semgen.terminology.finding_check``.

Flow for one numeric Observation: validate the measurement and its reference interval, compare the value with the
interval, give below / within / above.

The algorithm is ``semgen.bucketing.refrange`` and is unchanged: ``refrange.select_range`` chooses the reference interval
(the laboratory's own range with the result, else the Mayo source when configured; missing, ambiguous or conflicting
evidence blocks) and ``refrange.buckets`` gives below / within / above the reference interval, with the interval's
boundaries closed or open as the source states them. This module only turns an Observation fact into the measurement the
algorithm reads and returns the result as a derived ``Bucket`` (the interval used, its source, or why there is none);
the Observation itself (identity, codes, value, unit, time, encounter, stay, resource reference) is never changed and the
bucket is an additional attribute of it. Values and units are taken exactly as recorded: no unit is guessed or converted.

Unitless results: a value recorded without a unit and a laboratory range recorded without a unit on either bound are
both dimensionless (INR, specific gravity, ratios); they are compared with the same empty unit, so the algorithm's
identical-unit rule holds. A range with a unit and a value without one (or the reverse) stays refused (``unit``).

Every numeric Observation gets one ``status``:

=================================  ================================================================================
``bucketed``                       a reference interval was selected; ``bucket`` is set
``ineligible_observation_type``    no range of its own and not a laboratory result (FHIR category ``laboratory``):
                                   charted vital signs, scores, device settings and output volumes have no laboratory
                                   reference source
``reference_source_unavailable``   a laboratory result without its own range, and no fallback source is configured
``missing_laboratory_range``       a laboratory result without its own range that the configured fallback source
                                   could not supply (``blocked_reason`` says why, e.g. ``no_test_mapping``)
``unsupported_measurement``        a range exists but cannot be used as stated (unit, test identity, unbounded,
                                   subject partition), or no test identity
=================================  ================================================================================
"""
from __future__ import annotations

from typing import Literal, cast

from semgen.bucketing.refrange import MayoSource, buckets, select_range
from semgen.ingestion.fhir import Fact
from semgen.model import Blocked, Interval, Node, ReferenceRange, Subject, TestIdentity, _Frozen

BucketName = Literal["below_reference_interval", "within_reference_interval", "above_reference_interval"]
Status = Literal["bucketed", "ineligible_observation_type", "reference_source_unavailable", "missing_laboratory_range",
                 "unsupported_measurement"]
RANGE_SOURCE = "FHIR Observation.referenceRange"
LABORATORY = "laboratory"   # FHIR observation-category code of laboratory results
_FALLBACK_REASONS = ("no_test_mapping", "specimen_mismatch", "ambiguous_test_mapping", "no_applicable_range",
                     "ambiguous_range")


class Bucket(_Frozen):
    """A derived bucket for one Observation (``prov="derived"``), or why there is none (``bucket=None``)."""

    fact_id: str
    status: Status
    bucket: BucketName | None = None
    interval: dict | None = None          # the reference interval used (JSON form)
    selection: tuple[str, ...] = ()       # the filters the range selection applied
    range_source: str | None = None       # result | mayo
    blocked_reason: str | None = None     # the algorithm's own reason code
    blocked_detail: dict | None = None
    prov: Literal["derived"] = "derived"


def _range_unit(f: Fact) -> str:
    """The range's unit as recorded: one bound unit, two different ones joined (never equal to a value unit), or ""
    when neither bound states one (a unitless range; equal only to a unitless value)."""
    r = f.reference_range
    assert r is not None
    units = {u for u in (r.low_unit, r.high_unit) if u is not None}
    return "|".join(sorted(units))


def _node(f: Fact) -> Node | None:
    if f.value is None or not f.raw_codings:
        return None
    unit = f.value.unit or ""
    test = TestIdentity(system=f.raw_codings[0].system, code=f.raw_codings[0].code)
    rr = None
    if f.reference_range is not None:
        r = f.reference_range
        try:
            iv = Interval(lo=r.low, hi=r.high, unit=_range_unit(f))
        except ValueError:
            iv = None
        if iv is not None:
            rr = ReferenceRange(interval=iv, kind="reference", test=test, source=RANGE_SOURCE, source_ref=f.source_ref)
    return Node(id=f.fact_id, value=Interval.point(f.value.value, unit), test=test, reference_range=rr)


def _status(f: Fact, sel: Blocked) -> Status:
    lab = LABORATORY in f.category
    if f.reference_range is None and not lab:
        return "ineligible_observation_type"
    if f.reference_range is None and sel.reason == "mayo_unavailable":
        return "reference_source_unavailable"
    if f.reference_range is None and sel.reason in _FALLBACK_REASONS:
        return "missing_laboratory_range"
    return "unsupported_measurement"


def bucket(f: Fact, *, subject: Subject | None = None, mayo: MayoSource | None = None) -> Bucket:
    """The normative bucket of one numeric Observation fact."""
    node = _node(f)
    if node is None:
        return Bucket(fact_id=f.fact_id, status="unsupported_measurement",
                      blocked_reason="no_numeric_value" if f.value is None else "no_test_identity")
    sel = select_range(node, subject, mayo)
    if isinstance(sel, Blocked):
        return Bucket(fact_id=f.fact_id, status=_status(f, sel), blocked_reason=sel.reason,
                      blocked_detail=dict(sel.detail))
    assert node.value is not None
    name = cast(BucketName, next(n for n, b in buckets(sel.interval) if b.contains(node.value)))
    return Bucket(fact_id=f.fact_id, status="bucketed", bucket=name, interval=sel.interval.to_json(),
                  selection=tuple(sel.selection), range_source=sel.source.get("kind"))

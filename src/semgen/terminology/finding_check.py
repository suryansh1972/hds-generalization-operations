"""HDS-derived finding validation: does a finding the data provider attached to an Observation agree with that
Observation's own normative bucket?

This is terminology / evidence validation, not bucketing. Normative bucketing (``semgen.bucketing.normative``) only
places a recorded value below, within or above its reference interval and knows nothing of findings or concepts. The
finding is a statement by the data provider (an HDS interpretation of the result, carrying a SNOMED CT code); this
module reads that code's SNOMED CT definition, compares the direction it states with the bucket, and labels the finding.
It changes neither the bucket nor the finding, and it creates no concept.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from semgen.ingestion.fhir import Record
from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.reconciliation import SNOMED, MotifPolicy

if TYPE_CHECKING:
    from semgen.bucketing.normative import Bucket

CONFLICTING_CHECKS = ("conflicts_value_within_range", "conflicts_direction")


def reconcile_findings(record: Record, buckets: Mapping[str, Bucket], concept_model: ConceptModel | None,
                       policy: MotifPolicy) -> dict[str, str]:
    """Finding fact id -> how the HDS finding of an Observation compares with that Observation's own normative bucket
    (the same measurement read twice; the bucket is untouched):

    ``agrees`` (the finding's SNOMED CT definition states the bucket's direction), ``agrees_direction_not_stated``
    (outside the range; the finding states no direction), ``conflicts_value_within_range``, ``conflicts_direction``,
    or ``not_verifiable_no_bucket``."""
    pol = policy.section("snomed_measurement")
    directions = {bucket: set(codes) for bucket, codes in pol["bucket_interpretations"].items()}
    out = {}
    for f in record.facts:
        if f.kind != "finding":
            continue
        b = buckets.get(f.source_ref)
        if b is None or b.bucket is None:
            out[f.fact_id] = "not_verifiable_no_bucket"
        elif b.bucket not in directions:
            out[f.fact_id] = "conflicts_value_within_range"
        else:
            stated = {v for a in f.added if a.system == SNOMED and concept_model is not None
                      for t, v, _g in concept_model.defining(a.code) if t == pol["has_interpretation"]}
            other = set().union(*(codes for name, codes in directions.items() if name != b.bucket))
            out[f.fact_id] = ("agrees" if stated & directions[b.bucket] else "conflicts_direction" if stated & other
                              else "agrees_direction_not_stated")
    return out

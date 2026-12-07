"""What supports each statement of ``derived/<patient>.json.gz``, read against the patient's own resources.

A derived statement names a type, a concept and (usually) a stay: no resource and no time. Its supporting events are
found by exact identity only: events HDS gave the same code or the same ``stage1-id`` (the concept it read them as),
else (words-only statements) the same record wording, ignoring case and repeated spaces; in the named stay. Nothing is guessed, no code or event is made up
and nothing is dropped. Each statement gets one status:

* ``verified``: the events found show what the statement says;
* ``summary_unverified``: the events exist but cannot show it (no comparable doses, only orders or dispenses);
* ``conflicting``: the events found do not show it (one day only; no dose change among comparable doses);
* ``source_unavailable``: no resource of the patient carries the concept in that stay.

A derived statement never establishes a relation, a diagnosis or a motif: it describes the clinical member whose own
events support it. A dose change says nothing about why, or about the patient's response.
"""
from __future__ import annotations

from collections import defaultdict

from semgen.bucketing import Bucket
from semgen.concept_model import ConceptModel
from semgen.fhir import DerivedFact, Fact, Record
from semgen.model import _Frozen
from semgen.terminology import SNOMED, MotifPolicy

MEDICATION_KINDS = ("given on more than one day", "dose raised", "dose lowered")
FINDING_KINDS = ("abnormal on more than one day", "abnormal result")


class DerivedStatus(_Frozen):
    """One derived statement with what the record shows for it."""

    derived_id: str
    patient_id: str
    kind: str
    concept: str
    words_only: bool
    system: str | None
    code: str | None
    rule: str | None
    stage1_ids: tuple[str, ...]
    stay_id: str | None
    status: str
    reason: str
    matched_by: str | None = None                      # code | stage1_id | record_words
    supporting_fact_ids: tuple[str, ...] = ()
    first_time: str | None = None
    last_time: str | None = None
    days: int = 0
    dose_changes: tuple[dict, ...] = ()                # the first change found, per unit: from / to, with times
    duplicate_of: str | None = None                    # another statement of the same type with the same support


def _words(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


class _Index:
    def __init__(self, record: Record) -> None:
        self.code: dict[tuple[str, str, str], list[Fact]] = defaultdict(list)
        self.stage1: dict[tuple[str, str], list[Fact]] = defaultdict(list)
        self.words: dict[tuple[str, str], list[Fact]] = defaultdict(list)
        for f in record.facts:
            kind = "medication" if f.kind == "medication" else "finding" if f.kind == "finding" else None
            if kind is None:
                continue
            for a in f.added:
                self.code[(kind, a.system, a.code)].append(f)
                for sid in a.stage1_ids:
                    self.stage1[(kind, sid)].append(f)
            if kind == "medication":
                for w in {_words(f.text), *(_words(c.display) for c in f.raw_codings)} - {""}:
                    self.words[(kind, w)].append(f)

    def find(self, kind: str, d: DerivedFact) -> tuple[str | None, list[Fact]]:
        def in_stay(facts: list[Fact]) -> list[Fact]:
            return [f for f in facts if d.stay_id is None or f.stay_id == d.stay_id]
        by_code = in_stay(self.code.get((kind, d.system, d.code), [])) if d.system and d.code else []
        by_id = in_stay([f for sid in d.stage1_ids for f in self.stage1.get((kind, sid), [])])
        if by_code or by_id:                    # the code and the stage1-id name one HDS concept: both identify events
            return "code" if by_code else "stage1_id", by_code + by_id
        if d.words_only and d.concept.startswith("words:"):
            if hit := in_stay(self.words.get((kind, _words(d.concept[len("words:"):])), [])):
                return "record_words", hit
        return None, []


def _days(facts: list[Fact]) -> set[str]:
    return {f.time[:10] for f in facts if f.time}


def _dose_changes(facts: list[Fact], raised: bool) -> tuple[bool, list[dict]]:
    """(whether any two doses are comparable, the first change in the stated direction per unit), in time order."""
    by_unit: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        if f.dose is not None and f.time:
            by_unit[f.dose.unit or ""].append(f)
    comparable, changes = False, []
    for unit, fs in sorted(by_unit.items()):
        fs.sort(key=lambda f: (f.time or "", f.fact_id))
        comparable = comparable or len(fs) > 1
        for a, b in zip(fs, fs[1:], strict=False):
            assert a.dose is not None and b.dose is not None
            if (b.dose.value > a.dose.value) if raised else (b.dose.value < a.dose.value):
                changes.append({"unit": unit, "from": a.dose.value, "to": b.dose.value, "from_time": a.time,
                                "to_time": b.time, "from_fact_id": a.fact_id, "to_fact_id": b.fact_id})
                break
    return comparable, changes


def _assess(d: DerivedFact, facts: list[Fact]) -> tuple[str, str, list[Fact], list[dict]]:
    """(status, reason, the events used, dose changes) for the matched events."""
    if not facts:
        return "source_unavailable", "no resource of the patient carries this concept in the named stay", [], []
    if d.kind == "abnormal result":
        return "verified", "an observation carries this finding", facts, []
    if d.kind == "abnormal on more than one day":
        if len(_days(facts)) > 1:
            return "verified", "observations carry this finding on several days", facts, []
        return "conflicting", "the observations carrying this finding fall on one day", facts, []
    given = [f for f in facts if f.resource_type == "MedicationAdministration"]
    if d.kind == "given on more than one day":
        if len(_days(given)) > 1:
            return "verified", "administrations on several days", given, []
        if len(_days(facts)) > 1:
            return "summary_unverified", "only orders, dispenses or statements fall on several days", facts, []
        return "conflicting", "the recorded events fall on one day", facts, []
    raised = d.kind == "dose raised"
    comparable, changes = _dose_changes(given, raised)
    if changes:
        return "verified", "a later administration records a " + ("higher" if raised else "lower") + " dose", given, changes
    if comparable:
        return "conflicting", "the recorded administration doses show no such change", given, []
    return "summary_unverified", "no two administrations with a comparable dose", facts, []


def resolve(record: Record) -> tuple[DerivedStatus, ...]:
    """Every derived statement of the patient, in file order, each with its status and support."""
    index = _Index(record)
    out: list[DerivedStatus] = []
    seen: dict[tuple[str, tuple[str, ...]], str] = {}
    for d in record.derived:
        used: list[Fact]
        changes: list[dict]
        kind = "medication" if d.kind in MEDICATION_KINDS else "finding" if d.kind in FINDING_KINDS else None
        if kind is None:
            matched_by, status, reason, used, changes = None, "source_unavailable", "unknown statement type", [], []
        else:
            matched_by, facts = index.find(kind, d)
            facts = sorted({f.fact_id: f for f in facts}.values(), key=lambda f: f.fact_id)
            status, reason, used, changes = _assess(d, facts)
        support = tuple(sorted(f.fact_id for f in used))
        times = sorted(f.time for f in used if f.time)
        duplicate = seen.get((d.kind, support)) if support else None
        if support:
            seen.setdefault((d.kind, support), d.derived_id)
        out.append(DerivedStatus(
            derived_id=d.derived_id, patient_id=record.patient_id, kind=d.kind, concept=d.concept,
            words_only=d.words_only, system=d.system, code=d.code, rule=d.rule, stage1_ids=d.stage1_ids,
            stay_id=d.stay_id, status=status, reason=reason, matched_by=matched_by, supporting_fact_ids=support,
            first_time=times[0] if times else None, last_time=times[-1] if times else None, days=len(_days(used)),
            dose_changes=tuple(changes), duplicate_of=duplicate))
    return tuple(out)


CONFLICTING_CHECKS = ("conflicts_value_within_range", "conflicts_direction")


def reconcile_findings(record: Record, buckets: dict[str, Bucket], concept_model: ConceptModel | None,
                       policy: MotifPolicy) -> dict[str, str]:
    """Finding fact id -> how the HDS finding of an Observation compares with that Observation's own normative bucket
    (the same measurement read twice; bucketing itself is untouched):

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

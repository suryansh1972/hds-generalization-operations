"""Stage 6, attribute removal: semantic redundancy reduction that loses no patient information. It runs after
patient-constrained construction and never changes the complete motif: it labels every attribute and computes a
reduced projection.

``attribute_retained``: ``true`` retain; ``false`` a representation that another retained member states completely;
``null`` pending review. Every decision has a reason and evidence; only a rule below or a review record gives
``false``. A removed member names the retained member that stands for it (``merged_into``); in the reduced projection
its edges, relation records and knowledge rows move there, so nothing it stated or supported is lost. Recorded values,
times, codes and provenance (Observations, buckets, Conditions, medication and procedure events) are structural and
never removed; nor is any recorded clinical attribute (a medication, procedure, finding or symptom).

Rules, in order:

1. a review record (``review:<reason>``);
2. **definitional redundancy** (``entailed_by_the_recorded_disease_definition``): a categorical label *derived* from
   measurements that the recorded disease's own SNOMED CT definition entails (same observable and interpretation, or
   the reading names the disease's own concept). Only the label goes; its Observations (values, times, ranges,
   provenance) stay and point at the disease, which then carries the label's relation records;
3. **equivalent representation** (``represented_by_recorded_condition``): a derived phenotype label that is the same
   concept as a recorded Condition of the motif. The Condition stands for it; both occurrence sets stay;
4. otherwise ``true`` (``unique_patient_information``).

No external-knowledge criterion (frequency, relevance, missing knowledge) removes or suspends patient information:
where applicable disease-phenotype rows state a frequency, ``information`` records ``P(phenotype | disease)`` as the
interval they state and ``-log2 P`` as the corresponding interval, for review only. A broader recorded diagnosis is
never removed because a more specific one exists; recorded concepts are never removed for being hierarchically
related.

The disease anchor is never removed. ``reduced_qualifies`` says whether qualifying support remains in the projection
(on a retained patient-grounded attribute, or transferred to the member that stands for a removed one).
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from semgen.construction import MotifMember, PatientMotif
from semgen.model import _Frozen
from semgen.terminology import MotifPolicy

PHENOTYPE_KINDS = ("measurement_phenotype", "condition_phenotype", "symptom")
CONDITION_KINDS = ("condition_phenotype", "symptom", "disease")
_FRACTION = re.compile(r"(\d+)/(\d+)")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")
_HPO = re.compile(r"HP[:_](\d{7})")


class RetentionReview(_Frozen):
    """An explicit, reviewed decision about one attribute of one motif."""

    motif_id: str
    attribute_id: str
    attribute_retained: bool
    review_id: str
    reason: str


@dataclass(frozen=True)
class MotifFacts:
    """What retention needs to know about the relations of one motif (computed from the same knowledge resources)."""

    frequency_by_relation: dict[str, tuple[str, ...]] = field(default_factory=dict)
    definitional: frozenset[str] = frozenset()                # relation ids that are part of the disease definition


def frequency_class(value: str, policy: MotifPolicy) -> str | None:
    classes = {k: v for k, v in policy.section("hpo_frequency_classes").items() if k.startswith("HP:")}
    v = value.strip()
    if m := _HPO.fullmatch(v):
        key = f"HP:{m.group(1)}"
        return key if key in classes else None
    pct = None
    if m := _FRACTION.fullmatch(v):
        n, d = int(m.group(1)), int(m.group(2))
        pct = 100.0 * n / d if d and n <= d else None
    elif m := _PERCENT.fullmatch(v):
        pct = float(m.group(1))
    if pct is None:
        return None
    for key, c in classes.items():
        if c["lo"] <= pct <= c["hi"] or (c["lo"] < pct < c["hi"] + 1 and c["hi"] < 100):
            return key
    return None


def probability_interval(value: str, policy: MotifPolicy) -> tuple[float, float] | None:
    """P(phenotype | disease) as one frequency value states it: a point for a fraction or percentage, the published
    range for an HPO frequency class; None when it states none."""
    v = value.strip()
    if m := _FRACTION.fullmatch(v):
        n, d = int(m.group(1)), int(m.group(2))
        return (n / d, n / d) if d and 0 < n <= d else None
    if m := _PERCENT.fullmatch(v):
        p = float(m.group(1)) / 100
        return (p, p) if 0 < p <= 1 else None
    if m := _HPO.fullmatch(v):
        c = policy.section("hpo_frequency_classes").get(f"HP:{m.group(1)}")
        return (c["lo"] / 100, c["hi"] / 100) if c and c["lo"] > 0 else None
    return None


def information(freqs: Iterable[str], policy: MotifPolicy) -> dict:
    """``{"status", "frequency", "probability": [lo, hi], "bits": [lo, hi]}``: self-information -log2 P over the
    stated interval. Values whose intervals do not overlap conflict: unknown."""
    values = sorted(set(freqs))
    if not values:
        return {"status": "unknown_no_frequency"}
    intervals = [probability_interval(v, policy) for v in values]
    if any(i is None for i in intervals):
        return {"status": "unknown_unreadable_frequency", "frequency": values}
    found = [i for i in intervals if i is not None]
    if max(lo for lo, _ in found) > min(hi for _, hi in found):
        return {"status": "unknown_conflicting_frequency", "frequency": values}
    lo, hi = min(lo for lo, _ in found), max(hi for _, hi in found)
    return {"status": "stated", "frequency": values, "probability": [round(lo, 4), round(hi, 4)],
            "bits": [round(-math.log2(hi), 4) + 0.0, round(-math.log2(lo), 4) + 0.0]}


Decision = tuple[bool | None, str, tuple[str, ...], str | None, str]   # retained, reason, evidence, merged into, kind
SEMANTIC = "semantic_redundancy"


def _decide(m: MotifMember, motif: PatientMotif, facts: MotifFacts,
            reviews: dict[tuple[str, str], RetentionReview], disease: str,
            conditions: dict[str, str]) -> Decision:
    if m.role != "attribute":
        return None, "not_an_attribute", (), None, ""
    if (r := reviews.get((motif.motif_id, m.attribute_id or m.member_id))) is not None:
        return r.attribute_retained, f"review:{r.reason}", (r.review_id,), None, "review"
    if m.kind == "measurement_phenotype":       # a derived label: its Observations are members and always stay
        if entailed := tuple(sorted(set(m.supporting) & facts.definitional)):
            return False, "entailed_by_the_recorded_disease_definition", entailed, disease, SEMANTIC
        if (same := conditions.get(m.concept or "")) is not None:
            return False, "represented_by_recorded_condition", (same,), same, SEMANTIC
    return True, "unique_patient_information", (), None, ""


def _member_frequencies(m: MotifMember, facts: MotifFacts) -> list[str]:
    return [f for rid in m.supporting for f in facts.frequency_by_relation.get(rid, ())]


def assess(motif: PatientMotif, facts: MotifFacts, policy: MotifPolicy,
           reviews: dict[tuple[str, str], RetentionReview] | None = None) -> PatientMotif:
    """The motif with every decision and its reduced projection (the complete motif unchanged)."""
    reviews = reviews or {}
    disease = next(m.member_id for m in motif.members if m.role == "disease_concept" and m.disease_role == "anchor")
    conditions = {m.concept: m.member_id for m in motif.members
                  if m.role == "attribute" and m.kind in CONDITION_KINDS and m.concept}
    decisions = {m.member_id: _decide(m, motif, facts, reviews, disease, conditions) for m in motif.members}

    def final(target: str | None) -> str | None:
        """Follow a chain of removed targets to the retained member (the disease anchor is never removed)."""
        seen = set()
        while target is not None and decisions[target][0] is False:
            if target in seen or decisions[target][3] is None:
                return disease
            seen.add(target)
            target = decisions[target][3]
        return target

    members = []
    for m in motif.members:
        state, reason, ev, target, kind = decisions[m.member_id]
        info: dict = {}
        if m.role == "attribute" and m.kind in PHENOTYPE_KINDS:
            info = information(_member_frequencies(m, facts), policy)
        members.append(m.model_copy(update={"attribute_retained": state, "retention_reason": reason,
                                            "retention_evidence": ev, "information": info,
                                            "merged_into": final(target) if state is False else None,
                                            "retention_kind": kind}))
    reduced = _reachable(motif, members)
    related = {m.member_id for m in members if m.role == "disease_concept"} & reduced
    dependent = any(e.relation_ids and e.source in related and e.target in related for e in motif.edges)
    qualifies = dependent or any(m.role == "attribute" and m.supporting
                                 and (m.member_id in reduced or m.merged_into in reduced) for m in members)
    return motif.model_copy(update={"members": tuple(members), "reduced_member_ids": tuple(sorted(reduced)),
                                    "reduced_qualifies": qualifies})


def reduced_edges(motif: PatientMotif) -> list[dict]:
    """The projection's edges: an edge of a removed member moves to the member that stands for it (marked with
    ``transferred_from``) with its relation records and knowledge rows; an edge of a member removed with no stand-in is
    dropped."""
    keep = set(motif.reduced_member_ids)
    stand_in = {m.member_id: m.merged_into for m in motif.members if m.member_id not in keep}
    out: dict[tuple[str, str, str], dict] = {}
    for e in motif.edges:
        s = e.source if e.source in keep else stand_in.get(e.source)
        t = e.target if e.target in keep else stand_in.get(e.target)
        if s is None or t is None or s == t or s not in keep or t not in keep:
            continue
        row = out.setdefault((s, t, e.rel), {"source": s, "target": t, "rel": e.rel, "prov": e.prov,
                                             "relation_ids": set(), "transferred_from": set(), "kg_edges": []})
        row["relation_ids"] |= set(e.relation_ids)
        row["kg_edges"].extend(k for k in e.kg_edges if k not in row["kg_edges"])
        row["transferred_from"] |= {x for x, y in ((e.source, s), (e.target, t)) if x != y}
    return [{**v, "relation_ids": sorted(v["relation_ids"]), "transferred_from": sorted(v["transferred_from"])}
            for _, v in sorted(out.items())]


def _reachable(motif: PatientMotif, members: list[MotifMember]) -> set[str]:
    """Members reachable from the patient once removed members are replaced by their stand-ins."""
    removed = {m.member_id: m.merged_into for m in members if m.attribute_retained is False}
    adj: dict[str, set[str]] = defaultdict(set)
    for e in motif.edges:
        s = removed[e.source] if e.source in removed else e.source
        t = removed[e.target] if e.target in removed else e.target
        if s is not None and t is not None:
            adj[s].add(t)
            adj[t].add(s)
    root = next(m.member_id for m in members if m.role == "patient")
    seen, stack = {root}, [root]
    while stack:
        for n in adj[stack.pop()]:
            if n not in seen:
                seen.add(n)
                stack.append(n)
    return seen


def load_reviews(rows: Iterable[dict]) -> dict[tuple[str, str], RetentionReview]:
    out = {}
    for row in rows:
        r = RetentionReview.model_validate(row)
        out[(r.motif_id, r.attribute_id)] = r
    return out

"""Stage 6, attribute removal: the only generalization operation. It runs after knowledge-enriched construction and
never changes the complete motif: it labels every attribute and context concept, and computes a reduced projection.

``attribute_retained``: ``true`` retain; ``false`` explicitly justified non-retention; ``null`` insufficient evidence
or pending review. Every decision has a reason and evidence. Only a rule below or a review record gives ``false``.
A removed member names the retained member that stands for it (``merged_into``); in the reduced projection its
edges and supporting evidence move there, so nothing it stated or supported is lost. Recorded values, times and
provenance (Observations, buckets, Conditions, medication events) are structural and are never removed.

Rules, in order:

1. a review record (``review:<reason>``);
2. **definitional redundancy** (``entailed_by_the_recorded_disease_definition``): a categorical label derived from
   measurements that is entailed by the diagnosis itself (the recorded disease's own SNOMED CT definition states the
   same observable and interpretation, or the reading names the disease's own concept) restates it. Only the label
   goes; its Observations (values, times, ranges, provenance) stay and point at the disease;
3. **exact duplication**: a context concept that is the same concept as a patient-grounded member
   (``represented_by_patient_grounded_member``) or as the recorded disease itself (``restates_the_recorded_disease``);
   a derived phenotype label equal to a recorded Condition (``represented_by_recorded_condition``);
4. **hierarchical redundancy** (context only, ``broader_than_retained_concept``): a broader context phenotype of a
   retained more specific phenotype (HPO ``is-a``), or a parent disease of the anchor that SNOMED CT also states is an
   ancestor of the recorded disease. Distinct patient assertions are never removed because they are hierarchically
   related;
5. frequency-informed assessment of phenotype attributes: obligate / very frequent / frequent stay ``null`` review
   candidates, occasional / very rare ``true``, missing or conflicting ``null``. No information-content threshold
   removes anything;
6. otherwise ``true``.

**Self-information.** Where applicable disease-phenotype rows state a frequency, ``information`` records
``P(phenotype | disease)`` as the interval they state (a fraction or percentage is a point, an HPO frequency class its
published range) and ``-log2 P`` as the corresponding interval. Disagreeing or missing values are reported as unknown.
It informs review only.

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
    """What retention needs to know about the sources of one motif (computed from the same knowledge resources)."""

    frequency_by_relation: dict[str, tuple[str, ...]] = field(default_factory=dict)
    definitional: frozenset[str] = frozenset()                # relation ids that are part of the disease definition
    disease_cuis: frozenset[str] = frozenset()                # the motif's recorded diseases' own concepts
    broader_than: dict[str, str] = field(default_factory=dict)   # member id -> a more specific retained member id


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


def _phenotype_state(freqs: Iterable[str], policy: MotifPolicy) -> tuple[bool | None, str, tuple[str, ...]]:
    freqs = sorted(set(freqs))
    if not freqs:
        return None, "frequency_missing", ()
    found = {f: frequency_class(f, policy) for f in freqs}
    ev = tuple(f"{f}->{c}" for f, c in found.items())
    if any(c is None for c in found.values()):
        return None, "frequency_unclassifiable", ev
    names = {policy.section("hpo_frequency_classes")[c]["name"] for c in found.values() if c is not None}
    if len(names) > 1:
        return None, "frequency_classes_disagree", ev
    name = names.pop()
    if name in ("Obligate",):
        return None, "strong_redundancy_candidate_obligate", ev
    if name in ("Very frequent", "Frequent"):
        return None, f"redundancy_review_candidate_{name.lower().replace(' ', '_')}", ev
    if name in ("Occasional", "Very rare"):
        return True, f"informative_frequency_{name.lower().replace(' ', '_')}", ev
    return None, f"frequency_class_{name.lower()}", ev


Decision = tuple[bool | None, str, tuple[str, ...], str | None, str]   # retained, reason, evidence, merged into, kind


SEMANTIC, RELEVANCE = "semantic_redundancy", "contextual_relevance"


INFORMATIVE_FREQUENCY = {"Obligate", "Very frequent", "Frequent"}
UNINFORMATIVE_FREQUENCY = {"Occasional", "Very rare"}


def _relevance(m: MotifMember, policy: MotifPolicy) -> Decision:
    """Contextual relevance of one external concept, read from what enrichment stored on it (the rows, their classes
    and sources, the recorded concept it touches, the clinical members that connect to it). A concept excluded here is
    not redundant: it stays in the complete motif and its rows stay available; there is no stand-in."""
    ctx = m.context
    rows = ctx.get("kg_edges", ())
    cats, basis = set(ctx.get("categories", ())), set(ctx.get("basis", ()))
    classes = {str(e.get("class")) for e in rows}
    if rows and all(e.get("conflict") for e in rows):
        return None, "sources_conflict", tuple(sorted({str(e.get("label")) for e in rows})), None, RELEVANCE
    if rows and classes == {"investigational_indication"}:
        return None, "investigational_use_only", (), None, RELEVANCE
    recorded = bool(ctx.get("recorded_for_patient"))
    if classes == {"interaction"} and not recorded:
        return False, "unrecorded_interaction_partner", (), None, RELEVANCE
    if recorded:
        reason = "applicable_recorded_interaction" if classes == {"interaction"} else "relationship_with_recorded_concept"
        return True, reason, tuple(sorted(basis)), None, RELEVANCE
    if m.kind == "gene":
        return True, "shared_biological_evidence", (), None, RELEVANCE
    if "shared_by_members" in basis or int(ctx.get("connected_members") or 0) >= 2:
        return True, "shared_external_evidence", (f"{ctx.get('connected_members')} clinical members",), None, RELEVANCE
    if "disease_phenotypes" in cats:
        freqs = [f for e in rows if e.get("category") == "disease_phenotypes" for f in e.get("frequency", ())]
        names = {policy.section("hpo_frequency_classes")[c]["name"] for f in freqs
                 if (c := frequency_class(f, policy)) is not None}
        if names & INFORMATIVE_FREQUENCY:
            return True, "informative_disease_phenotype", tuple(sorted(names)), None, RELEVANCE
        if names and names <= UNINFORMATIVE_FREQUENCY:
            return False, "insufficient_patient_relevance", tuple(sorted(names)), None, RELEVANCE
        return None, "insufficient_evidence_for_decision", (), None, RELEVANCE
    if cats & {"disease_parents", "phenotype_parents"}:
        return True, "hierarchy_of_recorded_concept", (), None, RELEVANCE
    if "broader_indication_of_a_recorded_disease" in basis:
        return True, "applicable_alternative_indication", (), None, RELEVANCE
    return False, "generic_external_knowledge", tuple(sorted(cats)), None, RELEVANCE


def _decide(m: MotifMember, motif: PatientMotif, facts: MotifFacts, policy: MotifPolicy,
            reviews: dict[tuple[str, str], RetentionReview], disease: str,
            conditions: dict[str, str]) -> Decision:
    if m.role not in ("attribute", "context_concept"):
        return None, "not_an_attribute", (), None, ""
    if (r := reviews.get((motif.motif_id, m.attribute_id or m.member_id))) is not None:
        return r.attribute_retained, f"review:{r.reason}", (r.review_id,), None, "review"
    if m.role == "context_concept":
        if same := m.context.get("same_concept_as"):
            return False, "represented_by_patient_grounded_member", (same,), same, SEMANTIC
        if m.kind in ("phenotype", "disease") and (hit := facts.disease_cuis & set(m.context.get("umls_cuis", ()))):
            return False, "restates_the_recorded_disease", tuple(sorted(hit)), disease, SEMANTIC
        if (target := facts.broader_than.get(m.member_id)) is not None:
            return False, "broader_than_retained_concept", (target,), target, SEMANTIC
        return _relevance(m, policy)
    if m.kind in PHENOTYPE_KINDS:
        if m.kind == "measurement_phenotype":
            if entailed := tuple(sorted(set(m.supporting) & facts.definitional)):
                return False, "entailed_by_the_recorded_disease_definition", entailed, disease, SEMANTIC
            if (same := conditions.get(m.concept or "")) is not None:
                return False, "represented_by_recorded_condition", (same,), same, SEMANTIC
        state, reason, ev = _phenotype_state((f for rid in m.supporting for f in facts.frequency_by_relation.get(rid, ())),
                                             policy)
        return state, reason, ev, None, ""
    return True, "no_removal_policy_for_kind", (), None, ""


def _member_frequencies(m: MotifMember, facts: MotifFacts) -> list[str]:
    if m.role == "attribute":
        return [f for rid in m.supporting for f in facts.frequency_by_relation.get(rid, ())]
    return [f for e in m.context.get("kg_edges", ()) if e.get("category") == "disease_phenotypes"
            and e.get("applicability") in ("applicable", "source_mapped") for f in e.get("frequency", ())]


def assess(motif: PatientMotif, facts: MotifFacts, policy: MotifPolicy,
           reviews: dict[tuple[str, str], RetentionReview] | None = None) -> PatientMotif:
    """The motif with every decision and its reduced projection (the complete motif unchanged)."""
    reviews = reviews or {}
    disease = next(m.member_id for m in motif.members if m.role == "disease_concept" and m.disease_role == "anchor")
    conditions = {m.concept: m.member_id for m in motif.members
                  if m.role == "attribute" and m.kind in CONDITION_KINDS and m.concept}
    decisions = {m.member_id: _decide(m, motif, facts, policy, reviews, disease, conditions) for m in motif.members}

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
        if (m.role == "attribute" and m.kind in PHENOTYPE_KINDS) or (m.role == "context_concept"
                                                                     and m.kind == "phenotype"):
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

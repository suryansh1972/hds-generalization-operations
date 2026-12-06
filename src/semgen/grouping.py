"""Stage 4, disease grouping: which recorded diseases form one clinical pattern.

Evidence is only a **relation between two recorded diseases** that a qualifying record states (``semgen.relations``):

* ``equivalence``: the same SNOMED CT concept recorded under two keys (``SNOMED_same_concept``);
* ``subtype``: one is a subtype of the other in the SNOMED CT inferred is-a hierarchy, any ancestor
  (``SNOMED_is_a``); the more specific diagnosis is the anchor;
* ``dependency``: a SNOMED CT ``due to`` / ``after`` / ``associated with`` definition (``SNOMED_due_to`` ...); the
  disease whose definition carries the attribute is the *dependent*, the attribute's value its *cause*, the cause is
  the anchor.

Hierarchy and equivalence qualify only when both diagnoses are recorded in a common stay; a dependent recorded only
before its cause is demoted. Records that do not qualify (another episode, unclear order) are kept as contextual
``possible links`` and never group. Audited and not used: OptimusKG has no disease-disease clinical relation
(``DIS-DIS`` is ``PARENT``, a hierarchy); UMLS offers classification / mapping relations and undirected associations;
MIMIC FHIR has no explicit Condition-to-Condition reference. Shared drugs, phenotypes, genes, encounters and common
ancestors never group diseases.

Rules (deterministic, one hop, no transitive closure):

1. every recorded disease is a candidate; a related disease need not qualify on its own;
2. a candidate is a **pattern anchor** when it is the anchor of a link, or has qualifying patient-grounded support of
   its own (a drug, finding, procedure...);
3. the motif of an anchor holds the anchor, the diseases linked to it with it as anchor (their relations to each other
   included) and the attributes that qualify for any of them, each still attached to the disease its relation names;
4. a disease that is a related member of another motif keeps its own motif only when that motif would not already hold
   its whole group; identical groups are one motif; membership may overlap.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from semgen.relations import Anchor, RelationRecord

MOTIF_DEFINITION_VERSION = "patient-disease-group-1"


def _h(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def motif_id_of(patient_id: str, disease_key: str) -> str:
    return _h(patient_id, disease_key, MOTIF_DEFINITION_VERSION)


SUBTYPE, EQUIVALENCE, DEPENDENCY, ASSOCIATION, TEMPORAL = "subtype", "equivalence", "dependency", "association", "temporal"
CATEGORY = {"SNOMED_is_a": SUBTYPE, "SNOMED_same_concept": EQUIVALENCE, "SNOMED_due_to": DEPENDENCY,
            "SNOMED_associated_with": ASSOCIATION, "SNOMED_after": TEMPORAL}
DIRECTED = {SUBTYPE: True, DEPENDENCY: True, TEMPORAL: True, EQUIVALENCE: False, ASSOCIATION: False}


def category_of(relation_type: str) -> str:
    return CATEGORY.get(relation_type, DEPENDENCY)


@dataclass(frozen=True)
class Dependency:
    """A qualifying link between two recorded diseases. ``dependent`` -> ``cause`` reads: the dependent is due to /
    after the cause; is a subtype of it; or is the same concept. ``anchor`` is the one of the two that anchors the
    motif (the cause; the more specific disease; the first of two equivalent keys)."""

    dependent: str                         # disease key
    cause: str                             # disease key
    relation_type: str
    relation_ids: tuple[str, ...]          # the relation records that state it (seen from either disease)
    evidence: tuple[str, ...]
    category: str = DEPENDENCY
    anchor: str = ""


@dataclass(frozen=True)
class Plan:
    """One motif: its anchor, related diseases and the links among them."""

    anchor: str
    related: tuple[str, ...]
    dependencies: tuple[Dependency, ...]

    @property
    def diseases(self) -> tuple[str, ...]:
        return (self.anchor, *self.related)


def dependencies(anchors: list[Anchor], relations: list[RelationRecord]) -> list[Dependency]:
    """The links among the patient's recorded diseases, from the qualifying disease-disease relation records (each is
    seen from both diseases; it is one link)."""
    by_code: dict[str, list[str]] = {}
    for a in anchors:
        for code in a.snomed:
            by_code.setdefault(code, []).append(a.key)
    found: dict[tuple[str, str, str], tuple[list[str], list[str]]] = {}
    for r in relations:
        if not (r.qualifies and r.attribute_kind == "disease"):
            continue
        for other in by_code.get(r.attribute_key, ()):
            if other == r.disease_key:
                continue
            dependent, cause = ((r.disease_key, other) if r.direction in ("disease->other_disease", "equivalent")
                                else (other, r.disease_key))
            if r.direction == "equivalent" or r.relation_type == "SNOMED_associated_with":   # no roles: a structural order
                dependent, cause = sorted((dependent, cause), key=lambda k: (not k.startswith("KG:"), k))[::-1]
            ids, ev = found.setdefault((dependent, cause, r.relation_type), ([], []))
            ids.append(r.relation_id)
            ev.extend(r.evidence)
    out = []
    for (d, c, t), (ids, ev) in sorted(found.items()):
        cat = category_of(t)
        out.append(Dependency(d, c, t, tuple(sorted(set(ids))), tuple(dict.fromkeys(ev)), cat,
                              d if cat == SUBTYPE else c))
    return out


def plan(anchors: list[Anchor], deps: list[Dependency], supported: set[str]) -> list[Plan]:
    """The motifs of one patient. ``supported``: disease keys with a qualifying non-disease relation of their own."""
    linked: dict[str, set[str]] = {}
    for d in deps:
        other = d.cause if d.anchor == d.dependent else d.dependent
        linked.setdefault(d.anchor, set()).add(other)
    groups: dict[frozenset[str], Plan] = {}
    for a in sorted(anchors, key=lambda a: a.key):
        if not (linked.get(a.key) or a.key in supported):
            continue
        related = tuple(sorted(linked.get(a.key, ())))
        members = {a.key, *related}
        groups.setdefault(frozenset(members), Plan(a.key, related, tuple(
            d for d in deps if d.dependent in members and d.cause in members)))
    # a disease already a related member of a motif that holds its whole group needs no motif of its own
    kept = [p for p in groups.values()
            if not any(q is not p and p.anchor in q.related and set(p.diseases) <= set(q.diseases)
                       for q in groups.values())]
    return sorted(kept, key=lambda p: p.anchor)


def unsupported_links(plans: list[Plan], supported: set[str]) -> set[str]:
    """Relation ids of the subtype / equivalence links of motifs that have nothing patient-grounded behind them: no
    member with qualifying support of its own, and no explicit dependency / association / temporal link. The hierarchy then relates two diagnoses but
    describes no pattern, so those records are not qualifying."""
    out: set[str] = set()
    for p in plans:
        if any(k in supported for k in p.diseases) or any(d.category not in (SUBTYPE, EQUIVALENCE) for d in p.dependencies):
            continue
        out |= {i for d in p.dependencies if d.category in (SUBTYPE, EQUIVALENCE) for i in d.relation_ids}
    return out

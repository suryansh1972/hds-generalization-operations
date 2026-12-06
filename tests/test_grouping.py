"""Disease grouping: directed SNOMED CT dependencies only, one hop, independent diseases kept apart."""
from types import SimpleNamespace as NS

from semgen.grouping import Dependency, dependencies, plan


def anchor(key, code=None):
    return NS(key=key, snomed=(code,) if code else ())


def rel(rid, disease, other_code, direction, kind="disease", qualifies=True, typ="SNOMED_due_to"):
    return NS(relation_id=rid, disease_key=disease, attribute_key=other_code, attribute_kind=kind, qualifies=qualifies,
              direction=direction, relation_type=typ, evidence=(f"ev-{rid}",))


A, B, C, D_ = (anchor("A", "1"), anchor("B", "2"), anchor("C", "3"), anchor("D", "4"))


def test_direction_is_kept_the_dependent_is_the_disease_that_carries_the_attribute():
    # B is due to A: seen from B (disease->other) and from A (other->disease): one dependency
    deps = dependencies([A, B], [rel("r1", "B", "1", "disease->other_disease"),
                                 rel("r2", "A", "2", "other_disease->disease")])
    assert deps == [Dependency("B", "A", "SNOMED_due_to", ("r1", "r2"), ("ev-r1", "ev-r2"), "dependency", "A")]


def test_only_qualifying_disease_relations_count():
    deps = dependencies([A, B], [rel("r1", "B", "1", "disease->other_disease", qualifies=False),
                                 rel("r2", "B", "1", "disease->other_disease", kind="medication")])
    assert deps == []


def test_a_dependent_without_support_is_represented_in_its_cause_motif_only():
    deps = dependencies([A, B], [rel("r1", "B", "1", "disease->other_disease")])
    [p] = plan([A, B], deps, supported=set())
    assert (p.anchor, p.related) == ("A", ("B",)) and p.diseases == ("A", "B")


def test_independent_diseases_stay_independent_and_shared_attributes_group_nothing():
    # A and C each have their own support (say they share a drug): two motifs, never one
    plans = plan([A, C], [], supported={"A", "C"})
    assert [(p.anchor, p.related) for p in plans] == [("A", ()), ("C", ())]


def test_a_disease_without_support_or_dependency_has_no_motif():
    assert plan([A, D_], [], supported={"A"}) and [p.anchor for p in plan([A, D_], [], supported={"A"})] == ["A"]


def test_a_related_disease_whose_whole_group_is_in_another_motif_has_no_motif_of_its_own():
    deps = dependencies([A, B], [rel("r1", "B", "1", "disease->other_disease")])
    plans = plan([A, B], deps, supported={"B"})                       # B has support of its own, already in A's motif
    assert [(p.anchor, p.related) for p in plans] == [("A", ("B",))]


def test_a_related_disease_with_its_own_downstream_pattern_keeps_its_motif_and_membership_overlaps():
    deps = dependencies([A, B, C], [rel("r1", "B", "1", "disease->other_disease"),
                                    rel("r2", "C", "2", "disease->other_disease")])
    plans = plan([A, B, C], deps, supported=set())
    assert [(p.anchor, p.related) for p in plans] == [("A", ("B",)), ("B", ("C",))]


def test_subtype_makes_the_more_specific_disease_the_anchor_and_any_ancestor_counts():
    # A is a subtype of B (seen from A), and of C: both are related diseases of A, which anchors
    deps = dependencies([A, B, C], [rel("r1", "A", "2", "disease->other_disease", typ="SNOMED_is_a"),
                                    rel("r2", "B", "1", "other_disease->disease", typ="SNOMED_is_a"),
                                    rel("r3", "A", "3", "disease->other_disease", typ="SNOMED_is_a")])
    assert {(d.dependent, d.cause, d.category, d.anchor) for d in deps} == {
        ("A", "B", "subtype", "A"), ("A", "C", "subtype", "A")}
    [p] = plan([A, B, C], deps, supported={"B"})                     # B's own support does not give it a second motif
    assert (p.anchor, p.related) == ("A", ("B", "C"))


def test_equivalent_keys_are_one_motif_anchored_on_the_knowledge_graph_key():
    kg, rec = anchor("KG:X", "9"), anchor("UMLS:Y", "9")
    deps = dependencies([kg, rec], [rel("r1", "UMLS:Y", "9", "equivalent", typ="SNOMED_same_concept")])
    assert [(d.dependent, d.cause, d.category) for d in deps] == [("UMLS:Y", "KG:X", "equivalence")]
    [p] = plan([kg, rec], deps, supported=set())
    assert (p.anchor, p.related) == ("KG:X", ("UMLS:Y",))


def test_one_hop_only_a_chain_is_not_closed_transitively():
    deps = dependencies([A, B, C], [rel("r1", "B", "1", "disease->other_disease"),
                                    rel("r2", "C", "2", "disease->other_disease")])
    plans = {p.anchor: p for p in plan([A, B, C], deps, supported=set())}
    assert plans["A"].related == ("B",) and plans["B"].related == ("C",) and "C" not in plans["A"].diseases


def test_one_cause_with_several_dependents_is_one_motif_and_identical_groups_are_merged():
    deps = dependencies([A, B, C], [rel("r1", "B", "1", "disease->other_disease"),
                                    rel("r2", "C", "1", "disease->other_disease", typ="SNOMED_after")])
    plans = plan([A, B, C], deps, supported={"A"})
    assert [(p.anchor, p.related) for p in plans] == [("A", ("B", "C"))]
    assert {d.relation_type for d in plans[0].dependencies} == {"SNOMED_due_to", "SNOMED_after"}

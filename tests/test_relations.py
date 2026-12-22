"""The relationship families of the disease-centred methodology, one unit at a time: measurement (SNOMED CT Interprets /
Has interpretation, same-concept readings), MED-RT in both orientations, contraindication, disease references, and the
procedure family (Has focus only)."""
from semgen.identification.relations import (
    Anchor,
    Attributes,
    Product,
    Sources,
    disease_disease_relations,
    indication_relations,
    measurement_relations,
    medrt_relations,
    procedure_relations,
)
from semgen.ingestion.fhir import AddedCoding, Fact
from semgen.knowledge.optimuskg import DrugDiseaseAssociation, RelationAssertion
from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.reconciliation import Resolution, load_policy
from semgen.terminology.snomed import Hierarchy

SCT = "http://snomed.info/sct"
ROOT, DIS, OBS, OBS_CHILD, OTHER_OBS, FIND_HI, FIND_HI_CHILD, FIND_LO, DIS_SPLIT, SUB = (
    "1", "10", "20", "21", "22", "30", "31", "32", "11", "40")
INT, HASI, ABOVE, BELOW, CAUSE = "363714003", "363713009", "281302008", "281300000", "246075003"


def hierarchy() -> Hierarchy:
    isa = {DIS: {ROOT}, DIS_SPLIT: {ROOT}, OBS: {ROOT}, OBS_CHILD: {OBS}, OTHER_OBS: {ROOT}, FIND_HI: {ROOT},
           FIND_HI_CHILD: {ROOT}, FIND_LO: {ROOT}, SUB: {ROOT}, ROOT: set()}
    fsn = {c: f"c{c} (finding)" for c in isa}
    return Hierarchy.from_maps(isa, fsn, frozenset(fsn), "TEST", "TEST")


def cm() -> ConceptModel:
    return ConceptModel(None, {
        DIS: ((INT, OBS, "1"), (HASI, ABOVE, "1"), (CAUSE, SUB, "2")),   # "X above reference range", caused by SUB
        DIS_SPLIT: ((INT, OBS, "1"), (HASI, ABOVE, "2")),               # interprets and interpretation in two groups
        FIND_HI: ((INT, OBS, "1"), (HASI, ABOVE, "1")),
        FIND_HI_CHILD: ((INT, OBS_CHILD, "1"), (HASI, ABOVE, "1")),     # a descendant observable
        FIND_LO: ((INT, OBS, "1"), (HASI, BELOW, "1")),
    }, {"source": "synthetic"})


def src(**kw) -> Sources:
    base = {"policy": load_policy(), "kg": None, "umls": None, "hierarchy": hierarchy(), "concept_model": cm()}
    return Sources(**{**base, **kw})


def fact(fid, kind="finding", code=None):
    return Fact(fact_id=fid, patient_id="P", kind=kind, resource_type="Observation", source_ref=fid.split("#")[0],
                profile=None, encounter_id=None, stay_id=None, time=None,
                added=(AddedCoding(SCT, code, "r", ()),) if code else ())


def res(fid, code):
    return Resolution(fact_id=fid, target="phenotype", code=f"{SCT}|{code}", relation="no_kg_proposal",
                      accepted=False)


def anchor(snomed, key="UMLS:C1"):
    return Anchor("P", key, None, "record_code", [fact("Condition/d", "condition")], set(snomed), {"C1"})


def attrs(findings=(), products=None, ingredient_cuis=None, **kw):
    return Attributes(findings=list(findings), conditions=[], diseases=kw.pop("diseases", []), products=products or {},
                      ingredient_cuis=ingredient_cuis or {}, procedures=kw.pop("procedures", {}), encounters={}, **kw)


def finding(i, code, bucket):
    f = fact(f"Observation/o{i}#finding/{code}", code=code)
    return (f, res(f.fact_id, code), bucket)


def test_exact_observable_with_agreeing_bucket_is_matched():
    out = measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI, "above_reference_interval")]), src())
    assert [(r.relation_type, r.matched, r.match) for r in out] == [("SNOMED_interprets", True, "exact_observable")]
    assert out[0].direction == "disease->measurement" and out[0].source_ids and out[0].evidence


def test_bucket_must_agree_with_the_interpretation():
    # the reading says "above" but the value was bucketed below: never used
    assert measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI, "below_reference_interval")]), src()) == []
    # a "below" reading of a below-range value does not match a disease defined as "above"
    assert measurement_relations(anchor({DIS}), attrs([finding(1, FIND_LO, "below_reference_interval")]), src()) == []
    assert measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI, None)]), src()) == []


def test_descendant_observable_is_kept_unmatched_with_its_reason():
    out = measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI_CHILD, "above_reference_interval")]), src())
    assert [(r.matched, r.match) for r in out] == [(False, "observable_descendant")] and "descendant" in out[0].reason


def test_interprets_and_interpretation_from_different_groups_are_never_combined():
    assert measurement_relations(anchor({DIS_SPLIT}), attrs([finding(1, FIND_HI, "above_reference_interval")]),
                                 src()) == []


def test_a_same_concept_reading_is_identity_evidence():
    f = fact("Observation/o1#finding/" + DIS, code=DIS)
    out = measurement_relations(anchor({DIS}), attrs([(f, res(f.fact_id, DIS), "above_reference_interval")],
                                                     finding_checks={f.fact_id: "agrees"}), src())
    assert [(r.relation_type, r.matched, r.match) for r in out if r.relation_type != "SNOMED_interprets"] == [
        ("SNOMED_same_concept_reading", True, "same_concept")]
    unverified = measurement_relations(anchor({DIS}), attrs([(f, res(f.fact_id, DIS), "above_reference_interval")],
                                                            finding_checks={f.fact_id: "agrees_direction_not_stated"}),
                                       src())
    assert not [r for r in unverified if r.relation_type == "SNOMED_same_concept_reading"]   # bucket not confirmed


class FakeUmls:
    def cuis(self, sab, code):
        return frozenset()

    def medrt(self, cui1, cui2):
        return frozenset({"may_treat"}) if (cui1, cui2) == ("C1", "C_DRUG") else frozenset()


def _product(ingredient_cuis=True, accepted=False, kg_id=None):
    ing = Resolution(fact_id="M/1", target="drug", code=SUB, kg_id=kg_id, relation="equivalent" if accepted
                     else "no_kg_proposal", accepted=accepted)
    prod = Product("rx|1", "drug", ("rx|1",), (ing,))
    return attrs(products={"rx|1": (prod, [fact("M/1", "medication")])},
                 ingredient_cuis={SUB: frozenset({"C_DRUG"})} if ingredient_cuis else {})


def test_medrt_does_not_need_the_kg_drug_node():
    out = medrt_relations(anchor({DIS}), _product(), src(umls=FakeUmls()))
    assert [(r.relation_type, r.matched, r.direction) for r in out] == [("MEDRT_may_treat", True, "drug->disease")]


class InverseUmls(FakeUmls):
    """The inverse rows only: ``may_be_treated_by`` with the drug as CUI1 and the disease as CUI2."""

    def medrt(self, cui1, cui2):
        return frozenset({"may_be_treated_by"}) if (cui1, cui2) == ("C_DRUG", "C1") else frozenset()


def test_medrt_inverse_rows_keep_their_native_predicate_and_direction():
    out = medrt_relations(anchor({DIS}), _product(), src(umls=InverseUmls()))
    assert [(r.relation_type, r.direction, r.matched, r.source_ids) for r in out] == [
        ("MEDRT_may_be_treated_by", "disease->drug", True, ("mrrel:C_DRUG->C1:may_be_treated_by",))]


def test_a_reversed_medrt_row_is_never_read():
    class Reversed(FakeUmls):
        def medrt(self, cui1, cui2):
            return frozenset({"may_treat"}) if (cui1, cui2) == ("C_DRUG", "C1") else frozenset()   # wrong orientation
    assert medrt_relations(anchor({DIS}), _product(), src(umls=Reversed())) == []


class ConUmls(FakeUmls):
    """C1 may_treat C_DRUG, and C1 is also contraindicated for the same drug."""

    def medrt(self, cui1, cui2):
        return {("C1", "C_DRUG"): frozenset({"may_treat", "contraindicated_with_disease"})}.get((cui1, cui2), frozenset())


def test_a_contraindication_makes_the_medrt_match_unsupported():
    out = medrt_relations(anchor({DIS}), _product(), src(umls=ConUmls()))
    assert [(r.matched, "contraindicates" in r.reason) for r in out] == [(False, True)]


class ContraKg:
    def __init__(self, relation="INDICATION", source="DRUG_CENTRAL", conflict=False):
        self.relation, self.source, self.conflict = relation, source, conflict

    def node(self, n):
        return None

    def drug_disease(self, drug, disease):
        rows = [DrugDiseaseAssociation(release_digest="d", drug=drug, disease=disease, relation=self.relation, row=1,
                                       relation_conflict=self.conflict,
                                       relation_assertions=(RelationAssertion(source=self.source,
                                                                              relation=self.relation),))]
        return tuple(rows)

    def drugs_citing(self, disease, ref):
        return frozenset()


def _kg_anchor():
    return Anchor("P", "KG:D", "D", "exact", [fact("Condition/d", "condition")], {DIS}, {"C1"})


def test_an_approved_indication_is_matched_and_other_relations_are_unmatched_with_their_reason():
    a = _product(accepted=True, kg_id="DRUG")
    out = indication_relations(_kg_anchor(), a, src(kg=ContraKg()))
    assert [(r.relation_type, r.matched) for r in out] == [("INDICATION", True)]
    for relation in ("OFF_LABEL_USE", "CONTRAINDICATION"):
        out = indication_relations(_kg_anchor(), a, src(kg=ContraKg(relation=relation)))
        assert [(r.matched, "not an indication" in r.reason) for r in out] == [(False, True)]


def test_a_trial_phase_alone_and_a_conflict_between_sources_are_not_enough():
    a = _product(accepted=True, kg_id="DRUG")
    trial = indication_relations(_kg_anchor(), a, src(kg=ContraKg(source="OPEN_TARGETS")))
    assert [(r.matched, "without a label reference" in r.reason) for r in trial] == [(False, True)]
    conflict = indication_relations(_kg_anchor(), a, src(kg=ContraKg(conflict=True)))
    assert [(r.matched, r.reason) for r in conflict] == [(False, "the sources conflict on the relation")]


# --- disease-disease references ---------------------------------------------------------------------------------------
def test_disease_references_keep_their_native_predicate_and_direction_and_nothing_else():
    cm = ConceptModel(None, {"60": (("42752001", "61", "1"),)}, {"source": "synthetic"})
    isa = {"60": {ROOT}, "61": {ROOT}, "62": {"61"}, ROOT: set()}
    h = Hierarchy.from_maps(isa, {c: f"c{c} (disorder)" for c in isa}, frozenset(isa), "TEST", "TEST")
    a = anchor({"60"})
    other = attrs(diseases=[(fact("Condition/o", "condition"), ("61",)), (fact("Condition/q", "condition"), ("62",))])
    out = disease_disease_relations(a, other, src(concept_model=cm, hierarchy=h))
    assert sorted((r.relation_type, r.direction, r.attribute_key) for r in out) == [
        ("SNOMED_due_to", "disease->other_disease", "61")]   # 62 is a subtype of 61, not of 60: no relation
    assert all(r.matched and r.attribute_kind == "disease" for r in out)
    assert not any(r.relation_type in ("SNOMED_after", "SNOMED_same_concept") for r in out)


# --- disease-procedure: Has focus only -------------------------------------------------------------------------------
def test_a_procedure_relates_only_through_has_focus_and_site_morphology_is_not_read():
    cm = ConceptModel(None, {"70": (("363702006", DIS, "1"),), "71": (("363704007", "9", "1"), ("363700003", "8", "1"))},
                      {"source": "synthetic"})
    procedures = {"70": [fact("Procedure/p", "procedure")], "71": [fact("Procedure/q", "procedure")]}
    h = hierarchy()
    a = Anchor("P", "UMLS:C1", None, "record_code", [fact("Condition/d", "condition")], {DIS}, {"C1"})
    out = procedure_relations(a, attrs(procedures=procedures), src(concept_model=cm, hierarchy=h))
    assert [(r.relation_type, r.attribute_key, r.match, r.matched) for r in out] == [
        ("SNOMED_has_focus", "70", "exact", True)]


class BothRowsUmls(FakeUmls):
    """MRREL's two rows of one statement: C1 (disease) may_treat by C_DRUG, and its inverse."""

    def medrt(self, cui1, cui2):
        return {("C1", "C_DRUG"): frozenset({"may_treat"}),
                ("C_DRUG", "C1"): frozenset({"may_be_treated_by"})}.get((cui1, cui2), frozenset())


def test_medrt_reciprocal_rows_are_marked_as_one_statement():
    out = {r.relation_type: r for r in medrt_relations(anchor({DIS}), _product(), src(umls=BothRowsUmls()))}
    fwd, inv = out["MEDRT_may_treat"], out["MEDRT_may_be_treated_by"]
    assert fwd.reciprocal_of == inv.relation_id and inv.reciprocal_of == fwd.relation_id
    assert (fwd.direction, inv.direction) == ("drug->disease", "disease->drug")        # each keeps its own reading


# --- between members already selected (edges only) -------------------------------------------------------------------
from semgen.identification.relations import MemberConcepts, member_relations  # noqa: E402
from semgen.knowledge.optimuskg import OptimusKG  # noqa: E402
from tests.support.optimuskg import context_edge, write_release  # noqa: E402

ASSOC = "47429007"


class MedrtRows:
    """A UMLS stand-in holding MED-RT rows (CUI1, CUI2, RELA): the relationship of CUI2 to CUI1."""

    def __init__(self, rows):
        self.rows = rows

    def medrt(self, cui1, cui2):
        return frozenset(r for a, b, r in self.rows if (a, b) == (cui1, cui2))


def member_sources(tmp_path, edges=(), medrt=(), defining=None) -> Sources:
    kg = OptimusKG.open(write_release(
        tmp_path, drugs=[{"id": d} for d in ("D1", "D2", "D3", "DX")],
        phenotypes=[{"id": p, "version": "2025-05-06"} for p in ("P1", "P2", "PX")], context_edges=list(edges)))
    isa = {ROOT: set(), "100": {ROOT}, "101": {"100"}, "200": {ROOT}, ASSOC: {ROOT}}
    fsn = {c: f"c{c} (finding)" for c in isa} | {ASSOC: "Associated with (attribute)"}
    return Sources(load_policy(), kg, MedrtRows(list(medrt)), Hierarchy.from_maps(isa, fsn, frozenset(fsn), "T", "T"),
                   ConceptModel(None, defining or {}, {"source": "synthetic"}))


def kg_(*ids):
    return MemberConcepts(kg=frozenset(ids))


def test_a_supported_relation_between_two_members_is_one_statement_kept_as_stated(tmp_path):
    src_ = member_sources(tmp_path, edges=[context_edge("D1", "D2", "DRG-DRG", "SYNERGISTIC_INTERACTION",
                                                        sources={"direct": ["DRUG_BANK"]},
                                                        interaction_description="D1 may increase D2")])
    out = member_relations({"m1": kg_("D1"), "m2": kg_("D2"), "m3": kg_("D3")}, src_)   # m3: no relation, no statement
    assert [(r["subject"], r["object"], r["relation_type"], r["source"]) for r in out] == [
        ("m1", "m2", "SYNERGISTIC_INTERACTION", "OptimusKG")]
    assert out[0]["source_ids"] == ["optimuskg:DRG-DRG:D1->D2:SYNERGISTIC_INTERACTION"]
    assert "D1 may increase D2" in out[0]["evidence"][0] and out[0]["reciprocal_of"] is None


def test_absent_concepts_add_nothing_and_no_path_through_them_is_shortcut(tmp_path):
    src_ = member_sources(tmp_path, edges=[
        context_edge("D1", "DX", "DRG-DRG", "SYNERGISTIC_INTERACTION"),    # DX is not a member ...
        context_edge("DX", "D2", "DRG-DRG", "SYNERGISTIC_INTERACTION"),    # ... so D1 - DX - D2 gives no D1 - D2 edge
        context_edge("D2", "PX", "DRG-PHE", "INDICATION"),                 # PX is not a member
        context_edge("D1", "P1", "DRG-PHE", "ADVERSE_DRUG_REACTION")])     # direct: kept although DX is absent
    out = member_relations({"m1": kg_("D1"), "m2": kg_("D2"), "p1": kg_("P1")}, src_)
    assert [(r["subject"], r["object"], r["relation_type"]) for r in out] == [("m1", "p1", "ADVERSE_DRUG_REACTION")]


def test_conflicting_or_negated_rows_and_statements_within_one_member_are_not_edges(tmp_path):
    src_ = member_sources(tmp_path, edges=[
        context_edge("D1", "D2", "DRG-DRG", "SYNERGISTIC_INTERACTION", relation_conflict=True),
        context_edge("D1", "P1", "DRG-PHE", "ADVERSE_DRUG_REACTION", qualifier_not=True),
        context_edge("D2", "D3", "DRG-DRG", "SYNERGISTIC_INTERACTION")])   # two ingredients of one product
    assert member_relations({"m1": kg_("D1"), "combo": kg_("D2", "D3"), "p1": kg_("P1")}, src_) == []


def test_every_source_is_read_by_endpoints_with_its_own_direction(tmp_path):
    src_ = member_sources(tmp_path, edges=[context_edge("P2", "P1", "PHE-PHE", "PARENT")],   # from = the parent
                          medrt=[("C1", "C2", "may_treat"), ("C2", "C1", "may_be_treated_by")],
                          defining={"200": ((ASSOC, "100", "1"),)})
    members = {"a": MemberConcepts(kg=frozenset({"P1"}), snomed=frozenset({"101"}), cuis=frozenset({"C1"})),
               "b": MemberConcepts(kg=frozenset({"P2"}), snomed=frozenset({"100"})),
               "c": MemberConcepts(snomed=frozenset({"200"}), cuis=frozenset({"C2"}))}
    got = {(r["relation_type"], r["subject"], r["object"]): r for r in member_relations(members, src_)}
    assert set(got) == {("PARENT", "b", "a"),                          # P2 is the parent of P1, as the release states
                        ("SNOMED_is_a", "a", "b"),                     # inferred hierarchy
                        ("SNOMED_associated_with", "c", "b"),          # attribute named from its own FSN
                        ("MEDRT_may_treat", "c", "a"),                 # C2 may_treat C1 (row C1, C2)
                        ("MEDRT_may_be_treated_by", "a", "c")}         # its inverse row
    fwd, inv = got[("MEDRT_may_treat", "c", "a")], got[("MEDRT_may_be_treated_by", "a", "c")]
    assert fwd["reciprocal_of"] == inv["relation_id"] and inv["reciprocal_of"] == fwd["relation_id"]
    assert got[("PARENT", "b", "a")]["reciprocal_of"] is None
    assert got[("SNOMED_is_a", "a", "b")]["match"] == "inferred_is_a"

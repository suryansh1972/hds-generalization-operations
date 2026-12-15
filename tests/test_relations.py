"""Relation rules added by the final pipeline: SNOMED CT measurement definitions (R6), MED-RT without a KG drug node,
and the contextual-only relations (causative agent, KG parent indications, subsumed disease-disease definitions)."""
from semgen.concept_model import ConceptModel
from semgen.fhir import AddedCoding, Fact
from semgen.knowledge import DrugDiseaseAssociation, RelationAssertion
from semgen.relations import (
    Anchor,
    Attributes,
    Product,
    Sources,
    causative_agent_relations,
    hpo_equivalent_relations,
    measurement_relations,
    medrt_relations,
    parent_indication_relations,
    parent_medrt_relations,
    snomed_parent_node_relations,
)
from semgen.snomed import Hierarchy
from semgen.terminology import Resolution, load_policy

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


def attrs(findings=(), products=None, ingredient_cuis=None):
    return Attributes(findings=list(findings), conditions=[], diseases=[], products=products or {},
                      ingredient_cuis=ingredient_cuis or {}, procedures={}, encounters={})


def finding(i, code, bucket):
    f = fact(f"Observation/o{i}#finding/{code}", code=code)
    return (f, res(f.fact_id, code), bucket)


def test_exact_observable_with_agreeing_bucket_qualifies():
    out = measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI, "above_reference_interval")]), src())
    assert [(r.relation_type, r.status, r.match, r.evidence_class) for r in out] == [
        ("SNOMED_interprets", "qualifying", "exact_observable", "terminology_definition")]


def test_bucket_must_agree_with_the_interpretation():
    # the reading says "above" but the value was bucketed below: never used
    assert measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI, "below_reference_interval")]), src()) == []
    # a "below" reading of a below-range value does not match a disease defined as "above"
    assert measurement_relations(anchor({DIS}), attrs([finding(1, FIND_LO, "below_reference_interval")]), src()) == []
    assert measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI, None)]), src()) == []


def test_descendant_observable_is_contextual_only():
    out = measurement_relations(anchor({DIS}), attrs([finding(1, FIND_HI_CHILD, "above_reference_interval")]), src())
    assert [(r.status, r.match, r.qualifies) for r in out] == [("contextual", "observable_descendant", False)]


def test_interprets_and_interpretation_from_different_groups_are_never_combined():
    assert measurement_relations(anchor({DIS_SPLIT}), attrs([finding(1, FIND_HI, "above_reference_interval")]),
                                 src()) == []


def test_causative_agent_is_contextual_never_a_cause_claim():
    ing = Resolution(fact_id="M/1", target="drug", code=SUB, relation="equivalent", accepted=True)
    prod = Product("rx|1", "drug", ("rx|1",), (ing,))
    out = causative_agent_relations(anchor({DIS}), attrs(products={"rx|1": (prod, [fact("M/1", "medication")])}), src())
    assert [(r.relation_type, r.status, r.qualifies) for r in out] == [("SNOMED_causative_agent", "contextual", False)]
    assert "not a confirmed cause" in out[0].reason


class FakeUmls:
    def cuis(self, sab, code):
        return frozenset()

    def medrt(self, cui1, cui2):
        return frozenset({"may_treat"}) if (cui1, cui2) == ("C1", "C_DRUG") else frozenset()


def test_medrt_does_not_need_the_kg_drug_node():
    ing = Resolution(fact_id="M/1", target="drug", code=SUB, relation="no_kg_proposal", accepted=False)
    prod = Product("rx|1", "drug", ("rx|1",), (ing,))
    a = attrs(products={"rx|1": (prod, [fact("M/1", "medication")])}, ingredient_cuis={SUB: frozenset({"C_DRUG"})})
    out = medrt_relations(anchor({DIS}), a, src(umls=FakeUmls()))
    assert [(r.relation_type, r.status) for r in out] == [("MEDRT_may_treat", "qualifying")]


# --- R8: HPO reading that names the disease's own concept ----------------------------------------------------------
HPO = "http://purl.obolibrary.org/obo/hp.owl"


class HpoUmls:
    """HPO term HP:1 is concept C1 (ambiguous HP:2 names two); C1's SNOMED CT code is FIND_HI."""

    def __init__(self, snomed=(FIND_HI,)):
        self.snomed = frozenset(snomed)

    def cuis(self, sab, code):
        return frozenset({"HP:1": {"C1"}, "HP:2": {"C1", "C9"}, "HP:3": {"C7"}}.get(code, ()))

    def snomed_codes(self, cui):
        return self.snomed


def hpo_finding(code, bucket):
    f = Fact(fact_id=f"Observation/h#finding/{code}", patient_id="P", kind="finding", resource_type="Observation",
             source_ref="Observation/h", profile=None, encounter_id=None, stay_id=None, time=None,
             added=(AddedCoding(HPO, code, "r", ()),))
    return (f, res(f.fact_id, code), bucket)


def hpo_anchor(snomed=()):
    a = anchor(snomed)
    a.record_cuis = {"C1"}
    return a


def test_hpo_reading_of_the_same_concept_qualifies_when_direction_is_verified():
    out = hpo_equivalent_relations(hpo_anchor(), attrs([hpo_finding("HP:1", "above_reference_interval")]),
                                   src(umls=HpoUmls()))
    assert [(r.status, r.definitional, r.evidence_class) for r in out] == [("qualifying", True, "terminology_definition")]


def test_hpo_reading_against_the_definition_is_rejected_and_unverifiable_is_contextual():
    below = hpo_equivalent_relations(hpo_anchor(), attrs([hpo_finding("HP:1", "below_reference_interval")]),
                                     src(umls=HpoUmls()))
    assert [r.status for r in below] == ["rejected"]
    none = hpo_equivalent_relations(hpo_anchor(), attrs([hpo_finding("HP:1", "above_reference_interval")]),
                                    src(umls=HpoUmls(snomed=())))
    assert [r.status for r in none] == ["contextual"]


def test_hpo_ambiguous_or_different_concepts_never_match():
    for code in ("HP:2", "HP:3"):
        assert hpo_equivalent_relations(hpo_anchor(), attrs([hpo_finding(code, "above_reference_interval")]),
                                        src(umls=HpoUmls())) == []


# --- R7 / contextual: broader (parent) support --------------------------------------------------------------------
SCT_PARENT, SCT_CHILD = "50", "51"


def parent_hierarchy():
    isa = {SCT_CHILD: {SCT_PARENT}, SCT_PARENT: {ROOT}, ROOT: set()}
    fsn = {c: f"c{c} (disorder)" for c in isa}
    return Hierarchy.from_maps(isa, fsn, frozenset(fsn), "TEST", "TEST")


class Node:
    def __init__(self, cuis, name="n", kinds=("disease",)):
        self.umls_cuis, self.name, self.kinds = tuple(cuis), name, kinds
        self.drugbank_ids: tuple[str, ...] = ()


class ParentKg:
    def __init__(self, contraindicated=False, parent_cui="C_PARENT", relation="INDICATION", source="DRUG_CENTRAL"):
        self.contraindicated, self.parent_cui = contraindicated, parent_cui
        self.relation, self.source = relation, source

    def node(self, n):
        return Node([self.parent_cui]) if n == "PARENT" else Node(["C_CHILD"])

    def disease_parents(self, n):
        return ("PARENT",)

    def nodes_by_cui(self, c):
        return frozenset({"PARENT"}) if c == self.parent_cui else frozenset()

    def drug_disease(self, drug, disease):
        def row(relation, source):
            return DrugDiseaseAssociation(release_digest="d", drug=drug, disease=disease, relation=relation, row=1,
                                          relation_assertions=(RelationAssertion(source=source, relation=relation),))
        if disease == "PARENT":
            return (row(self.relation, self.source),)
        return (row("CONTRAINDICATION", "DRUG_CENTRAL"),) if self.contraindicated else ()

    def drugs_citing(self, disease, ref):
        return frozenset()


class ParentUmls:
    def __init__(self, contra=False):
        self.contra = contra

    def cuis(self, sab, code):
        return frozenset({SCT_PARENT: {"C_PARENT"}, SCT_CHILD: {"C_CHILD"}}.get(code, ()))

    def medrt(self, d, i):
        if d == "C_PARENT" and i == "C_DRUG":
            return frozenset({"may_treat"})
        return frozenset({"contraindicated_with_disease"}) if self.contra and d == "C_CHILD" else frozenset()


def parent_case(**kg):
    ing = Resolution(fact_id="M/1", target="drug", code=SUB, kg_id="DRUG", relation="equivalent", accepted=True)
    prod = Product("ing|1", "drug", ("rx|1",), (ing,))
    a = attrs(products={"ing|1": (prod, [fact("M/1", "medication")])}, ingredient_cuis={SUB: frozenset({"C_DRUG"})})
    an = Anchor("P", "KG:CHILD", "CHILD", "exact", [fact("Condition/d", "condition")], {SCT_CHILD}, {"C_CHILD"},
                {"C_CHILD"})
    return an, a, src(kg=ParentKg(**kg), umls=ParentUmls(), hierarchy=parent_hierarchy())


def test_parent_indication_qualifies_as_broader_only_when_snomed_confirms_the_direct_parent():
    out = parent_indication_relations(*parent_case())
    assert [(r.relation_type, r.status, r.evidence_class) for r in out] == [
        ("INDICATION_broader_parent", "qualifying", "broader_external")]
    out = parent_indication_relations(*parent_case(parent_cui="C_UNRELATED"))
    assert [(r.relation_type, r.status) for r in out] == [("INDICATION_kg_parent", "contextual")]


def test_parent_indication_is_rejected_when_contraindicated_for_the_recorded_subtype():
    out = parent_indication_relations(*parent_case(contraindicated=True))
    assert [(r.status, r.qualifies) for r in out] == [("rejected", False)]
    assert "contraindicated" in out[0].reason


def test_unapproved_parent_rows_never_appear():
    assert parent_indication_relations(*parent_case(relation="OFF_LABEL_USE")) == []
    assert parent_indication_relations(*parent_case(source="OPEN_TARGETS")) == []     # no phase / label


def test_parent_medrt_is_broader_and_blocked_by_contraindication():
    an, a, s = parent_case()
    out = parent_medrt_relations(an, a, s)
    assert [(r.relation_type, r.status, r.evidence_class) for r in out] == [
        ("MEDRT_may_treat_broader_parent", "qualifying", "broader_external")]
    blocked = parent_medrt_relations(an, a, src(umls=ParentUmls(contra=True), hierarchy=parent_hierarchy()))
    assert [r.status for r in blocked] == ["rejected"]


def test_snomed_parent_node_is_contextual_only():
    an, a, s = parent_case()
    assert snomed_parent_node_relations(an, a, s) == []             # the disease has its own node
    an.kg_id, an.key = None, "UMLS:C_CHILD"
    out = snomed_parent_node_relations(an, a, s)
    assert [(r.status, r.qualifies) for r in out] == [("contextual", False)]


def test_an_anatomical_grouping_parent_never_qualifies():
    an, a, s = parent_case()
    grouping = ConceptModel(None, {SCT_PARENT: (("363698007", "999", "1"),)}, {"source": "synthetic"})
    s = src(kg=ParentKg(), umls=ParentUmls(), hierarchy=parent_hierarchy(), concept_model=grouping)
    assert [(r.status, r.qualifies) for r in parent_medrt_relations(an, a, s)] == [("contextual", False)]
    assert [(r.relation_type, r.status) for r in parent_indication_relations(an, a, s)] == [
        ("INDICATION_kg_parent", "contextual")]
    primitive = ConceptModel(None, {SCT_PARENT: (("363698007", "999", "1"),)}, {"source": "synthetic"},
                             primitive=frozenset({SCT_PARENT}))
    s = src(kg=ParentKg(), umls=ParentUmls(), hierarchy=parent_hierarchy(), concept_model=primitive)
    assert [r.status for r in parent_medrt_relations(an, a, s)] == ["qualifying"]


def test_a_parent_never_supplies_evidence_for_a_subtype_with_its_own_causative_organism():
    isa = {SCT_CHILD: {SCT_PARENT}, SCT_PARENT: {ROOT}, "70": {ROOT}, ROOT: set()}
    fsn = {SCT_CHILD: "child (disorder)", SCT_PARENT: "parent (disorder)", "70": "bug (organism)", ROOT: "r (finding)"}
    h = Hierarchy.from_maps(isa, fsn, frozenset(fsn), "TEST", "TEST")
    an, a, _ = parent_case()
    cause = ConceptModel(None, {SCT_CHILD: ((CAUSE, "70", "1"),)}, {"source": "synthetic"})
    s = src(kg=ParentKg(), umls=ParentUmls(), hierarchy=h, concept_model=cause)
    for out in (parent_medrt_relations(an, a, s), parent_indication_relations(an, a, s)):
        assert [(r.status, r.qualifies) for r in out] == [("contextual", False)] and "organism" in out[0].reason
    same = ConceptModel(None, {SCT_CHILD: ((CAUSE, "70", "1"),), SCT_PARENT: ((CAUSE, "70", "1"),)}, {"source": "s"})
    s = src(kg=ParentKg(), umls=ParentUmls(), hierarchy=h, concept_model=same)
    assert [r.status for r in parent_medrt_relations(an, a, s)] == ["qualifying"]


# --- C2: MED-RT read with the disease's verified SNOMED CT concepts and the drug node's DrugBank concepts ------------
class ConceptUmls:
    """Disease SNOMED CT code DIS is concept C_DIS; DrugBank DB1 is concept C_DB. MED-RT: C_DIS may_treat C_DB, and
    one row in the reverse orientation (drug as CUI1), which is never read."""

    def cuis(self, sab, code):
        return frozenset({("SNOMEDCT_US", DIS): {"C_DIS"}, ("DRUGBANK", "DB1"): {"C_DB"}}.get((sab, code), ()))

    def medrt(self, cui1, cui2):
        return frozenset({("C_DIS", "C_DB"): {"may_treat"}, ("C_DB", "C_OTHER"): {"may_treat"}}.get((cui1, cui2), ()))


class DrugKg:
    def node(self, n):
        node = Node([], name=n, kinds=("drug",))
        node.drugbank_ids = ("DB1",) if n == "DRUG" else ()
        return node

    def drug_disease(self, drug, disease):
        return ()


def _drug_product(accepted, kg_id="DRUG"):
    ing = Resolution(fact_id="M/1", target="drug", code=SUB, kg_id=kg_id, relation="equivalent", accepted=accepted)
    return attrs(products={"rx|1": (Product("rx|1", "drug", ("rx|1",), (ing,)), [fact("M/1", "medication")])})


def test_medrt_reads_the_disease_snomed_concept_and_the_drug_node_drugbank_concept():
    a = Anchor("P", "CODE:x", None, "record_code", [fact("Condition/d", "condition")], {DIS}, set())   # no record CUI
    out = medrt_relations(a, _drug_product(True), src(umls=ConceptUmls(), kg=DrugKg()))
    assert [(r.relation_type, r.status, r.source_ids) for r in out] == [
        ("MEDRT_may_treat", "qualifying", ("mrrel:C_DB->C_DIS:may_treat",))]


def test_medrt_never_reads_the_drug_node_of_an_unaccepted_ingredient_nor_a_reversed_row():
    a = Anchor("P", "CODE:x", None, "record_code", [fact("Condition/d", "condition")], {DIS}, set())
    assert medrt_relations(a, _drug_product(False), src(umls=ConceptUmls(), kg=DrugKg())) == []
    other = Anchor("P", "UMLS:C_OTHER", None, "record_code", [fact("Condition/d", "condition")], set(), {"C_OTHER"})
    assert medrt_relations(other, _drug_product(True), src(umls=ConceptUmls(), kg=DrugKg())) == []


def test_an_established_use_admits_without_qualifying_and_interaction_or_contraindication_never_admits():
    from semgen.knowledge import DrugDiseaseAssociation
    from semgen.relations import _established_use
    from semgen.terminology import load_policy
    pol = load_policy()

    def row(rel, phase=None):
        return DrugDiseaseAssociation(release_digest="x", drug="D", disease="M", relation=rel, row=0,
                                      highest_clinical_trial_phase=phase)
    assert _established_use(row("OFF_LABEL_USE"), "", pol)
    assert _established_use(row("INDICATION", 4.0), "an indication without a label reference", pol)
    assert not _established_use(row("INDICATION", 2.0), "an indication without a label reference", pol)   # investigational
    assert not _established_use(row("CONTRAINDICATION", 4.0), "", pol)
    assert not _established_use(row("SYNERGISTIC_INTERACTION", 4.0), "", pol)

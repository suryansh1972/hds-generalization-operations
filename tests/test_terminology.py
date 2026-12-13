"""Terminology reconciliation (semgen.terminology), the UMLS index (semgen.umls) and the policy rules of relations."""
import gzip
import zipfile

import pytest

from semgen.fhir import AddedCoding, Coding, Fact
from semgen.knowledge import OptimusKG, RelationAssertion
from semgen.relations import approved_indication
from semgen.retention import frequency_class
from semgen.terminology import Terminology, load_policy
from semgen.umls import UmlsIndex, UmlsUnavailable, build_index
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def terms(tmp_path_factory):
    root = tmp_path_factory.mktemp("t")
    kg = OptimusKG.open(D.write_kg(root / "kg"))
    return Terminology(load_policy(), kg, UmlsIndex(D.write_umls(root / "umls")), D.hierarchy())


def cond(codes, *added):
    return Fact(fact_id="Condition/x", patient_id="P", kind="condition", resource_type="Condition",
                source_ref="Condition/x", profile=None, encounter_id=None, stay_id=None, time=None,
                raw_codings=tuple(Coding(s, c) for s, c in codes),
                added=tuple(AddedCoding(s, c, "r", tuple(ids)) for s, c, *ids in added))


@pytest.mark.parametrize("codes,added,relation,accepted", [
    ([(D.ICD10, "E11.9")], (D.SCT, D.T2DM, "MONDO_T2DM"), "exact", True),          # the node's own xref
    ([(D.ICD10, "E10.9")], (D.SCT, D.T1DM, "MONDO_T1DM"), "kg_broader", True),      # UMLS PAR only
    ([(D.ICD10, "N18.9")], (D.SCT, D.CKD, "MONDO_T1DM"), "uncorroborated", False),  # nothing independent
    # the HDS proposal conflicts with the KG xref; the record's own concept and that xref agree on MONDO_T2DM
    ([(D.ICD10, "E11.9")], (D.SCT, D.T2DM, "MONDO_T1DM"), "exact", True),
    ([(D.ICD10, "R99")], (D.SCT, "9", "OBA_1"), "equivalent", False),                 # shared CUI, but not a disease
])
def test_disease_mapping_relation(terms, codes, added, relation, accepted):
    r = terms.resolve_condition(cond(codes, added), "disease")
    assert (r.relation, r.accepted) == (relation, accepted)


def test_hds_wrong_proposal_is_corrected_independently_and_kept_as_evidence(terms):
    r = terms.resolve_condition(cond([(D.ICD10, "E11.9")], (D.SCT, D.T2DM, "MONDO_T1DM")), "disease")
    assert r.kg_id == "MONDO_T2DM" and "independent_of_hds" in r.evidence
    assert "hds:conflict:MONDO_T1DM" in r.evidence


def test_independent_umls_resolution_without_hds(terms):
    # no HDS proposal: one record concept, exactly one disease node states it, nothing contradicts it
    r = terms.resolve_condition(cond([(D.ICD10, "I10")]), "disease")
    assert (r.relation, r.accepted, r.kg_id) == ("equivalent", True, "MONDO_HTN")
    assert {"independent_of_hds", f"umls_same_cui:{D.C_HTN}", "hds:no_kg_proposal"} <= set(r.evidence)
    # the KG's own xref agreeing as well makes it exact (two independent sources)
    r = terms.resolve_condition(cond([(D.ICD10, "E11.9")]), "disease")
    assert (r.relation, r.accepted, r.kg_id) == ("exact", True, "MONDO_T2DM")


def test_unspecified_code_resolves_to_the_general_node_never_the_narrower_one(terms):
    # E78.5: its concept is MONDO_HLD's; MONDO_FAMHLD (a child of HLD) also cross-references E78.5
    r = terms.resolve_condition(cond([(D.ICD10, "E78.5")]), "disease")
    assert (r.kg_id, r.accepted) == ("MONDO_HLD", True)
    assert "kg_xref_narrower->MONDO_FAMHLD" in r.evidence
    # even when HDS proposes the narrower node and its xref agrees, the result is the general node
    r = terms.resolve_condition(cond([(D.ICD10, "E78.5")], (D.SCT, "77", "MONDO_FAMHLD")), "disease")
    assert (r.kg_id, r.accepted) == ("MONDO_HLD", True) and "hds:conflict:MONDO_FAMHLD" in r.evidence


def test_a_cross_reference_to_an_unrelated_disease_is_still_a_conflict(terms):
    r = terms.resolve_condition(cond([(D.ICD10, "Q99.9")]), "disease")       # xref names a node outside GEN's subtree
    assert (r.relation, r.accepted) == ("conflict", False) and "kg_xref->MONDO_OTHER" in r.evidence


def test_a_node_of_another_kind_never_contradicts_a_mapping(terms):
    # a phenotype node sharing the record code is not a competing disease
    real = terms.kg.nodes_by_xref
    terms.kg.nodes_by_xref = lambda system, code: real(system, code) | {"HP_FEVER"}
    try:
        r = terms.resolve_condition(cond([(D.ICD10, "E11.9")], (D.SCT, D.T2DM, "MONDO_T2DM")), "disease")
    finally:
        terms.kg.nodes_by_xref = real
    assert (r.relation, r.accepted, r.kg_id) == ("exact", True, "MONDO_T2DM")


def test_kg_xref_alone_never_resolves(terms):
    # K00.0 is named only by MONDO_LONE's xref; its UMLS concept is on no KG node
    r = terms.resolve_condition(cond([(D.ICD10, "K00.0")]), "disease")
    assert not r.accepted and r.kg_id is None


def test_ambiguous_record_concepts_are_never_combined_for_resolution(terms):
    r = terms.resolve_condition(cond([(D.ICD10, "Z99.9")]), "disease")
    assert not r.accepted and r.kg_id is None


def test_entry_terms_and_suppressed_atoms_are_not_a_codes_meaning(terms):
    assert terms.cuis(((("ICD10CM", "E11.9")),)) == {D.C_T2DM}                      # the ET atom's CUI is ignored
    assert terms.cuis((("ICD10CM", "N18.9"),)) == {D.C_CKD}                         # the suppressed AB atom too


def test_ambiguous_code_is_never_one_concept(terms):
    codes = (("ICD10CM", "Z99.9"),)
    assert len(terms.cuis(codes)) == 2 and terms.concept(codes) is None
    from semgen.identification import _record_key
    assert _record_key(terms, cond([(D.ICD10, "Z99.9")])) == "CODE:ICD10CM|Z99.9"   # the recorded code is the anchor


def test_equivalent_is_not_called_exact(terms):
    r = terms.resolve_condition(cond([(D.ICD10, "R50.9")], (D.HPO, "HP:x", "HP_FEVER")), "phenotype")
    assert r.relation == "equivalent" and r.accepted and any(e.startswith("umls_same_cui") for e in r.evidence)


def test_disease_typing(terms):
    assert terms.disease_type("MONDO_T2DM")[0] == "disease"
    assert terms.disease_type("OBA_1")[0] == "not_disease"
    assert terms.disease_type("HP_FEVER")[0] == "not_disease"


def test_condition_classes_from_record_codes(terms):
    assert terms.classify(cond([(D.ICD10, "E11.9")])).condition_class == "disease"
    assert terms.classify(cond([(D.ICD10, "R50.9")])).condition_class == "symptom"
    assert terms.classify(cond([(D.SCT, D.ANEMIA_CKD)])).condition_class == "disease"     # SNOMED tag
    assert terms.classify(cond([("http://example.org/local", "1")])).condition_class == "unclassified"


def test_hds_snomed_used_only_when_it_shares_a_concept_with_the_record(terms):
    assert terms.snomed_codes(cond([(D.ICD10, "E11.9")], (D.SCT, D.T2DM))) == ((D.T2DM, "equivalent"),)
    assert terms.snomed_codes(cond([(D.ICD10, "E11.9")], (D.SCT, D.CKD))) == ()


def test_ingredient_corroboration(terms):
    med = Fact(fact_id="M/1", patient_id="P", kind="medication", resource_type="MedicationAdministration",
               source_ref="M/1", profile=None, encounter_id=None, stay_id=None, time=None,
               added=(AddedCoding(D.SCT, D.MET, "r", ("CHEMBL_MET",)), AddedCoding(D.SCT, D.CKD, "r", ("CHEMBL_MET",))))
    ok, wrong = terms.resolve_ingredients(med)
    assert (ok.relation, ok.accepted, ok.code) == ("equivalent", True, D.MET)
    assert (wrong.relation, wrong.accepted) == ("uncorroborated", False)   # one ingredient of a mixture only


def _assoc(assertions, phase, refs):
    from semgen.knowledge import DrugDiseaseAssociation
    return DrugDiseaseAssociation(release_digest="x", drug="d", disease="D", relation="INDICATION", row=0,
                                  relation_assertions=tuple(RelationAssertion(source=s, relation=r)
                                                            for s, r in assertions),
                                  highest_clinical_trial_phase=phase, reference_ids=tuple(refs))


@pytest.mark.parametrize("assertions,phase,refs,ok", [
    ([("DRUG_CENTRAL", "INDICATION")], None, [], True),                                   # no phase needed
    ([("OPEN_TARGETS", "INDICATION")], 4.0, ["label/2016/020838s039lbl.pdf"], True),
    ([("OPEN_TARGETS", "INDICATION")], 4.0, ["EMEA/H/C/000818"], True),
    ([("OPEN_TARGETS", "INDICATION")], 4.0, ["NCT01"], False),                           # phase 4 trial only
    ([("OPEN_TARGETS", "INDICATION")], 4.0, ["N06AA23"], False),                         # ATC class only
    ([("OPEN_TARGETS", "INDICATION")], 3.0, ["label/2016/x.pdf"], False),                 # investigational
    ([("DRUG_CENTRAL", "OFF_LABEL_USE"), ("OPEN_TARGETS", "INDICATION")], 2.0, ["NCT1"], False),
])
def test_approved_indication(assertions, phase, refs, ok):
    assert approved_indication(_assoc(assertions, phase, refs), load_policy())[0] is ok


@pytest.mark.parametrize("value,name", [("HP:0040280", "Obligate"), ("20/20", "Obligate"), ("9/10", "Very frequent"),
                                        ("3/7", "Frequent"), ("10%", "Occasional"), ("1/30", "Very rare")])
def test_frequency_classes(value, name):
    p = load_policy()
    assert p.section("hpo_frequency_classes")[frequency_class(value, p)]["name"] == name


def test_frequency_unclassifiable():
    assert frequency_class("often", load_policy()) is None


def _nlm(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for name, text in members.items():
            z.writestr(name, gzip.compress(text.encode()) if name.endswith(".gz") else text.encode())


def test_index_build_joins_split_parts(tmp_path):
    d = tmp_path / "umls"
    d.mkdir()
    line = "C1|ENG|P|L1|PF|S1|Y|A1||||SNOMEDCT_US|PT|123|Name|0|N||\n"
    _nlm(d / "2099AA-1-meta.nlm", {
        "2099AA/META/MRCONSO.RRF.aa.gz": line + line[:30],        # a line split across two parts
        "2099AA/META/MRCONSO.RRF.ab.gz": line[30:] + line.replace("C1", "C3").replace("123", "9"),
        "2099AA/META/MRSTY.RRF.gz": "C1|T047|A1|Disease|AT1||\n"})
    _nlm(d / "2099AA-2-meta.nlm", {"2099AA/META/MRREL.RRF.aa.gz":
                                   "C1|A1|SCUI|PAR|C9|A9|SCUI||R1||SNOMEDCT_US|||N||\nC5|A|C|RO|C6|A|C|may_treat|R2||MED-RT|||N||\n"})
    with zipfile.ZipFile(d / "2099AA-otherks.nlm", "w") as z:
        z.writestr("2099AA/NET/SRSTRE1", "T047|T186|T046|\n")
    m = build_index(d, {"C9"}, "kgdigest", tmp_path / "idx")
    assert m["rows"] == {"conso": 3, "sty": 1, "rel": 2, "srstre1": 1}
    u = UmlsIndex(tmp_path / "idx")
    assert u.cuis("SNOMEDCT_US", "123") == {"C1"} and u.relations("C1", "C9") == {"PAR"}
    assert u.medrt("C5", "C6") == {"may_treat"} and u.tui_ancestors_or_self("T047") == {"T047", "T046"}
    with pytest.raises(UmlsUnavailable):
        build_index(d, set(), "x", tmp_path / "idx")            # not empty: refused


# --- A2: the record's own SNOMED CT code resolves a disease whose record codes name several concepts ---------------
def test_record_snomed_code_resolves_when_the_record_codes_name_several_concepts(terms):
    r = terms.resolve_condition(cond([(D.ICD10, "G43.909"), (D.SCT, D.MIGRAINE)]), "disease")
    assert (r.kg_id, r.relation, r.accepted) == ("MONDO_MIGRAINE", "equivalent", True)
    assert {"independent_of_hds", f"umls_same_cui:{D.C_MIGRAINE}", f"record_snomed:{D.MIGRAINE}"} <= set(r.evidence)


def test_record_snomed_resolution_keeps_the_more_specific_diagnosis_apart(terms):
    # UMLS states the SNOMED CT concept broader than the ICD code's: the node is broader, never the same disease
    r = terms.resolve_condition(cond([(D.ICD10, "J45.909"), (D.SCT, D.ASTHMA)]), "disease")
    assert (r.kg_id, r.relation, r.accepted) == ("MONDO_ASTHMA", "kg_broader", True)
    assert f"umls_rel:PAR/RB:{D.C_ASTHMA_ICD}->{D.C_ASTHMA}" in r.evidence


def test_an_hds_added_snomed_code_never_resolves_alone(terms):
    # the same SNOMED CT code added by HDS (not stated by the record) is not read by this route
    r = terms.resolve_condition(cond([(D.ICD10, "Z99.9")], (D.SCT, D.MIGRAINE)), "disease")
    assert not r.accepted and r.kg_id is None

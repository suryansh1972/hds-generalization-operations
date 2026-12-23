"""The pipeline end to end on the synthetic world (tests/support/motif_data.py): patient graph, concept resolution,
relationship matching and motif construction (the disease-centred methodology)."""
import json

import pytest

from semgen.construction.construct import ConstructionError, motif_id_of
from semgen.pipeline import open_sources, run_construct
from semgen.reporting.export import construct_documents, construct_header
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("w"))


def sources(w, **kw):
    return open_sources(fhir_coded=w["coded"], optimuskg=w["kg"], umls_index=w["umls"],
                        hierarchy=D.hierarchy(), concept_model=D.concept_model(), **kw)


@pytest.fixture(scope="module")
def run(world):
    return run_construct(sources(world))


def motifs(run, pid="SYN-1"):
    return {m.disease_key: m for p in run.patients if p.patient_id == pid for m in p.motifs}


def rels(run, key, pid="SYN-1"):
    return [r for p in run.patients if p.patient_id == pid for r in p.relations if r.disease_key == key]


def attrs_of(m, kind=None):
    return [x for x in m.members if x.role == "attribute" and (kind is None or x.kind == kind)]


# --- patient grounding ---------------------------------------------------------------------------------------------
def test_patients_zero_one_many(run):
    counts = {p.patient_id: len(p.motifs) for p in run.patients}
    assert counts == {"SYN-1": 2, "SYN-2": 0, "SYN-3": 0, "SYN-4": 1}
    assert run.report["patients_by_motif_count"] == {"zero": 2, "one": 1, "multiple": 1}


def test_expected_anchors_and_no_forced_motif(run):
    assert set(motifs(run)) == {"KG:MONDO_T2DM", "KG:MONDO_T1DM"}
    syn2 = next(p for p in run.patients if p.patient_id == "SYN-2")
    assert [d.outcome for d in syn2.diagnoses] == ["unmatched"]
    assert syn2.candidates[0].coverage_reason == "no recorded attribute is related to it by an eligible knowledge relationship"


def test_repeated_diagnosis_across_stays_is_one_motif(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    assert m.diagnosis_fact_ids == ("Condition/c1", "Condition/c2")
    assert set(m.source_stay_ids) == {"E1", "E3"}
    assert m.motif_id == motif_id_of("SYN-1", "KG:MONDO_T2DM")


def test_every_member_is_patient_grounded_and_no_unrecorded_node_enters(run):
    unrecorded = {"MONDO_OTHER", "MONDO_ANAEMIA_B", "CHEMBL_Z", "EXP_1", "GENE_A", "GENE_B", "GENE_C", "GENE_E", "GENE_P",
                  "GENE_U"}    # fixture KG concepts that no patient has a record of
    for m in (m for p in run.patients for m in p.motifs):
        assert {x.role for x in m.members} <= {"patient", "diagnosis", "disease_concept", "attribute", "observation",
                                               "bucket"}
        assert not {x.concept for x in m.members} & unrecorded
        assert all(x.source_fact_ids for x in m.members if x.role in ("diagnosis", "attribute", "observation"))
    assert run.report["unrecorded_kg_nodes_in_motifs"] == 0


# --- disease identity ---------------------------------------------------------------------------------------------
def test_only_exact_and_equivalent_mappings_identify_a_disease(run):
    assert motifs(run)["KG:MONDO_T1DM"].disease_mapping == "exact"
    oba = next(d for p in run.patients for d in p.diagnoses if d.fact_id == "Condition/c7")
    assert oba.disease.disease_type == "not_disease" and not oba.disease.accepted
    asthma = next(d for p in run.patients for d in p.diagnoses if d.fact_id == "Condition/t3")
    assert (asthma.disease.kg_id, asthma.disease.relation, asthma.disease.accepted) == ("MONDO_ASTHMA", "kg_broader", False)


def test_a_broader_disease_node_is_never_merged_nor_used(run):
    syn4 = next(p for p in run.patients if p.patient_id == "SYN-4")
    asthma = next(c for c in syn4.candidates if c.diagnosis_fact_ids == ("Condition/t3",))
    assert asthma.disease_kg_id is None and asthma.status == "unmatched" and not asthma.disease_key.startswith("KG:")
    assert asthma.coverage_reason == "mapped only to a broader disease node, which is not an identity"
    # the broader node has a phenotype row for a recorded phenotype and an indication for a recorded drug: neither matches
    assert not [r for r in syn4.relations if r.disease_key == asthma.disease_key]
    assert asthma.disease_key not in {m.disease_key for m in syn4.motifs}


# --- disease-phenotype ---------------------------------------------------------------------------------------------
def test_phenotype_exact_descendant_negated_and_non_phenotype_aspect(run):
    t1 = [r for r in rels(run, "KG:MONDO_T1DM") if r.relation_type == "PHENOTYPE_PRESENT"]
    assert {(r.match, r.matched) for r in t1} == {("exact", True)}
    t2 = [r for r in rels(run, "KG:MONDO_T2DM") if r.relation_type == "PHENOTYPE_PRESENT"]
    desc = [r for r in t2 if r.match.startswith("hpo_descendant")]
    assert desc and all(r.matched and "HP_ABN" in r.match for r in desc)
    mapped = [r for r in t2 if r.attribute_key == "HP_HYPERGLY" and r.match == "exact"]   # a source_mapped row
    assert mapped and not any(r.matched for r in mapped) and mapped[0].reason == "row applicability source_mapped"
    fever = [r for r in t2 if r.attribute_kind == "symptom"]
    assert fever and not any(r.matched for r in fever) and "negated" in fever[0].reason
    course = [r for r in t2 if r.attribute_key == "HP_COURSE"]                   # aspect C: a clinical course
    assert course and not any(r.matched for r in course) and "not a phenotype" in course[0].reason
    assert not any(x.concept == "HP_COURSE" for x in attrs_of(motifs(run)["KG:MONDO_T2DM"]))


def test_a_drug_phenotype_relation_never_admits_a_phenotype(run):
    m = next(m for p in run.patients if p.patient_id == "SYN-4" for m in p.motifs)
    assert m.disease_key == "KG:MONDO_T2DM"
    assert [x.kind for x in attrs_of(m)] == ["medication"]                       # HP_DRUGONLY is recorded, related to the drug
    assert not any(x.concept == "HP_DRUGONLY" for x in m.members)                # only through DRG-PHE: not a member
    supporting = {i for x in m.members for i in x.supporting}
    assert not any("DRG-PHE" in x for p in run.patients for r in p.relations if r.relation_id in supporting
                   for x in r.source_ids)


def test_measurement_phenotype_needs_an_abnormal_bucket(run):
    m = motifs(run)["KG:MONDO_T1DM"]
    obs = {x.source_fact_ids[0] for x in m.members if x.role == "observation"}
    assert obs == {"Observation/o1", "Observation/o3"}                           # o2 (within range) is not a member
    assert not any(x.source_fact_ids == ("Observation/o2",) for x in m.members)


# --- multiple diseases of one patient ---------------------------------------------------------------------------------
def test_each_matched_anchor_is_its_own_motif_and_shares_nothing(run):
    ms = motifs(run)
    hyper = {k for k, m in ms.items() for x in attrs_of(m, "measurement_phenotype") if x.concept == "HP_HYPERGLY"}
    assert hyper == {"KG:MONDO_T1DM", "KG:MONDO_T2DM"}     # supported independently for each disease: exact / descendant
    a, b = ms["KG:MONDO_T1DM"], ms["KG:MONDO_T2DM"]
    assert a.motif_id != b.motif_id and not {x.member_id for x in a.members} & {x.member_id for x in b.members}


def test_disease_links_are_references_only(run):
    syn4 = next(p for p in run.patients if p.patient_id == "SYN-4")
    m = syn4.motifs[0]
    types = {(x["relation_type"], x["direction"], x["other_label"]) for x in m.disease_links}
    assert types == {("DIS-DIS_PARENT", "disease->other_disease", "MONDO_DM"),
                     ("SNOMED_is_a", "disease->other_disease", "MONDO_DM")}
    assert not any(x.concept == "MONDO_DM" or x.disease_key == "KG:MONDO_DM" for x in m.members)   # no merging, no attributes
    dm = next(c for c in syn4.candidates if c.disease_key == "KG:MONDO_DM")
    assert dm.status == "unmatched" and not any(r.matched and r.attribute_kind != "disease" for r in syn4.relations
                                                if r.disease_key == "KG:MONDO_DM")
    ckd = [r for r in rels(run, next(k for k in (c.disease_key for p in run.patients for c in p.candidates)
                                     if D.C_CKD in k)) if r.attribute_kind == "disease"]
    assert {(r.relation_type, r.direction) for r in ckd} == {("SNOMED_due_to", "other_disease->disease")}


# --- medication ----------------------------------------------------------------------------------------------------
def _med(m, *ingredients):
    return next(x for x in attrs_of(m, "medication") if sorted(c["code"] for c in x.components) == sorted(ingredients))


def test_indications_and_medrt(run):
    t2 = rels(run, "KG:MONDO_T2DM")
    ind = [r for r in t2 if r.relation_type == "INDICATION" and r.matched]
    assert ind and ind[0].attribute_fact_ids == ("MedicationAdministration/m1", "MedicationAdministration/m2")
    assert {(r.relation_type, r.ingredient, r.matched) for r in t2 if r.relation_type.startswith("MEDRT")} == {
        ("MEDRT_may_treat", D.MET, True), ("MEDRT_may_prevent", D.DRUG_A, True), ("MEDRT_may_prevent", D.DRUG_A, False)}
    t1 = [r for r in rels(run, "KG:MONDO_T1DM") if r.relation_type == "INDICATION" and r.ingredient == D.MET]
    assert t1 and not t1[0].matched and "phase 3" in t1[0].reason                 # a trial phase alone is not enough
    ckd = next(k for k in (c.disease_key for p in run.patients for c in p.candidates) if D.C_CKD in k)
    assert not any(r.relation_type.startswith("MEDRT") for r in rels(run, ckd))   # a wrong-orientation row is never read


def test_a_contraindicated_ingredient_makes_its_product_unsupported(run):
    t2 = rels(run, "KG:MONDO_T2DM")
    combo = [r for r in t2 if r.relation_type == "MEDRT_may_prevent" and r.ingredient_scope == "component_of_combination_product"]
    assert [(r.matched, "contraindicated" in r.reason) for r in combo] == [(False, True)]
    single = [r for r in t2 if r.relation_type == "MEDRT_may_prevent" and r.ingredient_scope == "single_ingredient_product"]
    assert [r.matched for r in single] == [True]
    members = {x.concept for x in attrs_of(motifs(run)["KG:MONDO_T2DM"], "medication")}
    assert not any("C0000200+" in c for c in members)                           # the unsupported combination is no member


def test_one_medication_member_per_ingredient_set_with_every_product_under_it(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    met = _med(m, D.MET)
    assert met.concept == f"ing:{D.C_MET}" and [p["codes"] for p in met.products] == [[f"{D.RXN}|6809"]]
    assert met.products[0]["events"] == 2 and met.source_fact_ids == ("MedicationAdministration/m1", "MedicationAdministration/m2")
    assert set(met.relation_types) == {"INDICATION", "MEDRT_may_treat"} and len(met.supporting) == 2


def test_combination_label_needs_the_combination(run):
    t1 = [r for r in rels(run, "KG:MONDO_T1DM") if r.relation_type == "INDICATION" and r.ingredient in (D.DRUG_A, D.DRUG_B)]
    single = [r for r in t1 if r.ingredient_scope == "single_ingredient_product"]
    combo = [r for r in t1 if r.ingredient_scope == "component_of_combination_product"]
    assert single and not any(r.matched for r in single) and "combination products" in single[0].reason
    assert {(r.ingredient, r.matched) for r in combo} == {(D.DRUG_A, True), (D.DRUG_B, True)}
    member = _med(motifs(run)["KG:MONDO_T1DM"], D.DRUG_A, D.DRUG_B)
    assert [c["code"] for c in member.components] == [D.DRUG_A, D.DRUG_B]


# --- procedure and disease-disease -------------------------------------------------------------------------------
def test_procedure_has_focus_only(run):
    proc = {r.match for r in rels(run, "KG:MONDO_T2DM") if r.relation_type == "SNOMED_has_focus"}
    assert proc == {"exact", "disease_descendant_of_focus"}
    assert not [r for p in run.patients for r in p.relations if "site_and_morphology" in r.relation_type]
    assert {x.kind for x in attrs_of(motifs(run)["KG:MONDO_T2DM"])} >= {"procedure"}


# --- relationship provenance ---------------------------------------------------------------------------------------
KNOWN_EDGES = {"has_diagnosis", "has_observation", "has_medication_record", "has_procedure", "has_condition",
               "fhir_reference", "resolves_to", "bucketed_as", "interpreted_as"}


def test_membership_evidence_keeps_native_predicate_direction_sources_and_occurrences_never_as_edges(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    relations = {r.relation_id: r for p in run.patients for r in p.relations}
    for a in attrs_of(m):
        assert a.supporting and {relations[i].relation_type for i in a.supporting} == set(a.relation_types)
        for i in a.supporting:
            r = relations[i]
            assert r.matched and r.source_ids and r.evidence and set(r.attribute_fact_ids) <= set(a.source_fact_ids)
    met = _med(m, D.MET)
    ind = next(relations[i] for i in met.supporting if relations[i].relation_type == "INDICATION")
    assert ind.direction == "drug->disease"
    assert not any(e.relation_ids for e in m.edges)                               # no knowledge statement is an edge
    assert all(x["source"] == "FHIR" for e in m.edges for x in e.records)


def test_one_edge_per_vertex_pair_and_no_knowledge_edge(run):
    for p in run.patients:
        for m in p.motifs:
            pairs = [frozenset((e.source, e.target)) for e in m.edges]
            assert len(pairs) == len(set(pairs))                                   # never two edges on one pair
            assert {e.rel for e in m.edges} <= KNOWN_EDGES
    m = motifs(run)["KG:MONDO_T2DM"]
    met = _med(m, D.MET)
    d = next(x.member_id for x in m.members if x.role == "disease_concept")
    assert {"INDICATION", "MEDRT_may_treat"} <= set(met.relation_types)          # two sources: membership evidence
    assert not any({e.source, e.target} == {met.member_id, d} for e in m.edges)  # ... never an edge
    a = _med(m, D.DRUG_A)                                                       # MET - A interact (OptimusKG): no edge
    assert not any({e.source, e.target} == {met.member_id, a.member_id} for e in m.edges)


def test_recorded_and_structural_edges_stay_distinct(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    assert {e.prov for e in m.edges if e.rel in ("has_diagnosis", "has_medication_record")} == {"asserted"}
    assert {e.prov for e in m.edges if e.rel in ("bucketed_as", "interpreted_as")} == {"derived"}
    assert {e.prov for e in m.edges if e.rel == "resolves_to"} == {"context"}
    assert not any(e.records for e in m.edges if e.prov != "asserted")            # structural: never a FHIR reference
    for e in m.edges:                                  # every patient edge states the subject reference it stands for
        if e.rel.startswith("has_"):
            assert e.records and all(x["path"].endswith(".subject") for x in e.records)
            assert {x["object"] for x in e.records} == {e.source} and {x["subject"] for x in e.records} == {e.target}


def _with_rows(world, tmp, rows):
    """A copy of the synthetic world whose OptimusKG ``edges.parquet`` has ``rows`` added."""
    import shutil

    import polars as pl
    kg = tmp / "kg"
    shutil.copytree(world["kg"], kg)
    e = pl.read_parquet(kg / "edges.parquet")
    pl.concat([e, pl.DataFrame(rows, schema=e.schema)]).write_parquet(kg / "edges.parquet")
    return {**world, "kg": kg}


def _same_membership(run, run2):
    for p1, p2 in zip(run.patients, run2.patients, strict=True):
        assert [m.motif_id for m in p1.motifs] == [m.motif_id for m in p2.motifs]
        for a, b in zip(p1.motifs, p2.motifs, strict=True):
            strip = ("internal_references",)
            assert [x.model_dump(exclude=set(strip)) for x in a.members] == \
                   [x.model_dump(exclude=set(strip)) for x in b.members]
        assert p1.relations == p2.relations and p1.candidates == p2.candidates


def test_additional_external_knowledge_adds_no_edge(world, run, tmp_path):
    from tests.support.optimuskg import context_edge
    rows = [context_edge("CHEMBL_MET", "HP_HYPERGLY", "DRG-PHE", "ADVERSE_DRUG_REACTION", sources={"direct": ["X"]}),
            context_edge("CHEMBL_MET", "MONDO_T2DM", "DRG-DIS", "CONTRAINDICATION"),
            context_edge("CHEMBL_A", "CHEMBL_MET", "DRG-DRG", "SYNERGISTIC_INTERACTION")]
    run2 = run_construct(sources(_with_rows(world, tmp_path, rows)))
    for p1, p2 in zip(run.patients, run2.patients, strict=True):
        assert [m.motif_id for m in p1.motifs] == [m.motif_id for m in p2.motifs]
        for a, b in zip(p1.motifs, p2.motifs, strict=True):
            assert [x.member_id for x in a.members] == [x.member_id for x in b.members]
            assert a.edges == b.edges                                              # knowledge never draws an edge


# --- recorded FHIR references ------------------------------------------------------------------------------------------
def _referenced_world(world, tmp):
    """SYN-1 with FHIR references added to its medication administrations: m1 names its reason (Condition c1), an
    unresolvable resource, an Annotation-like object and an HDS extension (neither a record Reference) and a contained
    resource; m2 (metformin, as m1) is part of m1; m4 (drug A) is part of m1 and cites it as supporting information."""
    pid, items = D.syn1()
    extra = {
        "m1": {"reasonReference": [{"reference": "Condition/c1", "display": "T2DM"}],
               "supportingInformation": [{"reference": "Observation/NOPE"}],
               "note": [{"text": "not a Reference", "reference": "Condition/c2"}],
               "contained": [{"resourceType": "Medication", "id": "x", "subject": {"reference": "Condition/c2"}}],
               "medicationReference": {"reference": "#x"},
               "extension": [{"url": "urn:hds:fhir:test", "valueReference": {"reference": "Condition/c2"}}]},
        "m2": {"partOf": [{"reference": "MedicationAdministration/m1"}]},
        "m4": {"partOf": [{"reference": "MedicationAdministration/m1"}],
               "supportingInformation": [{"reference": "urn:uuid:m1"}]}}     # by the bundle entry's fullUrl
    out = []
    for it in items:
        if isinstance(it, tuple) and it[0].get("id") in extra:
            it = ({**it[0], **extra[it[0]["id"]]}, *it[1:])
        out.append(it)
    return {**world, "coded": D.write_fhir(tmp / "fhir", patients=[[pid, out], D.syn2(), D.syn3(), D.syn4()])}


@pytest.fixture(scope="module")
def referenced(world, tmp_path_factory):
    return run_construct(sources(_referenced_world(world, tmp_path_factory.mktemp("ref"))))


def _edge(m, a, b):
    return next((e for e in m.edges if {e.source, e.target} == {a, b}), None)


def test_references_never_change_membership_bucketing_or_identity(run, referenced):
    _same_membership(run, referenced)
    for p1, p2 in zip(run.patients, referenced.patients, strict=True):
        assert [x.values for m in p1.motifs for x in m.members] == [x.values for m in p2.motifs for x in m.members]


def test_knowledge_supported_member_without_a_recorded_disease_reference_has_no_disease_edge(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    met = _med(m, D.MET)
    assert met.supporting                                                         # a member through knowledge only
    clinical = {x.member_id for x in m.members if x.role in ("diagnosis", "disease_concept")}
    assert not any({e.source, e.target} & clinical and met.member_id in (e.source, e.target) for e in m.edges)


def test_an_explicit_reason_reference_is_a_recorded_edge_to_the_diagnosis(referenced):
    m = motifs(referenced)["KG:MONDO_T2DM"]
    met = _med(m, D.MET)
    dx = next(x.member_id for x in m.members if x.role == "diagnosis" and x.source_fact_ids == ("Condition/c1",))
    e = _edge(m, met.member_id, dx)
    assert e.rel == "fhir_reference" and e.prov == "asserted" and e.relation_types == ("MedicationAdministration.reasonReference",)
    assert e.records == ({"source": "FHIR", "path": "MedicationAdministration.reasonReference", "subject": met.member_id,
                          "object": dx, "assertions": [["MedicationAdministration/m1", "Condition/c1"]]},)
    d = next(x.member_id for x in m.members if x.role == "disease_concept")
    assert _edge(m, met.member_id, d) is None                                    # never to the disease concept


def test_several_references_between_two_members_are_one_edge_with_every_assertion(referenced):
    m = motifs(referenced)["KG:MONDO_T2DM"]
    met, a = _med(m, D.MET), _med(m, D.DRUG_A)
    e = _edge(m, met.member_id, a.member_id)
    assert e.rel == "fhir_reference"
    assert [(x["path"], x["subject"], x["assertions"]) for x in e.records] == [
        ("MedicationAdministration.partOf", a.member_id, [["MedicationAdministration/m4", "MedicationAdministration/m1"]]),
        ("MedicationAdministration.supportingInformation", a.member_id,
         [["MedicationAdministration/m4", "MedicationAdministration/m1"]])]


def test_references_within_one_member_are_its_provenance_never_a_self_loop(referenced):
    m = motifs(referenced)["KG:MONDO_T2DM"]
    met = _med(m, D.MET)
    assert met.internal_references == ({"source": "FHIR", "path": "MedicationAdministration.partOf",
                                        "assertions": [["MedicationAdministration/m2", "MedicationAdministration/m1"]]},)
    assert not any(e.source == e.target for e in m.edges)


def test_only_record_references_resolved_in_the_bundle_are_kept(referenced):
    syn1 = next(p for p in referenced.patients if p.patient_id == "SYN-1")
    assert ("MedicationAdministration/m1", "MedicationAdministration.supportingInformation",
            "Observation/NOPE not in bundle") in syn1.unresolved                  # reported, never guessed
    m = motifs(referenced)["KG:MONDO_T2DM"]
    c2 = next(x.member_id for x in m.members if x.source_fact_ids == ("Condition/c2",))
    assert not any(c2 in (e.source, e.target) for e in m.edges if e.rel == "fhir_reference")   # Annotation, HDS, contained
    assert all(x["source"] == "FHIR" for e in m.edges for x in e.records)


def members_role(m, member_id):
    return next(x.role for x in m.members if x.member_id == member_id)


def test_relations_are_concept_level_with_readable_evidence_and_a_reason_when_unmatched(run):
    for r in (x for p in run.patients for x in p.relations):
        assert r.attribution == "concept_level" and r.evidence
        assert r.matched or r.reason
    assert not [r for p in run.patients for r in p.relations if hasattr(r, "status") or hasattr(r, "qualifies")]


def test_an_hpo_path_is_relation_provenance_never_a_node(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    assert not any(x.concept == "HP_ABN" for x in m.members)
    supporting = {i for x in m.members for i in x.supporting}
    assert any("HP_ABN" in r.match for r in rels(run, "KG:MONDO_T2DM") if r.relation_id in supporting)


def test_every_matched_relation_has_its_attribute_in_its_motif(run):
    for p in run.patients:
        by = {m.disease_key: {f for x in attrs_of(m) for f in x.source_fact_ids} for m in p.motifs}
        for r in p.relations:
            if r.matched and r.attribute_kind != "disease":
                assert set(r.attribute_fact_ids) <= by[r.disease_key]


def test_a_matched_relation_left_out_of_its_motif_is_a_construction_error(run):
    from semgen.construction.construct import MotifMember, _check_matched_endpoints
    r = next(r for p in run.patients for r in p.relations if r.matched and r.attribute_kind == "medication")
    held = [MotifMember(member_id="a", role="attribute", kind="medication", prov="asserted",
                        source_fact_ids=r.attribute_fact_ids[:-1])]
    _check_matched_endpoints([r], [MotifMember(member_id="a", role="attribute", kind="medication", prov="asserted",
                                               source_fact_ids=r.attribute_fact_ids)], "m")
    with pytest.raises(ConstructionError):
        _check_matched_endpoints([r], held, "m")


# --- missing information -------------------------------------------------------------------------------------------
def test_without_kg_or_umls_relations_are_unavailable_not_empty(world):
    r = run_construct(open_sources(fhir_coded=world["coded"]))
    assert r.sources["relations_available"]["disease_phenotype_optimuskg"] is False and r.report["motifs"] == 0


def test_an_unmapped_recorded_disease_loses_no_patient_information(run):
    ckd = next(c for p in run.patients for c in p.candidates if D.C_CKD in c.disease_key)
    assert ckd.status == "unmatched" and ckd.diagnosis_fact_ids
    d = next(d for p in run.patients for d in p.diagnoses if d.fact_id in ckd.diagnosis_fact_ids)
    assert d.outcome == "unmatched" and d.reason == ckd.coverage_reason


def test_unresolved_references_are_reported(run):
    syn3 = next(p for p in run.patients if p.patient_id == "SYN-3")
    assert ("Condition/g1", "encounter", "Encounter/MISSING not in bundle") in syn3.unresolved
    assert any(f == "subject" for _, f, _ in syn3.unresolved)


# --- reproducibility and the report ----------------------------------------------------------------------------------
def test_deterministic_documents(world):
    a, b = run_construct(sources(world)), run_construct(sources(world))
    da = construct_documents(a, construct_header(a, patient_filter=None))
    db = construct_documents(b, construct_header(b, patient_filter=None))
    assert json.dumps(da, sort_keys=True) == json.dumps(db, sort_keys=True)


def test_the_run_has_four_stages_and_no_removed_concepts(run, world):
    docs = construct_documents(run, construct_header(run, patient_filter=None))
    assert docs["run_header"]["stages"] == ["patient_graph_preparation", "concept_resolution", "motif_identification",
                                            "motif_construction"]
    assert not {"reduced_motifs", "encounter_context", "context_patterns"} & set(docs)
    banned = {"retention", "enrichment", "reduced", "grouping", "qualified", "isolated", "contextual_only"}
    text = json.dumps(docs["report"]) + json.dumps([m for m in docs["motifs"]][:1])
    assert not any(b in text for b in banned)


def test_report_counts(run):
    r = run.report
    assert r["motifs"] == 3 and r["candidates"] == len([c for p in run.patients for c in p.candidates])
    assert r["unmatched_anchors"] == r["candidates"] - r["motifs"]
    assert sum(r["unmatched_anchors_by_coverage_reason"].values()) == r["unmatched_anchors"]
    assert r["matched_relation_records"] + r["unmatched_relation_records"] == r["relation_records"]
    assert r["unrecorded_kg_nodes_in_motifs"] == 0


def test_medication_member_keeps_product_ingredients_and_each_occurrence_dose_and_route(run):
    met = _med(motifs(run)["KG:MONDO_T2DM"], D.MET)
    occ = {v["fact_id"]: v for v in met.values}
    assert set(occ) == {"MedicationAdministration/m1", "MedicationAdministration/m2"}
    assert (occ["MedicationAdministration/m1"]["dose"], occ["MedicationAdministration/m1"]["dose_unit"],
            occ["MedicationAdministration/m1"]["route"]) == (500, "mg", "PO")
    assert occ["MedicationAdministration/m2"]["dose"] is None          # not recorded: unknown, never filled in
    assert occ["MedicationAdministration/m1"]["codes"] == [f"{D.RXN}|6809"] and occ["MedicationAdministration/m1"]["time"]


def test_open_sources_never_reads_the_mayo_location_from_the_environment(world, monkeypatch, tmp_path):
    monkeypatch.setenv("SEMGEN_MAYO_DB", str(tmp_path / "would-be-refused.sqlite"))
    assert sources(world).mayo is None


def test_different_products_of_one_ingredient_set_are_one_attribute_with_both_kept(tmp_path):
    from semgen.identification.identify import _ingredient_sets
    from semgen.terminology.reconciliation import Resolution

    def fact(i, rx):
        from semgen.ingestion.fhir import Coding, Fact
        return Fact(fact_id=f"M/{i}", patient_id="P", kind="medication", resource_type="MedicationRequest",
                    source_ref=f"M/{i}", profile=None, encounter_id=None, stay_id=None, time=None,
                    raw_codings=(Coding("rx", rx),))

    def ing(code, kg="K", accepted=True):
        return Resolution(fact_id="x", target="drug", code=code, kg_id=kg, relation="equivalent", accepted=accepted)

    class Names:
        def name(self, c):
            return c

    cuis = {"S1": frozenset({"C1"}), "S1syn": frozenset({"C1"}), "SALT": frozenset({"C2"})}
    out = _ingredient_sets([(fact(1, "a"), (ing("S1"),)), (fact(2, "b"), (ing("S1syn"),)),
                            (fact(3, "c"), (ing("SALT"),)), (fact(4, "d"), (ing("S1"), ing("SALT")))], cuis, Names())
    assert sorted(out) == ["ing:C1", "ing:C1+C2", "ing:C2"]          # synonym codes join; salt and combination do not
    product, occurrences = out["ing:C1"]
    assert [f.fact_id for f in occurrences] == ["M/1", "M/2"] and len(product.representations) == 2
    assert product.codes == ("rx|a", "rx|b")


def test_the_original_record_view_states_its_references(referenced):
    rec = next(p for p in referenced.patients if p.patient_id == "SYN-1").record["references"]
    between = [(x["path"], x["target_type"], x["count"]) for x in rec["between_records"]]
    assert ("MedicationAdministration.reasonReference", "Condition", 1) in between
    assert between.count(("MedicationAdministration.partOf", "MedicationAdministration", 1)) == 2   # m2 -> m1, m4 -> m1
    assert ("MedicationAdministration.supportingInformation", "MedicationAdministration", 1) in between   # by fullUrl
    assert {"resource": "MedicationAdministration/m1", "field": "MedicationAdministration.supportingInformation",
            "detail": "Observation/NOPE not in bundle"} in rec["unresolved"]

"""The pipeline end to end on the synthetic world (tests/support/motif_data.py): identification, candidate
qualification, knowledge-enriched construction and attribute removal."""
import json

import pytest

from semgen.construction import motif_id_of
from semgen.export import construct_documents, construct_header
from semgen.pipeline import open_sources, run_construct
from semgen.retention import load_reviews
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("w"))


def sources(w, **kw):
    return open_sources(fhir_raw=w["raw"], fhir_coded=w["coded"], optimuskg=w["kg"], umls_index=w["umls"],
                        hierarchy=D.hierarchy(), concept_model=D.concept_model(), **kw)


@pytest.fixture(scope="module")
def run(world):
    return run_construct(sources(world))


def motifs(run, pid="SYN-1"):
    return {m.disease_key: m for p in run.patients if p.patient_id == pid for m in p.motifs}


def rels(run, key, pid="SYN-1"):
    return [r for p in run.patients if p.patient_id == pid for r in p.relations if r.disease_key == key]


def test_patients_zero_one_many(run):
    counts = {p.patient_id: len(p.motifs) for p in run.patients}
    assert counts["SYN-2"] == 0 and counts["SYN-3"] == 0 and counts["SYN-1"] == 3
    assert run.report["patients_by_motif_count"] == {"zero": 2, "one": 0, "multiple": 1}


def test_expected_anchors_and_no_forced_motif(run):
    keys = set(motifs(run))
    assert {"KG:MONDO_T2DM", "KG:MONDO_T1DM"} <= keys
    assert sum(k.startswith("UMLS:") for k in keys) == 1          # CKD, with the anaemia (due to CKD) grouped inside it
    syn2 = next(p for p in run.patients if p.patient_id == "SYN-2")
    assert [d.outcome for d in syn2.diagnoses] == ["isolated"]


def test_repeated_diagnosis_across_stays_is_one_motif(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    assert m.diagnosis_fact_ids == ("Condition/c1", "Condition/c2")
    assert set(m.source_stay_ids) == {"E1", "E3"}
    assert m.motif_id == motif_id_of("SYN-1", "KG:MONDO_T2DM")


def test_mapping_relations_are_labelled(run):
    ms = motifs(run)
    assert ms["KG:MONDO_T2DM"].disease_mapping == "exact"          # the node's own xref names E11.9
    assert ms["KG:MONDO_T1DM"].disease_mapping == "kg_broader"     # UMLS PAR only
    oba = next(d for p in run.patients for d in p.diagnoses if d.fact_id == "Condition/c7")
    assert oba.disease.disease_type == "not_disease" and not oba.disease.accepted


def test_phenotype_exact_descendant_negated_contextual(run):
    t1 = [r for r in rels(run, "KG:MONDO_T1DM") if r.relation_type == "PHENOTYPE_PRESENT"]
    assert {(r.match, r.qualifies) for r in t1} == {("exact", True)}
    t2 = [r for r in rels(run, "KG:MONDO_T2DM") if r.relation_type == "PHENOTYPE_PRESENT"]
    desc = [r for r in t2 if r.match.startswith("hpo_descendant")]
    assert desc and all(r.qualifies and "HP_ABN" in r.match for r in desc)   # source_mapped row, HPO descendant
    fever = [r for r in t2 if r.attribute_kind == "symptom"]
    assert fever and not any(r.qualifies for r in fever) and "negated" in fever[0].reason


def test_measurement_phenotype_needs_an_abnormal_bucket(run):
    m = motifs(run)["KG:MONDO_T1DM"]
    obs = {mm.source_fact_ids[0] for mm in m.members if mm.role == "observation"}
    assert obs == {"Observation/o1", "Observation/o3"}                     # o2 is within range
    ctx = [mm for mm in m.members if mm.role == "context_measurement"]
    assert ctx and ctx[0].source_fact_ids == ("Observation/o2",) and not ctx[0].supporting
    assert ctx[0].values[0]["bucket"] == "within_reference_interval" and ctx[0].values[0]["value"] == 90


def test_temporal_context(run):
    t1 = [r for r in rels(run, "KG:MONDO_T1DM") if r.qualifies]
    assert {k for r in t1 for k in r.temporal} == {"cross_stay", "no_stay_context"}


def test_indications_and_medrt(run):
    t2 = rels(run, "KG:MONDO_T2DM")
    ind = [r for r in t2 if r.relation_type == "INDICATION"]
    assert ind and ind[0].qualifies and ind[0].attribute_fact_ids == ("MedicationAdministration/m1",
                                                                      "MedicationAdministration/m2")
    assert {(r.relation_type, r.ingredient) for r in t2 if r.relation_type.startswith("MEDRT")} == {
        ("MEDRT_may_treat", D.MET), ("MEDRT_may_prevent", D.DRUG_A)}
    t1_ind = [r for r in rels(run, "KG:MONDO_T1DM") if r.relation_type == "INDICATION" and r.ingredient == D.MET]
    assert t1_ind and not t1_ind[0].qualifies and "phase 3" in t1_ind[0].reason
    ckd = next(k for k in motifs(run) if k.startswith("UMLS:") and D.C_CKD in k)
    assert not any(r.relation_type.startswith("MEDRT") for r in rels(run, ckd))   # wrong-orientation row ignored


def _med(m, *ingredients):
    return next(mm for mm in m.members if mm.role == "attribute" and mm.kind == "medication"
                and sorted(c["code"] for c in mm.components) == sorted(ingredients))


def test_one_medication_member_per_ingredient_set_with_every_product_under_it(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    met = _med(m, D.MET)
    assert met.concept == f"ing:{D.C_MET}" and [p["codes"] for p in met.products] == [[f"{D.RXN}|6809"]]
    assert met.products[0]["events"] == 2 and met.source_fact_ids == ("MedicationAdministration/m1", "MedicationAdministration/m2")
    assert [c["code"] for c in met.components] == [D.MET] and met.codes == (f"{D.RXN}|6809",)
    assert set(met.relation_types) == {"INDICATION", "MEDRT_may_treat"} and len(met.supporting) == 2
    prevent = [r for r in rels(run, "KG:MONDO_T2DM") if r.relation_type == "MEDRT_may_prevent"]
    assert prevent and {r.ingredient for r in prevent} == {D.DRUG_A}           # may_prevent kept distinct


def test_combination_label_needs_the_combination(run):
    t1 = [r for r in rels(run, "KG:MONDO_T1DM") if r.relation_type == "INDICATION" and r.ingredient in (D.DRUG_A, D.DRUG_B)]
    single = [r for r in t1 if r.ingredient_scope == "single_ingredient_product"]
    combo = [r for r in t1 if r.ingredient_scope == "component_of_combination_product"]
    assert single and not any(r.qualifies for r in single) and "combination products" in single[0].reason
    assert {(r.ingredient, r.qualifies) for r in combo} == {(D.DRUG_A, True), (D.DRUG_B, True)}
    # the single ingredient and the combination are different ingredient sets, never one attribute
    assert {r.attribute_key for r in single}.isdisjoint({r.attribute_key for r in combo})
    member = _med(motifs(run)["KG:MONDO_T1DM"], D.DRUG_A, D.DRUG_B)
    assert [c["code"] for c in member.components] == [D.DRUG_A, D.DRUG_B]


def test_relations_are_concept_level_with_readable_evidence(run):
    for r in (x for p in run.patients for x in p.relations):
        assert r.attribution == "concept_level" and r.evidence
    m = motifs(run)["KG:MONDO_T2DM"]
    assert m.disease_label == "MONDO_T2DM" and m.disease_codes == (f"{D.ICD10}|E11.9",)   # fixture KG names = ids
    assert all(mm.label for mm in m.members)


def test_snomed_disease_disease_and_procedure(run):
    ckd = next(k for k in motifs(run) if D.C_CKD in k)
    anaemia = next(c.disease_key for p in run.patients for c in p.candidates if D.C_ANEMIA_CKD in c.disease_key)
    assert {(r.relation_type, r.direction) for r in rels(run, anaemia)} == {("SNOMED_due_to", "disease->other_disease")}
    assert {(r.relation_type, r.direction) for r in rels(run, ckd)} == {("SNOMED_due_to", "other_disease->disease")}
    proc = {r.match for r in rels(run, "KG:MONDO_T2DM") if r.relation_type == "SNOMED_has_focus"}
    assert proc == {"exact", "disease_descendant_of_focus"}


def test_provenance_kinds_and_connectivity(run):
    m = motifs(run)["KG:MONDO_T1DM"]
    prov = {mm.role: mm.prov for mm in m.members}
    assert prov["patient"] == prov["diagnosis"] == prov["observation"] == "asserted"
    assert prov["bucket"] == "derived" and prov["disease_concept"] == "context"
    pheno = next(mm for mm in m.members if mm.kind == "measurement_phenotype")
    assert pheno.prov == "derived"                                         # the HPO reading is not a patient assertion
    rel_edges = [e for e in m.edges if e.rel == "PHENOTYPE_PRESENT"]
    assert rel_edges and all(e.prov == "context" and e.relation_ids for e in rel_edges)
    kg_edges = [e for e in m.edges if e.rel.startswith("kg:")]   # enrichment: context, no supporting relation record
    assert kg_edges and all(e.prov == "context" and not e.relation_ids for e in kg_edges)
    assert m.claim == "research_candidate"


def test_retention(world):
    run0 = run_construct(sources(world))
    t1 = motifs(run0)["KG:MONDO_T1DM"]
    pheno = next(mm for mm in t1.members if mm.kind == "measurement_phenotype")
    assert pheno.attribute_retained is None and pheno.retention_reason == "redundancy_review_candidate_very_frequent"
    med = next(mm for mm in motifs(run0)["KG:MONDO_T2DM"].members if mm.kind == "medication")
    assert med.attribute_retained is True and med.retention_reason == "no_removal_policy_for_kind"
    reviews = load_reviews([{"motif_id": t1.motif_id, "attribute_id": pheno.attribute_id, "attribute_retained": False,
                             "review_id": "R1", "reason": "reviewed redundant"}])
    reviewed = motifs(run_construct(sources(world), reviews=reviews))["KG:MONDO_T1DM"]
    p2 = next(mm for mm in reviewed.members if mm.kind == "measurement_phenotype")
    assert p2.attribute_retained is False and len(reviewed.members) == len(t1.members)   # the full motif is kept
    assert p2.member_id not in reviewed.reduced_member_ids


def test_unresolved_references_and_attribution(run):
    syn3 = next(p for p in run.patients if p.patient_id == "SYN-3")
    assert ("Condition/g1", "encounter", "Encounter/MISSING not in bundle") in syn3.unresolved
    assert any(f == "subject" for _, f, _ in syn3.unresolved)


def test_deterministic_documents(world):
    a, b = run_construct(sources(world)), run_construct(sources(world))
    da = construct_documents(a, construct_header(a, patient_filter=None))
    db = construct_documents(b, construct_header(b, patient_filter=None))
    assert json.dumps(da, sort_keys=True) == json.dumps(db, sort_keys=True)


def test_without_kg_or_umls_relations_are_unavailable_not_empty(world):
    r = run_construct(open_sources(fhir_raw=world["raw"], fhir_coded=world["coded"]))
    assert r.sources["relations_available"]["R1_phenotype"] is False and r.report["motifs"] == 0


# --- candidate qualification ------------------------------------------------------------------------------------
def test_candidate_status_per_recorded_disease(run):
    cands = {(c.patient_id, c.disease_key): c for p in run.patients for c in p.candidates}
    qualified = {k for k, c in cands.items() if c.status == "qualified"}
    anchors = {(p.patient_id, m.disease_key) for p in run.patients for m in p.motifs}
    assert anchors <= qualified
    for k in qualified - anchors:       # a qualified disease without a motif of its own is represented in another
        assert cands[k].related_in and not cands[k].anchor_of
    assert cands[("SYN-2", "KG:MONDO_LONE")].status == "isolated"
    for c in cands.values():   # status follows the relation records, never the enrichment
        st = c.relations_by_status
        assert (c.status == "qualified") == bool(st.get("qualifying"))
        assert (c.status == "contextual_only") == (not st.get("qualifying") and bool(st.get("contextual")))


def test_contextual_only_candidates_are_not_motifs(run):
    ctx = [c for p in run.patients for c in p.candidates if c.status == "contextual_only"]
    keys = {(m.patient_id, m.disease_key) for p in run.patients for m in p.motifs}
    assert all((c.patient_id, c.disease_key) not in keys for c in ctx)
    assert run.report["motifs"] == sum(1 for p in run.patients for c in p.candidates if c.anchor_of)


def test_multiple_overlapping_motifs_share_an_independently_supported_attribute(run):
    ms = motifs(run)
    hyper = {k for k, m in ms.items() for mm in m.members if mm.role == "attribute"
             and mm.kind == "measurement_phenotype" and mm.concept == "HP_HYPERGLY"}
    assert {"KG:MONDO_T1DM", "KG:MONDO_T2DM"} <= hyper       # exact for T1DM, HPO descendant for T2DM
    assert run.report["grounded_attributes_shared_by_several_motifs_of_a_patient"] >= 1


def test_rejected_and_unresolved_records_are_kept_with_reasons(run):
    rs = [r for p in run.patients for r in p.relations]
    assert all(r.qualifies == (r.status == "qualifying") for r in rs)
    rejected = [r for r in rs if r.status == "rejected"]
    assert rejected and all(r.reason for r in rejected)       # the negated fever row, the combination-label mismatch


# --- knowledge-enriched construction ------------------------------------------------------------------------------
def ctx_members(m):
    return {mm.concept: mm for mm in m.members if mm.role == "context_concept"}


def ref(m, category):
    return {x["kg_id"]: x["reason"] for x in m.reference_context.get(category, [])}


def seeds_of(mm):
    return {e["seed_type"] for e in mm.context["kg_edges"]}


def classes_of(mm):
    return {e["class"] for e in mm.context["kg_edges"]}


def test_enrichment_has_a_seed_of_every_eligible_member_kind(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    assert m.enrichment["seeds"] == {"disease": 1, "medication": 4, "phenotype": 1}
    assert m.enrichment["status"] == "enriched"
    kinds = {e["seed_type"] for e in m.edges for e in e.kg_edges} | {e["seed_type"] for mm in m.members
                                                                       for e in (mm.context.get("kg_edges") or [])}
    assert kinds == {"disease", "medication", "phenotype"}


def test_disease_enrichment_phenotypes_parents_exposures_and_shared_genes(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    ctx = ctx_members(m)
    assert ctx["MONDO_DM"].context["categories"] == ["disease_parents"]
    assert "MONDO_T2DM_CHILD" not in ctx
    assert "EXP_1" not in ctx and ref(m, "disease_exposures") == {"EXP_1": "exposure_without_specific_patient_evidence"}
    assert "HP_ABN" in ctx and "HP_FEVER" in ctx and ctx["HP_FEVER"].context["categories"] == ["drug_phenotypes"]
    assert ref(m, "disease_phenotypes") == {"HP_OTHER": "annotation_not_applicable_to_this_disease"}


def test_shared_genes_are_the_intersection_of_disease_genes_with_drug_or_phenotype_genes(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    ctx = ctx_members(m)
    assert set(ctx["GENE_A"].context["categories"]) == {"disease_genes", "drug_targets"}      # disease ∩ drug target
    assert set(ctx["GENE_P"].context["categories"]) == {"disease_genes", "phenotype_genes"}   # disease ∩ phenotype gene
    assert "GENE_B" not in ctx and m.enrichment["rows_not_used"]["disease_genes"] == 1        # Open Targets alone
    assert ref(m, "disease_genes")["GENE_U"] == "no_shared_clinical_evidence"
    assert ref(m, "drug_targets") == {"GENE_C": "no_shared_clinical_evidence", "GENE_E": "pharmacokinetic_relation"}
    assert m.enrichment["shared_genes"] == 2
    # the gene is connected to every seed that gives it: the disease, the drug and the phenotype
    assert {e["seed_type"] for e in ctx["GENE_A"].context["kg_edges"]} == {"disease", "medication"}
    assert {e["seed_type"] for e in ctx["GENE_P"].context["kg_edges"]} == {"disease", "phenotype"}
    t1 = ctx_members(motifs(run)["KG:MONDO_T1DM"])
    assert not any(c.startswith("GENE_") for c in t1)       # T1DM has no disease gene: no gene is shared


def test_a_medication_finds_another_recorded_disease_and_an_unrecorded_one(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    ctx = ctx_members(m)
    t1 = ctx["MONDO_T1DM"]                                       # recorded for the patient, with a motif of its own
    assert t1.context["recorded_for_patient"] == ["MONDO_T1DM"] and "drug_diseases" in t1.context["categories"]
    med_rows = [e for e in t1.context["kg_edges"] if e["seed_type"] == "medication"]
    assert med_rows and med_rows[0]["class"] == "investigational_indication"      # not an approved indication
    other = ctx["MONDO_OTHER"]                                   # an alternative indication not in the record
    assert other.context["recorded_for_patient"] == [] and other.prov == "context"
    assert {e["class"] for e in other.context["kg_edges"] if e["seed_type"] == "medication"} == {"approved_indication"}
    assert other.member_id not in {e.target for e in m.edges if e.rel == "has_diagnosis"}   # never a patient finding


def test_enrichment_is_conditioned_on_the_patients_record(run):
    ms = motifs(run)
    t2, t1 = ms["KG:MONDO_T2DM"], ms["KG:MONDO_T1DM"]
    ctx2, ctx1 = ctx_members(t2), ctx_members(t1)
    # a disease several clinical members reach is active; one reached by a single phenotype only is reference
    assert ctx2["MONDO_OTHER"].context["connected_members"] >= 2 and "shared_by_members" in ctx2["MONDO_OTHER"].context["basis"]
    assert "MONDO_OTHER" not in ctx1 and ref(t1, "phenotype_diseases") == {"MONDO_OTHER": "phenotype_association_not_shared"}
    # a concept recorded elsewhere is active first, whatever its class
    assert ctx2["MONDO_T1DM"].context["basis"] == ["recorded_elsewhere"]
    assert set(t2.enrichment["basis"]) >= {"member", "recorded_elsewhere", "shared_by_members", "member_interaction", "shared_gene"}
    # nothing retrieved is lost: what is not active is listed with its reason and class
    assert all(x["reason"] and x["kg_id"] for rows in t1.reference_context.values() for x in rows)


def test_relationships_with_recorded_concepts_keep_their_timing(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    t1 = ctx_members(m)["MONDO_T1DM"]
    assert all(e["temporal"]["relation"] in ("same_stay", "different_stays", "unknown") for e in t1.context["kg_edges"]
               if e["seed_type"] in ("medication", "phenotype", "disease"))


def test_a_phenotype_reaches_a_recorded_disease_through_the_same_umls_concept_without_creating_a_diagnosis(run):
    for key in ("KG:MONDO_T2DM", "KG:MONDO_T1DM"):
        m = motifs(run)[key]
        node = ctx_members(m)["MONDO_ANAEMIA_A"]           # the record has anaemia in CKD under no single KG node
        assert node.context["basis"] == ["recorded_elsewhere"] and node.context["recorded_for_patient"]
        assert any(e["seed_type"] == "phenotype" and e["class"] == "phenotype_present" for e in node.context["kg_edges"])
        assert "MONDO_ANAEMIA_B" not in ctx_members(m)      # its annotation is negated
        # external knowledge: never a diagnosis, never a disease of the motif, never a grouping
        assert [d["key"] for d in m.diseases] == [key]
        assert not any(mm.role in ("diagnosis", "disease_concept") and "naemia" in mm.label for mm in m.members)


def test_a_phenotype_finds_more_diseases(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    ctx = ctx_members(m)
    for disease in ("MONDO_T1DM", "MONDO_OTHER"):
        assert "phenotype_diseases" in ctx[disease].context["categories"]
        assert any(e["seed_type"] == "phenotype" and e["class"] == "phenotype_present"
                   for e in ctx[disease].context["kg_edges"])


def interaction_rows(m):
    return [(e, k) for e in m.edges for k in e.kg_edges if k["class"] == "interaction"]


def test_interaction_between_two_members_is_kept_with_what_the_record_says_about_exposure(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    members = {mm.member_id: mm for mm in m.members}
    rows = interaction_rows(m)
    assert rows and all(k["basis"] == "member_interaction" and k["detail"] for _, k in rows)
    assert all(members[e.source].role == "attribute" and members[e.target].role == "attribute" for e, _ in rows)
    states = {k["exposure"]["overlap"]: k["exposure"] for _, k in rows}
    assert set(states) == {"overlap", "unknown"}           # a period holds the other's point / points in one admission
    assert states["overlap"]["basis"] == "recorded_administrations_coincide" and states["overlap"]["administrations"] == [2, 2]
    assert states["unknown"]["basis"] == "administrations_in_one_admission_without_a_recorded_period"
    assert all(e.prov == "context" and not e.relation_ids for e, _ in rows)      # knowledge, never an observed event


def test_a_recorded_drug_outside_the_motif_is_active_only_when_its_recorded_exposure_overlaps(run):
    t1 = motifs(run)["KG:MONDO_T1DM"]
    met = ctx_members(t1)["CHEMBL_MET"]                     # recorded elsewhere; overlaps drug A of the combination
    rows = [k for k in met.context["kg_edges"] if k["class"] == "interaction"]
    assert [k["basis"] for k in rows] == ["recorded_interaction_overlapping_exposure"]
    assert rows[0]["exposure"]["overlap"] == "overlap"
    # the pair with drug B is two points in one admission: overlap not established, so reference (evidence kept)
    reasons = {x["reason"]: x for x in t1.reference_context["drug_interactions"]}
    assert reasons["exposure_overlap_not_established"]["exposure"]["overlap"] == "unknown"
    assert reasons["exposure_overlap_not_established"]["detail"] and reasons["exposure_overlap_not_established"]["sources"] is not None


def test_a_drug_the_patient_has_no_record_of_is_reference_knowledge_only(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    assert not any(c.startswith("CHEMBL_Z") for c in ctx_members(m))
    counted = [x for x in m.reference_context["drug_interactions"] if x["reason"] == "interaction_partner_not_recorded"]
    assert counted and counted[0]["count"] >= 1


def test_context_is_deduplicated_and_recorded_concepts_are_not_duplicated(run):
    for m in (m for p in run.patients for m in p.motifs):
        concepts = [(mm.kind, mm.concept) for mm in m.members if mm.role == "context_concept"]
        assert len(concepts) == len(set(concepts))
        assert len({mm.member_id for mm in m.members}) == len(m.members)
    m = motifs(run)["KG:MONDO_T2DM"]
    assert "CHEMBL_MET" not in ctx_members(m)                    # the recorded drug is the grounded member itself
    support = next(e for e in m.edges if e.rel == "INDICATION" and e.relation_ids)
    assert any(k["class"] == "approved_indication" for k in support.kg_edges)   # its row is added to the evidence


def test_a_disease_gets_no_motif_from_a_shared_attribute_alone(run):
    ms = motifs(run)
    assert [d["key"] for d in ms["KG:MONDO_T2DM"].diseases] == ["KG:MONDO_T2DM"]
    assert [d["key"] for d in ms["KG:MONDO_T1DM"].diseases] == ["KG:MONDO_T1DM"]    # share a phenotype, never grouped


def test_a_multi_disease_motif_holds_the_dependency_with_its_relation_records(run):
    ckd = next(m for k, m in motifs(run).items() if D.C_CKD in k)
    assert [d["role"] for d in ckd.diseases] == ["anchor", "related"]
    dep = ckd.dependencies[0]
    assert dep["relation_type"] == "SNOMED_due_to" and dep["cause"] == ckd.disease_key and dep["relation_ids"]
    members = {mm.member_id: mm for mm in ckd.members}
    edge = next(e for e in ckd.edges if e.relation_ids and members[e.source].role == "disease_concept")
    assert members[edge.source].disease_role == "related" and members[edge.target].disease_role == "anchor"
    assert {x.relation_id for p in run.patients for x in p.relations} >= set(dep["relation_ids"])


def test_enriched_concepts_absent_from_the_record_are_never_patient_assertions(run):
    m = motifs(run)["KG:MONDO_T2DM"]
    patient = next(mm.member_id for mm in m.members if mm.role == "patient")
    ctx = {mm.member_id for mm in m.members if mm.role == "context_concept"}
    assert ctx
    for e in m.edges:
        if e.source in ctx or e.target in ctx:
            assert e.prov == "context" and patient not in (e.source, e.target)
    assert not any(mm.role == "attribute" and mm.member_id in ctx for mm in m.members)


def test_enrichment_does_not_change_qualification(world, monkeypatch):
    from semgen.knowledge import KnowledgeUnavailable, OptimusKG

    a = run_construct(sources(world))

    def unavailable(self):
        raise KnowledgeUnavailable("disabled in test")
    monkeypatch.setattr(OptimusKG, "context_available", unavailable)
    b = run_construct(sources(world))
    core = lambda r: {(m.patient_id, m.disease_key): sorted(x.member_id for x in m.members  # noqa: E731
                                                         if x.role != "context_concept") for p in r.patients
                      for m in p.motifs}
    assert core(a) == core(b)
    assert [c.status for p in a.patients for c in p.candidates] == [c.status for p in b.patients for c in p.candidates]
    assert all(m.enrichment["status"].startswith("unavailable") for p in b.patients for m in p.motifs)


def test_motif_size_before_and_after_enrichment_reported_separately(run):
    r = run.report
    assert r["context_concepts"] > 0 and r["motif_size_enriched_members"]["mean"] > r["motif_size_core_members"]["mean"]
    assert r["grounded_attributes"] == sum(r["grounded_attributes_by_kind"].values())


# --- attribute removal --------------------------------------------------------------------------------------------
def test_external_concepts_absent_from_the_record_are_never_removed_for_that(run):
    for m in (m for p in run.patients for m in p.motifs):
        for mm in m.members:
            if mm.role == "context_concept" and mm.attribute_retained is False:
                assert mm.merged_into and mm.retention_reason in (
                    "represented_by_patient_grounded_member", "broader_than_retained_concept"), mm.retention_reason
    m = motifs(run)["KG:MONDO_T2DM"]
    ctx = ctx_members(m)
    for c in ("MONDO_OTHER", "GENE_A"):      # not in the record, linking several members: kept
        assert ctx[c].attribute_retained is not False and ctx[c].member_id in m.reduced_member_ids
    assert ctx["MONDO_DM"].attribute_retained is True


def test_every_attribute_decision_has_a_reason_and_the_full_motif_is_kept(run):
    for m in (m for p in run.patients for m in p.motifs):
        for mm in m.members:
            assert mm.retention_reason
            if mm.role not in ("attribute", "context_concept"):
                assert mm.attribute_retained is None and mm.retention_reason == "not_an_attribute"
        removed = {mm.member_id for mm in m.members if mm.attribute_retained is False}
        assert not removed & set(m.reduced_member_ids)
        assert len(m.members) >= len(m.reduced_member_ids)


def test_reduced_projection_is_connected_and_keeps_the_anchor(run):
    for m in (m for p in run.patients for m in p.motifs):
        keep = set(m.reduced_member_ids)
        d = next(mm.member_id for mm in m.members if mm.role == "disease_concept" and mm.disease_role == "anchor")
        assert d in keep
        adj: dict[str, set[str]] = {}
        for e in m.edges:
            if e.source in keep and e.target in keep:
                adj.setdefault(e.source, set()).add(e.target)
                adj.setdefault(e.target, set()).add(e.source)
        root = next(mm.member_id for mm in m.members if mm.role == "patient")
        seen, stack = {root}, [root]
        while stack:
            for n in adj.get(stack.pop(), ()):
                if n not in seen:
                    seen.add(n)
                    stack.append(n)
        assert seen == keep


def test_reduced_export_keeps_diseases_dependencies_and_knowledge_rows(run):
    from semgen.export import reduced_motif
    for m in (m for p in run.patients for m in p.motifs):
        red = reduced_motif(m)
        assert red["diseases"] == list(m.diseases) and red["dependencies"] == list(m.dependencies)
        full_rows = sum(len(e.kg_edges) for e in m.edges if e.source in m.reduced_member_ids
                        and e.target in m.reduced_member_ids)
        assert sum(len(e["kg_edges"]) for e in red["edges"]) >= full_rows       # rows move with their edges, none lost
        keep = set(m.reduced_member_ids)
        assert {d.member_id for d in m.members if d.role == "disease_concept"} <= keep   # every group disease is kept


def test_removing_all_qualifying_support_is_reported(world):
    run0 = run_construct(sources(world))
    t1 = motifs(run0)["KG:MONDO_T1DM"]
    reviews = load_reviews([{"motif_id": t1.motif_id, "attribute_id": a.attribute_id, "attribute_retained": False,
                             "review_id": f"R{i}", "reason": "test"}
                            for i, a in enumerate(x for x in t1.members if x.role == "attribute")])
    run1 = run_construct(sources(world), reviews=reviews)
    t1b = motifs(run1)["KG:MONDO_T1DM"]
    assert t1b.reduced_qualifies is False
    assert run1.report["reduced_projections_not_qualifying"] == 1


# --- reporting denominators --------------------------------------------------------------------------------------
def test_report_denominators(run):
    r = run.report
    assert r["candidates"] == sum(r["candidates_by_status"].values())
    assert r["candidates_keyed_by_recorded_code"] == sum(1 for p in run.patients for c in p.candidates
                                                         if c.disease_key.startswith("CODE:"))
    assert r["motifs"] == sum(len(p.motifs) for p in run.patients)
    assert r["diagnosis_facts"] == sum(r["diagnosis_facts_by_outcome"].values())
    assert r["relation_records"] == sum(r["relation_records_by_status"].values())
    assert r["medication_ingredient_set_members"] == r["grounded_attributes_by_kind"].get("medication", 0)
    assert r["medication_ingredient_sets_distinct"] <= r["medication_ingredient_set_members"]
    assert r["medication_ingredient_set_members"] <= r["medication_product_representations"] <= r["medication_events"]
    assert sum(r["motifs_by_support_breadth"].values()) == r["motifs"]
    assert sum(r["context_category_memberships"].values()) >= r["context_concepts"]
    assert r["reduced_projections_losing_source_facts"] == 0 and r["removed_without_a_stand_in"] == 0


def test_medication_member_keeps_product_ingredients_and_each_occurrence_dose_and_route(run):
    met = _med(motifs(run)["KG:MONDO_T2DM"], D.MET)
    occ = {v["fact_id"]: v for v in met.values}
    assert set(occ) == {"MedicationAdministration/m1", "MedicationAdministration/m2"}
    assert (occ["MedicationAdministration/m1"]["dose"], occ["MedicationAdministration/m1"]["dose_unit"],
            occ["MedicationAdministration/m1"]["route"]) == (500, "mg", "PO")
    assert occ["MedicationAdministration/m2"]["dose"] is None          # not recorded: unknown, never filled in
    assert occ["MedicationAdministration/m1"]["codes"] == [f"{D.RXN}|6809"] and occ["MedicationAdministration/m1"]["time"]


def test_a_related_disease_recorded_twice_is_one_attribute_with_both_occurrences(run):
    ckd = next(m for k, m in motifs(run).items() if D.C_CKD in k)
    anaemia = [d for d in ckd.diseases if d["role"] == "related"]
    assert len(anaemia) == 1 and D.C_ANEMIA_CKD in anaemia[0]["key"]
    assert anaemia[0]["diagnosis_fact_ids"] == ["Condition/c6", "Condition/c6b"]


def test_open_sources_never_reads_the_mayo_location_from_the_environment(world, monkeypatch, tmp_path):
    monkeypatch.setenv("SEMGEN_MAYO_DB", str(tmp_path / "would-be-refused.sqlite"))
    assert sources(world).mayo is None


def test_different_products_of_one_ingredient_set_are_one_attribute_with_both_kept(tmp_path):
    from semgen.identification import _ingredient_sets
    from semgen.terminology import Resolution

    def fact(i, rx):
        from semgen.fhir import Coding, Fact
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

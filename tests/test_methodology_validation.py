"""Methodology validation (motif-policy-8, frozen): metamorphic and controlled-knowledge scenarios that the rule-level
tests in test_motifs.py do not cover. Each test perturbs one input of the synthetic world and states which motifs must
change and which must not. Nothing here changes the methodology."""
import polars as pl
import pytest

from semgen.pipeline import open_sources, run_construct
from tests.support import motif_data as D


def construct(root, patients=None, extra_medrt=()):
    coded = D.write_fhir(root / "fhir", patients)
    umls = D.write_umls(root / "umls")
    if extra_medrt:
        rel = pl.read_parquet(umls / "rel.parquet")
        add = pl.DataFrame(list(extra_medrt), schema=rel.columns, orient="row")
        pl.concat([rel, add]).write_parquet(umls / "rel.parquet")
    return run_construct(open_sources(fhir_coded=coded, optimuskg=D.write_kg(root / "kg" / "3.2"), umls_index=umls,
                                      hierarchy=D.hierarchy(), concept_model=D.concept_model()))


def shape(run, pid="SYN-1"):
    """Each motif of a patient as its id and its attribute members (concept, facts, relation types)."""
    return {m.disease_key: (m.motif_id, sorted((x.concept, x.source_fact_ids, x.relation_types)
                                               for x in m.members if x.role == "attribute"))
            for p in run.patients if p.patient_id == pid for m in p.motifs}


def without(patient, *fact_ids):
    pid, items = patient
    return [pid, [it for it in items if (it if isinstance(it, dict) else it[0])["id"] not in fact_ids]]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    return construct(tmp_path_factory.mktemp("base"), [D.syn1()])


def test_removing_one_diagnosis_leaves_the_other_motif_unchanged(base, tmp_path):
    cut = construct(tmp_path, [without(D.syn1(), "c3")])          # drop the T1DM diagnosis
    assert set(shape(cut)) == {"KG:MONDO_T2DM"}
    assert shape(cut)["KG:MONDO_T2DM"] == shape(base)["KG:MONDO_T2DM"]


def test_an_attribute_related_to_two_diseases_is_a_separate_member_of_each(base):
    by = {m.disease_key: m for p in base.patients for m in p.motifs}
    t1, t2 = ([x for x in by[k].members if x.concept == "HP_HYPERGLY"][0] for k in ("KG:MONDO_T1DM", "KG:MONDO_T2DM"))
    assert t1.member_id != t2.member_id and t1.source_fact_ids == t2.source_fact_ids
    rs = [r for r in base.patients[0].relations if r.matched and r.attribute_key == "HP_HYPERGLY"]
    assert {r.disease_key for r in rs} == {"KG:MONDO_T1DM", "KG:MONDO_T2DM"}
    assert {r.match for r in rs if r.disease_key == "KG:MONDO_T1DM"} == {"exact"}       # direct annotation
    assert {r.match for r in rs if r.disease_key == "KG:MONDO_T2DM"} != {"exact"}       # through an HPO ancestor


def test_resource_order_does_not_change_any_motif(base, tmp_path):
    pid, items = D.syn1()
    assert shape(construct(tmp_path, [[pid, list(reversed(items))]])) == shape(base)


def test_patients_are_isolated(base, tmp_path):
    lone = ["SYN-5", [D.encounter("H1", "SYN-5", "2103-01-01T00:00:00+00:00", "2103-01-02T00:00:00+00:00"),
                      D.condition("h1", "SYN-5", "H1", [D.coding(D.ICD10, "E11.9")],
                                  [D.added(D.SCT, D.T2DM, "MONDO_T2DM")])]]
    both = construct(tmp_path, [D.syn1(), lone])
    assert shape(both) == shape(base)
    assert shape(both, "SYN-5") == {}                             # same disease, none of SYN-1's attributes


def test_medrt_relates_a_disease_without_a_kg_identity_and_nothing_else_moves(base, tmp_path):
    run = construct(tmp_path, [D.syn1()], extra_medrt=[(D.C_CKD, D.C_MET, "RO", "may_treat", "MED-RT")])
    s, b = shape(run), shape(base)
    assert set(s) == set(b) | {f"UMLS:{D.C_CKD}"}
    assert {k: s[k] for k in b} == b
    assert [(c, t) for c, _, t in s[f"UMLS:{D.C_CKD}"][1]] == [(f"ing:{D.C_MET}", ("MEDRT_may_treat",))]


def test_longitudinal_occurrences_keep_every_stay_and_time_relation(base):
    p = base.patients[0]
    m = {m.disease_key: m for m in p.motifs}["KG:MONDO_T2DM"]
    met = next(x for x in m.members if x.concept == f"ing:{D.C_MET}")
    assert met.source_stay_ids == ("E1", "E3") and met.temporal == {"same_stay": 2}
    for r in (r for r in p.relations if r.matched and r.attribute_key == met.concept and r.disease_key == m.disease_key):
        assert r.temporal == {"same_stay": 2} and r.order == {"during_a_diagnosis_stay": 2}
    hyper = next(x for x in m.members if x.concept == "HP_HYPERGLY")
    assert None in hyper.source_stay_ids                          # a result outside any stay is kept, not dropped


def test_a_condition_resolved_to_a_phenotype_is_never_an_anchor(base):
    p = base.patients[0]
    fever = next(d for d in p.diagnoses if d.fact_id == "Condition/c4")
    assert fever.outcome == "not_a_disease" and fever.disease_key is None
    assert fever.phenotype is not None and fever.phenotype.kg_id == "HP_FEVER"
    assert all("FEVER" not in c.disease_key for c in p.candidates)

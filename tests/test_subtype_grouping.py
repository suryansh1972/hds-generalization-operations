"""Subtype and equivalence grouping on synthetic patients: any ancestor, specific anchor, same episode only."""
import pytest

from semgen.pipeline import open_sources, run_construct
from tests.support import motif_data as D


def syn_same_stay():
    pid = "SYN-4"
    return [pid, [D.encounter("H1", pid, "2102-01-01T00:00:00+00:00", "2102-01-05T00:00:00+00:00"),
                  D.condition("a1", pid, "H1", [D.coding(D.SCT, D.ANEMIA)]),
                  D.condition("a2", pid, "H1", [D.coding(D.SCT, D.ANEMIA_CKD)]),
                  D.condition("a3", pid, "H1", [D.coding(D.SCT, D.DISEASE)]),      # the grandparent of a2
                  D.procedure("pa", pid, "H1", D.PROC_ANEMIA, "2102-01-02T08:00:00+00:00")]]   # support of a2


def syn_siblings():
    pid = "SYN-6"
    return [pid, [D.encounter("K1", pid, "2102-01-01T00:00:00+00:00", "2102-01-05T00:00:00+00:00"),
                  D.condition("s1", pid, "K1", [D.coding(D.SCT, D.T2DM)]),       # two subtypes of one (unrecorded)
                  D.condition("s2", pid, "K1", [D.coding(D.SCT, D.T1DM)])]]      # diabetes, in one stay: never grouped


def syn_bare():
    pid = "SYN-7"
    return [pid, [D.encounter("L1", pid, "2102-01-01T00:00:00+00:00", "2102-01-05T00:00:00+00:00"),
                  D.condition("n1", pid, "L1", [D.coding(D.SCT, D.ANEMIA)]),
                  D.condition("n2", pid, "L1", [D.coding(D.SCT, D.ANEMIA_CKD)])]]    # a hierarchy and nothing behind it


def syn_apart():
    pid = "SYN-5"          # anaemia in 2100, anaemia due to CKD (with a procedure) 26 months later
    return [pid, [D.encounter("J1", pid, "2100-01-01T00:00:00+00:00", "2100-01-05T00:00:00+00:00"),
                  D.encounter("J2", pid, "2102-06-01T00:00:00+00:00", "2102-06-04T00:00:00+00:00"),
                  D.condition("b1", pid, "J1", [D.coding(D.SCT, D.ANEMIA)]),
                  D.condition("b2", pid, "J2", [D.coding(D.SCT, D.ANEMIA_CKD)]),
                  D.procedure("pb", pid, "J2", D.PROC_ANEMIA, "2102-06-02T08:00:00+00:00")]]


def syn_roles(order):
    """CKD with a disease defined as associated with it and one defined as after it, in the given stay order."""
    pid = "SYN-8" if order == "assoc_first" else "SYN-9"
    first, second = ("M1", "M2")
    cause_stay, dep_stay = (second, first) if order == "assoc_first" else (first, second)
    return [pid, [D.encounter("M1", pid, "2100-01-01T00:00:00+00:00", "2100-01-05T00:00:00+00:00"),
                  D.encounter("M2", pid, "2102-06-01T00:00:00+00:00", "2102-06-04T00:00:00+00:00"),
                  D.condition("r1", pid, cause_stay, [D.coding(D.SCT, D.CKD)]),
                  D.condition("r2", pid, dep_stay, [D.coding(D.SCT, D.ASSOC_A)]),
                  D.condition("r3", pid, dep_stay, [D.coding(D.SCT, D.AFTER_A)])]]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("sub")
    raw, coded = D.write_fhir(root / "fhir", [syn_same_stay(), syn_apart(), syn_siblings(), syn_bare(), syn_roles("assoc_first"),
                                                          syn_roles("after_first")])
    srcs = open_sources(fhir_raw=raw, fhir_coded=coded, optimuskg=D.write_kg(root / "kg" / "3.2"),
                        umls_index=D.write_umls(root / "umls"), hierarchy=D.hierarchy(), concept_model=D.concept_model())
    return run_construct(srcs)


def patient(run, pid):
    return next(p for p in run.patients if p.patient_id == pid)


def test_subtype_in_one_stay_is_one_motif_with_the_specific_disease_as_anchor_and_every_ancestor_related(run):
    p = patient(run, "SYN-4")
    [m] = p.motifs                                          # the broader diagnoses have no motif of their own
    roles = {d["key"]: d["role"] for d in m.diseases}
    assert D.C_ANEMIA_CKD in m.disease_key and roles[m.disease_key] == "anchor"
    assert sorted(roles.values()) == ["anchor", "related", "related"]       # the parent and the grandparent
    assert {(d["category"], d["relation_type"]) for d in m.dependencies} == {("subtype", "SNOMED_is_a")}
    assert {d["anchor"] for d in m.dependencies if m.disease_key in (d["dependent"], d["cause"])} == {m.disease_key}
    # every recorded diagnosis of the three diseases is kept
    assert {f for d in m.diseases for f in d["diagnosis_fact_ids"]} == {"Condition/a1", "Condition/a2", "Condition/a3"}
    cands = {c.disease_key: c for c in p.candidates}
    assert sum(1 for c in cands.values() if c.related_in and not c.anchor_of) == 2


def test_sibling_diseases_with_a_common_unrecorded_ancestor_are_not_grouped(run):
    p = patient(run, "SYN-6")
    assert not any(c.related_in or c.anchor_of for c in p.candidates) and p.motifs == ()
    assert not [r for r in p.relations if r.relation_type in ("SNOMED_is_a", "SNOMED_same_concept")]


def test_a_hierarchy_with_no_patient_grounded_support_is_not_a_motif(run):
    p = patient(run, "SYN-7")
    rs = [r for r in p.relations if r.relation_type == "SNOMED_is_a"]
    assert rs and all(r.status == "contextual" and "no patient-grounded support" in r.reason for r in rs)
    assert p.motifs == () and not any(c.status == "qualified" for c in p.candidates)


def test_a_subtype_pair_in_different_admissions_is_grouped_longitudinally_and_each_keeps_its_own_episode(run):
    p = patient(run, "SYN-5")
    [m] = p.motifs
    roles = {d["key"]: d for d in m.diseases}
    assert D.C_ANEMIA_CKD in m.disease_key and roles[m.disease_key]["role"] == "anchor"          # the specific disease
    rel = next(d for d in roles.values() if d["role"] == "related")
    assert rel["diagnosis_fact_ids"] == ["Condition/b1"] and roles[m.disease_key]["diagnosis_fact_ids"] == ["Condition/b2"]
    assert rel["stay_ids"] != roles[m.disease_key]["stay_ids"]
    [dep] = m.dependencies
    assert dep["category"] == "subtype" and dep["temporal"]["relation"] == "different_stays"   # related, not one episode
    dx = {x.source_fact_ids[0]: x.source_stay_ids for x in m.members if x.role == "diagnosis"}
    assert dx["Condition/b1"] != dx["Condition/b2"]                                              # each diagnosis keeps its stay
    r = next(r for r in p.relations if r.relation_type == "SNOMED_is_a")
    assert r.qualifies and "different stays" in r.evidence[0]
    assert all(not c.status == "isolated" for c in p.candidates)


def roles_motif(run, pid):
    p = patient(run, pid)
    return p, {d["category"]: d for m in p.motifs for d in m.dependencies}


def test_an_association_assigns_no_cause_and_is_not_demoted_by_recording_order(run):
    # the associated disease is recorded in 2100, before CKD (2102): an association states no order
    p, deps = roles_motif(run, "SYN-8")
    assert "association" in deps and deps["association"]["directed"] is False
    assert not any(r.relation_type == "SNOMED_associated_with" and not r.qualifies for r in p.relations)


def test_a_dependency_recorded_before_its_cause_is_not_qualifying_and_after_keeps_temporal_semantics(run):
    p, deps = roles_motif(run, "SYN-8")                      # CKD (cause) recorded after "after CKD": order contradicts
    assert "temporal" not in deps
    rs = [r for r in p.relations if r.relation_type == "SNOMED_after"]
    assert rs and all(r.status == "contextual" for r in rs)
    p9, deps9 = roles_motif(run, "SYN-9")                    # CKD first, then the "after" disease: consistent
    assert deps9["temporal"]["category"] == "temporal" and deps9["temporal"]["directed"] is True
    assert deps9["association"]["directed"] is False         # recorded 26 months after CKD: associated, no roles
    assert "dependency" not in deps9                         # neither is read as a causal due-to


def test_every_diagnosis_code_and_relation_record_of_a_group_is_preserved(run):
    p = patient(run, "SYN-5")
    [m] = p.motifs
    assert set(m.diagnosis_fact_ids) == {"Condition/b1", "Condition/b2"}
    codes = {c for x in m.members if x.role == "diagnosis" for c in x.codes}
    assert {f"{D.SCT}|{D.ANEMIA}", f"{D.SCT}|{D.ANEMIA_CKD}"} <= codes
    ids = {r.relation_id for r in p.relations}
    assert all(set(d["relation_ids"]) <= ids and d["evidence"] for d in m.dependencies)
    assert {x.source_stay_ids for x in m.members if x.role == "diagnosis"} == {(x,) for x in
                                                                              {s for d in m.diseases for s in d["stay_ids"]}}

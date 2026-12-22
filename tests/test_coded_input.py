"""The coded build as the one input: mapping-aware use of HDS codes, derived statements, finding reconciliation, and
the safeguards against identity collapse."""
import pytest

from semgen.bucketing.normative import bucket
from semgen.ingestion.derived import resolve
from semgen.ingestion.fhir import AddedCoding, CodedBuild, Coding, Fact, load_record
from semgen.knowledge.optimuskg import OptimusKG
from semgen.pipeline import open_sources, run_construct
from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.finding_check import reconcile_findings
from semgen.terminology.reconciliation import Terminology, load_policy
from semgen.terminology.umls import UmlsIndex
from tests.support import motif_data as D


# --- mapping specificity ------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def terms(tmp_path_factory):
    root = tmp_path_factory.mktemp("t")
    return Terminology(load_policy(), OptimusKG.open(D.write_kg(root / "kg")), UmlsIndex(D.write_umls(root / "umls")),
                       D.hierarchy())


def cond(record, added, display=None):
    return Fact(fact_id=f"Condition/{record}-{added}", patient_id="P", kind="condition", resource_type="Condition",
                source_ref="x", profile=None, encounter_id=None, stay_id=None, time=None,
                raw_codings=tuple(Coding(s, c, display) for s, c in record),
                added=(AddedCoding(D.SCT, added, "a rule", ("X",)),))


@pytest.mark.parametrize("record,added,relation,eligibility", [
    ([(D.ICD10, "E11.9")], D.T2DM, "equivalent", "reasoning"),
    ([(D.ICD10, "E11.9")], D.DM, "broader", "broader_only"),                 # UMLS's code is a kind of the HDS code
    ([(D.ICD10, "N18.9")], D.T2DM, "conflicting", "excluded"),               # UMLS has a code, unrelated
    ([(D.ICD10, "R50.9")], D.T2DM, "unconfirmed", "exploratory"),            # nothing to compare with
    ([(D.ICD10, "Z99.9")], D.T2DM, "status_mismatch", "excluded"),           # a status code read as a disease
    ([(D.ICD10, "E11.9")], "999999", "inactive", "excluded"),
    ([(D.ICD10, "E11.9"), (D.SCT, D.T2DM)], D.T2DM, "original", "reasoning"),
])
def test_each_hds_code_is_related_to_the_record_and_given_an_eligibility(terms, record, added, relation, eligibility):
    [a] = terms.assess_codes(cond(record, added))
    assert (a.relation, a.eligibility, a.rule) == (relation, eligibility, "a rule")
    reasoning = {c for c, _ in terms.snomed_codes(cond(record, added))}
    assert (added in reasoning) == (eligibility == "reasoning")
    assert (added in terms.broader_codes(cond(record, added))) == (eligibility == "broader_only")


def test_a_code_whose_name_is_the_records_wording_is_confirmed(terms):
    [a] = terms.assess_codes(cond([(D.ICD10, "K00.0")], D.ANEMIA, display="Anaemia"))
    assert (a.relation, a.eligibility) == ("equivalent_by_term", "reasoning")


# --- grouping safeguards ------------------------------------------------------------------------------------------
def syn_mapping():
    """E11.9 (HDS code broader: diabetes), E10.9 (HDS code unconfirmed: the same diabetes), diabetes recorded with its
    own SNOMED CT code and supported by a procedure: all in one stay."""
    pid = "SYN-M"
    return [pid, [D.encounter("H", pid, "2100-01-01T00:00:00+00:00", "2100-01-05T00:00:00+00:00"),
                  D.condition("m1", pid, "H", [D.coding(D.ICD10, "E11.9")], [D.added(D.SCT, D.DM)]),
                  D.condition("m2", pid, "H", [D.coding(D.ICD10, "E10.9")], [D.added(D.SCT, D.DM)]),
                  D.condition("m3", pid, "H", [D.coding(D.SCT, D.DM)]),
                  D.procedure("pm", pid, "H", D.PROC_DM, "2100-01-02T08:00:00+00:00")]]


def run_world(tmp_path_factory, patients, derived=None):
    root = tmp_path_factory.mktemp("w")
    coded = D.write_fhir(root / "fhir", patients, derived)
    return run_construct(open_sources(fhir_coded=coded, optimuskg=D.write_kg(root / "kg" / "3.2"),
                                      umls_index=D.write_umls(root / "umls"), hierarchy=D.hierarchy(),
                                      concept_model=D.concept_model()))


def test_one_added_code_never_makes_two_diagnoses_the_same_and_a_broader_code_is_never_used(tmp_path_factory):
    [p] = run_world(tmp_path_factory, [syn_mapping()]).patients
    assert not [r for r in p.relations if r.relation_type == "SNOMED_same_concept"]
    by_fact = {c.diagnosis_fact_ids[0]: c for c in p.candidates}
    t2, t1, dm = by_fact["Condition/m1"], by_fact["Condition/m2"], by_fact["Condition/m3"]
    assert len({t2.disease_key, t1.disease_key, dm.disease_key}) == 3                    # three identities
    # the HDS code (diabetes) is only broader than E11.9 and unconfirmed for E10.9: neither relates its diagnosis to the
    # recorded diabetes, and neither procedure focus nor disease link is read through it
    assert not [r for r in p.relations if r.disease_key in (t2.disease_key, t1.disease_key)
                and r.attribute_kind in ("disease", "procedure") and r.matched]
    [m] = p.motifs
    assert m.disease_key == dm.disease_key and not m.disease_links               # diabetes: the recorded code, its procedure
    assert {x.kind for x in m.members if x.role == "attribute"} == {"procedure"}
    diag = next(x for x in m.members if x.role == "diagnosis" and x.source_fact_ids == ("Condition/m3",))
    assert ("record", D.DM, "original", "record") in {(c["source"], c["code"], c["relation"], c["eligibility"])
                                                      for c in diag.codings}


# --- derived statements -------------------------------------------------------------------------------------------
def syn_derived():
    pid = "SYN-D"
    met = [D.added(D.SCT, D.MET, "CHEMBL_MET")]
    return [pid, [D.encounter("H", pid, "2100-01-01T00:00:00+00:00", "2100-01-09T00:00:00+00:00"),
                  D.condition("k1", pid, "H", [D.coding(D.ICD10, "K00.0")]),
                  D.medication("a1", pid, "H", "2100-01-02T08:00:00+00:00", met, dose=(500, "mg", "PO")),
                  D.medication("a2", pid, "H", "2100-01-03T08:00:00+00:00", met, dose=(1000, "mg", "PO"))]]


def statements():
    return [D.derived_fact("given on more than one day", D.SCT, D.MET, "H", "CHEMBL_MET"),
            D.derived_fact("dose raised", D.SCT, D.MET, "H", "CHEMBL_MET"),
            D.derived_fact("dose lowered", D.SCT, D.MET, "H", "CHEMBL_MET"),
            D.derived_fact("given on more than one day", None, None, "H", words="unknown fluid"),
            D.derived_fact("abnormal result", "http://purl.obolibrary.org/obo/hp.owl", "HP:X", None, "HP_X"),
            D.derived_fact("given on more than one day", D.SCT, D.DRUG_A, "H", "CHEMBL_MET")]


def test_every_derived_statement_gets_a_status_and_nothing_is_made_up(tmp_path):
    coded = D.write_fhir(tmp_path, [syn_derived()], {"SYN-D": statements()})
    got = resolve(load_record(CodedBuild(coded), "SYN-D"))
    assert [(d.kind, d.status) for d in got] == [
        ("given on more than one day", "verified"), ("dose raised", "verified"), ("dose lowered", "conflicting"),
        ("given on more than one day", "source_unavailable"), ("abnormal result", "source_unavailable"),
        ("given on more than one day", "verified")]
    assert got[1].dose_changes[0]["from"] == 500 and got[1].dose_changes[0]["to"] == 1000
    assert got[1].supporting_fact_ids == ("MedicationAdministration/a1", "MedicationAdministration/a2")
    assert got[3].words_only and got[3].supporting_fact_ids == () and got[3].first_time is None
    assert got[5].duplicate_of == got[0].derived_id                                  # the same events, stated twice


def test_derived_statements_alone_create_no_relation_and_no_motif(tmp_path_factory):
    run = run_world(tmp_path_factory, [syn_derived()], {"SYN-D": statements()})
    [p] = run.patients
    assert p.motifs == () and not [r for r in p.relations if r.qualifies]
    assert len(p.derived) == 6 and run.report["derived_statements_by_status"]["source_unavailable"] == 2


def test_a_statement_attaches_only_to_the_member_whose_own_events_support_it(tmp_path_factory):
    derived = {"SYN-1": [D.derived_fact("given on more than one day", D.SCT, D.MET, None, "CHEMBL_MET")]}
    run = run_world(tmp_path_factory, [D.syn1()], derived)
    members = [x for m in run.patients[0].motifs for x in m.members if x.role == "attribute" and x.kind == "medication"]
    holders = {x.label for x in members if x.longitudinal}
    assert holders == {x.label for x in members if any(c["code"] == D.MET for c in x.components)} and holders
    assert all(d["status"] == "verified" for x in members for d in x.longitudinal)
    assert all(not x.longitudinal for m in run.patients[0].motifs for x in m.members if x.role == "context_concept")


# --- HDS finding against the normative bucket ---------------------------------------------------------------------
def test_an_hds_finding_is_compared_with_the_observations_own_bucket(tmp_path):
    pid = "SYN-F"
    items = [D.observation("high", pid, None, 250, 70, 100, "2100-01-01T00:00:00+00:00",
                           [D.added(D.SCT, "7001", "HP_A")]),
             D.observation("normal", pid, None, 90, 70, 100, "2100-01-02T00:00:00+00:00",
                           [D.added(D.SCT, "7002", "HP_A")]),
             D.observation("low_called_high", pid, None, 300, 70, 100, "2100-01-03T00:00:00+00:00",
                           [D.added(D.SCT, "7003", "HP_B")])]
    rec = load_record(CodedBuild(D.write_fhir(tmp_path, [[pid, items]])), pid)
    buckets = {f.fact_id: bucket(f) for f in rec.facts if f.kind == "observation"}
    has = load_policy().section("snomed_measurement")["has_interpretation"]
    model = ConceptModel(None, {"7001": ((has, "281302008", "1"),), "7003": ((has, "281300000", "1"),)}, {})
    got = {k.split("#")[0].split("/")[1]: v for k, v in reconcile_findings(rec, buckets, model, load_policy()).items()}
    assert got == {"high": "agrees", "normal": "conflicts_value_within_range", "low_called_high": "conflicts_direction"}


def test_a_broader_knowledge_graph_node_never_makes_two_different_diagnoses_one(tmp_path_factory, monkeypatch):
    from semgen.terminology.reconciliation import Resolution

    def broader(self, f, target):
        return Resolution(fact_id=f.fact_id, target=target, kg_id="MONDO_DM" if target == "disease" else None,
                          relation="kg_broader" if target == "disease" else "no_kg_proposal", accepted=False,
                          reason="mapping kg_broader")
    monkeypatch.setattr(Terminology, "resolve_condition", broader)
    [p] = run_world(tmp_path_factory, [syn_mapping()]).patients
    keys = {c.disease_key for c in p.candidates}
    assert len(keys) == 3 and not any(k.startswith("KG:") for k in keys)                # the node is not an identity
    assert {c.disease_kg_id for c in p.candidates} == {None}                            # and no knowledge is read through it
    assert len({c.disease_label for c in p.candidates}) > 1                              # named by the record
    assert not [r for r in p.relations if r.relation_type == "SNOMED_same_concept"]


def test_an_unconfirmed_hds_code_relates_a_diagnosis_to_nothing(tmp_path_factory):
    """E10.9 has no SNOMED CT code in UMLS, so its HDS code T1DM stays ``unconfirmed`` (exploratory): the diagnosis
    keeps its own identity and no disease link or procedure is read through the code, even though diabetes and a
    procedure focused on it are recorded."""
    pid = "SYN-B"
    patient = [pid, [D.encounter("H", pid, "2100-01-01T00:00:00+00:00", "2100-01-05T00:00:00+00:00"),
                     D.condition("b1", pid, "H", [D.coding(D.ICD10, "E10.9")], [D.added(D.SCT, D.T1DM, "MONDO_T1DM")]),
                     D.condition("b2", pid, "H", [D.coding(D.SCT, D.DM)]),
                     D.procedure("pb", pid, "H", D.PROC_DM, "2100-01-02T08:00:00+00:00")]]
    [p] = run_world(tmp_path_factory, [patient]).patients
    by_fact = {c.diagnosis_fact_ids[0]: c for c in p.candidates}
    t1, dm = by_fact["Condition/b1"], by_fact["Condition/b2"]
    assert t1.disease_mapping == "exact" and not [r for r in p.relations if r.disease_key == t1.disease_key
                                                  and r.attribute_kind in ("disease", "procedure")]
    [m] = p.motifs
    assert m.disease_key == dm.disease_key and not m.disease_links
    diag = next(x for x in p.motifs[0].members if x.role == "diagnosis")
    assert diag.source_fact_ids == ("Condition/b2",)

"""Stage 5 recorded encounter context (semgen.encounter_context): scopes, attribution classes, context-only disease
patterns and unresolved clinical records, on the synthetic world (E1 is an admission with child encounter E1b; E3 is
another stay; SYN-3's diagnosis names an encounter that is not in the bundle)."""
import json

import pytest

from semgen.construction import construct
from semgen.export import construct_documents, reduced_motif
from semgen.fhir import CodedBuild, load_record
from semgen.identification import identify
from semgen.model import Subject
from semgen.pipeline import _prepare_umls, open_sources, run_construct
from semgen.relations import Sources
from semgen.terminology import Terminology
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("w"))


def sources(w):
    return open_sources(fhir_coded=w["coded"], optimuskg=w["kg"], umls_index=w["umls"],
                        hierarchy=D.hierarchy(), concept_model=D.concept_model())


@pytest.fixture(scope="module")
def run(world):
    return run_construct(sources(world))


def patient(run, pid="SYN-1"):
    return next(p for p in run.patients if p.patient_id == pid)


def motif(run, key, pid="SYN-1"):
    return next(m for m in patient(run, pid).motifs if m.disease_key == key)


def scopes(m):
    return {s["encounter_id"]: s["encounter_ids"] for s in m.recorded_context["scopes"]}


def test_scope_is_the_diagnosis_encounter_and_the_encounters_below_it(run):
    assert scopes(motif(run, "KG:MONDO_T2DM")) == {"E1": ["E1", "E1b"], "E3": ["E3"]}


def test_a_child_encounter_diagnosis_never_reaches_its_parent_or_another_stay(run):
    t1 = motif(run, "KG:MONDO_T1DM")             # diagnosed on E1b only
    assert scopes(t1) == {"E1b": ["E1b"]}
    assert t1.recorded_context["events_by_kind"] == {"diagnosis": 1}          # nothing of E1 or E3 leaks in
    # its supported attributes recorded elsewhere stay explicit, outside the scope
    assert t1.recorded_context["supported_events_outside_scope"]


def test_a_longitudinal_motif_keeps_its_stays_distinct(run):
    rc = motif(run, "KG:MONDO_T2DM").recorded_context
    assert rc["stay_ids"] == ["E1", "E3"] and len(rc["scopes"]) == 2
    assert all(len(s["diagnosis_fact_ids"]) == 1 for s in rc["scopes"])


def test_a_procedure_without_a_relation_is_encounter_membership_never_support(run):
    ckd = next(m for m in patient(run).motifs if D.C_CKD in m.disease_key)
    rc = ckd.recorded_context
    assert rc["events_by_attribution"]["encounter_membership"]["procedure"] == 2
    assert "procedure" not in rc["events_by_attribution"].get("supported", {})
    assert not any(x.kind == "procedure" for x in ckd.members)      # context never becomes a member or an edge


def test_context_only_pattern_and_unresolved_record(run):
    pats = patient(run, "SYN-2").patterns
    assert [(p["category"], p["disease_key"]) for p in pats] == [("context_only_disease_pattern", "KG:MONDO_LONE")]
    assert pats[0]["qualification_unavailable"]["candidate_status"] == "isolated"
    assert not patient(run, "SYN-2").motifs
    fever = [p for p in patient(run).patterns if p["category"] == "unresolved_clinical_record"]
    assert [p["condition_class"] for p in fever] == ["symptom"]
    assert fever[0]["in_recorded_context_of"]                       # accessible through the encounters it shares


def test_a_diagnosis_whose_encounter_is_missing_has_no_scope(run):
    (p,) = patient(run, "SYN-3").patterns
    rc = p["recorded_context"]
    assert rc["scopes"] == [] and rc["diagnosis_occurrences_without_encounter"] == ["Condition/g1"]


def test_events_are_listed_once_and_motifs_only_refer_to_them(run):
    assert run.report["recorded_event_duplicates"] == 0
    m = motif(run, "KG:MONDO_T2DM")
    text = json.dumps(m.recorded_context)
    assert "Observation/o2" not in text and "MedicationAdministration/m1" not in text      # counts, never copies
    # two motifs sharing E1 / E3 each count the shared context; the patient row holds each event once
    assert run.report["recorded_context_motif_memberships_by_kind"]["diagnosis"] > \
        run.report["recorded_events_in_supported_motif_context_by_kind"]["diagnosis"]


def test_context_changes_no_qualification_grouping_or_enrichment(world, run):
    s = sources(world)
    terms = Terminology(s.policy, s.kg, s.umls, s.hierarchy, s.concept_model)
    src = Sources(s.policy, s.kg, s.umls, s.hierarchy, s.concept_model)
    record = load_record(CodedBuild(s.fhir_coded), "SYN-1")
    _prepare_umls(terms, record.facts)
    ident = identify(record, terms, src, subject=Subject(sex=record.gender))
    plain = {m.disease_key: m for m in construct(ident, terms, policy_version=s.policy.version, kg_version=s.kg.digest)}
    for m in patient(run).motifs:
        assert {x.member_id for x in m.members} == {x.member_id for x in plain[m.disease_key].members}
        assert m.enrichment == plain[m.disease_key].enrichment and m.edges == plain[m.disease_key].edges
    assert [c.status for c in patient(run).candidates] == [c.status for c in ident.candidates]


def test_reduction_keeps_the_context_references(run):
    for m in patient(run).motifs:
        assert reduced_motif(m)["recorded_context"] == m.recorded_context


def test_context_output_is_deterministic(world, run):
    again = run_construct(sources(world))
    for stem in ("encounter_context", "context_patterns"):
        a, b = construct_documents(run, {})[stem], construct_documents(again, {})[stem]
        assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)

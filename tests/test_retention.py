"""Attribute removal: each redundancy rule, its safeguards (values and provenance kept, evidence transferred, full
motif unchanged, connectivity), what is never removed, and the frequency / self-information report."""
from semgen.construction import MotifEdge, MotifMember, PatientMotif
from semgen.export import reduced_motif
from semgen.retention import MotifFacts, assess, information
from semgen.terminology import load_policy

POL = load_policy()


def member(mid, role, kind="x", prov="asserted", **kw):
    return MotifMember(member_id=mid, role=role, kind=kind, prov=prov, label=mid, **kw)


def motif(extra, edges):
    base = [member("P", "patient"), member("DX", "diagnosis"), member("D", "disease_concept", "disease", "context", disease_role="anchor")]
    es = [MotifEdge(source=s, target=t, rel=r, prov="context") for s, t, r in
          [("P", "DX", "has_diagnosis"), ("DX", "D", "resolves_to"), *edges]]
    return PatientMotif(motif_id="m", patient_id="p", disease_key="k", disease_kg_id=None, disease_label="d",
                        disease_codes=(), disease_mapping="exact", diagnosis_fact_ids=("c",), source_stay_ids=(None,),
                        identification_policy_version="t", knowledge_graph_version=None, relation_types=(),
                        members=tuple(base + extra), edges=tuple(es))


def measurement_motif():
    obs = member("OBS", "observation", "Observation", values=({"value": 90, "time": "2100-01-01"},))
    label = member("LOW", "attribute", "measurement_phenotype", "derived", concept="HP_X", supporting=("r1",),
                   source_fact_ids=("f1",))
    return motif([obs, label], [("P", "OBS", "has_observation"), ("OBS", "LOW", "interpreted_as"),
                                ("D", "LOW", "SNOMED_interprets")])


def get(m, mid):
    return next(x for x in m.members if x.member_id == mid)


def test_definitional_label_is_removed_but_values_and_support_are_kept():
    full = measurement_motif()
    out = assess(full, MotifFacts(definitional=frozenset({"r1"})), POL)
    low = get(out, "LOW")
    assert (low.attribute_retained, low.retention_reason, low.merged_into) == (
        False, "entailed_by_the_recorded_disease_definition", "D")
    assert low.retention_evidence == ("r1",) and [x.member_id for x in out.members] == [x.member_id for x in full.members]
    assert "OBS" in out.reduced_member_ids and "LOW" not in out.reduced_member_ids and out.reduced_qualifies is True
    red = reduced_motif(out)
    edge = next(e for e in red["edges"] if e["rel"] == "interpreted_as")
    assert (edge["source"], edge["target"], edge["transferred_from"]) == ("OBS", "D", ["LOW"])
    anchor = next(x for x in red["members"] if x["member_id"] == "D")
    assert anchor["transferred_evidence"][0]["supporting"] == ["r1"]
    assert anchor["transferred_evidence"][0]["source_fact_ids"] == ["f1"]
    assert get(out, "OBS").values[0]["value"] == 90                       # the measurements themselves are untouched


def test_a_stated_frequency_informs_review_and_never_removes_or_suspends_patient_information():
    out = assess(measurement_motif(), MotifFacts(frequency_by_relation={"r1": ("HP:0040280",)}), POL)
    assert (get(out, "LOW").attribute_retained, get(out, "LOW").retention_reason) == (True, "unique_patient_information")
    assert get(out, "LOW").information == {"status": "stated", "frequency": ["HP:0040280"], "probability": [1.0, 1.0],
                                           "bits": [0.0, 0.0]}
    assert get(out, "LOW").attribute_retained is True and "LOW" in out.reduced_member_ids


def test_equivalent_representation_is_reconciled_with_every_occurrence_kept():
    obs = member("OBS", "observation", "Observation", source_fact_ids=("Observation/1",))
    label = member("LBL", "attribute", "measurement_phenotype", "derived", concept="HP_FEVER", supporting=("r1",),
                   source_fact_ids=("finding/1",))
    cond = member("COND", "attribute", "symptom", concept="HP_FEVER", supporting=("r2",),
                  source_fact_ids=("Condition/9",))
    full = motif([obs, label, cond], [("P", "OBS", "has_observation"), ("OBS", "LBL", "interpreted_as"),
                                      ("P", "COND", "has_condition"), ("D", "LBL", "PHENOTYPE_PRESENT"),
                                      ("D", "COND", "PHENOTYPE_PRESENT")])
    out = assess(full, MotifFacts(), POL)
    assert (get(out, "LBL").attribute_retained, get(out, "LBL").retention_reason, get(out, "LBL").merged_into) == (
        False, "represented_by_recorded_condition", "COND")
    assert get(out, "COND").attribute_retained is True and {"OBS", "COND"} <= set(out.reduced_member_ids)
    red = reduced_motif(out)
    cond_out = next(x for x in red["members"] if x["member_id"] == "COND")
    assert cond_out["source_fact_ids"] == ["Condition/9"]
    assert cond_out["transferred_evidence"][0]["source_fact_ids"] == ["finding/1"]       # both occurrence sets kept
    assert cond_out["transferred_evidence"][0]["supporting"] == ["r1"]
    edge = next(e for e in red["edges"] if e["rel"] == "interpreted_as")
    assert (edge["source"], edge["target"]) == ("OBS", "COND")                            # the measurement stays linked


def test_recorded_measurements_and_conditions_are_never_removed_as_definitional():
    obs = member("OBS", "observation", "Observation", source_fact_ids=("Observation/1",))
    cond = member("COND", "attribute", "condition_phenotype", concept="HP_X", supporting=("r1",),
                  source_fact_ids=("Condition/2",))
    med = member("MED", "attribute", "medication", concept="ing:1", supporting=("r1",), source_fact_ids=("M/1",))
    m = motif([obs, cond, med], [("P", "OBS", "has_observation"), ("P", "COND", "has_condition"),
                                 ("P", "MED", "has_medication_record"), ("D", "COND", "SNOMED_interprets"),
                                 ("D", "MED", "INDICATION")])
    out = assess(m, MotifFacts(definitional=frozenset({"r1"})), POL)
    assert get(out, "COND").attribute_retained is True and get(out, "MED").attribute_retained is True
    assert get(out, "OBS").retention_reason == "not_an_attribute"
    assert {"OBS", "COND", "MED"} <= set(out.reduced_member_ids)


def test_two_patient_assertions_are_never_removed_for_being_hierarchically_related():
    a = member("A", "attribute", "condition_phenotype", concept="HP_BROAD", supporting=("r",))
    b = member("B", "attribute", "condition_phenotype", concept="HP_NARROW", supporting=("s",))
    m = motif([a, b], [("P", "A", "has_condition"), ("P", "B", "has_condition")])
    out = assess(m, MotifFacts(), POL)
    assert get(out, "A").attribute_retained is True and get(out, "B").attribute_retained is True


def test_self_information_keeps_intervals_and_unknowns():
    assert information(["1/4"], POL)["bits"] == [2.0, 2.0]
    hpo = information(["HP:0040283"], POL)                          # occasional: 5-29%
    assert hpo["probability"] == [0.05, 0.29] and hpo["bits"][0] < hpo["bits"][1]
    assert information([], POL)["status"] == "unknown_no_frequency"
    assert information(["HP:0040281", "1/20"], POL)["status"] == "unknown_conflicting_frequency"
    assert information(["often"], POL)["status"] == "unknown_unreadable_frequency"

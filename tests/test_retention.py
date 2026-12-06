"""Attribute removal: each redundancy rule, its safeguards (values and provenance kept, evidence transferred, full
motif unchanged, connectivity) and the frequency / self-information report."""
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


def test_a_label_that_is_not_definitional_is_never_removed_by_that_rule():
    out = assess(measurement_motif(), MotifFacts(frequency_by_relation={"r1": ("HP:0040280",)}), POL)
    assert get(out, "LOW").attribute_retained is None
    assert get(out, "LOW").retention_reason == "strong_redundancy_candidate_obligate"      # review, not removal
    assert get(out, "LOW").information == {"status": "stated", "frequency": ["HP:0040280"], "probability": [1.0, 1.0],
                                           "bits": [0.0, 0.0]}


def test_context_duplicates_and_broader_context_move_their_evidence():
    drug = member("MED", "attribute", "medication", supporting=("r2",), concept="ing:1")
    dup = member("CTXD", "context_concept", "drug", "context", concept="K",
                 context={"same_concept_as": "MED", "kg_edges": [{"row": 7}]})
    broad = member("CTXB", "context_concept", "disease", "context", concept="PAR", context={"kg_edges": [{"row": 8}]})
    same_as_dx = member("CTXS", "context_concept", "phenotype", "context", concept="HP_D",
                        context={"umls_cuis": ["C1"], "kg_edges": []})
    m = motif([drug, dup, broad, same_as_dx], [("P", "MED", "has_medication_record"), ("D", "CTXD", "kg:INDICATION"),
                                               ("CTXB", "D", "kg:PARENT"), ("D", "CTXS", "kg:PHENOTYPE_PRESENT")])
    out = assess(m, MotifFacts(disease_cuis=frozenset({"C1"}), broader_than={"CTXB": "D"}), POL)
    got = {x: (get(out, x).attribute_retained, get(out, x).retention_reason, get(out, x).merged_into)
           for x in ("CTXD", "CTXB", "CTXS", "MED")}
    assert got["CTXD"] == (False, "represented_by_patient_grounded_member", "MED")
    assert got["CTXB"] == (False, "broader_than_retained_concept", "D")
    assert got["CTXS"] == (False, "restates_the_recorded_disease", "D")
    assert got["MED"] == (True, "no_removal_policy_for_kind", None)
    med = next(x for x in reduced_motif(out)["members"] if x["member_id"] == "MED")
    assert med["transferred_evidence"][0]["kg_edges"] == [{"row": 7}]


def test_two_patient_assertions_are_never_removed_for_being_hierarchically_related():
    a = member("A", "attribute", "condition_phenotype", concept="HP_BROAD", supporting=("r",))
    b = member("B", "attribute", "condition_phenotype", concept="HP_NARROW", supporting=("s",))
    m = motif([a, b], [("P", "A", "has_condition"), ("P", "B", "has_condition")])
    out = assess(m, MotifFacts(broader_than={"A": "B"}), POL)      # the hierarchy rule applies to context only
    assert get(out, "A").attribute_retained is not False and get(out, "B").attribute_retained is not False


def test_self_information_keeps_intervals_and_unknowns():
    assert information(["1/4"], POL)["bits"] == [2.0, 2.0]
    hpo = information(["HP:0040283"], POL)                          # occasional: 5-29%
    assert hpo["probability"] == [0.05, 0.29] and hpo["bits"][0] < hpo["bits"][1]
    assert information([], POL)["status"] == "unknown_no_frequency"
    assert information(["HP:0040281", "1/20"], POL)["status"] == "unknown_conflicting_frequency"
    assert information(["often"], POL)["status"] == "unknown_unreadable_frequency"


# --- contextual relevance: a different reason from semantic redundancy ----------------------------------------------
def ctx(mid, kind="drug", categories=(), basis=(), rows=(), recorded=(), connected=0):
    return member(mid, "context_concept", kind, "context", concept=mid,
                  context={"categories": list(categories), "basis": list(basis), "kg_edges": list(rows),
                           "recorded_for_patient": list(recorded), "connected_members": connected, "umls_cuis": []})


def relevance_motif():
    med = member("MED", "attribute", "medication", supporting=("r1",), concept="ing:1")
    nodes = [
        ctx("REC", categories=["drug_diseases"], rows=[{"class": "approved_indication"}], recorded=["x"]),
        ctx("SHARED", "disease", ["drug_diseases"], ["shared_by_members"], [{"class": "approved_indication"}], connected=2),
        ctx("GENE", "gene", ["disease_genes"], ["shared_gene"]),
        ctx("GENERIC", "disease", ["phenotype_diseases"], [], [{"class": "phenotype_present"}]),
        ctx("PARTNER", "drug", ["drug_interactions"], [], [{"class": "interaction"}]),
        ctx("INTER", "drug", ["drug_interactions"], ["recorded_interaction"], [{"class": "interaction"}], ["y"]),
        ctx("FREQ", "phenotype", ["disease_phenotypes"], ["informative_single_member"],
            [{"category": "disease_phenotypes", "class": "phenotype_present", "frequency": ["HP:0040281"]}]),
        ctx("RARE", "phenotype", ["disease_phenotypes"], ["informative_single_member"],
            [{"category": "disease_phenotypes", "class": "phenotype_present", "frequency": ["HP:0040284"]}]),
        ctx("NOFREQ", "phenotype", ["disease_phenotypes"], ["informative_single_member"],
            [{"category": "disease_phenotypes", "class": "phenotype_present", "frequency": []}]),
        ctx("TRIAL", "disease", ["drug_diseases"], ["recorded_elsewhere"], [{"class": "investigational_indication"}]),
    ]
    return motif([med, *nodes], [("P", "MED", "has_medication_record"), ("D", "MED", "INDICATION")]
                 + [("D", n.member_id, "kg:X") for n in nodes])


def test_contextual_relevance_is_assessed_from_what_enrichment_stored_and_is_not_redundancy():
    out = assess(relevance_motif(), MotifFacts(), POL)
    got = {x.member_id: (x.attribute_retained, x.retention_reason, x.retention_kind) for x in out.members
           if x.role == "context_concept"}
    assert got["REC"] == (True, "relationship_with_recorded_concept", "contextual_relevance")
    assert got["SHARED"] == (True, "shared_external_evidence", "contextual_relevance")
    assert got["GENE"] == (True, "shared_biological_evidence", "contextual_relevance")
    assert got["INTER"] == (True, "applicable_recorded_interaction", "contextual_relevance")
    assert got["FREQ"] == (True, "informative_disease_phenotype", "contextual_relevance")
    assert got["GENERIC"] == (False, "generic_external_knowledge", "contextual_relevance")
    assert got["PARTNER"] == (False, "unrecorded_interaction_partner", "contextual_relevance")
    assert got["RARE"] == (False, "insufficient_patient_relevance", "contextual_relevance")
    assert got["NOFREQ"] == (None, "insufficient_evidence_for_decision", "contextual_relevance")
    assert got["TRIAL"] == (None, "investigational_use_only", "contextual_relevance")


def test_a_relevance_exclusion_has_no_stand_in_stays_in_the_full_motif_and_leaves_the_reduced_motif_connected():
    full = relevance_motif()
    out = assess(full, MotifFacts(), POL)
    excluded = [x for x in out.members if x.attribute_retained is False]
    assert {x.member_id for x in excluded} == {"GENERIC", "PARTNER", "RARE"} and all(x.merged_into is None for x in excluded)
    assert [x.member_id for x in out.members] == [x.member_id for x in full.members]            # nothing is deleted
    assert not {x.member_id for x in excluded} & set(out.reduced_member_ids)
    assert {"P", "D", "MED", "REC", "NOFREQ"} <= set(out.reduced_member_ids)                     # null is kept pending
    assert out.reduced_qualifies is True


def test_semantic_removal_needs_a_stand_in_and_is_reported_as_a_different_kind():
    dup = ctx("DUP", rows=[{"row": 1}])
    dup = dup.model_copy(update={"context": {**dup.context, "same_concept_as": "MED"}})
    med = member("MED", "attribute", "medication", supporting=("r1",), concept="ing:1")
    out = assess(motif([med, dup, ctx("GENERIC", "disease", ["phenotype_diseases"])],
                       [("P", "MED", "has_medication_record"), ("D", "MED", "INDICATION"), ("D", "DUP", "kg:X"),
                        ("D", "GENERIC", "kg:X")]), MotifFacts(), POL)
    assert (get(out, "DUP").retention_kind, get(out, "DUP").merged_into) == ("semantic_redundancy", "MED")
    assert (get(out, "GENERIC").retention_kind, get(out, "GENERIC").merged_into) == ("contextual_relevance", None)

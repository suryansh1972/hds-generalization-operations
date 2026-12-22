"""Coverage report of one run: counts only, every one with its own unit (the key says which).

Units are never mixed: ``patients``; ``candidates`` (patient x recorded disease concept, i.e. anchors); ``motifs`` (matched
anchors, each constructed); ``unmatched_anchors`` (anchors with no motif, each with its coverage reason);
``diagnosis_facts`` (Condition resources); ``grounded_attributes`` (patient-grounded attribute members, counted once per
motif); ``grounded_unique_concepts`` (distinct across all motifs); medication: ``..._members`` (ingredient set x motif),
``..._ingredient_sets_distinct``, ``..._product_representations`` and ``..._events``; ``matched_relation_records`` and
``unmatched_relation_records`` (knowledge that does not support a match, by reason); ``disease_links`` (lightweight
disease-disease references); ``unrecorded_kg_nodes_in_motifs`` (members that are neither the patient, a recorded or derived
fact, nor the concept of a recorded diagnosis: 0 by construction); ``observations`` (numeric Observations bucketed or not).
"""
from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from semgen.pipeline import PatientRun

ATTRIBUTE_KINDS = ("condition_phenotype", "symptom", "measurement_phenotype", "medication", "procedure")


def _dist(xs: list[int]) -> dict:
    return ({"n": len(xs), "mean": round(statistics.mean(xs), 2), "median": statistics.median(xs), "max": max(xs)}
            if xs else {"n": 0})


GROUNDED_ROLES = ("patient", "diagnosis", "disease_concept", "attribute", "observation", "bucket")


def _unrecorded(m) -> bool:
    """A member that is not patient-grounded: not the patient, not a recorded or derived fact (no source fact), not the
    concept of a recorded diagnosis."""
    if m.role not in GROUNDED_ROLES:
        return True
    return m.role not in ("patient", "disease_concept") and not m.source_fact_ids


def _coding_and_derived(results: Sequence[PatientRun], motifs: list) -> dict:
    """The coded build's own information: derived statements, HDS findings against the normative buckets, and the
    codings of the motifs' clinical members."""
    derived = [d for r in results for d in r.derived]
    members = [x for mo in motifs for x in mo.members if x.codings]
    attached = [d for mo in motifs for x in mo.members for d in x.longitudinal]
    hds: Counter[str] = Counter()
    for x in members:
        if x.role == "diagnosis":
            for c in x.codings:
                if c["source"] == "hds_added" and c["system"].endswith("sct"):
                    hds[f"{c['relation']} -> {c['eligibility']}"] += 1
    return {
        "derived_statements": len(derived),
        "derived_statements_by_type_and_status": dict(sorted(Counter(f"{d.kind}: {d.status}" for d in derived).items())),
        "derived_statements_by_status": dict(sorted(Counter(d.status for d in derived).items())),
        "derived_statements_words_only": sum(1 for d in derived if d.words_only),
        "derived_statements_same_support_as_another": sum(1 for d in derived if d.duplicate_of),
        "derived_statements_attached_to_motif_members": len({d["derived_id"] for d in attached}),
        "derived_attachments_by_type_and_status": dict(sorted(Counter(f"{d['kind']}: {d['status']}"
                                                                      for d in attached).items())),
        "hds_findings_against_normative_bucket": dict(sorted(sum((Counter(r.finding_checks) for r in results),
                                                                 Counter()).items())),
        "motif_diagnosis_hds_snomed_by_relation": dict(sorted(hds.items())),
        "motif_diagnoses_with_record_snomed": sum(1 for x in members if x.role == "diagnosis" and any(
            c["source"] == "record" and c["system"].endswith("sct") for c in x.codings)),
        "motif_diagnoses_with_any_snomed": sum(1 for x in members if x.role == "diagnosis" and any(
            c["system"].endswith("sct") for c in x.codings)),
        "motif_diagnoses": sum(1 for x in members if x.role == "diagnosis"),
    }


def summary(results: Sequence[PatientRun]) -> dict:
    motifs = [m for r in results for m in r.motifs]
    cands = [c for r in results for c in r.candidates]
    unmatched = [c for c in cands if c.status == "unmatched"]
    per_patient = Counter(m.patient_id for m in motifs)
    dist = Counter(per_patient.get(r.patient_id, 0) for r in results)
    dx = [d for r in results for d in r.diagnoses]
    rels = [x for r in results for x in r.relations]
    grounded = [a for mo in motifs for a in mo.members if a.role == "attribute"]
    meds = [a for a in grounded if a.kind == "medication"]
    occ: Counter[str] = Counter()
    concepts: dict[str, set[str]] = {}
    for a in grounded:
        occ[a.kind] += len(a.source_fact_ids)
        concepts.setdefault(a.kind, set()).add(a.concept or "")
    kinds_per_motif = [{a.kind for a in mo.members if a.role == "attribute"} for mo in motifs]
    buckets = sum((Counter(r.bucket_counts) for r in results), Counter())
    matched = [x for x in rels if x.matched]
    links = [x for m in motifs for x in m.disease_links]
    return {
        "patients": len(results),
        "patient_graph_facts_by_kind": dict(sorted(sum((Counter(r.graph["facts_by_kind"]) for r in results),
                                                       Counter()).items())),
        **_coding_and_derived(results, motifs),
        "candidates": len(cands),
        "candidates_by_status": dict(sorted(Counter(c.status for c in cands).items())),
        "candidates_by_key_kind": dict(sorted(Counter(c.disease_key.split(":", 1)[0] for c in cands).items())),
        "motifs": len(motifs),
        "unmatched_anchors": len(unmatched),
        "unmatched_anchors_by_coverage_reason": dict(sorted(Counter(c.coverage_reason for c in unmatched).items())),
        "patients_with_motifs": sum(1 for r in results if per_patient.get(r.patient_id)),
        "patients_by_motif_count": {"zero": dist.get(0, 0), "one": dist.get(1, 0),
                                    "multiple": sum(v for k, v in dist.items() if k > 1)},
        "motifs_per_patient_distribution": {str(k): v for k, v in sorted(dist.items())},
        "distinct_disease_concepts_in_motifs": len({m.disease_key for m in motifs}),
        "motifs_by_disease_mapping": dict(sorted(Counter(m.disease_mapping for m in motifs).items())),
        "motifs_by_relation_type": dict(sorted(Counter(t for m in motifs for t in m.relation_types).items())),
        "diagnosis_facts": len(dx),
        "diagnosis_facts_by_outcome": dict(sorted(Counter(d.outcome for d in dx).items())),
        "diagnosis_facts_by_class": dict(sorted(Counter(d.condition_class for d in dx).items())),
        "diagnosis_facts_in_motifs": len({f for m in motifs for f in m.diagnosis_fact_ids}),
        "disease_mapping_relations": dict(sorted(Counter(d.disease.relation for d in dx
                                                         if d.condition_class == "disease").items())),
        "disease_facts_resolved_independently_of_hds": sum(1 for d in dx if "independent_of_hds" in d.disease.evidence),
        # patient-grounded attributes
        "grounded_attributes": len(grounded),
        "grounded_attributes_by_kind": dict(sorted(Counter(a.kind for a in grounded).items())),
        "grounded_unique_concepts_by_kind": {k: len(v) for k, v in sorted(concepts.items())},
        "grounded_occurrences_by_kind": dict(sorted(occ.items())),
        "medication_ingredient_set_members": len(meds),
        "medication_ingredient_sets_distinct": len({a.concept for a in meds}),
        "medication_product_representations": sum(len(a.products) for a in meds),
        "medication_events": sum(len(a.source_fact_ids) for a in meds),
        "grounded_attributes_per_motif": _dist([sum(1 for a in mo.members if a.role == "attribute") for mo in motifs]),
        "motifs_with_measurement_support": sum(1 for k in kinds_per_motif if "measurement_phenotype" in k),
        "motifs_with_phenotype_support": sum(1 for k in kinds_per_motif if k & {"condition_phenotype", "symptom"}),
        "motifs_with_medication_support": sum(1 for k in kinds_per_motif if "medication" in k),
        "motifs_with_procedure_support": sum(1 for k in kinds_per_motif if "procedure" in k),
        "motifs_with_two_or_more_attribute_kinds": sum(1 for k in kinds_per_motif if len(k) >= 2),
        "motif_size_members": _dist([len(mo.members) for mo in motifs]),
        "unrecorded_kg_nodes_in_motifs": sum(1 for mo in motifs for m in mo.members if _unrecorded(m)),
        # relations
        "relation_records": len(rels),
        "matched_relation_records": len(matched),
        "matched_relations_by_type": dict(sorted(Counter(x.relation_type for x in matched).items())),
        "unmatched_relation_records": len(rels) - len(matched),
        "unmatched_relations_by_reason": dict(Counter(f"{x.relation_type}: {x.reason.split(' (')[0]}"
                                                      for x in rels if not x.matched).most_common()),
        "disease_links": len(links),
        "disease_links_by_relation_type": dict(sorted(Counter(x["relation_type"] for x in links).items())),
        # measurements
        "observations_by_bucket_status": dict(sorted(sum((Counter(r.bucket_status) for r in results),
                                                         Counter()).items())),
        "observations_by_bucket": {k: v for k, v in sorted(buckets.items()) if k.endswith("_interval")},
        "unresolved_references": dict(sorted(Counter(f"{ref.split('/')[0]}.{fld}" for r in results
                                                     for ref, fld, _ in r.unresolved).items())),
    }

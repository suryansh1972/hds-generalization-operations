"""Coverage report of one run: counts only, every one with its own unit (the key says which).

Units are never mixed: ``patients``; ``candidates`` (patient x recorded disease concept); ``motifs`` (qualified
candidates, each constructed); ``diagnosis_facts`` (Condition resources); ``grounded_attributes`` (patient-grounded
attribute members, counted once per motif); ``grounded_unique_concepts`` (distinct across all motifs); medication:
``..._members`` (ingredient set x motif), ``..._ingredient_sets_distinct`` (across all motifs),
``..._product_representations`` (distinct record products under those members) and ``..._events``; context:
``context_concepts`` (node x motif, counted once however many categories it is in), ``context_category_memberships``
(node x motif x category, so its sum exceeds the node count by the overlaps), ``context_reference_rows`` (listed,
not in the graph); ``relation_records``; ``observations`` (numeric Observations bucketed or not).
"""
from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING

from semgen.encounter_context import ATTRIBUTION, row_events

if TYPE_CHECKING:
    from semgen.pipeline import PatientRun

PHENOTYPE_KINDS = ("condition_phenotype", "symptom")


def _dist(xs: list[int]) -> dict:
    return ({"n": len(xs), "mean": round(statistics.mean(xs), 2), "median": statistics.median(xs), "max": max(xs)}
            if xs else {"n": 0})


def _endpoint(member, ends: dict) -> str:
    """Where the far end of a knowledge row is: a member of the motif the record grounds, a concept recorded for the
    patient elsewhere, or a concept not in the record."""
    m = ends[member]
    if m.role != "context_concept":
        return "grounded_member"
    return "recorded_elsewhere" if m.context.get("recorded_for_patient") else "not_recorded"


def _enrichment(motifs: list) -> dict:
    """Every knowledge row of every motif once (rows live on edges): by seed type, category, class, and where the far
    end lies; plus the sizes of the new context."""
    by_seed: Counter[str] = Counter()
    by_cat: Counter[str] = Counter()
    by_class: Counter[str] = Counter()
    cat_seed: Counter[str] = Counter()
    split: dict[str, Counter[str]] = {c: Counter() for c in ("drug_diseases", "phenotype_diseases", "disease_phenotypes",
                                                             "drug_interactions", "drug_phenotypes", "disease_drugs")}
    for mo in motifs:
        ends = {m.member_id: m for m in mo.members}
        for e in mo.edges:
            for row in e.kg_edges:
                by_seed[row["seed_type"]] += 1
                by_cat[row["category"]] += 1
                by_class[row["class"]] += 1
                cat_seed[f"{row['seed_type']}:{row['category']}"] += 1
                if row["category"] in split:
                    far = e.target if e.source == row.get("seed") else e.source     # the end that is not the seed
                    split[row["category"]][f"{row['class']}: {_endpoint(far, ends)}"] += 1
    nodes = [m for mo in motifs for m in mo.members if m.role == "context_concept"]
    inter: Counter[str] = Counter()
    inter_basis: Counter[str] = Counter()
    for mo in motifs:
        for e in mo.edges:
            for row in e.kg_edges:
                if row["class"] == "interaction":
                    state = (row.get("exposure") or {}).get("overlap") or "not_assessed"
                    inter[state] += 1
                    inter_basis[f"{row.get('basis')}: {state}"] += 1
    pd_reasons = Counter(x["reason"] for mo in motifs for x in mo.reference_context.get("phenotype_diseases", ()))
    return {
        "active_interaction_rows": sum(inter.values()),
        "active_interaction_rows_by_exposure": dict(sorted(inter.items())),
        "active_interaction_rows_by_basis_and_exposure": dict(sorted(inter_basis.items())),
        "interaction_reference_rows_by_reason": dict(sorted(Counter(
            x["reason"] for mo in motifs for x in mo.reference_context.get("drug_interactions", ())).items())),
        "active_phenotype_disease_rows": by_cat.get("phenotype_diseases", 0),
        "phenotype_disease_reference_rows_by_reason": dict(sorted(pd_reasons.items(), key=lambda kv: -kv[1])),
        "knowledge_rows_by_seed_type": dict(sorted(by_seed.items())),
        "knowledge_rows_by_category": dict(sorted(by_cat.items())),
        "knowledge_rows_by_class": dict(sorted(by_class.items())),
        "knowledge_rows_by_seed_type_and_category": dict(sorted(cat_seed.items())),
        "alternative_indications_of_recorded_medications": dict(sorted(split["drug_diseases"].items())),
        "disease_associations_of_recorded_phenotypes": dict(sorted(split["phenotype_diseases"].items())),
        "disease_phenotype_rows_of_recorded_diseases": dict(sorted(split["disease_phenotypes"].items())),
        "drug_drug_interaction_rows": dict(sorted(split["drug_interactions"].items())),
        "drug_phenotype_rows_of_recorded_medications": dict(sorted(split["drug_phenotypes"].items())),
        "enrichment_rows_by_basis": dict(sorted(sum((Counter(mo.enrichment.get("basis", {})) for mo in motifs),
                                                    Counter()).items())),
        "enrichment_rows_involving_other_recorded_concepts": sum(
            v for mo in motifs for k, v in mo.enrichment.get("basis", {}).items()
            if k in ("member", "recorded_elsewhere", "recorded_interaction")),
        "context_concepts_shared_by_two_or_more_members": sum(1 for m in nodes
                                                              if int(m.context.get("connected_members") or 0) >= 2),
        "reference_rows_by_reason": dict(sorted(Counter(x["reason"] for mo in motifs
                                                        for v in mo.reference_context.values() for x in v).items(),
                                                key=lambda kv: -kv[1])),
        "context_concepts_by_seed_type": dict(sorted(Counter(
            s for m in nodes for s in {r["seed_type"] for r in m.context["kg_edges"]}).items())),
        "context_concepts_recorded_for_the_patient": sum(1 for m in nodes if m.context.get("recorded_for_patient")),
        "shared_genes_per_motif": _dist([mo.enrichment.get("shared_genes", 0) for mo in motifs]),
        "shared_genes_total": sum(mo.enrichment.get("shared_genes", 0) for mo in motifs),
        "existing_members_connected_by_a_knowledge_row": sum(mo.enrichment.get("connected_members", 0) for mo in motifs),
        "seeds_by_type": dict(sorted(sum((Counter(mo.enrichment.get("seeds", {})) for mo in motifs), Counter()).items())),
    }


def _groups(results: Sequence[PatientRun]) -> dict:
    cands = [c for r in results for c in r.candidates]
    motifs = [m for r in results for m in r.motifs]
    qualified = [c for c in cands if c.status == "qualified"]
    in_motifs = {(c.patient_id, c.disease_key): len(c.anchor_of) + len(c.related_in) for c in cands}
    sizes = [len(m.diseases) for m in motifs]
    independent = 0
    for r in results:
        owner: Counter[str] = Counter(d["key"] for m in r.motifs for d in m.diseases)
        independent += sum(1 for m in r.motifs if all(owner[d["key"]] == 1 for d in m.diseases))
    deps = [d for m in motifs for d in m.dependencies]
    mdx = {f for m in motifs for d in m.diseases for f in d["diagnosis_fact_ids"]}
    qdx = {f for c in qualified for f in c.diagnosis_fact_ids}
    return {
        "initial_candidates": len(cands),
        "qualified_candidates": len(qualified),
        "final_motifs": len(motifs),
        "single_disease_motifs": sum(1 for n in sizes if n == 1),
        "multi_disease_motifs": sum(1 for n in sizes if n > 1),
        "diseases_per_motif": _dist(sizes),
        "patients_with_multi_disease_motifs": len({m.patient_id for m in motifs if len(m.diseases) > 1}),
        "qualified_diseases_with_a_motif_of_their_own": sum(1 for c in qualified if c.anchor_of),
        "qualified_diseases_represented_only_within_other_motifs": sum(1 for c in qualified
                                                                      if not c.anchor_of and c.related_in),
        "qualified_diseases_in_two_or_more_motifs": sum(1 for c in qualified
                                                        if in_motifs[(c.patient_id, c.disease_key)] > 1),
        "independent_motifs_sharing_no_disease_with_another": independent,
        "grouping_links_by_category": dict(sorted(Counter(d["category"] for d in deps).items())),
        "possible_links_not_grouped": sum(len(m.possible_links) for m in motifs),
        "possible_links_by_relation_type": dict(sorted(Counter(x["relation_type"] for m in motifs
                                                               for x in m.possible_links).items())),
        "grouping_links_by_temporal_relation": dict(sorted(Counter(
            (d.get("temporal") or {}).get("relation", "unknown") for d in deps).items())),
        "grouping_links_across_admissions_by_category": dict(sorted(Counter(
            d["category"] for d in deps if (d.get("temporal") or {}).get("relation") == "different_stays").items())),
        "grouping_dependencies": len(deps),
        "grouping_dependencies_by_relation_type": dict(sorted(Counter(d["relation_type"] for d in deps).items())),
        "grouping_dependency_relation_records": len({i for d in deps for i in d["relation_ids"]}),
        "diagnosis_facts_in_motifs": len(mdx),
        "diagnosis_facts_of_qualified_diseases": len(qdx),
        "diagnosis_facts_of_qualified_diseases_missing_from_motifs": len(qdx - mdx),
    }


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
        "exploratory_mapping_reference_rows": sum(len(mo.reference_context.get("exploratory_mappings", ()))
                                                  for mo in motifs),
    }


def _recorded_context(results: Sequence[PatientRun]) -> dict:
    """Recorded encounter context, counted apart from knowledge-supported attributes (unique occurrences per patient,
    unique concepts, and repeated motif memberships kept separate). Context is encounter membership, not recall of
    clinical relationships."""
    events: Counter[str] = Counter()
    duplicates = 0
    in_motif_scope: Counter[str] = Counter()
    in_any_scope: Counter[str] = Counter()
    memberships: Counter[str] = Counter()
    attribution: dict[str, Counter[str]] = {a: Counter() for a in ATTRIBUTION}
    concepts_per_motif: list[int] = []
    cross_stay_motifs = 0
    patterns: Counter[str] = Counter()
    pattern_dx = unresolved_dx = without_encounter = 0
    for r in results:
        ev = row_events(r.context)
        ids = [fid for v in ev.values() for fid, _ in v]
        duplicates += len(ids) - len(set(ids))
        kind_of = {fid: k for v in ev.values() for fid, k in v}
        events.update(kind_of.values())
        without_encounter += sum(r.context.get("without_encounter", {}).get("events_by_kind", {}).values())
        motif_scope: set[str] = set()
        any_scope: set[str] = set()
        for m in r.motifs:
            rc = m.recorded_context
            encs = {e for s in rc.get("scopes", ()) for e in s["encounter_ids"]}
            mine = {fid for e in encs for fid, _ in ev.get(e, ())}
            motif_scope |= mine
            memberships.update(kind_of[f] for f in mine)
            for a, c in rc.get("events_by_attribution", {}).items():
                attribution[a].update(c)
            concepts_per_motif.append(sum(rc.get("concepts_by_kind", {}).values()))
            cross_stay_motifs += len(rc.get("stay_ids", ())) > 1
        any_scope |= motif_scope
        for p in r.patterns:
            patterns[p["category"]] += 1
            if p["category"] == "context_only_disease_pattern":
                pattern_dx += len(p["diagnosis_occurrences"])
                any_scope |= {fid for s in p["recorded_context"]["scopes"] for e in s["encounter_ids"]
                              for fid, _ in ev.get(e, ())}
            else:
                unresolved_dx += len(p["occurrences"])
        in_motif_scope.update(kind_of[f] for f in motif_scope)
        in_any_scope.update(kind_of[f] for f in any_scope)
    return {
        "recorded_events_by_kind": dict(sorted(events.items())),
        "recorded_events_without_encounter": without_encounter,
        "recorded_event_duplicates": duplicates,
        "recorded_events_in_supported_motif_context_by_kind": dict(sorted(in_motif_scope.items())),
        "recorded_events_in_any_context_by_kind": dict(sorted(in_any_scope.items())),
        "recorded_context_motif_memberships_by_kind": dict(sorted(memberships.items())),
        "recorded_context_events_by_attribution": {a: dict(sorted(c.items())) for a, c in attribution.items()},
        "recorded_context_concepts_per_motif": _dist(concepts_per_motif),
        "motifs_with_context_in_several_stays": cross_stay_motifs,
        "context_patterns_by_category": dict(sorted(patterns.items())),
        "diagnosis_facts_in_context_only_patterns": pattern_dx,
        "diagnosis_facts_in_unresolved_records": unresolved_dx,
    }


def summary(results: Sequence[PatientRun]) -> dict:
    motifs = [m for r in results for m in r.motifs]
    cands = [c for r in results for c in r.candidates]
    per_patient = Counter(m.patient_id for m in motifs)
    dist = Counter(per_patient.get(r.patient_id, 0) for r in results)
    dx = [d for r in results for d in r.diagnoses]
    rels = [x for r in results for x in r.relations]
    grounded = [a for mo in motifs for a in mo.members if a.role == "attribute"]
    context = [a for mo in motifs for a in mo.members if a.role == "context_concept"]
    meds = [a for a in grounded if a.kind == "medication"]
    occ: Counter[str] = Counter()
    concepts: dict[str, set[str]] = {}
    for a in grounded:
        occ[a.kind] += len(a.source_fact_ids)
        concepts.setdefault(a.kind, set()).add(a.concept or "")
    qualifying = {x.relation_id: x for x in rels if x.qualifies}
    support: Counter[str] = Counter()
    base_support = 0
    for mo in motifs:
        used = [qualifying[i] for a in mo.members if a.role == "attribute" for i in a.supporting if i in qualifying]
        broader = [x for x in used if x.evidence_class == "broader_external"]
        support["exact_only" if not broader else "broader_parent_only" if len(broader) == len(used)
                else "exact_and_broader_parent"] += 1
        base_support += any("base_of_modification" in x.match for x in used)
    shared = Counter((mo.patient_id, a.kind, a.concept) for mo in motifs for a in mo.members if a.role == "attribute")
    kinds_per_motif = [{a.kind for a in mo.members if a.role == "attribute"} for mo in motifs]
    cat_motifs: Counter[str] = Counter()
    cat_concepts: Counter[str] = Counter()
    not_used: Counter[str] = Counter()
    reference: Counter[str] = Counter()
    enrich_status: Counter[str] = Counter()
    for mo in motifs:
        enrich_status[mo.enrichment.get("status", "none")] += 1
        for c, n in mo.enrichment.get("categories", {}).items():
            cat_concepts[c] += n
            cat_motifs[c] += 1 if n else 0
        for c, n in mo.enrichment.get("rows_not_used", {}).items():
            not_used[c] += n
        for c, n in mo.enrichment.get("reference", {}).items():
            reference[c] += n
    core_sizes = [sum(1 for a in mo.members if a.role != "context_concept") for mo in motifs]
    full_sizes = [len(mo.members) for mo in motifs]
    reduced_sizes = [len(mo.reduced_member_ids) for mo in motifs]
    grounded_attr_sizes = [sum(1 for a in mo.members if a.role == "attribute") for mo in motifs]
    reduced_grounded = [sum(1 for a in mo.members if a.role == "attribute" and a.member_id in set(mo.reduced_member_ids))
                        for mo in motifs]
    state = {True: "true", False: "false", None: "null"}
    losing = 0
    for mo in motifs:
        keep = set(mo.reduced_member_ids)
        full = {f for a in mo.members for f in a.source_fact_ids}
        kept = {f for a in mo.members if a.member_id in keep or a.merged_into in keep for f in a.source_fact_ids}
        losing += bool(full - kept)
    reduced_kinds = [{a.kind for a in mo.members if a.role == "attribute" and a.member_id in set(mo.reduced_member_ids)}
                     for mo in motifs]
    buckets = sum((Counter(r.bucket_counts) for r in results), Counter())
    return {
        "patients": len(results),
        "patient_graph_facts_by_kind": dict(sorted(sum((Counter(r.graph["facts_by_kind"]) for r in results),
                                                       Counter()).items())),
        **_coding_and_derived(results, motifs),
        **_groups(results),
        **_enrichment(motifs),
        **_recorded_context(results),
        "candidates": len(cands),
        "candidates_by_status": dict(sorted(Counter(c.status for c in cands).items())),
        "candidates_by_key_kind": dict(sorted(Counter(c.disease_key.split(":", 1)[0] for c in cands).items())),
        "candidates_keyed_by_recorded_code": sum(1 for c in cands if c.disease_key.startswith("CODE:")),
        "motifs": len(motifs),
        "motifs_keyed_by_recorded_code": sum(1 for m in motifs if m.disease_key.startswith("CODE:")),
        "patients_with_motifs": sum(1 for r in results if per_patient.get(r.patient_id)),
        "patients_by_motif_count": {"zero": dist.get(0, 0), "one": dist.get(1, 0),
                                    "multiple": sum(v for k, v in dist.items() if k > 1)},
        "motifs_per_patient_distribution": {str(k): v for k, v in sorted(dist.items())},
        "distinct_disease_concepts_in_motifs": len({m.disease_key for m in motifs}),
        "disease_concepts_by_key_kind": dict(Counter(k.split(":", 1)[0] for k in {m.disease_key for m in motifs})),
        "motifs_by_disease_mapping": dict(sorted(Counter(m.disease_mapping for m in motifs).items())),
        "motifs_by_relation_type": dict(sorted(Counter(t for m in motifs for t in m.relation_types).items())),
        "diagnosis_facts": len(dx),
        "diagnosis_facts_by_outcome": dict(sorted(Counter(d.outcome for d in dx).items())),
        "diagnosis_facts_by_class": dict(sorted(Counter(d.condition_class for d in dx).items())),
        "disease_mapping_relations": dict(sorted(Counter(d.disease.relation for d in dx
                                                         if d.condition_class == "disease").items())),
        "disease_facts_resolved_independently_of_hds": sum(1 for d in dx if "independent_of_hds" in d.disease.evidence),
        # patient-grounded richness
        "grounded_attributes": len(grounded),
        "grounded_attributes_by_kind": dict(sorted(Counter(a.kind for a in grounded).items())),
        "grounded_unique_concepts_by_kind": {k: len(v) for k, v in sorted(concepts.items())},
        "grounded_occurrences_by_kind": dict(sorted(occ.items())),
        "medication_ingredient_set_members": len(meds),
        "medication_ingredient_sets_distinct": len({a.concept for a in meds}),
        "medication_product_representations": sum(len(a.products) for a in meds),
        "medication_events": sum(len(a.source_fact_ids) for a in meds),
        "motifs_by_support_breadth": dict(sorted(support.items())),
        "motifs_using_base_of_modification_evidence": base_support,
        "grounded_attributes_per_motif": _dist(grounded_attr_sizes),
        "motifs_with_measurement_support": sum(1 for k in kinds_per_motif if "measurement_phenotype" in k),
        "motifs_with_phenotype_support": sum(1 for k in kinds_per_motif if k & set(PHENOTYPE_KINDS)),
        "motifs_with_medication_only_core": sum(1 for k in kinds_per_motif if k == {"medication"}),
        "motifs_with_two_or_more_attribute_kinds": sum(1 for k in kinds_per_motif if len(k) >= 2),
        "grounded_attributes_shared_by_several_motifs_of_a_patient": sum(1 for v in shared.values() if v > 1),
        # external enrichment (context, never patient findings)
        "context_concepts": len(context),
        "context_concepts_by_entity_type": dict(sorted(Counter(a.kind for a in context).items())),
        "context_category_memberships": dict(sorted(cat_concepts.items())),
        "context_concepts_in_two_or_more_categories": sum(1 for a in context if len(a.context["categories"]) > 1),
        "context_reference_rows_by_category": dict(sorted((k, v) for k, v in reference.items())),
        "motifs_with_context_category": dict(sorted(cat_motifs.items())),
        "context_rows_not_used_by_category": dict(sorted(not_used.items())),
        "enrichment_status": dict(sorted(enrich_status.items())),
        "context_concepts_same_as_grounded_member": sum(1 for a in context if a.context.get("same_concept_as")),
        "motif_size_core_members": _dist(core_sizes),
        "motif_size_enriched_members": _dist(full_sizes),
        # relations
        "relation_records": len(rels),
        "relation_records_by_status": dict(sorted(Counter(x.status for x in rels).items())),
        "qualifying_relations_by_type": dict(sorted(Counter(x.relation_type for x in rels if x.qualifies).items())),
        "contextual_relations_by_type": dict(sorted(Counter(x.relation_type for x in rels
                                                            if x.status == "contextual").items())),
        "rejected_or_unresolved_by_reason": dict(Counter(f"{x.status}: {x.relation_type}: {x.reason.split(' (')[0]}"
                                                         for x in rels if x.status in ("rejected", "unresolved"))
                                                 .most_common()),
        # attribute removal
        "retention_grounded": dict(sorted(Counter(state[a.attribute_retained] for a in grounded).items())),
        "retention_context": dict(sorted(Counter(state[a.attribute_retained] for a in context).items())),
        "retention_reasons": dict(sorted(Counter(a.retention_reason for a in grounded + context).items())),
        "reduced_motif_members": _dist(reduced_sizes),
        "reduced_grounded_attributes_per_motif": _dist(reduced_grounded),
        "reduced_projections_not_qualifying": sum(1 for m in motifs if m.reduced_qualifies is False),
        "removed_by_reason": dict(sorted(Counter(f"{a.role}: {a.retention_reason}" for a in grounded + context
                                                 if a.attribute_retained is False).items())),
        "semantic_redundancy_removals": dict(sorted(Counter(
            f"{a.role}: {a.retention_reason}" for a in grounded + context
            if a.attribute_retained is False and a.retention_kind == "semantic_redundancy").items())),
        "contextual_relevance_exclusions": dict(sorted(Counter(
            a.retention_reason for a in context if a.attribute_retained is False
            and a.retention_kind == "contextual_relevance").items())),
        "pending_retention_decisions_by_reason": dict(sorted(Counter(
            a.retention_reason for a in grounded + context if a.attribute_retained is None
            and a.role in ("attribute", "context_concept")).items())),
        "contextual_relevance_retained_by_reason": dict(sorted(Counter(
            a.retention_reason for a in context if a.attribute_retained is True).items())),
        "removed_without_a_stand_in": sum(1 for a in grounded + context if a.attribute_retained is False
                                          and a.retention_kind == "semantic_redundancy" and a.merged_into is None),
        "reduced_projections_losing_source_facts": losing,
        "reduced_motifs_with_measurement_label": sum(1 for k in reduced_kinds if "measurement_phenotype" in k),
        "phenotype_information_status": dict(sorted(Counter(a.information["status"] for a in grounded + context
                                                            if a.information).items())),
        # measurements
        "observations_by_bucket_status": dict(sorted(sum((Counter(r.bucket_status) for r in results),
                                                         Counter()).items())),
        "observations_by_bucket": {k: v for k, v in sorted(buckets.items()) if k.endswith("_interval")},
        "unresolved_references": dict(sorted(Counter(f"{ref.split('/')[0]}.{fld}" for r in results
                                                     for ref, fld, _ in r.unresolved).items())),
    }

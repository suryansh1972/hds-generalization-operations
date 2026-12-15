"""Stage 5, patient-constrained relationship retrieval: typed OptimusKG rows **between concepts the patient's record
holds**. The record determines the nodes; knowledge only determines the edges.

``E = {(u, r, v) in E_KG : u in V_motif and v in V_patient}``. ``V_motif`` are the patient-grounded members of this
motif: each recorded disease with a KG node, the drug node of each recorded medication ingredient, each recorded
phenotype (HPO id) and any recorded gene. ``V_patient`` adds what the record holds outside this motif (the patient's
other recorded diseases, drugs and phenotypes, ``IdentificationResult.recorded``). Per seed, the direct typed rows of
the installed release are read (one hop, nothing is expanded):

========  ===========================================================================================================
disease   DIS-PHE phenotypes (applicable rows), DIS-DIS parents, DRG-DIS drugs, DIS-GEN genes
drug      DRG-DIS diseases, DRG-PHE phenotypes, DRG-DRG interactions with the patient's other recorded drugs,
          DRG-GEN targets (pharmacodynamic)
phenotype DIS-PHE diseases (applicable rows), DRG-PHE drugs, PHE-PHE parents, PHE-GEN genes
========  ===========================================================================================================

Where the far end of a row lies decides what happens to it:

- **a member of this motif**: an edge between the two members (``kg:<RELATION>``, ``prov = context``), or one more
  evidence row on the qualifying relation edge that already joins them. Its class, direction, sources, frequency,
  applicability and timing are kept; it never qualifies anything;
- **a concept recorded for the patient outside this motif**: a relationship annotation of the member
  (``relationships_to_recorded_concepts``), never a node: the motif's membership does not change. An interaction
  partner is kept only when the record shows overlapping exposure (``semgen.exposure``);
- **a concept the patient has no record of**: not used; only counted by category (``not_recorded``). No node, no
  edge, no listing: an unrecorded disease, drug, phenotype, gene, exposure or ancestor never enters a motif.

Gene, exposure and genetic rows are read only when such a concept is itself patient-grounded (the HDS build records
none). External knowledge never says why a drug was given, never adds a diagnosis and never qualifies a motif.
"""
from __future__ import annotations

from collections import defaultdict

from semgen.exposure import exposure_overlap
from semgen.identification import IdentificationResult
from semgen.knowledge import KnowledgeUnavailable, OptimusKG
from semgen.relations import Anchor, approved_indication
from semgen.terminology import Terminology

CATEGORIES = ("disease_phenotypes", "disease_parents", "disease_drugs", "disease_genes",
              "drug_diseases", "drug_phenotypes", "drug_interactions", "drug_targets",
              "phenotype_diseases", "phenotype_drugs", "phenotype_parents", "phenotype_genes")
PHENOTYPE_KINDS = ("measurement_phenotype", "condition_phenotype", "symptom")
GENE_KIND = "gene"
DRUG_PHENOTYPE_CLASS = {"INDICATION": "indication", "OFF_LABEL_USE": "off_label_use",
                        "ADVERSE_DRUG_REACTION": "adverse_effect", "ASSOCIATED_WITH": "association",
                        "CONTRAINDICATION": "contraindication"}


def enrich(members: dict[str, dict], member, edge, edges: dict, dm: dict[str, str], anchors: dict[str, Anchor],
           ident: IdentificationResult, terms: Terminology, kg_version: str | None) -> tuple[dict, list[dict]]:
    """The knowledge rows among the motif's members (added to ``edges``), the summary, and the relationships of its
    members to concepts recorded for the patient outside the motif. ``member`` is unused: no node is ever added."""
    del member
    kg: OptimusKG | None = terms.kg
    count = lambda: {c: 0 for c in CATEGORIES}  # noqa: E731
    out: dict = {"kg_version": kg_version, "between_members": count(), "to_recorded_outside_motif": count(),
                 "not_recorded": count(), "not_applicable": count(), "connected_member_pairs": 0}
    outside: list[dict] = []
    if kg is None:
        return {**out, "status": "knowledge_graph_unavailable"}, outside
    try:
        out["available"] = kg.context_available()
    except KnowledgeUnavailable as e:
        return {**out, "status": f"unavailable: {e}"}, outside
    pol = terms.policy.section("enrichment")
    active_applicability = set(pol["active_phenotype_applicability"])
    moi, negated = pol["disease_phenotypes"]["exclude_hpo_branch"], set(pol["disease_phenotypes"]["exclude_applicability"])
    pharmacokinetic = set(pol["pharmacokinetic_relations"])

    # --- V_motif: the motif's patient-grounded concepts, by KG id -------------------------------------------------
    disease_seeds: list[tuple[str, str]] = [(dm[k], str(anchors[k].kg_id)) for k in dm if anchors[k].kg_id]
    drug_seeds: list[tuple[str, str]] = []
    phenotype_seeds: list[tuple[str, str]] = []
    gene_seeds: list[tuple[str, str]] = []
    index: dict[str, dict[str, str]] = {"disease": {kg_id: m for m, kg_id in disease_seeds}, "drug": {},
                                        "phenotype": {}, GENE_KIND: {}}
    for m in members.values():
        if m.get("role") != "attribute":
            continue
        if m["kind"] == "medication":
            for c in m.get("components") or ():
                if c.get("accepted") and c.get("kg_drug"):
                    drug_seeds.append((m["member_id"], c["kg_drug"]))
                    index["drug"].setdefault(c["kg_drug"], m["member_id"])
        elif m["kind"] in PHENOTYPE_KINDS and (m.get("concept") or "").startswith("HP_") and kg.node(m["concept"]):
            phenotype_seeds.append((m["member_id"], m["concept"]))
            index["phenotype"].setdefault(m["concept"], m["member_id"])
        elif m["kind"] == GENE_KIND and m.get("concept"):
            gene_seeds.append((m["member_id"], m["concept"]))
            index[GENE_KIND].setdefault(m["concept"], m["member_id"])
    alias: dict[str, str] = {}     # DrugBank id -> a drug node of the motif (the same drug under another id)
    for drug in index["drug"]:
        known = kg.node(drug)
        for db in known.drugbank_ids if known else ():
            alias[db] = drug
    recorded = ident.recorded
    recorded_alias: dict[str, str] = {}
    for d in recorded.get("drug", {}):
        dn = kg.node(d)
        for db in dn.drugbank_ids if dn else ():
            recorded_alias[db] = d
    cui_member = {c: dm[k] for k in dm for c in anchors[k].cuis}     # verified UMLS concept -> a disease of the motif

    def disease_cuis(kg_id: str) -> set[str]:
        known = kg.node(kg_id)
        return set(known.umls_cuis) if known else set()

    def resolve(kind: str, kg_id: str) -> str | None:
        """The member of the motif that is this concept, else None."""
        if kg_id in index.get(kind, {}):
            return index[kind][kg_id]
        if kind == "disease":               # a disease node that states the same UMLS concept as a disease of the motif
            return next((cui_member[c] for c in sorted(disease_cuis(kg_id)) if c in cui_member), None)
        if kind == "drug":
            known = kg.node(kg_id)
            for db in known.drugbank_ids if known else ():
                if db in alias:
                    return index["drug"][alias[db]]
        return None

    def recorded_labels(kind: str, kg_id: str) -> tuple[str, ...]:
        """How the record names this concept when the patient has it outside the motif; () when not recorded."""
        if kg_id in recorded.get(kind, {}):
            return recorded[kind][kg_id]
        if kind == "disease":               # the same concept recorded under a key without this node
            hit = sorted(c for c in disease_cuis(kg_id) if c in ident.recorded_cuis)
            return tuple(sorted({lab for c in hit for lab in ident.recorded_cuis[c]}))
        if kind == "drug":
            known = kg.node(kg_id)
            for db in known.drugbank_ids if known else ():
                if db in recorded_alias:
                    return recorded["drug"][recorded_alias[db]]
        return ()

    rstays = ident.recorded_stays
    seed_kind = {"disease": "disease", "medication": "drug", "phenotype": "phenotype", GENE_KIND: GENE_KIND}

    def stays_of(kind: str, kg_id: str) -> set[str]:
        out_ = set(rstays.get(kind, {}).get(kg_id, ()))
        if kind == "disease" and not out_:
            out_ = {s for c in disease_cuis(kg_id) for s in ident.recorded_cui_stays.get(c, ())}
        return out_

    def temporal(kind_a: str, id_a: str, kind_b: str, id_b: str) -> dict:
        a, b = stays_of(kind_a, id_a), stays_of(kind_b, id_b)
        if not a or not b:
            return {"relation": "unknown"}
        shared = a & b
        return {"relation": "same_stay" if shared else "different_stays", "shared_stays": len(shared),
                "seed_stays": len(a), "other_stays": len(b)}

    support: dict[frozenset, dict] = {}     # a member pair already joined by a qualifying relation: its first edge
    for existing_edge in edges.values():
        if existing_edge["relation_ids"]:
            support.setdefault(frozenset((existing_edge["source"], existing_edge["target"])), existing_edge)
    pairs: set[frozenset] = set()
    basis_count: dict[str, int] = defaultdict(int)
    seen: set[tuple] = set()

    def place(category: str, kind: str, other: str, seed_m: str, rel: str, row: dict, *, other_is_source: bool) -> None:
        """One retrieved row whose far end is ``other`` (a ``kind`` concept), placed by where that end lies."""
        target = resolve(kind, other)
        names = () if target else recorded_labels(kind, other)
        if target is None and not names:
            out["not_recorded"][category] += 1
            return
        seed_t = row.get("seed_type", "")
        data = {**row, "temporal": temporal(seed_kind.get(seed_t, seed_t), str(row.get("seed_kg", "")), kind, other)}
        if target is None:
            basis_count["recorded_outside_motif"] += 1
            out["to_recorded_outside_motif"][category] += 1
            held = list(ident.held_by.get(kind, {}).get(other, ()))
            outside.append({"member": seed_m, "category": category, "relation": rel,
                            "other": {"entity_type": kind, "kg_id": other, "kg_label": kg.entity(other)[1] or other,
                                      "recorded_as": list(names), "held_by_motifs": held},
                            **data, "basis": "recorded_outside_motif",
                            "membership": membership(kind, str(row.get("class", "")), bool(held))})
            return
        if target == seed_m:
            return
        basis_count["member"] += 1
        connect(category, *((target, seed_m) if other_is_source else (seed_m, target)), rel, {**data, "basis": "member"})

    def connect(category: str, source: str, target: str, rel: str, row: dict) -> None:
        """One knowledge row as an edge between two members (``source`` -> ``target`` as the row states it)."""
        pair = frozenset((source, target))
        if pair in support:      # already a qualifying relation: the row is added to its evidence
            support[pair]["kg_edges"].append({"category": category, **row})
        else:
            edge(source, target, f"kg:{rel}", "context")
            edges[(source, target, f"kg:{rel}")]["kg_edges"].append({"category": category, **row})
        pairs.add(pair)
        out["between_members"][category] += 1

    def phenotype_row(r, base: dict, disease: str, phenotype: str) -> dict:
        return {**base, "label": "DIS-PHE", "relation": r.relation, "direction": "disease->phenotype",
                "class": "phenotype_present", "from": disease, "to": phenotype, "row": r.row,
                "applicability": r.applicability, "applicability_reason": r.applicability_reason,
                "sources": list(r.sources_direct), "references": list(r.references), "frequency": list(r.frequency),
                "evidence_type": list(r.evidence_type)}

    def applicable(r, category: str) -> bool:
        if r.applicability in negated or r.phenotype == moi or moi in kg.phenotype_ancestors(r.phenotype) \
                or r.applicability not in active_applicability:
            out["not_applicable"][category] += 1
            return False
        return True

    # --- disease seeds ---------------------------------------------------------------------------------------------
    for seed_m, dis in disease_seeds:
        base = {"seed": seed_m, "seed_type": "disease", "seed_kg": dis}
        for r in kg.phenotypes_of(dis):
            if ("DIS-PHE", r.row) in seen:
                continue
            seen.add(("DIS-PHE", r.row))
            if applicable(r, "disease_phenotypes"):
                place("disease_phenotypes", "phenotype", r.phenotype, seed_m, r.relation,
                      phenotype_row(r, base, dis, r.phenotype), other_is_source=False)
        for par in kg.disease_parents(dis):
            place("disease_parents", "disease", par, seed_m, "PARENT",
                  {**base, "label": "DIS-DIS", "relation": "PARENT", "direction": "parent->disease", "class": "hierarchy",
                   "from": par, "to": dis}, other_is_source=True)
        for row in kg.drug_rows_for_disease(dis):
            if ("DRG-DIS", row.row) in seen:
                continue
            seen.add(("DRG-DIS", row.row))
            place("disease_drugs", "drug", row.drug, seed_m, row.relation,
                  _drug_disease_row(row, _drug_disease_class(row, terms, kg), base), other_is_source=True)

    # --- drug seeds ------------------------------------------------------------------------------------------------
    for seed_m, drug in drug_seeds:
        base = {"seed": seed_m, "seed_type": "medication", "seed_kg": drug}
        for row in kg.drug_disease_rows_of(drug):
            if ("DRG-DIS", row.row) in seen:
                continue
            seen.add(("DRG-DIS", row.row))
            place("drug_diseases", "disease", row.disease, seed_m, row.relation,
                  _drug_disease_row(row, _drug_disease_class(row, terms, kg), base), other_is_source=False)
        for pr in kg.drug_phenotype_rows(drug):
            if ("DRG-PHE", pr.row) in seen:
                continue
            seen.add(("DRG-PHE", pr.row))
            place("drug_phenotypes", "phenotype", pr.phenotype, seed_m, pr.relation, _drug_phenotype_row(pr, base),
                  other_is_source=False)
    seed_drugs = frozenset(d for _, d in drug_seeds)
    patient_drugs = seed_drugs | frozenset(recorded.get("drug", {}))
    for ia in kg.drug_interactions(patient_drugs):
        if ia.source_id not in seed_drugs and ia.target_id not in seed_drugs:
            continue
        ia_key = ("DRG-DRG", frozenset((ia.source_id, ia.target_id)), ia.detail)
        if ia_key in seen:
            continue
        seen.add(ia_key)
        ea, eb = ident.exposures.get(ia.source_id, ()), ident.exposures.get(ia.target_id, ())
        state, why = exposure_overlap(ea, eb)
        s_m, t_m = resolve("drug", ia.source_id), resolve("drug", ia.target_id)
        seed_end, other_end = (ia.source_id, ia.target_id) if s_m else (ia.target_id, ia.source_id)
        seed_member: str = s_m or t_m or ""
        ia_row: dict = {"seed": seed_member, "seed_type": "medication", "seed_kg": seed_end, "label": "DRG-DRG",
               "relation": ia.relation, "class": "interaction", "direction": "drug-drug", "from": ia.source_id,
               "to": ia.target_id, "sources": list(ia.sources), "assertions": list(ia.assertions),
               "detail": list(ia.detail),
               "exposure": {"overlap": state, "basis": why, "administrations": [len(ea), len(eb)],
                            "records": [ident.medication_records.get(ia.source_id, {}),
                                        ident.medication_records.get(ia.target_id, {})]}}
        out.setdefault("interactions_by_exposure", {}).setdefault(state, 0)
        out["interactions_by_exposure"][state] += 1
        if s_m and t_m:            # both drugs are members (or two ingredients of one): kept with what the record says
            basis_count["member_interaction"] += 1
            connect("drug_interactions", s_m, t_m, ia.relation,
                    {**ia_row, "temporal": temporal("drug", ia.source_id, "drug", ia.target_id),
                     "basis": "member_interaction"})
        elif state == "overlap":   # a recorded partner outside the motif: only with recorded overlapping exposure
            place("drug_interactions", "drug", other_end, seed_member, ia.relation, ia_row,
                  other_is_source=other_end == ia.source_id)
        else:
            out.setdefault("interactions_without_established_overlap", 0)
            out["interactions_without_established_overlap"] += 1
    for _seed_m, drug in drug_seeds:     # partners the patient has no record of: counted only
        out["not_recorded"]["drug_interactions"] += len(kg.drug_interaction_partners(drug) - patient_drugs)

    # --- phenotype seeds -------------------------------------------------------------------------------------------
    for seed_m, ph in phenotype_seeds:
        base = {"seed": seed_m, "seed_type": "phenotype", "seed_kg": ph}
        for r in kg.phenotype_disease_rows(ph):
            if ("DIS-PHE", r.row) in seen:
                continue
            seen.add(("DIS-PHE", r.row))
            if applicable(r, "phenotype_diseases"):
                place("phenotype_diseases", "disease", r.disease, seed_m, r.relation,
                      phenotype_row(r, base, r.disease, ph), other_is_source=True)
        for pr in kg.phenotype_drug_rows(ph):
            if ("DRG-PHE", pr.row) in seen:
                continue
            seen.add(("DRG-PHE", pr.row))
            place("phenotype_drugs", "drug", pr.drug, seed_m, pr.relation, _drug_phenotype_row(pr, base),
                  other_is_source=True)
        for par in kg.phenotype_parents(ph):
            place("phenotype_parents", "phenotype", par, seed_m, "PARENT",
                  {**base, "label": "PHE-PHE", "relation": "PARENT", "direction": "parent->phenotype",
                   "class": "hierarchy", "from": par, "to": ph}, other_is_source=True)

    # --- genes: only a gene that is itself patient-grounded is an endpoint ------------------------------------------
    if index[GENE_KIND] or recorded.get(GENE_KIND):
        for seed_m, dis in disease_seeds:
            for g in kg.disease_genes(dis):
                place("disease_genes", GENE_KIND, g.target_id, seed_m, g.relation, {
                    "seed": seed_m, "seed_type": "disease", "seed_kg": dis, "label": g.label, "relation": g.relation,
                    "class": "gene_association", "direction": "disease-gene", "from": dis, "to": g.target_id,
                    "sources": list(g.sources), "scores": dict(g.scores)}, other_is_source=False)
        for seed_m, drug in drug_seeds:
            for t in kg.drug_targets(drug):
                if t.relation in pharmacokinetic:
                    out["not_applicable"]["drug_targets"] += 1
                    continue
                place("drug_targets", GENE_KIND, t.target_id, seed_m, t.relation, {
                    "seed": seed_m, "seed_type": "medication", "seed_kg": drug, "label": t.label,
                    "relation": t.relation, "class": "drug_target", "direction": "drug->gene", "from": drug,
                    "to": t.target_id, "sources": list(t.sources), "assertions": list(t.assertions),
                    "references": list(t.references), "mechanisms_of_action": list(t.detail)}, other_is_source=False)
        for seed_m, ph in phenotype_seeds:
            for gene in sorted(kg.phenotype_genes(ph)):
                place("phenotype_genes", GENE_KIND, gene, seed_m, "ASSOCIATED_WITH", {
                    "seed": seed_m, "seed_type": "phenotype", "seed_kg": ph, "label": "PHE-GEN",
                    "relation": "ASSOCIATED_WITH", "class": "gene_association", "direction": "phenotype-gene",
                    "from": ph, "to": gene}, other_is_source=False)
    out["basis"] = dict(sorted(basis_count.items()))
    out["connected_member_pairs"] = len(pairs)
    out["seeds"] = {"disease": len(disease_seeds), "medication": len(drug_seeds), "phenotype": len(phenotype_seeds),
                    GENE_KIND: len(gene_seeds)}
    out["status"] = "retrieved" if disease_seeds or drug_seeds or phenotype_seeds or gene_seeds else "no_kg_concept"
    return out, outside


def membership(kind: str, klass: str, held_elsewhere: bool) -> dict[str, str]:
    """Why a relationship to a concept recorded outside the motif does not make that concept a member. A recorded
    concept is a member only through a qualifying relation to a disease of the motif (``semgen.relations``); every such
    concept already is one (``construction._check_qualifying_endpoints``), so no row placed here is eligible."""
    if kind == "disease":
        return ({"category": "other_pattern", "reason": "a recorded disease with a supported pattern of its own; "
                 "diseases are never merged through a shared medication or phenotype"} if held_elsewhere else
                {"category": "inapplicable_or_unresolved", "reason": "a recorded disease without a supported pattern "
                 "(no qualifying relation of its own, or its knowledge-graph identity is not accepted)"})
    if klass == "contraindication":
        return {"category": "inapplicable_or_unresolved", "reason": "a contraindication: safety knowledge about the "
                "member, never support for a disease of the motif"}
    if held_elsewhere:
        return {"category": "other_pattern", "reason": "a member of another motif of the patient, with no qualifying "
                "relation to a disease of this one"}
    return {"category": "contextual", "reason": f"{klass or 'a relationship'} of the member, not a qualifying relation "
            "to a disease of the motif: kept as a relationship, not a member"}


def _drug_disease_class(row, terms: Terminology, kg: OptimusKG) -> str:
    if row.relation == "INDICATION":
        return "approved_indication" if approved_indication(row, terms.policy, kg, frozenset())[0] \
            else "investigational_indication"
    return {"OFF_LABEL_USE": "off_label_use", "CONTRAINDICATION": "contraindication"}.get(row.relation,
                                                                                      row.relation.lower())


def _drug_disease_row(row, klass: str, base: dict) -> dict:
    return {**base, "label": "DRG-DIS", "relation": row.relation, "class": klass, "direction": "drug->disease",
            "from": row.drug, "to": row.disease, "row": row.row, "sources": list(row.sources_direct),
            "references": list(row.reference_ids[:10]),
            "assertions": [f"{a.source}:{a.relation}" for a in row.relation_assertions],
            "highest_clinical_trial_phase": row.highest_clinical_trial_phase, "conflict": row.relation_conflict}


def _drug_phenotype_row(pr, base: dict) -> dict:
    return {**base, "label": "DRG-PHE", "relation": pr.relation,
            "class": DRUG_PHENOTYPE_CLASS.get(pr.relation, pr.relation.lower()), "direction": "drug->phenotype",
            "from": pr.drug, "to": pr.phenotype, "row": pr.row, "sources": list(pr.sources),
            "references": list(pr.references[:10]), "highest_clinical_trial_phase": pr.phase, "conflict": pr.conflict}

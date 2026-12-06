"""Stage 5 enrichment: typed OptimusKG knowledge around every mapped patient-grounded member of one motif.

Seeds: each recorded disease of the motif, the drug node of each recorded medication ingredient, each recorded
phenotype (KG phenotype id). Per seed, the direct typed rows of the installed release are retrieved (nothing is
expanded from a retrieved node):

========  ===========================================================================================================
disease   DIS-PHE phenotypes (applicable rows), DIS-DIS parents (hierarchy, never a clinical dependency), DRG-DIS
          drugs (approved indication, off-label use, investigational indication, contraindication), EXP-DIS exposures,
          DIS-GEN genes (shared only)
drug      DRG-DIS diseases (same classes), DRG-PHE phenotypes (indication, off-label use, adverse reaction,
          association, contraindication), DRG-DRG interactions with the patient's other recorded drugs, DRG-GEN
          targets (pharmacodynamic and shared only)
phenotype DIS-PHE diseases (applicable rows), DRG-PHE drugs, PHE-PHE parents (direct), PHE-GEN genes (shared only)
========  ===========================================================================================================

The release has no disease-disease clinical (causal / complication / association) relation: ``DIS-DIS`` is only
``PARENT``. A row whose other end is a concept already in the motif is an **edge between existing members**; the
concept is never duplicated. An end that is recorded for the patient but is not in this motif is a context node marked
``recorded_for_patient``. Any other end is a context node. Rows that touch nothing recorded and are weak or negative
(investigational indications, contraindications) are listed as reference context, as are DIS-PHE rows that are not
applicable. Genes: ``G(d) ∩ (G(m) ∪ G(p))``. External knowledge never says why a drug was given, never adds a diagnosis
and never qualifies a motif.
"""
from __future__ import annotations

from collections import defaultdict

from semgen.exposure import exposure_overlap
from semgen.identification import IdentificationResult
from semgen.knowledge import KnowledgeUnavailable, OptimusKG
from semgen.relations import Anchor, approved_indication
from semgen.terminology import Terminology

CATEGORIES = ("disease_phenotypes", "disease_parents", "disease_drugs", "disease_exposures", "disease_genes",
              "drug_diseases", "drug_phenotypes", "drug_interactions", "drug_targets",
              "phenotype_diseases", "phenotype_drugs", "phenotype_parents", "phenotype_genes")
PHENOTYPE_KINDS = ("measurement_phenotype", "condition_phenotype", "symptom")
DRUG_PHENOTYPE_CLASS = {"INDICATION": "indication", "OFF_LABEL_USE": "off_label_use",
                        "ADVERSE_DRUG_REACTION": "adverse_effect", "ASSOCIATED_WITH": "association",
                        "CONTRAINDICATION": "contraindication"}


def enrich(members: dict[str, dict], member, edge, edges: dict, dm: dict[str, str], anchors: dict[str, Anchor],
           ident: IdentificationResult, terms: Terminology, kg_version: str | None) -> tuple[dict, dict]:
    kg: OptimusKG | None = terms.kg
    out: dict = {"kg_version": kg_version, "categories": {c: 0 for c in CATEGORIES},
                 "relations": {c: 0 for c in CATEGORIES}, "reference": {c: 0 for c in CATEGORIES},
                 "rows_not_used": {}, "connected_members": 0}
    reference: dict[str, list[dict]] = defaultdict(list)
    if kg is None:
        return {**out, "status": "knowledge_graph_unavailable"}, {}
    try:
        out["available"] = kg.context_available()
    except KnowledgeUnavailable as e:
        return {**out, "status": f"unavailable: {e}"}, {}
    pol = terms.policy.section("enrichment")
    weak = {k: v for k, v in pol["unrecorded_endpoint_reference"].items() if not k.startswith("_")}
    active_applicability = set(pol["active_phenotype_applicability"])
    moi, negated = pol["disease_phenotypes"]["exclude_hpo_branch"], set(pol["disease_phenotypes"]["exclude_applicability"])

    # --- seeds and the concepts already in the motif --------------------------------------------------------------
    disease_seeds: list[tuple[str, str, str]] = [(dm[k], str(anchors[k].kg_id), k) for k in dm if anchors[k].kg_id]
    drug_seeds: list[tuple[str, str]] = []
    phenotype_seeds: list[tuple[str, str]] = []
    index: dict[str, dict[str, str]] = {"disease": {kg_id: m for m, kg_id, _ in disease_seeds}, "drug": {}, "phenotype": {}}
    alias: dict[str, str] = {}     # DrugBank id -> a drug node already in the motif (the same drug under another id)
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
    for drug in list(index["drug"]):
        known = kg.node(drug)
        for db in known.drugbank_ids if known else ():
            alias[db] = drug
    recorded = ident.recorded
    recorded_alias: dict[str, str] = {}
    for d in recorded["drug"]:
        dn = kg.node(d)
        for db in dn.drugbank_ids if dn else ():
            recorded_alias[db] = d
    seen: set[tuple] = set()
    ctx_key: dict[str, str] = {}
    support: dict[frozenset, dict] = {}     # a member pair already joined by a qualifying relation: its first edge
    for existing_edge in edges.values():
        if existing_edge["relation_ids"]:
            support.setdefault(frozenset((existing_edge["source"], existing_edge["target"])), existing_edge)

    def etype(kg_id: str) -> str:
        return kg.entity(kg_id)[0]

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

    def node(kg_id: str, kind: str, category: str) -> str:
        etype_, name = kg.entity(kg_id)
        key = f"ctx|{etype_}|{kg_id}"
        if key not in members:
            n = kg.node(kg_id)
            member(key, role="context_concept", kind=etype_, prov="context", concept=kg_id, label=name or kg_id,
                   context={"entity_type": etype_, "kg_id": kg_id, "kg_version": kg_version, "categories": [],
                            "kg_edges": [], "same_concept_as": None, "umls_cuis": list(n.umls_cuis) if n else [],
                            "recorded_for_patient": list(recorded_labels(kind, kg_id)) if kind in recorded else [],
                            "held_by_motifs": list(ident.held_by.get(kind, {}).get(kg_id, ()))})
        ctx_key[members[key]["member_id"]] = key
        ctx = members[key]["context"]
        if category not in ctx["categories"]:
            ctx["categories"].append(category)
            out["categories"][category] += 1
        return members[key]["member_id"]

    def connect(category: str, source: str, target: str, rel: str, row: dict, ctx_member: str | None = None) -> None:
        """One knowledge row as an edge between two members (``source`` -> ``target`` as the row states it)."""
        pair = frozenset((source, target))
        if pair in support and ctx_member is None:   # already a qualifying relation: the row is added to its evidence
            support[pair]["kg_edges"].append({"category": category, **row})
        else:
            edge(source, target, f"kg:{rel}", "context")
            edges[(source, target, f"kg:{rel}")]["kg_edges"].append({"category": category, **row})
            if ctx_member is None:
                out["connected_members"] += 1
        if ctx_member is not None:
            members[ctx_key[ctx_member]]["context"]["kg_edges"].append({"category": category, **row})
        out["relations"][category] += 1

    def refer(category: str, kg_id: str, why: str, **info) -> None:
        reference[category].append({"kg_id": kg_id, "label": kg.entity(kg_id)[1] or kg_id, "reason": why, **info})

    pending: list[dict] = []

    def consider(category: str, kind: str, other: str, seed_m: str, rel: str, row: dict, *, other_is_source: bool,
                 klass: str = "") -> None:
        """One retrieved row whose far end is ``other`` (a ``kind`` concept). It is kept for the decision below."""
        pending.append({"category": category, "kind": kind, "other": other, "seed": seed_m, "rel": rel, "row": row,
                        "other_is_source": other_is_source, "klass": klass})

    # --- disease seeds ---------------------------------------------------------------------------------------------
    for seed_m, dis, key in disease_seeds:
        base = {"seed": seed_m, "seed_type": "disease", "seed_kg": dis}
        skipped = 0
        for r in kg.phenotypes_of(dis):
            if r.applicability in negated or r.phenotype == moi or moi in kg.phenotype_ancestors(r.phenotype):
                skipped += 1
                continue
            if ("DIS-PHE", r.row) in seen:
                continue
            seen.add(("DIS-PHE", r.row))
            if r.applicability not in active_applicability:
                refer("disease_phenotypes", r.phenotype, "annotation_not_applicable_to_this_disease",
                      seed=seed_m, applicability=r.applicability, row=r.row)
                continue
            consider("disease_phenotypes", "phenotype", r.phenotype, seed_m, r.relation,
                  {**base, "label": "DIS-PHE", "relation": r.relation, "direction": "disease->phenotype", "class": "phenotype_present",
                   "from": dis, "to": r.phenotype, "row": r.row, "applicability": r.applicability,
                   "applicability_reason": r.applicability_reason, "sources": list(r.sources_direct),
                   "references": list(r.references), "frequency": list(r.frequency),
                   "evidence_type": list(r.evidence_type)}, other_is_source=False)
        out["rows_not_used"]["disease_phenotypes"] = out["rows_not_used"].get("disease_phenotypes", 0) + skipped
        for par in kg.disease_parents(dis):
            consider("disease_parents", "disease", par, seed_m, "PARENT",
                  {**base, "label": "DIS-DIS", "relation": "PARENT", "direction": "parent->disease", "class": "hierarchy",
                   "from": par, "to": dis}, other_is_source=True)
        for row in kg.drug_rows_for_disease(dis):
            if ("DRG-DIS", row.row) in seen:
                continue
            seen.add(("DRG-DIS", row.row))
            klass = _drug_disease_class(row, terms, kg)
            consider("disease_drugs", "drug", row.drug, seed_m, row.relation, _drug_disease_row(row, klass, base),
                  other_is_source=True, klass=klass)
        for x in kg.disease_exposures(dis):
            consider("disease_exposures", "exposure", x.source_id, seed_m, x.relation,
                  {**base, "label": x.label, "relation": x.relation, "direction": "exposure->disease", "class": "exposure",
                   "from": x.source_id, "to": dis, "sources": list(x.sources), "references": list(x.references),
                   "detail": list(x.detail)}, other_is_source=True)

    # --- drug seeds ------------------------------------------------------------------------------------------------
    for seed_m, drug in drug_seeds:
        base = {"seed": seed_m, "seed_type": "medication", "seed_kg": drug}
        for row in kg.drug_disease_rows_of(drug):
            if ("DRG-DIS", row.row) in seen:
                continue
            seen.add(("DRG-DIS", row.row))
            klass = _drug_disease_class(row, terms, kg)
            consider("drug_diseases", "disease", row.disease, seed_m, row.relation, _drug_disease_row(row, klass, base),
                  other_is_source=False, klass=klass)
        for pr in kg.drug_phenotype_rows(drug):
            if ("DRG-PHE", pr.row) in seen:
                continue
            seen.add(("DRG-PHE", pr.row))
            consider("drug_phenotypes", "phenotype", pr.phenotype, seed_m, pr.relation, _drug_phenotype_row(pr, base),
                  other_is_source=False, klass=DRUG_PHENOTYPE_CLASS.get(pr.relation, pr.relation.lower()))
    seed_drugs = frozenset(d for _, d in drug_seeds)
    patient_drugs = seed_drugs | frozenset(recorded["drug"])
    for ia in kg.drug_interactions(patient_drugs):
        if ia.source_id not in seed_drugs and ia.target_id not in seed_drugs:
            continue
        ia_key = ("DRG-DRG", frozenset((ia.source_id, ia.target_id)), ia.detail)
        if ia_key in seen:
            continue
        seen.add(ia_key)
        ia_row = {"seed_type": "medication", "label": "DRG-DRG", "relation": ia.relation, "class": "interaction",
                  "direction": "drug-drug", "from": ia.source_id, "to": ia.target_id, "sources": list(ia.sources),
                  "assertions": list(ia.assertions), "detail": list(ia.detail)}
        s_m, t_m = resolve("drug", ia.source_id), resolve("drug", ia.target_id)
        if s_m and t_m:
            pending.append({"category": "drug_interactions", "kind": "drug", "other": ia.target_id, "seed": s_m,
                            "pair": (s_m, t_m), "rel": ia.relation, "row": {**ia_row, "seed": s_m,
                            "seed_kg": ia.source_id}, "other_is_source": False, "klass": "interaction"})
        else:
            seed_end, other_end = (ia.source_id, ia.target_id) if s_m else (ia.target_id, ia.source_id)
            seed_member = s_m or t_m or ""
            consider("drug_interactions", "drug", other_end, seed_member, ia.relation,
                     {**ia_row, "seed": seed_member, "seed_kg": seed_end},
                     other_is_source=other_end == ia.source_id, klass="interaction")

    # --- phenotype seeds -------------------------------------------------------------------------------------------
    for seed_m, ph in phenotype_seeds:
        base = {"seed": seed_m, "seed_type": "phenotype", "seed_kg": ph}
        for r in kg.phenotype_disease_rows(ph):
            if r.applicability in negated or r.phenotype == moi or ("DIS-PHE", r.row) in seen:
                continue
            seen.add(("DIS-PHE", r.row))
            if r.applicability not in active_applicability:
                refer("phenotype_diseases", r.disease, "annotation_not_applicable_to_this_disease",
                      seed=seed_m, applicability=r.applicability, row=r.row)
                continue
            consider("phenotype_diseases", "disease", r.disease, seed_m, r.relation,
                  {**base, "label": "DIS-PHE", "relation": r.relation, "direction": "disease->phenotype",
                   "class": "phenotype_present", "from": r.disease, "to": ph, "row": r.row,
                   "applicability": r.applicability, "applicability_reason": r.applicability_reason,
                   "sources": list(r.sources_direct), "references": list(r.references),
                   "frequency": list(r.frequency), "evidence_type": list(r.evidence_type)}, other_is_source=True)
        for pr in kg.phenotype_drug_rows(ph):
            if ("DRG-PHE", pr.row) in seen:
                continue
            seen.add(("DRG-PHE", pr.row))
            consider("phenotype_drugs", "drug", pr.drug, seed_m, pr.relation, _drug_phenotype_row(pr, base),
                  other_is_source=True, klass=DRUG_PHENOTYPE_CLASS.get(pr.relation, pr.relation.lower()))
        for par in kg.phenotype_parents(ph):
            consider("phenotype_parents", "phenotype", par, seed_m, "PARENT",
                  {**base, "label": "PHE-PHE", "relation": "PARENT", "direction": "parent->phenotype",
                   "class": "hierarchy", "from": par, "to": ph}, other_is_source=True)

    # --- the decision: what is active, what is reference ------------------------------------------------------------
    rstays = ident.recorded_stays
    seed_kind = {"disease": "disease", "medication": "drug", "phenotype": "phenotype"}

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

    # S(x): the distinct clinical members that connect to the external concept x through an applicable typed data (weak
    # rows, duplicate source rows and interactions do not count; a member is one ingredient set / phenotype / disease)
    evidence_members: dict[tuple[str, str], set[str]] = defaultdict(set)
    for p in pending:
        if p["klass"] not in weak and p["category"] != "drug_interactions":
            evidence_members[(p["kind"], p["other"])].add(p["seed"])
    family = set().union(*(kg.disease_ancestors(d) for _, d, _ in disease_seeds)) if disease_seeds else set()
    not_selected = {
        "disease_drugs": "indicated_drug_not_recorded", "drug_diseases": "alternative_indication_without_patient_relevance",
        "phenotype_diseases": "phenotype_association_not_shared", "drug_phenotypes": "phenotype_not_recorded",
        "phenotype_drugs": "drug_not_recorded", "disease_exposures": "exposure_without_specific_patient_evidence",
        "disease_phenotypes": "annotation_not_applicable_to_this_disease"}
    basis_count: dict[str, int] = defaultdict(int)
    for p in pending:
        category, kind, other, seed_m, klass = p["category"], p["kind"], p["other"], p["seed"], p["klass"]
        data = p["row"]
        seed_t = data.get("seed_type", "")
        existing = resolve(kind, other)
        rec = bool(recorded_labels(kind, other))
        if seed_t in seed_kind and (existing or rec):
            data = {**data, "temporal": temporal(seed_kind[seed_t], str(data.get("seed_kg", "")), kind, other)}
        members_n = len(evidence_members.get((kind, other), ()))
        if category == "drug_interactions":
            ea, eb = ident.exposures.get(data["from"], ()), ident.exposures.get(data["to"], ())
            state, why = exposure_overlap(ea, eb)
            exposure = {"overlap": state, "basis": why, "administrations": [len(ea), len(eb)],
                        "records": [ident.medication_records.get(data["from"], {}),
                                    ident.medication_records.get(data["to"], {})]}
            data = {**data, "exposure": exposure}
            if "pair" in p:            # both drugs are members: the knowledge stays, with what the record says
                basis = "member_interaction"
            elif state == "overlap":
                basis = "recorded_interaction_overlapping_exposure"
            else:
                refer(category, other, "exposure_known_not_to_overlap" if state == "non_overlapping"
                      else "exposure_overlap_not_established", seed=seed_m, klass=klass, exposure=exposure,
                      detail=data.get("detail"), sources=data.get("sources"))
                continue
        elif existing:
            basis = "member"
        elif rec:
            basis = "recorded_elsewhere"
        elif klass in weak:
            refer(category, other, weak[klass], seed=seed_m, klass=klass)
            continue
        elif members_n >= 2:
            basis = "shared_by_members"
        elif category in ("disease_phenotypes", "disease_parents", "phenotype_parents"):
            basis = "informative_single_member"
        elif category == "drug_diseases" and klass == "approved_indication" and other in family:
            basis = "broader_indication_of_a_recorded_disease"
        else:
            refer(category, other, not_selected.get(category, "single_member_without_patient_relevance"), seed=seed_m,
                  klass=klass, relation=p["rel"])
            continue
        basis_count[basis] += 1
        if "pair" in p:
            s_m, t_m = p["pair"]
            connect(category, s_m, t_m, p["rel"], {**data, "basis": basis})
            continue
        target = existing or node(other, kind, category)
        s, t = (target, seed_m) if p["other_is_source"] else (seed_m, target)
        connect(category, s, t, p["rel"], {**data, "basis": basis}, ctx_member=None if existing else target)
        if not existing:
            ctx = members[ctx_key[target]]["context"]
            ctx["connected_members"] = members_n or 1
            ctx.setdefault("basis", [])
            if basis not in ctx["basis"]:
                ctx["basis"].append(basis)
    out["basis"] = dict(sorted(basis_count.items()))
    for _seed_m, drug in drug_seeds:     # partners the patient has no record of: kept as reference (counted, not listed)
        unrecorded = len(kg.drug_interaction_partners(drug) - patient_drugs)
        if unrecorded:
            reference["drug_interactions"].append({
                "kg_id": drug, "label": f"{unrecorded} interaction partners of {kg.entity(drug)[1]} not recorded for "
                "this patient", "reason": "interaction_partner_not_recorded", "count": unrecorded})

    # --- genes: G(d) intersect (G(m) union G(p)) -------------------------------------------------------------------
    pharmacokinetic = set(pol["pharmacokinetic_relations"])
    d_genes: dict[str, list[tuple]] = defaultdict(list)
    for seed_m, dis, _ in disease_seeds:
        for g in kg.disease_genes(dis):
            d_genes[g.target_id].append((seed_m, dis, g))
        out["rows_not_used"]["disease_genes"] = (out["rows_not_used"].get("disease_genes", 0)
                                                 + kg.disease_gene_rows(dis) - len(kg.disease_genes(dis)))
    m_genes: dict[str, list[tuple]] = defaultdict(list)
    for seed_m, drug in drug_seeds:
        for t in kg.drug_targets(drug):
            if t.relation in pharmacokinetic:
                refer("drug_targets", t.target_id, "pharmacokinetic_relation", seed=seed_m, relation=t.relation)
            else:
                m_genes[t.target_id].append((seed_m, drug, t))
    p_genes: dict[str, list[tuple]] = defaultdict(list)
    for seed_m, ph in phenotype_seeds:
        for pg in kg.phenotype_genes(ph):
            p_genes[pg].append((seed_m, ph, None))
    shared = set(d_genes) & (set(m_genes) | set(p_genes))
    out["shared_genes"] = len(shared)
    for gene in sorted(shared):
        gene_node = node(gene, "gene", "disease_genes")
        members[ctx_key[gene_node]]["context"]["basis"] = ["shared_gene"]
        members[ctx_key[gene_node]]["context"]["connected_members"] = len(
            {x[0] for x in d_genes[gene]} | {x[0] for x in m_genes.get(gene, ())} | {x[0] for x in p_genes.get(gene, ())})
        out["basis"]["shared_gene"] = out["basis"].get("shared_gene", 0) + 1
        for seed_m, dis, g in d_genes[gene]:
            n = node(gene, "gene", "disease_genes")
            connect("disease_genes", seed_m, n, g.relation, {
                "seed": seed_m, "seed_type": "disease", "seed_kg": dis, "label": g.label, "relation": g.relation,
                "class": "gene_association", "direction": "disease-gene", "from": dis, "to": gene,
                "sources": list(g.sources), "scores": dict(g.scores)}, ctx_member=n)
        for seed_m, drug, t in m_genes.get(gene, ()):
            n = node(gene, "gene", "drug_targets")
            connect("drug_targets", seed_m, n, t.relation, {
                "seed": seed_m, "seed_type": "medication", "seed_kg": drug, "label": t.label, "relation": t.relation,
                "class": "drug_target", "direction": "drug->gene", "from": drug, "to": gene, "sources": list(t.sources),
                "assertions": list(t.assertions), "references": list(t.references),
                "mechanisms_of_action": list(t.detail)}, ctx_member=n)
        for seed_m, ph, _ in p_genes.get(gene, ()):
            n = node(gene, "gene", "phenotype_genes")
            connect("phenotype_genes", seed_m, n, "ASSOCIATED_WITH", {
                "seed": seed_m, "seed_type": "phenotype", "seed_kg": ph, "label": "PHE-GEN",
                "relation": "ASSOCIATED_WITH", "class": "gene_association", "direction": "phenotype-gene", "from": ph,
                "to": gene}, ctx_member=n)
    for gene in sorted(set(d_genes) - shared):
        refer("disease_genes", gene, "no_shared_clinical_evidence")
    for gene in sorted(set(m_genes) - shared):
        refer("drug_targets", gene, "no_shared_clinical_evidence")
    for seed_m, ph in phenotype_seeds:
        unshared = len(kg.phenotype_genes(ph) - shared)
        if unshared:
            reference["phenotype_genes"].append({"kg_id": ph, "label": f"{unshared} genes of {kg.entity(ph)[1]}",
                                                 "reason": "no_shared_clinical_evidence", "count": unshared})
    out["reference"].update({k: len(v) for k, v in reference.items()})
    out["status"] = "enriched" if members else "empty"
    if not disease_seeds:
        out["status"] = "no_kg_disease_node"
    out["context_concepts"] = sum(1 for m in members.values() if m.get("role") == "context_concept")
    out["seeds"] = {"disease": len(disease_seeds), "medication": len(drug_seeds), "phenotype": len(phenotype_seeds)}
    return out, dict(sorted(reference.items()))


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

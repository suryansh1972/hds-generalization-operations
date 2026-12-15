"""Stage 5, patient-constrained motif construction: one connected subgraph per planned motif (``semgen.grouping``):
one anchor disease, the recorded diseases that depend on it, the patient-grounded attributes of all of them, and the
typed OptimusKG relationships among those members (``semgen.enrichment``). The patient record determines the nodes;
knowledge only determines edges between them. No concept the patient has no record of is ever a member.

A motif holds the patient, every diagnosis fact of each of its diseases, the disease concepts (``disease_role``
``anchor`` or ``related``, with the directed dependency edges among them), every attribute that has a qualifying
relation to any of them, and the members needed to show where each attribute came from. Provenance is per member:

- ``asserted``: what the record states (the patient, Conditions, Observations with their values, medication and
  procedure occurrences);
- ``derived``: deterministic transformations of the record (a normative bucket, an HDS phenotype reading);
- ``context``: terminology and knowledge about recorded concepts (the disease concepts, every relation edge, every
  OptimusKG row between two members). The HPO path through which a recorded phenotype reaches a disease annotation is
  provenance of its relation record (``match``), never a node.

A relation edge never becomes a patient assertion. A medication attribute is one member per canonical ingredient set
(``components``) with every product representation (``products``) and event (``values``). An attribute that supports
several diseases of the motif is one member with an edge to each. Other measurements of a supporting test are
``context_measurement`` members (asserted values, never supporting evidence).

Identity: ``motif_id = H(patient, anchor key, MOTIF_DEFINITION_VERSION)``; ``attribute_id = H(motif_id, kind,
attribute key)``. Every member is reachable from the patient; a motif that is not connected is a construction error.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Literal

from semgen.enrichment import enrich
from semgen.fhir import Fact
from semgen.grouping import DIRECTED, MOTIF_DEFINITION_VERSION, Plan, _h, motif_id_of
from semgen.identification import IdentificationResult
from semgen.model import _Frozen
from semgen.provenance import annotate
from semgen.refrange import OUT_OF_RANGE
from semgen.relations import Anchor, RelationRecord, anchor_label
from semgen.terminology import Terminology

__all__ = ["MOTIF_DEFINITION_VERSION", "motif_id_of"]
Prov = Literal["asserted", "derived", "context"]


class ConstructionError(Exception):
    """A constructed motif violates a construction invariant (an internal error)."""


class MotifMember(_Frozen):
    member_id: str
    role: Literal["patient", "diagnosis", "disease_concept", "attribute", "observation", "bucket",
                  "context_measurement"]
    kind: str
    prov: Prov
    concept: str | None = None                # the resolved concept (KG id, SNOMED code, HPO id) or the ingredient set
    label: str | None = None                  # readable clinical label
    concept_label: str | None = None          # readable name of ``concept`` when it differs from ``label``
    codes: tuple[str, ...] = ()               # the record's own codings, "system|code"
    codings: tuple[dict, ...] = ()            # every coding (record and HDS) with relation, eligibility, provenance
    longitudinal: tuple[dict, ...] = ()       # derived statements about this attribute, with status and support
    components: tuple[dict, ...] = ()         # medication ingredient set: its ingredients (code, label, KG drug, mapping)
    products: tuple[dict, ...] = ()           # medication: every recorded product representation of the set
    attribute_id: str | None = None
    disease_key: str | None = None            # disease_concept: the recorded disease it stands for
    disease_role: str | None = None           # disease_concept: "anchor" or "related" (depends on the anchor)
    diseases: tuple[str, ...] = ()            # attribute: the disease keys of the motif it supports
    source_fact_ids: tuple[str, ...] = ()
    source_stay_ids: tuple[str | None, ...] = ()
    source_encounter_ids: tuple[str | None, ...] = ()
    mapping_status: str | None = None
    supporting: tuple[str, ...] = ()          # qualifying relation ids
    related: tuple[str, ...] = ()             # relation ids that admit it without qualifying (an established use)
    membership_basis: str = ""                # attribute: qualifying_relation / established_use / related_to_member
    related_members: tuple[tuple[str, str], ...] = ()   # related_to_member: (member id, knowledge relation) it joins
    relation_types: tuple[str, ...] = ()
    temporal: dict[str, int] = {}
    values: tuple[dict, ...] = ()             # occurrences (value, unit, range, bucket / dose, route, stay, time)
    attribute_retained: bool | None = None
    retention_kind: str = ""       # semantic_redundancy | contextual_relevance | review | '' when not removed
    retention_reason: str = ""
    retention_evidence: tuple[str, ...] = ()
    merged_into: str | None = None            # removed as redundant: the retained member that stands for it
    information: dict = {}                    # phenotype frequency given the disease and its self-information


class MotifEdge(_Frozen):
    source: str
    target: str
    rel: str
    prov: Prov
    relation_ids: tuple[str, ...] = ()
    kg_edges: tuple[dict, ...] = ()           # the OptimusKG rows behind a knowledge edge (all provenance kept)


class PatientMotif(_Frozen):
    motif_id: str
    patient_id: str
    disease_key: str                          # the anchor disease
    disease_kg_id: str | None
    disease_label: str                        # the anchor's label
    disease_codes: tuple[str, ...]            # the anchor's recorded diagnosis codes, "system|code"
    disease_mapping: str
    diseases: tuple[dict, ...] = ()           # every disease of the motif: key, label, role, KG node, diagnosis facts
    dependencies: tuple[dict, ...] = ()       # links among them (subtype / equivalence / dependency), with evidence
    possible_links: tuple[dict, ...] = ()     # contextual disease-disease records to diseases outside the motif
    diagnosis_fact_ids: tuple[str, ...]
    source_stay_ids: tuple[str | None, ...]
    motif_scope: Literal["patient_longitudinal"] = "patient_longitudinal"
    motif_definition_version: str = MOTIF_DEFINITION_VERSION
    identification_policy_version: str
    knowledge_graph_version: str | None
    relation_types: tuple[str, ...]
    members: tuple[MotifMember, ...]
    edges: tuple[MotifEdge, ...]
    enrichment: dict = {}                     # relationship retrieval: rows between members / to recorded concepts
    relationships_to_recorded_concepts: tuple[dict, ...] = ()   # KG rows from a member to a concept recorded for
    #                                           the patient outside this motif (annotations, never nodes)
    reference_context: dict = {}              # exploratory mappings of a recorded diagnosis without a KG node
    recorded_context: dict = {}               # the diagnoses' encounters: references and counts (encounter_context)
    reduced_member_ids: tuple[str, ...] = ()
    reduced_qualifies: bool | None = None
    claim: Literal["research_candidate"] = "research_candidate"


def _stays(fs: list[Fact]) -> tuple[tuple[str | None, ...], tuple[str | None, ...]]:
    return (tuple(sorted({f.stay_id for f in fs}, key=lambda s: s or "")),
            tuple(sorted({f.encounter_id for f in fs}, key=lambda s: s or "")))


def _obs_values(fs: list[Fact], ident: IdentificationResult) -> tuple[dict, ...]:
    hds: dict[str, list[dict]] = defaultdict(list)      # the HDS reading of the same measurement, with its agreement
    wanted = {f.fact_id for f in fs}
    for g in ident.record.facts:
        if g.kind == "finding" and g.source_ref in wanted:
            hds[g.source_ref] += [{"system": a.system, "code": a.code, "rule": a.rule,
                                   "check": ident.finding_checks.get(g.fact_id)} for a in g.added]
    out = []
    for f in sorted(fs, key=lambda f: (f.time or "", f.fact_id)):
        b = ident.buckets.get(f.fact_id)
        rr = f.reference_range
        out.append({"fact_id": f.fact_id, "value": f.value.value if f.value else None,
                    "unit": f.value.unit if f.value else None, "range_low": rr.low if rr else None,
                    "range_high": rr.high if rr else None, "bucket": b.bucket if b else None,
                    "bucket_blocked": b.blocked_reason if b else None, "stay_id": f.stay_id, "time": f.time,
                    "hds_findings": hds.get(f.fact_id, [])})
    return tuple(out)


def _codes(f: Fact) -> tuple[str, ...]:
    return tuple(f"{c.system}|{c.code}" for c in f.raw_codings)


def build_motif(plan: Plan, anchors: dict[str, Anchor], rels: dict[str, list[RelationRecord]],
                ident: IdentificationResult, terms: Terminology, *, policy_version: str,
                kg_version: str | None) -> PatientMotif:
    anchor = anchors[plan.anchor]
    mid = motif_id_of(anchor.patient_id, anchor.key)
    facts = {f.fact_id: f for f in ident.record.facts}
    members: dict[str, dict] = {}
    edges: dict[tuple[str, str, str], dict] = {}

    def member(key: str, **kw) -> str:
        m = members.setdefault(key, {"member_id": _h(mid, key), **kw})
        return m["member_id"]

    def edge(s: str, t: str, rel: str, prov: Prov, rid: str | None = None) -> dict:
        e = edges.setdefault((s, t, rel), {"source": s, "target": t, "rel": rel, "prov": prov, "relation_ids": set(),
                                           "kg_edges": []})
        if rid:
            e["relation_ids"].add(rid)
        return e

    p = member("patient", role="patient", kind="Patient", prov="asserted", concept=anchor.patient_id,
               label=anchor.patient_id)
    dm: dict[str, str] = {}                      # disease key -> its disease_concept member
    info: list[dict] = []
    for key in plan.diseases:
        da = anchors[key]
        label = anchor_label(da, terms)
        codes = tuple(sorted({c for f in da.facts for c in _codes(f)}))
        role = "anchor" if key == plan.anchor else "related"
        dm[key] = member(f"disease|{key}", role="disease_concept", kind="disease", prov="context",
                         concept=da.kg_id or da.key, label=label, codes=codes, mapping_status=da.mapping,
                         disease_key=key, disease_role=role)
        for f in da.facts:
            dx = member(f"dx|{f.fact_id}", role="diagnosis", kind="Condition", prov="asserted",
                        concept="+".join(_codes(f)), label=terms.fact_label(f), codes=_codes(f),
                        source_fact_ids=(f.fact_id,), source_stay_ids=(f.stay_id,), source_encounter_ids=(f.encounter_id,))
            edge(p, dx, "has_diagnosis", "asserted")
            edge(dx, dm[key], "resolves_to", "context")
        times = sorted(f.time for f in da.facts if f.time)
        info.append({"key": key, "label": label, "role": role, "kg_id": da.kg_id, "mapping": da.mapping,
                     "diagnosis_fact_ids": [f.fact_id for f in da.facts],
                     "stay_ids": sorted({f.stay_id for f in da.facts if f.stay_id}),
                     "first_recorded": times[0] if times else None, "last_recorded": times[-1] if times else None})
    for dep in plan.dependencies:                # dependent -> cause, as stated by SNOMED CT (not by the record)
        for rid in dep.relation_ids:
            edge(dm[dep.dependent], dm[dep.cause], dep.relation_type, "context", rid)
    disease_label = info[0]["label"]
    disease_codes = tuple(sorted({c for f in anchor.facts for c in _codes(f)}))

    by_attr: dict[tuple[str, str], list[tuple[str, RelationRecord]]] = defaultdict(list)
    for key in plan.diseases:
        for r in rels.get(key, ()):
            if r.membership and r.attribute_kind != "disease":
                by_attr[(r.attribute_kind, r.attribute_key)].append((key, r))
    supporting_tests: dict[tuple[str, str], str] = {}

    def link(a: str, dk: str, r: RelationRecord) -> None:
        d = dm[dk]
        if r.match.startswith("hpo_descendant"):     # the HPO path stays in the relation record's match
            edge(d, a, r.relation_type, "context", r.relation_id)
        elif r.direction.endswith("->disease") or r.direction.startswith("other_disease"):
            edge(a, d, r.relation_type, "context", r.relation_id)
        else:
            edge(d, a, r.relation_type, "context", r.relation_id)

    def add_attribute(kind: str, key: str, occ: list[str], rs: list[RelationRecord], common: dict) -> str:
        """One attribute member with every occurrence it stands for, reachable from the patient."""
        occ_facts = [facts[i] for i in occ if i in facts]
        if kind == "measurement_phenotype":
            obs = [facts[f.source_ref] for f in occ_facts if f.source_ref in facts]
            stays, encs = _stays(obs)
            a = member(f"attr|{kind}|{key}", role="attribute", kind=kind, prov="derived", concept=key,
                       label=terms.name(key) or key,
                       codes=tuple(sorted({f"{x.system}|{x.code}" for f in occ_facts for x in f.added})),
                       source_fact_ids=tuple(occ), source_stay_ids=stays, source_encounter_ids=encs, **common)
            for o in obs:
                om = member(f"obs|{o.fact_id}", role="observation", kind="Observation", prov="asserted",
                            concept="+".join(_codes(o)), label=terms.fact_label(o), codes=_codes(o),
                            source_fact_ids=(o.fact_id,), source_stay_ids=(o.stay_id,),
                            source_encounter_ids=(o.encounter_id,), values=_obs_values([o], ident))
                edge(p, om, "has_observation", "asserted")
                b = ident.buckets.get(o.fact_id)
                if b is not None and b.bucket:
                    bm = member(f"bucket|{o.fact_id}", role="bucket", kind="normative_bucket", prov="derived",
                                concept=b.bucket, label=b.bucket.replace("_", " "), source_fact_ids=(o.fact_id,))
                    edge(om, bm, "bucketed_as", "derived")
                edge(om, a, "interpreted_as", "derived")
                if o.raw_codings:
                    supporting_tests[(o.raw_codings[0].system, o.raw_codings[0].code)] = a
            return a
        stays, encs = _stays(occ_facts)
        extra: dict = {}
        if kind == "medication" and key in ident.attributes.products:
            product = ident.attributes.products[key][0]
            by_ing: dict[str, set[str]] = defaultdict(set)
            for r in rs:
                by_ing[r.ingredient or ""].add(r.relation_type)
            extra = {"label": product.label, "codes": product.codes, "products": product.representations,
                     "values": tuple(
                {"fact_id": f.fact_id, "resource_type": f.resource_type, "time": f.time, "stay_id": f.stay_id,
                 "status": f.status, "codes": list(_codes(f)), "product_text": f.text,
                 "dose": f.dose.value if f.dose else None, "dose_unit": f.dose.unit if f.dose else None,
                 "route": f.route, "dose_text": f.dose_text}
                for f in sorted(occ_facts, key=lambda f: (f.time or "", f.fact_id))),
                "components": tuple(
                {"code": i.code, "label": terms.name(i.code), "kg_drug": i.kg_id, "kg_drug_label": terms.name(i.kg_id),
                 "mapping": i.relation, "accepted": i.accepted, "base_code": i.base_code,
                 "base_label": terms.name(i.base_code), "relation_types": sorted(by_ing.get(i.code or "", ()))}
                for i in product.ingredients)}
        elif kind == "procedure":
            extra = {"label": terms.name(key) or terms.fact_label(occ_facts[0]),
                     "codes": tuple(sorted({c for f in occ_facts for c in _codes(f)}))}
        else:   # a recorded Condition (condition phenotype, symptom)
            extra = {"label": " / ".join(sorted({terms.fact_label(f) for f in occ_facts})),
                     "codes": tuple(sorted({c for f in occ_facts for c in _codes(f)})),
                     "concept_label": terms.name(key)}
        a = member(f"attr|{kind}|{key}", role="attribute", kind=kind, prov="asserted", concept=key,
                   source_fact_ids=tuple(occ), source_stay_ids=stays, source_encounter_ids=encs, **extra, **common)
        edge(p, a, {"medication": "has_medication_record", "procedure": "has_procedure"}.get(kind, "has_condition"),
             "asserted")
        return a

    for (kind, key), pairs in sorted(by_attr.items()):
        rs = [r for _, r in pairs]
        temporal: dict[str, int] = defaultdict(int)
        for r in rs:
            for k, v in r.temporal.items():
                temporal[k] = max(temporal[k], v)
        q_ids = sorted({r.relation_id for r in rs if r.qualifies})
        common = {"attribute_id": _h(mid, kind, key), "supporting": tuple(q_ids),
                  "related": tuple(sorted({r.relation_id for r in rs if not r.qualifies})),
                  "membership_basis": "qualifying_relation" if q_ids else "established_use",
                  "relation_types": tuple(sorted({r.relation_type for r in rs})),
                  "temporal": dict(sorted(temporal.items())), "diseases": tuple(sorted({k for k, _ in pairs}))}
        a = add_attribute(kind, key, sorted({fid for r in rs for fid in r.attribute_fact_ids}), rs, common)
        for dk, r in pairs:
            link(a, dk, r)
    for (kind, key), (occ, via) in sorted(_related_attributes(members, ident, terms).items()):
        add_attribute(kind, key, occ, [], {"attribute_id": _h(mid, kind, key), "membership_basis": "related_to_member",
                                           "related_members": tuple(sorted(via)),
                                           "relation_types": tuple(sorted({f"kg:{r}" for _, r in via}))})
    # longitudinal context: other measurements of a supporting test, never supporting evidence
    for (system, code), a in sorted(supporting_tests.items()):
        used = {fid for m in members.values() for fid in m.get("source_fact_ids", ())}
        others = [f for f in ident.record.facts if f.kind == "observation" and f.value is not None
                  and f.raw_codings and (f.raw_codings[0].system, f.raw_codings[0].code) == (system, code)
                  and f.fact_id not in used]
        if others:
            stays, encs = _stays(others)
            cm = member(f"ctx|{system}|{code}", role="context_measurement", kind="Observation", prov="asserted",
                        concept=f"{system}|{code}", label=terms.fact_label(others[0]), codes=(f"{system}|{code}",),
                        source_fact_ids=tuple(sorted(f.fact_id for f in others)),
                        source_stay_ids=stays, source_encounter_ids=encs, values=_obs_values(others, ident))
            edge(p, cm, "has_observation", "asserted")
            edge(cm, a, "same_test_as_supporting_observation", "derived")
    enrichment, outside = enrich(members, member, edge, edges, dm, anchors, ident, terms, kg_version)
    annotate(members.values(), {k: anchors[k].facts for k in plan.diseases}, ident, terms)
    reference = {"exploratory_mappings": exploratory} if (exploratory := _exploratory(plan, anchors, terms)) else {}
    built = [MotifMember.model_validate({k: (tuple(v) if isinstance(v, set) else v) for k, v in m.items()})
             for m in members.values()]
    built.sort(key=lambda m: (m.role, m.member_id))
    out_edges = sorted((MotifEdge.model_validate({**e, "relation_ids": tuple(sorted(e["relation_ids"])),
                                                  "kg_edges": tuple(e["kg_edges"])}) for e in edges.values()),
                       key=lambda e: (e.source, e.target, e.rel))
    _check_connected(p, built, out_edges, mid)
    _check_qualifying_endpoints(plan, rels, built, mid)
    qualifying = {r.relation_type for k in plan.diseases for r in rels.get(k, ()) if r.qualifies}
    return PatientMotif(
        motif_id=mid, patient_id=anchor.patient_id, disease_key=anchor.key, disease_kg_id=anchor.kg_id,
        disease_label=disease_label, disease_codes=disease_codes, disease_mapping=anchor.mapping, diseases=tuple(info),
        dependencies=tuple({"dependent": d.dependent, "cause": d.cause, "relation_type": d.relation_type,
                            "relation_ids": list(d.relation_ids), "evidence": list(d.evidence),
                            "category": d.category, "anchor": d.anchor, "directed": DIRECTED.get(d.category, True),
                            "temporal": _link_temporal(anchors[d.dependent], anchors[d.cause])}
                           for d in plan.dependencies),
        possible_links=_possible_links(plan, anchors, rels, ident, terms),
        diagnosis_fact_ids=tuple(f.fact_id for k in plan.diseases for f in anchors[k].facts),
        source_stay_ids=_stays([f for k in plan.diseases for f in anchors[k].facts])[0],
        identification_policy_version=policy_version, knowledge_graph_version=kg_version,
        relation_types=tuple(sorted(qualifying)), members=tuple(built), edges=tuple(out_edges),
        enrichment=enrichment, relationships_to_recorded_concepts=tuple(outside), reference_context=reference)


def _related_attributes(members: dict[str, dict], ident: IdentificationResult,
                        terms: Terminology) -> dict[tuple[str, str], tuple[list[str], set[tuple[str, str]]]]:
    """One hop between attributes, never recursive: a recorded medication or phenotype that is not yet a member, that an
    OptimusKG therapeutic-use row (``enrichment.attribute_membership_relations``) joins to a medication or phenotype
    attribute the motif already holds through its diseases. Only non-disease phenotypes (an out-of-range reading, a
    symptom or finding Condition) join: a recorded disease is never drawn into another disease's motif. The row
    itself becomes the edge in ``enrich``; the member supports no disease."""
    kg = terms.kg
    if kg is None:
        return {}
    allowed = set(terms.policy.section("enrichment")["attribute_membership_relations"])
    attrs = ident.attributes
    held = {(m["kind"], m["concept"]) for m in members.values() if m.get("role") == "attribute"}
    phenotypes: dict[str, tuple[str, list[str]]] = {}         # HPO node -> (kind, occurrences), patient-grounded
    for f, res, b in attrs.findings:
        if res.accepted and res.kg_id and b in OUT_OF_RANGE:
            phenotypes.setdefault(res.kg_id, ("measurement_phenotype", []))[1].append(f.fact_id)
    for f, cls, res in attrs.conditions:
        if cls in ("symptom", "finding") and res.accepted and res.kg_id and res.kg_id not in phenotypes:
            phenotypes.setdefault(res.kg_id, ("symptom" if cls == "symptom" else "condition_phenotype", []))[1].append(
                f.fact_id)
    drugs: dict[str, list[str]] = defaultdict(list)          # KG drug -> recorded product keys
    for key, (product, _occ) in attrs.products.items():
        for i in product.ingredients:
            if i.accepted and i.kg_id:
                drugs[i.kg_id].append(key)
    out: dict[tuple[str, str], tuple[list[str], set[tuple[str, str]]]] = {}
    for m in sorted(members.values(), key=lambda m: m["member_id"]):
        if m.get("role") != "attribute" or m.get("membership_basis") == "related_to_member":
            continue
        if m["kind"] == "medication":
            for c in m.get("components") or ():
                for row in kg.drug_phenotype_rows(c["kg_drug"]) if c.get("accepted") and c.get("kg_drug") else ():
                    if row.relation in allowed and row.phenotype in phenotypes:
                        kind, occ = phenotypes[row.phenotype]
                        if (kind, row.phenotype) not in held:
                            out.setdefault((kind, row.phenotype), (sorted(occ), set()))[1].add((m["member_id"], row.relation))
        elif m["kind"] in ("measurement_phenotype", "symptom", "condition_phenotype") and kg.node(m["concept"] or ""):
            for row in kg.phenotype_drug_rows(m["concept"]):
                for key in drugs.get(row.drug, ()) if row.relation in allowed else ():
                    if ("medication", key) not in held:
                        occ = sorted(f.fact_id for f in attrs.products[key][1])
                        out.setdefault(("medication", key), (occ, set()))[1].add((m["member_id"], row.relation))
    return out


def _exploratory(plan: Plan, anchors: dict[str, Anchor], terms: Terminology) -> list[dict]:
    """For a disease of the motif without a knowledge-graph node: the disease nodes an unconfirmed HDS code would
    reach. Reference knowledge only (never a mapping, never an edge, never a qualification)."""
    kg = terms.kg
    out: dict[tuple[str, str], dict] = {}
    for key in plan.diseases:
        da = anchors[key]
        if da.kg_id is not None or kg is None:
            continue
        for f in da.facts:
            for a in terms.assess_codes(f):
                if a.eligibility != "exploratory":
                    continue
                for n in sorted(kg.nodes_by_xref("SNOMEDCT_US", a.code)):
                    if terms.disease_type(n)[0] == "disease":
                        out[(n, a.code)] = {"kg_id": n, "label": terms.name(n) or n, "disease_key": key, "code": a.code,
                                            "relation": a.relation, "reason": "unconfirmed_hds_mapping_exploratory_only"}
    return [v for _, v in sorted(out.items())]


def _link_temporal(a: Anchor, b: Anchor) -> dict:
    """Whether two linked diagnoses are recorded in a common stay. A link says the diseases are related, never that
    different admissions are one clinical episode."""
    sa, sb = {f.stay_id for f in a.facts if f.stay_id}, {f.stay_id for f in b.facts if f.stay_id}
    if not sa or not sb:
        return {"relation": "unknown"}
    return {"relation": "same_stay" if sa & sb else "different_stays", "shared_stays": len(sa & sb),
            "stays": [len(sa), len(sb)]}


def _possible_links(plan: Plan, anchors: dict[str, Anchor], rels: dict[str, list[RelationRecord]],
                    ident: IdentificationResult, terms: Terminology) -> tuple[dict, ...]:
    """Contextual disease-disease records of the motif's diseases towards diseases outside it (another episode, an
    unclear order): never grouped, kept as links with their reason so the connection stays visible. A link names the
    motifs that hold the other disease, so independent motifs stay separately reachable."""
    by_code = {c: k for k, a in anchors.items() for c in a.snomed}
    out: dict[tuple[str, str, str, str], dict] = {}
    for key in plan.diseases:
        for r in rels.get(key, ()):
            other = by_code.get(r.attribute_key)
            if r.attribute_kind != "disease" or r.status != "contextual" or other is None or other in plan.diseases:
                continue
            da = anchors[other]
            k = (key, other, r.relation_type, r.direction)
            entry = out.setdefault(k, {
                "disease": key, "other": other, "other_label": anchor_label(da, terms), "relation_type": r.relation_type,
                "direction": r.direction, "reason": r.reason, "relation_ids": [],
                "other_motif_ids": [motif_id_of(anchor_of(plan, anchors).patient_id, p.anchor)
                                    for p in ident.plans if other in p.diseases]})
            entry["relation_ids"].append(r.relation_id)
    return tuple(out.values())


def anchor_of(plan: Plan, anchors: dict[str, Anchor]) -> Anchor:
    return anchors[plan.anchor]


def _check_connected(root: str, members: list[MotifMember], edges: list[MotifEdge], mid: str) -> None:
    adj: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        adj[e.source].add(e.target)
        adj[e.target].add(e.source)
    seen, stack = {root}, [root]
    while stack:
        for n in adj[stack.pop()]:
            if n not in seen:
                seen.add(n)
                stack.append(n)
    if missing := sorted({m.member_id for m in members} - seen):
        raise ConstructionError(f"motif {mid}: members not connected to the patient: {missing}")
    diseases = {m.member_id for m in members if m.role == "disease_concept"}
    if not any(m.role == "attribute" for m in members) and not any(
            e.relation_ids and e.source in diseases and e.target in diseases for e in edges):
        raise ConstructionError(f"motif {mid}: no attribute and no dependency (only qualifying groups are constructed)")


def _check_qualifying_endpoints(plan: Plan, rels: dict[str, list[RelationRecord]], members: list[MotifMember],
                                mid: str) -> None:
    """Every qualifying relation of a disease of the motif to a recorded attribute has that attribute, with every
    occurrence the relation names, as a member: relationships established in identification are never left out."""
    held = {fid for m in members if m.role == "attribute" for fid in m.source_fact_ids}
    missing = sorted({r.relation_id for k in plan.diseases for r in rels.get(k, ())
                      if r.membership and r.attribute_kind != "disease" and not set(r.attribute_fact_ids) <= held})
    if missing:
        raise ConstructionError(f"motif {mid}: qualifying relations whose attribute is not a member: {missing}")


def construct(ident: IdentificationResult, terms: Terminology, *, policy_version: str,
              kg_version: str | None) -> tuple[PatientMotif, ...]:
    """One motif per plan of the patient (anchor order)."""
    rels: dict[str, list[RelationRecord]] = defaultdict(list)
    for r in ident.relations:
        rels[r.disease_key].append(r)
    anchors = {a.key: a for a in ident.anchors}
    return tuple(build_motif(p, anchors, rels, ident, terms, policy_version=policy_version, kg_version=kg_version)
                 for p in ident.plans)

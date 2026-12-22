"""Stage 4, motif construction: one connected subgraph per matched anchor (``semgen.identification.identify``): the
patient, the anchor disease with its diagnosis facts, and every recorded attribute that a **matched** knowledge
relationship relates to it. The patient record determines the nodes; knowledge only determines which edges between them
are eligible. No concept the patient has no record of is ever a member, and nothing is added for context.

Provenance is per member:

- ``asserted``: what the record states (the patient, Conditions, Observations with their values, medication and
  procedure occurrences);
- ``derived``: deterministic transformations of the record (a normative bucket, an HDS phenotype reading);
- ``context``: terminology and knowledge about recorded concepts (the disease concept and every relation edge). The
  HPO path through which a recorded phenotype reaches a disease annotation is provenance of its relation record
  (``match``), never a node.

One edge per vertex pair. A knowledge edge holds every statement on the pair (``MotifEdge.records``), each keeping the
source's native predicate and direction, its source and knowledge ids, the mapping evidence and the recorded occurrences;
it never becomes a patient assertion. Once membership is fixed, direct statements between any two clinical members, the anchor
included (``semgen.identification.relations.member_relations``), are added the same way: edges only, never a vertex. A
statement that established membership is listed in its attribute's ``supporting``; any other record on an edge is
projected knowledge about the two concepts (not evidence of treatment, causality or a recorded event). A statement
identification already evaluated for a pair is never projected again: it stays the membership record when matched, and
in ``relations`` with the policy's reason when not. A medication attribute is
one member per canonical ingredient set (``components``) with every product representation (``products``) and event
(``values``). Disease-disease relations are not members: they are lightweight references to the patient's other recorded
diseases (``PatientMotif.disease_links``), with no merging, attribute transfer or ordering.

Identity: ``motif_id = H(patient, anchor key, MOTIF_DEFINITION_VERSION)``; ``attribute_id = H(motif_id, kind,
attribute key)``. Every member is reachable from the patient; a motif that is not connected is a construction error.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Literal

from semgen.construction.provenance import annotate
from semgen.identification.identify import IdentificationResult
from semgen.identification.motif_id import MOTIF_DEFINITION_VERSION, _h, motif_id_of
from semgen.identification.relations import (
    Anchor,
    MemberConcepts,
    RelationRecord,
    Sources,
    anchor_label,
    member_relations,
)
from semgen.ingestion.fhir import Fact
from semgen.model import _Frozen
from semgen.terminology.reconciliation import SNOMED, Terminology

__all__ = ["MOTIF_DEFINITION_VERSION", "motif_id_of"]
Prov = Literal["asserted", "derived", "context"]
KNOWLEDGE = "knowledge_relation"   # ``MotifEdge.rel`` of the one edge holding every knowledge statement on a pair


class ConstructionError(Exception):
    """A constructed motif violates a construction invariant (an internal error)."""


class MotifMember(_Frozen):
    member_id: str
    role: Literal["patient", "diagnosis", "disease_concept", "attribute", "observation", "bucket"]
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
    source_fact_ids: tuple[str, ...] = ()
    source_stay_ids: tuple[str | None, ...] = ()
    source_encounter_ids: tuple[str | None, ...] = ()
    mapping_status: str | None = None
    supporting: tuple[str, ...] = ()          # the matched relation ids behind an attribute
    relation_types: tuple[str, ...] = ()
    temporal: dict[str, int] = {}
    values: tuple[dict, ...] = ()             # occurrences (value, unit, range, bucket / dose, route, stay, time)


class MotifEdge(_Frozen):
    """One edge per vertex pair. A record edge (``has_diagnosis``, ``bucketed_as`` ...) is its own relation. A
    knowledge edge (``rel == KNOWLEDGE``) holds every knowledge statement between its two vertices in ``records``, each
    with its native predicate (``relation_type``), ``subject`` -> ``object`` direction, source, knowledge ids, evidence
    and the recorded occurrences it concerns; ``source`` / ``target`` then only name the pair."""

    source: str
    target: str
    rel: str
    prov: Prov
    relation_ids: tuple[str, ...] = ()
    relation_types: tuple[str, ...] = ()      # the distinct native predicates of a knowledge edge's records
    records: tuple[dict, ...] = ()


class PatientMotif(_Frozen):
    motif_id: str
    patient_id: str
    disease_key: str                          # the anchor disease
    disease_kg_id: str | None
    disease_label: str                        # the anchor's label
    disease_codes: tuple[str, ...]            # the anchor's recorded diagnosis codes, "system|code"
    disease_mapping: str
    disease_links: tuple[dict, ...] = ()      # lightweight references to the patient's other recorded diseases
    diagnosis_fact_ids: tuple[str, ...]
    source_stay_ids: tuple[str | None, ...]
    motif_scope: Literal["patient_longitudinal"] = "patient_longitudinal"
    motif_definition_version: str = MOTIF_DEFINITION_VERSION
    identification_policy_version: str
    knowledge_graph_version: str | None
    relation_types: tuple[str, ...]
    members: tuple[MotifMember, ...]
    edges: tuple[MotifEdge, ...]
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


def build_motif(anchor: Anchor, anchors: dict[str, Anchor], rels: list[RelationRecord], ident: IdentificationResult,
                terms: Terminology, *, policy_version: str, kg_version: str | None) -> PatientMotif:
    mid = motif_id_of(anchor.patient_id, anchor.key)
    facts = {f.fact_id: f for f in ident.record.facts}
    members: dict[str, dict] = {}
    edges: dict[tuple[str, str, str], dict] = {}

    def member(key: str, **kw) -> str:
        m = members.setdefault(key, {"member_id": _h(mid, key), **kw})
        return m["member_id"]

    def edge(s: str, t: str, rel: str, prov: Prov, record: dict | None = None) -> None:
        """A record edge is keyed by its relation; a knowledge statement joins the pair's one knowledge edge."""
        key = (KNOWLEDGE, *sorted((s, t))) if record is not None else (s, t, rel)
        e = edges.setdefault(key, {"source": s, "target": t, "rel": KNOWLEDGE if record is not None else rel,
                                   "prov": prov, "relation_ids": set(), "records": []})
        if record is not None and record["relation_id"] not in e["relation_ids"]:
            e["relation_ids"].add(record["relation_id"])
            e["records"].append(record)

    p = member("patient", role="patient", kind="Patient", prov="asserted", concept=anchor.patient_id,
               label=anchor.patient_id)
    disease_label = anchor_label(anchor, terms)
    codes = tuple(sorted({c for f in anchor.facts for c in _codes(f)}))
    d = member(f"disease|{anchor.key}", role="disease_concept", kind="disease", prov="context",
               concept=anchor.kg_id or anchor.key, label=disease_label, codes=codes, mapping_status=anchor.mapping,
               disease_key=anchor.key)
    for f in anchor.facts:
        dx = member(f"dx|{f.fact_id}", role="diagnosis", kind="Condition", prov="asserted",
                    concept="+".join(_codes(f)), label=terms.fact_label(f), codes=_codes(f),
                    source_fact_ids=(f.fact_id,), source_stay_ids=(f.stay_id,), source_encounter_ids=(f.encounter_id,))
        edge(p, dx, "has_diagnosis", "asserted")
        edge(dx, d, "resolves_to", "context")

    by_attr: dict[tuple[str, str], list[RelationRecord]] = defaultdict(list)
    for r in rels:
        if r.matched and r.attribute_kind != "disease":
            by_attr[(r.attribute_kind, r.attribute_key)].append(r)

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

    for (kind, key), rs in sorted(by_attr.items()):
        temporal: dict[str, int] = defaultdict(int)
        for r in rs:
            for k, v in r.temporal.items():
                temporal[k] = max(temporal[k], v)
        common = {"attribute_id": _h(mid, kind, key), "supporting": tuple(sorted({r.relation_id for r in rs})),
                  "relation_types": tuple(sorted({r.relation_type for r in rs})),
                  "temporal": dict(sorted(temporal.items()))}
        a = add_attribute(kind, key, sorted({fid for r in rs for fid in r.attribute_fact_ids}), rs, common)
        for r in rs:   # every statement keeps the source's native predicate and direction
            subject, obj = (d, a) if r.direction.startswith("disease") else (a, d)
            edge(d, a, KNOWLEDGE, "context", {
                "relation_id": r.relation_id, "relation_type": r.relation_type, "direction": r.direction,
                "subject": subject, "object": obj, "match": r.match, "source": r.source,
                "source_ids": list(r.source_ids), "ingredient": r.ingredient, "mapping_evidence": list(r.mapping_evidence),
                "evidence": list(r.evidence), "frequency": list(r.frequency),
                "occurrence_fact_ids": list(r.attribute_fact_ids), "reciprocal_of": r.reciprocal_of})
    annotate(members.values(), {anchor.key: anchor.facts}, ident, terms)
    # every clinical vertex once membership is fixed: the anchor (its verified identities) and each attribute
    clinical = {m["member_id"]: m for m in members.values() if m["role"] in ("disease_concept", "attribute")}
    concepts = {i: _anchor_concepts(anchor) if m["role"] == "disease_concept" else _concepts(m, terms)
                for i, m in clinical.items()}
    src = Sources(terms.policy, terms.kg, terms.umls, terms.h, terms.cm)
    # a statement identification already evaluated for a pair is the same assertion when found again: it stays once,
    # as the membership record when matched, or in ``relations`` with the policy's reason when not
    stated = {(r["source"], r["relation_type"], r["subject"], r["object"]): r["relation_id"]
              for e in edges.values() for r in e["records"]}
    for r in rels:
        a = members.get(f"attr|{r.attribute_kind}|{r.attribute_key}")
        if not r.matched and a is not None:
            ends = (d, a["member_id"]) if r.direction.startswith("disease") else (a["member_id"], d)
            stated.setdefault((r.source, r.relation_type, *ends), r.relation_id)
    projected = member_relations(concepts, src)
    restated = {r["relation_id"]: stated[k] for r in projected
                if (k := (r["source"], r["relation_type"], r["subject"], r["object"])) in stated}
    for r in projected:
        if r["relation_id"] in restated:
            continue
        s, o = clinical[r["subject"]], clinical[r["object"]]   # edges between members only: no vertex is added
        edge(*sorted((s["member_id"], o["member_id"])), KNOWLEDGE, "context", {
            **r, "direction": f"{s['kind']}->{o['kind']}",
            "reciprocal_of": restated.get(r["reciprocal_of"], r["reciprocal_of"]),
            "occurrence_fact_ids": sorted({*s.get("source_fact_ids", ()), *o.get("source_fact_ids", ())})})
    built = [MotifMember.model_validate({k: (tuple(v) if isinstance(v, set) else v) for k, v in m.items()})
             for m in members.values()]
    built.sort(key=lambda m: (m.role, m.member_id))
    out_edges = sorted((MotifEdge.model_validate({**e, "relation_ids": tuple(sorted(e["relation_ids"])),
                                                  "relation_types": tuple(sorted({r["relation_type"] for r in e["records"]})),
                                                  "records": tuple(sorted(e["records"], key=lambda r: r["relation_id"]))})
                        for e in edges.values()), key=lambda e: (e.source, e.target, e.rel))
    _check_connected(p, built, out_edges, mid)
    _check_matched_endpoints(rels, built, mid)
    return PatientMotif(
        motif_id=mid, patient_id=anchor.patient_id, disease_key=anchor.key, disease_kg_id=anchor.kg_id,
        disease_label=disease_label, disease_codes=codes, disease_mapping=anchor.mapping,
        disease_links=_disease_links(anchor, anchors, rels, terms),
        diagnosis_fact_ids=tuple(f.fact_id for f in anchor.facts), source_stay_ids=_stays(anchor.facts)[0],
        identification_policy_version=policy_version, knowledge_graph_version=kg_version,
        relation_types=tuple(sorted({r.relation_type for r in rels if r.matched and r.attribute_kind != "disease"})),
        members=tuple(built), edges=tuple(out_edges))


def _anchor_concepts(anchor: Anchor) -> MemberConcepts:
    """The anchor's verified identities, as concept resolution fixed them: its KG node, record SNOMED CT codes and
    UMLS concepts."""
    return MemberConcepts(frozenset({anchor.kg_id} - {None}), frozenset(anchor.snomed), frozenset(anchor.cuis))


def _concepts(m: dict, terms: Terminology) -> MemberConcepts:
    """The verified concepts of an attribute member, from what the member already holds: a medication's ingredients
    (their SNOMED CT codes, and the KG drug node when accepted); otherwise its concept when it is a KG node, and its
    SNOMED CT codings eligible for reasoning (``codings``). Each SNOMED CT code adds its one UMLS concept, each KG node
    its own concepts."""
    if m["kind"] == "medication":
        comps = m.get("components") or ()
        kg = {c["kg_drug"] for c in comps if c.get("accepted") and c.get("kg_drug")}
        snomed = {c["code"] for c in comps if c.get("code")}
    else:
        kg = {m["concept"]} if terms.kg is not None and m.get("concept") and terms.kg.node(m["concept"]) else set()
        snomed = {c["code"] for c in m.get("codings") or () if c["system"] == SNOMED
                  and c["eligibility"] in ("record", "reasoning")}
    cuis: set[str] = set()
    if terms.umls is not None:
        cuis = {next(iter(x)) for c in snomed if len(x := terms.umls.cuis("SNOMEDCT_US", c)) == 1}
    if terms.kg is not None:
        cuis |= {c for k in kg if (n := terms.kg.node(k)) for c in n.umls_cuis}
    return MemberConcepts(frozenset(kg), frozenset(snomed), frozenset(cuis))


def _disease_links(anchor: Anchor, anchors: dict[str, Anchor], rels: list[RelationRecord],
                   terms: Terminology) -> tuple[dict, ...]:
    """Matched disease-disease relations as lightweight references to the patient's other recorded diseases: the
    source's native predicate and direction, never a merge, an attribute transfer or a temporal statement. A link names
    the motif of the other disease when it has one (the other anchor is matched)."""
    by_code = {c: k for k, a in anchors.items() for c in a.snomed}
    node_of = {a.kg_id: k for k, a in anchors.items() if a.kg_id}
    out: dict[tuple[str, str, str], dict] = {}
    for r in rels:
        if r.attribute_kind != "disease" or not r.matched:
            continue
        other = node_of.get(r.attribute_key) if r.relation_type.startswith("DIS-DIS") else by_code.get(r.attribute_key)
        if other is None or other == anchor.key:
            continue
        k = (other, r.relation_type, r.direction)
        entry = out.setdefault(k, {
            "other": other, "other_label": anchor_label(anchors[other], terms), "other_kg_id": anchors[other].kg_id,
            "relation_type": r.relation_type, "direction": r.direction, "source": r.source, "relation_ids": [],
            "source_ids": [], "evidence": [], "other_diagnosis_fact_ids": list(r.attribute_fact_ids)})
        entry["relation_ids"].append(r.relation_id)
        entry["source_ids"] += [x for x in r.source_ids if x not in entry["source_ids"]]
        entry["evidence"] += [x for x in r.evidence if x not in entry["evidence"]]
    return tuple(out.values())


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
    if not any(m.role == "attribute" for m in members):
        raise ConstructionError(f"motif {mid}: no attribute (only matched anchors are constructed)")


def _check_matched_endpoints(rels: list[RelationRecord], members: list[MotifMember], mid: str) -> None:
    """Every matched relation to a recorded attribute has that attribute, with every occurrence the relation names, as
    a member: relationships established in identification are never left out."""
    held = {fid for m in members if m.role == "attribute" for fid in m.source_fact_ids}
    missing = sorted({r.relation_id for r in rels if r.matched and r.attribute_kind != "disease"
                      and not set(r.attribute_fact_ids) <= held})
    if missing:
        raise ConstructionError(f"motif {mid}: matched relations whose attribute is not a member: {missing}")


def construct(ident: IdentificationResult, terms: Terminology, *, policy_version: str,
              kg_version: str | None) -> tuple[PatientMotif, ...]:
    """One motif per matched anchor of the patient (anchor order)."""
    rels: dict[str, list[RelationRecord]] = defaultdict(list)
    for r in ident.relations:
        rels[r.disease_key].append(r)
    anchors = {a.key: a for a in ident.anchors}
    return tuple(build_motif(anchors[k], anchors, rels[k], ident, terms, policy_version=policy_version,
                             kg_version=kg_version) for k in ident.matched)

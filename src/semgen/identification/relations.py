"""Knowledge relationships between one recorded disease (an anchor) and the patient's other recorded attributes.

Patient records determine the clinical nodes; biomedical knowledge determines which relationships between them are
eligible. The audited MIMIC FHIR data states no disease-to-attribute reference, so every relation here is external
knowledge or a terminology definition about the *concepts* (``attribution`` is ``concept_level``): none says why this
patient received a drug or what caused a disease. Five families, each read through a native predicate and keeping
its direction:

=============  ================================================================================================
disease-       OptimusKG ``DIS-PHE`` ``PHENOTYPE_PRESENT``: the row is applicable, not negated, and its aspect names a
phenotype      phenotypic abnormality (``P``; inheritance, clinical course, modifier and history aspects are not
               phenotypes); the recorded phenotype is the row's phenotype or a verified HPO descendant of it
disease-       OptimusKG ``DRG-DIS`` ``INDICATION`` (a source's own approved-indication evidence; a trial phase alone
medication     is not enough) and UMLS MED-RT ``may_treat`` / ``may_prevent`` with their inverses; a conflict between
               sources, a contraindication, or a combination-product label the patient's product does not contain
               makes the match unsupported
disease-       SNOMED CT ``Interprets`` / ``Has interpretation`` in one relationship group, the interpretation agreeing
measurement    with the Observation's own normative bucket; or a reading that is the disease's own concept
               (identity evidence)
disease-       SNOMED CT ``Has focus``: a recorded procedure focused on the disease's concept or on an ancestor of it
procedure
disease-       SNOMED CT ``is_a`` / ``due to`` / ``associated with`` and OptimusKG ``DIS-DIS PARENT`` between two
disease        recorded diseases: lightweight references only (no merging, no attribute transfer, no ordering)
=============  ================================================================================================

``member_relations`` reads, by endpoints and not by relation type, the direct statements between two members already
selected (construction adds them as edges only). A broader disease node (``kg_broader``) is never an identity, so nothing known about it is read as knowledge about the
recorded disease. Every record is ``matched`` or, when knowledge exists that does not support the match, unmatched
with a concise ``reason`` (coverage information, never a verdict on the patient). A medication attribute is one
recorded **product** (the record's own medication codes) with every occurrence; each relation names the ingredient
that carries it and whether that ingredient is the whole product or one component of a combination. A procedure
attribute is one SNOMED CT code with every occurrence. ``temporal`` counts the attribute's occurrences by stay context
relative to the anchor's diagnosis stays; ``order`` by time relative to those stays' periods (descriptive: no window,
no causal reading).
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from semgen.bucketing.refrange import OUT_OF_RANGE
from semgen.ingestion.fhir import Encounter, Fact
from semgen.knowledge.optimuskg import OptimusKG
from semgen.model import _Frozen
from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.reconciliation import MotifPolicy, Resolution
from semgen.terminology.snomed import Hierarchy
from semgen.terminology.umls import UmlsIndex

SNOMED_SYSTEM = "http://snomed.info/sct"
HPO_SYSTEM = "http://purl.obolibrary.org/obo/hp.owl"

AttributeKind = Literal["measurement_phenotype", "condition_phenotype", "symptom", "medication", "disease", "procedure"]


class RelationRecord(_Frozen):
    relation_id: str
    patient_id: str
    disease_key: str
    attribute_kind: AttributeKind
    attribute_key: str                    # the attribute concept (KG phenotype / product / SNOMED code / disease)
    attribute_fact_ids: tuple[str, ...]   # every recorded occurrence the attribute stands for
    diagnosis_fact_ids: tuple[str, ...]   # the anchor's diagnosis facts the relation was evaluated for
    relation_type: str                    # the native predicate of the source
    direction: str
    match: str
    source: str
    source_ids: tuple[str, ...]           # the knowledge rows / definitions it rests on
    disease_mapping: str                  # exact / equivalent / record_code
    ingredient: str | None = None
    ingredient_scope: str | None = None   # single_ingredient_product / component_of_combination_product
    mapping_evidence: tuple[str, ...] = ()   # how the patient-side concept was mapped to the knowledge node
    evidence: tuple[str, ...] = ()        # the source statement(s), readable
    attribution: Literal["concept_level"] = "concept_level"
    frequency: tuple[str, ...] = ()       # DIS-PHE: the frequency values the matched rows state (kept as stated)
    temporal: dict[str, int]
    order: dict[str, int]
    matched: bool                         # the knowledge supports this match; otherwise ``reason`` says what it lacks
    reason: str = ""
    reciprocal_of: str | None = None      # the same source statement read from the other end (its inverse row)


@dataclass
class Anchor:
    """One recorded disease of one patient: every diagnosis fact resolved to the same concept."""

    patient_id: str
    key: str
    kg_id: str | None
    mapping: str                                  # exact / equivalent / record_code
    facts: list[Fact]
    snomed: set[str] = field(default_factory=set)   # record SNOMED codes (exact or equivalent)
    cuis: set[str] = field(default_factory=set)     # record CUIs, plus the node's when the mapping is exact/equivalent
    record_cuis: set[str] = field(default_factory=set)   # the record codes' own concepts only


def anchor_label(anchor: Anchor, terms) -> str:
    """The node's name, else the record's own wording."""
    return terms.name(anchor.kg_id) or min(terms.fact_label(f) for f in anchor.facts)


@dataclass(frozen=True)
class Product:
    """One canonical ingredient set of a patient's medication record, with every product representation under it."""

    key: str                           # "ing:" + the canonical ingredient identities (UMLS concept, else SNOMED code)
    label: str
    codes: tuple[str, ...]             # every record coding of its products, "system|code"
    ingredients: tuple[Resolution, ...]   # one per ingredient of the set (accepted or not)
    representations: tuple[dict, ...] = ()   # the distinct record products: codes, text, ingredient codes, events

    @property
    def scope(self) -> str:
        return "single_ingredient_product" if len(self.ingredients) == 1 else "component_of_combination_product"


@dataclass
class Attributes:
    """A patient's attributes as relation extraction reads them."""

    findings: list[tuple[Fact, Resolution, str | None]]   # (finding, phenotype resolution, bucket name)
    conditions: list[tuple[Fact, str, Resolution]]        # (condition, class, phenotype resolution)
    diseases: list[tuple[Fact, tuple[str, ...]]]          # other disease-class conditions and their SNOMED codes
    products: dict[str, tuple[Product, list[Fact]]]       # product key -> (product, occurrences)
    ingredient_cuis: dict[str, frozenset[str]]            # ingredient SNOMED code -> its one UMLS concept (or none)
    procedures: dict[str, list[Fact]]                     # procedure SNOMED code -> occurrences
    encounters: dict[str, Encounter]
    finding_checks: dict[str, str] = field(default_factory=dict)   # HDS finding -> agreement with its bucket
    disease_nodes: dict[str, str] = field(default_factory=dict)    # disease fact -> its accepted KG disease node


@dataclass(frozen=True)
class Sources:
    policy: MotifPolicy
    kg: OptimusKG | None
    umls: UmlsIndex | None
    hierarchy: Hierarchy | None
    concept_model: ConceptModel | None


def _fsn(src: Sources, code: str) -> str:
    name = src.hierarchy.fsn(code) if src.hierarchy is not None else None
    return f"{code} |{name}|" if name else code


def _rid(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def _dt(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _context(anchor: Anchor, occ: list[Fact], enc: dict[str, Encounter]) -> tuple[dict[str, int], dict[str, int]]:
    stays = {f.stay_id for f in anchor.facts if f.stay_id}
    periods: list[tuple[datetime, datetime]] = []
    for s in sorted(stays):
        if s in enc and (a := _dt(enc[s].start)) is not None and (b := _dt(enc[s].end)) is not None:
            periods.append((a, b))
    temporal: Counter[str] = Counter()
    order: Counter[str] = Counter()
    for f in occ:
        temporal["no_stay_context" if f.stay_id is None else "same_stay" if f.stay_id in stays else "cross_stay"] += 1
        t = _dt(f.time)
        if t is None or not periods:
            order["unknown"] += 1
        elif any(a <= t <= b for a, b in periods):
            order["during_a_diagnosis_stay"] += 1
        elif t < min(a for a, _ in periods):
            order["before_first_diagnosis_stay"] += 1
        elif t > max(b for _, b in periods):
            order["after_last_diagnosis_stay"] += 1
        else:
            order["between_diagnosis_stays"] += 1
    return dict(sorted(temporal.items())), dict(sorted(order.items()))


def _record(anchor: Anchor, kind: AttributeKind, key: str, occ: list[Fact], enc: dict[str, Encounter], **kw) -> RelationRecord:
    """One relation record: ``matched`` (with no reason) or unmatched (the reason is required)."""
    if not kw["matched"] and not kw.get("reason"):
        raise ValueError(f"relation {kw['relation_type']}: an unmatched record needs a reason")
    temporal, order = _context(anchor, occ, enc)
    ids = tuple(sorted(f.fact_id for f in occ))
    return RelationRecord(
        relation_id=_rid(anchor.patient_id, anchor.key, kind, key, kw["relation_type"], kw["direction"],
                         kw.get("ingredient") or "", *kw["source_ids"], *ids),
        patient_id=anchor.patient_id, disease_key=anchor.key, attribute_kind=kind, attribute_key=key,
        attribute_fact_ids=ids, diagnosis_fact_ids=tuple(sorted(f.fact_id for f in anchor.facts)),
        disease_mapping=anchor.mapping, temporal=temporal, order=order, **kw)


# --- disease - phenotype -------------------------------------------------------------------------------------------
def phenotype_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    if src.kg is None or anchor.kg_id is None:
        return []
    pol = src.policy.section("phenotype_relation")
    qualifying, aspects = set(pol["qualifying_applicability"]), set(pol["phenotype_aspects"])
    rows: dict[str, list] = {}
    for r in src.kg.phenotypes_of(anchor.kg_id):
        rows.setdefault(r.phenotype, []).append(r)
    grouped: dict[tuple[AttributeKind, str], tuple[list[Fact], tuple[str, ...]]] = {}
    for f, res, b in a.findings:
        if res.accepted and res.kg_id and b in OUT_OF_RANGE:
            grouped.setdefault(("measurement_phenotype", res.kg_id), ([], res.evidence))[0].append(f)
    own = {f.fact_id for f in anchor.facts}
    for f, cls, res in a.conditions:
        if res.accepted and res.kg_id and f.fact_id not in own:
            grouped.setdefault(("symptom" if cls == "symptom" else "condition_phenotype", res.kg_id),
                               ([], res.evidence))[0].append(f)
    out = []
    for (kind, ph), (occ, mev) in sorted(grouped.items()):
        cands: list[tuple[str, str, tuple[str, ...]]] = [(ph, "exact", (ph,))]
        cands += [(anc, "hpo_descendant", path) for anc, path in sorted(src.kg.phenotype_ancestors(ph).items())]
        found = []
        for target, match, path in cands:
            rs = rows.get(target)
            if not rs:
                continue
            eligible = [r for r in rs if r.applicability in qualifying and aspects & set(r.aspect)]
            negated = any(r.applicability == "rejected" for r in rs)
            ok = bool(eligible) and not negated
            if ok:
                reason = ""
            elif negated:
                reason = "negated or zero-frequency row present"
            elif not any(r.applicability in qualifying for r in rs):
                reason = f"row applicability {', '.join(sorted({r.applicability for r in rs}))}"
            else:
                reason = f"row aspect {', '.join(sorted({x for r in rs for x in r.aspect})) or 'none'} is not a phenotype"
            found.append((target, match, path, eligible if ok else rs, ok, reason))
        if any(x[4] and x[1] == "exact" for x in found):
            found = [x for x in found if x[1] == "exact"]   # an exact match makes ancestor matches moot
        for target, match, path, rs, ok, reason in found:
            ev = tuple(f"OptimusKG DIS-PHE row {r.row}: {r.applicability}; aspect {', '.join(r.aspect) or 'none'}; "
                       f"references {', '.join(r.references) or 'none'}; evidence {', '.join(r.evidence_type) or 'none'}; "
                       f"frequency {', '.join(r.frequency) or 'none'}" for r in rs)
            out.append(_record(anchor, kind, ph, occ, a.encounters, relation_type="PHENOTYPE_PRESENT", evidence=ev,
                               direction="disease->phenotype", match=match if match == "exact" else
                               f"hpo_descendant via {' > '.join(path)}", source="OptimusKG",
                               source_ids=tuple(f"dis_phe_row:{r.row}:{r.applicability}" for r in rs),
                               mapping_evidence=mev,
                               frequency=tuple(sorted({v for r in rs if r.applicability in qualifying
                                                       for v in r.frequency})),
                               matched=ok, reason=reason))
    return out


# --- disease - medication ------------------------------------------------------------------------------------------
def approved_indication(assoc, policy: MotifPolicy, kg: OptimusKG | None = None,
                        product_drugs: frozenset[str] = frozenset()) -> tuple[bool, str]:
    """Whether one DRG-DIS row carries a source's own approved-indication evidence for this ingredient (or for a
    combination the patient's product contains), and why (not). A trial phase alone is not enough."""
    pol = policy.section("indication_relation")
    own = {(x.source, x.relation) for x in assoc.relation_assertions}
    if (pol["drugcentral_source"], "INDICATION") in own:
        return True, "DrugCentral's own indication assertion" + ("" if assoc.reference_ids
                                                                 else " (no reference in this release)")
    if (pol["open_targets_source"], "INDICATION") in own:
        phase = assoc.highest_clinical_trial_phase
        labels = [r for r in assoc.reference_ids
                  if any(re.search(p, r) for p in pol["regulatory_label_reference_patterns"].values())]
        if phase is None or phase < pol["open_targets_approved_phase"] or not labels:
            return False, (f"Open Targets indication at phase {phase}" + ("" if labels else " without a label reference"))
        if kg is None:
            return True, f"Open Targets phase {phase:g} with label reference"
        cited = {r: kg.drugs_citing(assoc.disease, r) for r in labels}
        if own_labels := [r for r, ds in cited.items() if ds <= {assoc.drug}]:
            return True, f"Open Targets phase {phase:g}; label(s) for this ingredient: {', '.join(own_labels[:3])}"
        if combo := [r for r, ds in cited.items() if ds <= product_drugs]:
            return True, (f"Open Targets phase {phase:g}; combination label(s) {', '.join(combo[:3])} whose every "
                          "ingredient is in the patient's product")
        return False, ("label evidence only for combination products (each label is cited for other drugs too) whose "
                       "ingredients the patient's product does not all contain")
    stated = ", ".join(sorted(f"{s}:{r}" for s, r in own)) or assoc.relation
    return False, f"no source asserts an indication ({stated})"


def _ingredient_concepts(ing: Resolution, a: Attributes, src: Sources) -> list[tuple[str, frozenset[str]]]:
    """(match label, concepts) to read for an ingredient: its own, then its permitted base substance. Its own are the
    UMLS concept of its SNOMED CT substance and, for an accepted ingredient (substance and KG drug share a UMLS
    concept), the concepts of the drug node's DrugBank cross-references (the same drug, verified)."""
    own = set(a.ingredient_cuis.get(ing.code or "", frozenset()))
    if ing.accepted and ing.kg_id and src.kg is not None and src.umls is not None and (node := src.kg.node(ing.kg_id)):
        own |= {c for db in node.drugbank_ids for c in src.umls.cuis("DRUGBANK", db)}
    out = [("exact", frozenset(own))]
    if ing.base_code and src.umls is not None:
        base = src.umls.cuis("SNOMEDCT_US", ing.base_code)
        if len(base) == 1:
            out.append((f"base_of_modification:{ing.base_code}", base))
    return out


def disease_concepts(anchor: Anchor, src: Sources) -> set[str]:
    """The UMLS concepts a recorded disease is verified to be: its own (``Anchor.cuis``) and the one concept of each of
    its SNOMED CT codes that stand for it in reasoning (the record's own, or HDS codes verified equivalent). Never a
    broader code's concept."""
    out = set(anchor.cuis)
    if src.umls is not None:
        for c in sorted(anchor.snomed):
            if len(found := src.umls.cuis("SNOMEDCT_US", c)) == 1:
                out |= found
    return out


def _medrt_hits(diseases: set[str], ing: Resolution, a: Attributes, src: Sources,
                relas: dict[str, str]) -> tuple[set[tuple[str, str, str, str, str]], str]:
    """MED-RT rows between the ingredient's concepts and the disease's, for the ingredient itself, else for its
    permitted base. ``relas`` maps a drug->disease predicate to its inverse. MRREL states the relationship of CUI2 to
    CUI1 (verified on 2026AB: a ``may_treat`` row has the disease as CUI1 and the drug as CUI2; its inverse
    ``may_be_treated_by`` the drug as CUI1 and the disease as CUI2). Each hit is (rela, CUI1, CUI2, drug concept,
    disease concept), the row exactly as stored."""
    assert src.umls is not None
    for label, concepts in _ingredient_concepts(ing, a, src):
        hits = set()
        for d in diseases:
            for i in concepts:
                hits |= {(r, d, i, i, d) for r in src.umls.medrt(d, i) if r in relas}
                hits |= {(r, i, d, i, d) for r in src.umls.medrt(i, d) if r in relas.values()}
        if hits:
            return hits, label
    return set(), "exact"


def _contraindicated(anchor: Anchor, product: Product, a: Attributes, src: Sources) -> str:
    """Why a medication match is unsupported: some ingredient of the product is contraindicated for the recorded
    disease itself (knowledge graph row on its node, or MED-RT on its concepts). "" when nothing says so."""
    relation = src.policy.section("indication_relation")["contraindication_relation"]
    contra = src.policy.section("medrt_relation")["contraindication_relas"]
    for ing in product.ingredients:
        if src.kg is not None and anchor.kg_id and ing.kg_id and ing.accepted:
            for r in src.kg.drug_disease(ing.kg_id, anchor.kg_id):
                if r.relation == relation or any(x.relation == relation for x in r.relation_assertions):
                    return f"{ing.kg_id} is contraindicated for {anchor.kg_id}"
        if src.umls is not None and ing.code and _medrt_hits(disease_concepts(anchor, src), ing, a, src, contra)[0]:
            return f"MED-RT contraindicates {ing.code} for the recorded disease"
    return ""


def indication_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """OptimusKG DRG-DIS rows between a recorded ingredient and the disease's own node. An approved INDICATION is
    matched unless the sources conflict or the product's ingredient is contraindicated; every other row (trial phase
    only, contraindication, off-label use) is kept unmatched with its reason."""
    if src.kg is None or anchor.kg_id is None:
        return []
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        drugs = frozenset(i.kg_id for i in product.ingredients if i.accepted and i.kg_id)
        against: str | None = None
        for ing in product.ingredients:
            if not (ing.accepted and ing.kg_id and ing.code):
                continue
            for assoc in src.kg.drug_disease(ing.kg_id, anchor.kg_id):
                ok, why = (approved_indication(assoc, src.policy, src.kg, drugs) if assoc.relation == "INDICATION"
                           else (False, f"relation {assoc.relation} is not an indication"))
                if ok and assoc.relation_conflict:
                    ok, why = False, "the sources conflict on the relation"
                if ok:
                    if against is None:
                        against = _contraindicated(anchor, product, a, src)
                    if against:
                        ok, why = False, against
                ev = (f"OptimusKG DRG-DIS row {assoc.row} {assoc.drug}->{assoc.disease}: "
                      f"{', '.join(f'{x.source}:{x.relation}' for x in assoc.relation_assertions)}; phase "
                      f"{assoc.highest_clinical_trial_phase}; references {', '.join(assoc.reference_ids[:5]) or 'none'}"
                      f"{' ...' if len(assoc.reference_ids) > 5 else ''}; decision: {why}",)
                out.append(_record(anchor, "medication", key, occ, a.encounters,
                                   relation_type=assoc.relation, direction="drug->disease",
                                   match=f"base_of_modification:{ing.base_code}" if ing.relation == "modification_of_base"
                                   else "exact",
                                   source="OptimusKG", source_ids=(f"drug_disease_row:{assoc.row}", f"kg_drug:{ing.kg_id}"),
                                   ingredient=ing.code, ingredient_scope=product.scope, evidence=ev,
                                   mapping_evidence=ing.evidence, matched=ok, reason="" if ok else why))
    return out


def medrt_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """UMLS MED-RT ``may_treat`` / ``may_prevent`` (and the inverse rows) between the ingredient and the disease."""
    if src.umls is None:
        return []
    diseases = disease_concepts(anchor, src)
    if not diseases:
        return []
    pol = src.policy.section("medrt_relation")
    relas = dict(pol["relas"])
    inverse_of = _medrt_inverses(src)
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        against: str | None = None
        for ing in product.ingredients:
            if not ing.code:   # MED-RT is read through the ingredient's concepts (``_ingredient_concepts``)
                continue
            hits, via = _medrt_hits(diseases, ing, a, src, relas)
            recs: dict[tuple[str, str, str], RelationRecord] = {}
            for rela, c1, c2, i, d in sorted(hits):
                if against is None:
                    against = _contraindicated(anchor, product, a, src)
                inverse = rela in relas.values()
                recs[(rela, c1, c2)] = _record(
                    anchor, "medication", key, occ, a.encounters, relation_type=f"MEDRT_{rela}",
                    direction="disease->drug" if inverse else "drug->disease", match=via,
                    source="UMLS MED-RT", source_ids=(f"mrrel:{c1}->{c2}:{rela}",),
                    ingredient=ing.code, ingredient_scope=product.scope, mapping_evidence=ing.evidence,
                    evidence=(f"MED-RT {rela}: drug concept {i}, disease concept {d} (curated VA "
                              "knowledge, not a regulatory approval)",),
                    matched=not against, reason=against or "")
            for (rela, c1, c2), r in recs.items():   # MRREL states a relationship and its inverse as two rows
                mirror = recs.get((inverse_of.get(f"MEDRT_{rela}", "").removeprefix("MEDRT_"), c2, c1))
                out.append(r.model_copy(update={"reciprocal_of": mirror.relation_id}) if mirror else r)
    return out


def _medrt_inverses(src: Sources) -> dict[str, str]:
    """The MED-RT relationship pairs the policy declares inverse of each other, both ways, as relation types."""
    pol = src.policy.section("medrt_relation")
    pairs = {**pol["relas"], **pol["contraindication_relas"]}
    return {f"MEDRT_{k}": f"MEDRT_{v}" for a, b in pairs.items() for k, v in ((a, b), (b, a))}


# --- disease - disease (lightweight references) ----------------------------------------------------------------------
def _other_diseases(anchor: Anchor, a: Attributes) -> dict[str, list[Fact]]:
    """The patient's other recorded diseases by SNOMED CT code: one attribute per concept, every occurrence kept."""
    own = {f.fact_id for f in anchor.facts}
    out: dict[str, list[Fact]] = {}
    for f, codes in a.diseases:
        if f.fact_id not in own:
            for c in codes:
                out.setdefault(c, []).append(f)
    return out


def disease_disease_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """References between two recorded diseases, kept as stated by the source and never used to merge diseases,
    transfer attributes or order them in time: SNOMED CT ``due to`` / ``associated with`` (exact concepts, either
    direction) and ``is_a`` (either direction), and an OptimusKG ``DIS-DIS PARENT`` edge between their nodes."""
    cm, h = src.concept_model, src.hierarchy
    attrs = src.policy.section("snomed_disease_disease")["attributes"]
    out = []
    if cm is not None and h is not None and anchor.snomed:
        for oc, occ in sorted(_other_diseases(anchor, a).items()):
            hits: list[tuple[str, str, str, str]] = []   # (type, direction, subject, object)
            for attr_id, name in sorted(attrs.items()):
                hits += [(f"SNOMED_{name}", "disease->other_disease", s, oc) for s in sorted(anchor.snomed)
                         if oc in cm.values(s, attr_id)]
                hits += [(f"SNOMED_{name}", "other_disease->disease", oc, s) for s in sorted(anchor.snomed)
                         if s in cm.values(oc, attr_id)]
            for s in sorted(anchor.snomed):
                if s != oc and oc in h.ancestors(s):
                    hits.append(("SNOMED_is_a", "disease->other_disease", s, oc))
                elif s != oc and s in h.ancestors(oc):
                    hits.append(("SNOMED_is_a", "other_disease->disease", oc, s))
            for rtype, direction, sub, obj in hits:
                predicate = rtype.removeprefix("SNOMED_")
                out.append(_record(anchor, "disease", oc, occ, a.encounters, relation_type=rtype, direction=direction,
                                   match="exact", source="SNOMED CT", source_ids=(f"{sub} {predicate} {obj}",),
                                   evidence=(f"SNOMED CT: {_fsn(src, sub)} --{predicate}--> {_fsn(src, obj)} "
                                             "(definition of the concepts, not a statement about this patient)",),
                                   matched=True))
    if src.kg is not None and anchor.kg_id is not None:
        by_node: dict[str, list[Fact]] = {}
        for f, _codes in a.diseases:
            node = a.disease_nodes.get(f.fact_id)
            if node and node != anchor.kg_id and f.fact_id not in {x.fact_id for x in anchor.facts}:
                by_node.setdefault(node, []).append(f)
        for node, occ in sorted(by_node.items()):
            for direction, child, parent in (("disease->other_disease", anchor.kg_id, node),
                                             ("other_disease->disease", node, anchor.kg_id)):
                if parent in src.kg.disease_parents(child):
                    out.append(_record(anchor, "disease", node, occ, a.encounters, relation_type="DIS-DIS_PARENT",
                                       direction=direction, match="exact", source="OptimusKG",
                                       source_ids=(f"dis_dis_parent:{parent}->{child}",),
                                       evidence=(f"OptimusKG DIS-DIS PARENT: {parent} is a parent of {child}",),
                                       matched=True))
    return out


# --- disease - procedure -------------------------------------------------------------------------------------------
def procedure_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """A recorded procedure whose SNOMED CT definition has a focus (``Has focus``) that is the disease's concept or an
    ancestor of it (the disease is a kind of the procedure's focus). Nothing else relates a procedure to a disease."""
    cm, h = src.concept_model, src.hierarchy
    if cm is None or h is None or not anchor.snomed:
        return []
    attrs = src.policy.section("snomed_procedure")["attributes"]
    out = []
    for code, occ in sorted(a.procedures.items()):
        for attr_id, name in sorted(attrs.items()):
            for focus in sorted(cm.values(code, attr_id)):
                for s in sorted(anchor.snomed):
                    match = "exact" if s == focus else "disease_descendant_of_focus" if focus in h.ancestors(s) else None
                    if match:
                        out.append(_record(anchor, "procedure", code, occ, a.encounters,
                                           relation_type=f"SNOMED_{name}", direction="procedure->disease", match=match,
                                           source="SNOMED CT", source_ids=(f"{code} {attr_id} {focus}",),
                                           evidence=(f"SNOMED CT: {_fsn(src, code)} --{name}--> {_fsn(src, focus)}; "
                                                     f"recorded disease {_fsn(src, s)} ({match})",), matched=True))
    return out


# --- disease - measurement -----------------------------------------------------------------------------------------
def _interpretations(cm: ConceptModel, code: str, interprets: str, has_interp: str) -> set[tuple[str, str]]:
    """(observable, interpretation) pairs stated in the same relationship group of ``code``'s definition. Pairs from
    different groups are never combined."""
    groups: dict[str, dict[str, set[str]]] = {}
    for t, v, g in cm.defining(code):
        if t in (interprets, has_interp):
            groups.setdefault(g, {}).setdefault(t, set()).add(v)
    return {(i, x) for d in groups.values() for i in d.get(interprets, ()) for x in d.get(has_interp, ())}


def measurement_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """A recorded disease related to an out-of-range Observation's HDS reading, in one of two ways:

    * ``Interprets`` / ``Has interpretation`` (one relationship group each): the disease's definition and the reading
      interpret the **same observable** and both interpretations agree with the Observation's own normative bucket. A
      reading of a descendant observable is kept unmatched (it says more than the disease's definition).
    * **Same concept** (identity evidence): the reading is the disease's own concept (the same SNOMED CT code, or an HPO
      term and the recorded disease are one UMLS concept), the reading agreeing with the bucket.

    Says nothing about why the value was abnormal; the bucket is read, never changed, and no finding is created."""
    cm, h = src.concept_model, src.hierarchy
    if cm is None or h is None or not anchor.snomed and not anchor.record_cuis:
        return []
    pol = src.policy.section("snomed_measurement")
    it, hi, dirs = pol["interprets"], pol["has_interpretation"], pol["bucket_interpretations"]
    accepted_checks = set(src.policy.section("snomed_reading")["accepted_checks"])
    dpairs = {(c, i, x) for c in anchor.snomed for i, x in _interpretations(cm, c, it, hi)}
    found: dict[tuple[str, str, str], tuple[list[Fact], set[str], tuple[str, ...]]] = {}   # (key, type, match)

    def add(key: str, rtype: str, match: str, f: Fact, ev: str, mev: tuple[str, ...]) -> None:
        occ, evs, _ = found.setdefault((key, rtype, match), ([], set(), mev))
        if f not in occ:
            occ.append(f)
        evs.add(ev)
    for f, res, b in a.findings:
        added = f.added[0]
        if b not in dirs:
            continue
        key = res.kg_id if res.accepted and res.kg_id else added.code
        if added.system == SNOMED_SYSTEM:
            for i, x in _interpretations(cm, added.code, it, hi):
                if x not in dirs[b]:
                    continue   # the reading's interpretation does not agree with the bucket: not used
                for c, di, dx in dpairs:
                    if dx in dirs[b]:
                        match = "exact_observable" if i == di else "observable_descendant" if di in h.ancestors(i) else None
                        if match:
                            add(key, "SNOMED_interprets", match, f, f"{c}|{di}|{dx} ~ {added.code}|{i}|{x}", res.evidence)
            if added.code in anchor.snomed and a.finding_checks.get(f.fact_id) in accepted_checks:
                add(key, "SNOMED_same_concept_reading", "same_concept", f, f"{added.code}|{added.code}", res.evidence)
        elif added.system == HPO_SYSTEM and src.umls is not None and anchor.record_cuis:
            concepts = src.umls.cuis("HPO", added.code.replace("_", ":"))
            if len(concepts) == 1 and concepts <= anchor.record_cuis:
                # the HPO term and the disease are one concept; a SNOMED CT definition of either must state the
                # bucket's direction (and none the opposite) for the reading to agree with the value
                cui = next(iter(concepts))
                codes = set(anchor.snomed) | set(src.umls.snomed_codes(cui))
                directional = {y for v in dirs.values() for y in v}
                stated = {x for c in codes for _, x in _interpretations(cm, c, it, hi)} & directional
                if stated & set(dirs[b]) and not stated - set(dirs[b]):
                    add(key, "HPO_same_concept_reading", f"same_concept:{cui}", f, f"{cui}|{b}", res.evidence)
    out = []
    exact_keys = {k for k, t, m in found if m == "exact_observable"}
    for (key, rtype, match), (occ, ev, mev) in sorted(found.items()):
        if match == "observable_descendant" and key in exact_keys:
            continue   # an exact match of the same reading makes the descendant match moot
        ok = match != "observable_descendant"
        if rtype == "SNOMED_interprets":
            evidence = tuple(f"SNOMED CT: disease {_fsn(src, e.split('|')[0])} interprets {_fsn(src, e.split('|')[1])} as "
                             f"{_fsn(src, e.split('|')[2].split(' ')[0])}; reading {_fsn(src, e.split(' ~ ')[1].split('|')[0])}"
                             " of the recorded value agrees with its normative bucket" for e in sorted(ev))
            direction, source = "disease->measurement", "SNOMED CT"
        else:
            evidence = (f"the reading of the recorded value is the disease's own concept ({', '.join(sorted(ev))}); it "
                        "agrees with the value's normative bucket",)
            direction, source = "disease=reading", "SNOMED CT" if rtype.startswith("SNOMED") else "UMLS / HPO / SNOMED CT"
        out.append(_record(anchor, "measurement_phenotype", key, occ, a.encounters, relation_type=rtype,
                           direction=direction, match=match, source=source, source_ids=tuple(sorted(ev)),
                           evidence=evidence, mapping_evidence=mev, matched=ok,
                           reason="" if ok else "observable of the reading is a descendant of the disease's observable"))
    return out


EXTRACTORS = (phenotype_relations, indication_relations, medrt_relations, measurement_relations,
              procedure_relations, disease_disease_relations)


def relations_for(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """Every relation record of one anchor, in a deterministic order; duplicates (same id) dropped."""
    seen: dict[str, RelationRecord] = {}
    for extract in EXTRACTORS:
        for r in extract(anchor, a, src):
            seen.setdefault(r.relation_id, r)
    return sorted(seen.values(), key=lambda r: (r.attribute_kind, r.attribute_key, r.relation_type, r.relation_id))


# --- between members already selected (edges only) -------------------------------------------------------------------
@dataclass(frozen=True)
class MemberConcepts:
    """The verified concepts one motif member stands for: its accepted KG nodes, its SNOMED CT codes eligible for
    reasoning and the single UMLS concept of each."""

    kg: frozenset[str] = frozenset()
    snomed: frozenset[str] = frozenset()
    cuis: frozenset[str] = frozenset()


def _attribute_name(src: Sources, attr: str) -> str:
    """A SNOMED CT attribute as a predicate name, from its own FSN ("Due to (attribute)" -> "due_to")."""
    fsn = src.hierarchy.fsn(attr) if src.hierarchy is not None else None
    if not fsn:
        return attr
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"\s*\([^()]*\)\s*$", "", fsn).lower()).strip("_") or attr


def member_relations(members: dict[str, MemberConcepts], src: Sources) -> list[dict]:
    """Direct knowledge statements between two members of one motif, read by their endpoints and not by relation type.
    Each one is a statement whose subject is a concept of one member and whose object is a concept of another:

    * every OptimusKG ``edges.parquet`` row (``OptimusKG.edges_between``), whatever its label and relation;
    * every SNOMED CT inferred defining relationship (``ConceptModel.defining``) and inferred is-a;
    * every UMLS MED-RT relationship (MRREL states the relationship of CUI2 to CUI1).

    Each keeps its native predicate (an OptimusKG row's ``relation``, as the membership records name it), the source's direction (``subject`` -> ``object``), its source row and evidence.
    Only source-level safeguards apply: a row whose sources conflict, or that is negated, states nothing. A statement
    within one member (two ingredients of one product) is not between members. The anchor may be one of ``members``
    (by its verified identities); its policy-governed matches above stay what establishes membership. Nothing is traversed, ranked or scored, no vertex is added, and
    a statement is concept-level knowledge, never a claim about this patient. ``reciprocal_of`` marks the same
    statement read from the other end (the same relation, or a MED-RT inverse the policy declares, with subject and
    object swapped). Standardizing a predicate is left to downstream canonicalization."""
    def owners(field: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for m, c in sorted(members.items()):
            for x in sorted(getattr(c, field)):
                out.setdefault(x, []).append(m)
        return out

    found: list[dict] = []

    def add(own: dict[str, list[str]], rtype: str, s: str, o: str, source: str, sid: str, ev: str,
            match: str = "exact", undirected: bool = False) -> None:
        for sm in own[s]:
            for om in own[o]:
                if sm != om:
                    found.append({"relation_id": _rid(sm, om, rtype, sid), "relation_type": rtype, "subject": sm,
                                  "object": om, "subject_concept": s, "object_concept": o, "match": match,
                                  "source": source, "source_ids": [sid], "evidence": [ev], "undirected": undirected})
    own = owners("kg")
    if src.kg is not None and len(own) > 1:
        for e in src.kg.edges_between(frozenset(own)):
            if e.conflict or e.negated:
                continue
            add(own, e.relation, e.source_id, e.target_id, "OptimusKG",
                f"optimuskg:{e.label}:{e.source_id}->{e.target_id}:{e.relation}",
                f"OptimusKG {e.label} {e.relation}: {e.source_id} -> {e.target_id}; sources "
                f"{', '.join(e.sources) or 'none'}; assertions {', '.join(e.assertions) or 'none'}; references "
                f"{', '.join(e.references[:5]) or 'none'}{'; ' + e.detail[0] if e.detail and e.detail[0] else ''}",
                undirected=e.undirected)
    own = owners("snomed")
    if src.concept_model is not None and src.hierarchy is not None and len(own) > 1:
        for c in sorted(own):
            for t, v, g in src.concept_model.defining(c):
                if v in own and v != c:
                    name = _attribute_name(src, t)
                    add(own, f"SNOMED_{name}", c, v, "SNOMED CT", f"{c} {t} {v}",
                        f"SNOMED CT: {_fsn(src, c)} --{name}--> {_fsn(src, v)} (group {g}; definition of the "
                        "concepts, not a statement about this patient)")
            for p in sorted(src.hierarchy.ancestors(c) & own.keys()):
                add(own, "SNOMED_is_a", c, p, "SNOMED CT", f"{c} is_a {p}",
                    f"SNOMED CT: {_fsn(src, c)} is a {_fsn(src, p)} (inferred hierarchy)", match="inferred_is_a")
    own = owners("cuis")
    if src.umls is not None and len(own) > 1:
        for c1 in sorted(own):
            for c2 in sorted(own):
                for rela in sorted(src.umls.medrt(c1, c2)) if c1 != c2 else ():
                    add(own, f"MEDRT_{rela}", c2, c1, "UMLS MED-RT", f"mrrel:{c1}->{c2}:{rela}",
                        f"MED-RT: {c2} {rela} {c1} (curated VA knowledge about the concepts)")
    inverse_of = _medrt_inverses(src)
    key = {(r["source"], r["relation_type"], r["subject"], r["object"], r["subject_concept"], r["object_concept"]): r
           for r in found}
    for r in found:
        for rt in (r["relation_type"], inverse_of.get(r["relation_type"])):
            mirror = key.get((r["source"], rt, r["object"], r["subject"], r["object_concept"], r["subject_concept"]))
            if mirror is not None and mirror is not r:
                r["reciprocal_of"] = mirror["relation_id"]
                break
        else:
            r["reciprocal_of"] = None
    return sorted({r["relation_id"]: r for r in found}.values(), key=lambda r: r["relation_id"])

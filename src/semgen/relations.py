"""Typed clinical relations between one recorded disease (an anchor) and the patient's other recorded attributes.

The audited MIMIC FHIR data has no explicit disease-to-attribute reference (no ``reasonReference``,
``Encounter.diagnosis`` or ``Condition.evidence``), so every relation here is external knowledge or a terminology
definition about the *concepts*. None states why this patient received a drug or what caused a disease.

=====  =====================================  =========================================================================
R1     OptimusKG ``PHENOTYPE_PRESENT``         a disease-phenotype row whose ``semgen.annotation`` outcome is in the
                                               policy's qualifying list, not negated; the observed phenotype equals the
                                               row's phenotype or is an HPO descendant of it (``match``)
R2     OptimusKG ``INDICATION``                a source's own approved-indication assertion: DrugCentral's INDICATION,
                                               or an Open Targets INDICATION at phase 4 citing a regulatory label
R3     UMLS MED-RT                             ``may_treat`` / ``may_prevent`` between the ingredient and the disease
                                               (MRREL rows with the disease as CUI1 and the drug as CUI2; verified on
                                               2026AB: every ``may_treat`` row has a disorder CUI1 and a drug CUI2)
R4     SNOMED CT ``due to`` / ``associated     between two recorded diseases' own concepts, exact concept only,
       with`` / ``after``                      direction kept
R5     SNOMED CT ``has focus``                 a recorded procedure focused on the disease or on an ancestor of it
R6     SNOMED CT ``interprets`` +              the disease's definition and a recorded Observation's HDS SNOMED CT
       ``has interpretation``                  reading interpret the same observable in one relationship group, the
                                               interpretation agreeing with the Observation's own bucket (a descendant
                                               observable is contextual)
R6b    SNOMED CT reading                      a recorded Observation's HDS SNOMED CT reading is the disease's concept, a
                                               concept the disease is a kind of, or a kind of the disease; the reading
                                               agrees with the Observation's bucket
R5b    SNOMED CT site + morphology             a recorded procedure's site and morphology equal or subsume the disease's
                                               finding site and associated morphology (a site alone relates nothing)
R9     SNOMED CT symptom / finding             a recorded symptom or finding Condition named by a defining attribute of
                                               the disease (or naming it), or one a kind of the other
=====  =====================================  =========================================================================

``membership``: every qualifying record admits its attribute to the motifs that hold its disease; an established
non-approval use (an Open Targets indication at the approved phase without a label reference, a source's off-label use)
admits it too while staying ``contextual``: it never qualifies, anchors or groups a disease.

Every record has a ``status``: ``qualifying``; ``contextual`` (relevant knowledge that does not establish support:
trial-phase or off-label indications, phenotype rows curated for another record, descendant observables, SNOMED CT
causative agents, approved indications of a KG parent disease, R4 values that only subsume the other disease);
``rejected`` (contraindications, negated or zero-frequency rows, another combination's label); ``unresolved`` (the
sources do not settle it). Non-qualifying records are kept with their reason.

A medication attribute is one recorded **product** (the record's own medication codes) with every occurrence; each
relation names the ingredient that carries it and whether that ingredient is the whole product or one component of a
combination. An Open Targets indication whose regulatory labels are all labels of combination products (cited for
several drugs) qualifies only when the patient's product contains every ingredient such a label names. A procedure
attribute is one SNOMED CT code with every occurrence. A relation is about the concepts (``attribution`` is
``concept_level``): it does not say that any particular occurrence was for the disease, and occurrence counts are not
independent confirmation. Rows that match but do not qualify are kept with
``qualifies=False`` and the reason. ``temporal`` counts the attribute's occurrences by stay context relative to the
anchor's diagnosis stays; ``order`` by time relative to those stays' periods (no window, no causal reading).
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from semgen.concept_model import ConceptModel
from semgen.fhir import Encounter, Fact
from semgen.knowledge import OptimusKG
from semgen.model import _Frozen
from semgen.refrange import OUT_OF_RANGE
from semgen.snomed import Hierarchy
from semgen.terminology import MotifPolicy, Resolution
from semgen.umls import UmlsIndex

SNOMED_SYSTEM = "http://snomed.info/sct"
HPO_SYSTEM = "http://purl.obolibrary.org/obo/hp.owl"

EvidenceClass = Literal["applicable_external", "broader_external", "terminology_definition", "not_qualifying"]
Status = Literal["qualifying", "contextual", "rejected", "unresolved"]
AttributeKind = Literal["measurement_phenotype", "condition_phenotype", "symptom", "medication", "disease", "procedure"]


class RelationRecord(_Frozen):
    relation_id: str
    patient_id: str
    disease_key: str
    attribute_kind: AttributeKind
    attribute_key: str                    # the attribute concept (KG phenotype / ingredient / SNOMED code / fact)
    attribute_fact_ids: tuple[str, ...]   # every recorded occurrence the attribute stands for
    diagnosis_fact_ids: tuple[str, ...]   # the anchor's diagnosis facts the relation was evaluated for
    relation_type: str
    direction: str
    match: str
    source: str
    source_ids: tuple[str, ...]
    evidence_class: EvidenceClass
    disease_mapping: str                  # exact / equivalent / kg_broader / record_code
    ingredient: str | None = None
    ingredient_scope: str | None = None   # single_ingredient_product / component_of_combination_product
    evidence: tuple[str, ...] = ()        # the source statement(s), readable
    attribution: Literal["concept_level"] = "concept_level"
    frequency: tuple[str, ...] = ()       # R1: the frequency values the qualifying rows state (retention input)
    temporal: dict[str, int]
    order: dict[str, int]
    qualifies: bool                       # status == "qualifying"
    membership: bool = False              # the attribute joins a motif that holds the disease (every qualifying
    #                                       relation; also an established non-approval use: never qualifies, never groups)
    status: Status
    reason: str = ""
    definitional: bool = False            # the attribute is part of what the recorded disease concept itself states


@dataclass
class Anchor:
    """One recorded disease of one patient: every diagnosis fact resolved to the same concept."""

    patient_id: str
    key: str
    kg_id: str | None
    mapping: str                                  # exact / equivalent / kg_broader / record_code
    facts: list[Fact]
    snomed: set[str] = field(default_factory=set)   # record SNOMED codes (exact or equivalent)
    cuis: set[str] = field(default_factory=set)     # record CUIs, plus the node's when the mapping is exact/equivalent
    record_cuis: set[str] = field(default_factory=set)   # the record codes' own concepts only
    broader: set[str] = field(default_factory=set)       # HDS codes verified broader than the record's diagnosis
    broader_by_node: dict[str, str] = field(default_factory=dict)   # those of them verified through the accepted
    #                                    kg_broader node whose concept they name: code -> that node


def anchor_label(anchor: Anchor, terms) -> str:
    """The node's name, except where the node is only a broader one shared by different diagnoses (then the record's)."""
    split = anchor.key.startswith("KG:") and "|" in anchor.key
    return (None if split else terms.name(anchor.kg_id)) or min(terms.fact_label(f) for f in anchor.facts)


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
    condition_codes: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)   # symptom / finding
    #                                                   Condition -> its reasoning SNOMED CT codes (relation)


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
    """One relation record. ``status`` defaults to ``qualifying`` when ``qualifies`` and must be given otherwise."""
    kw.setdefault("status", "qualifying" if kw["qualifies"] else None)
    kw["membership"] = kw["qualifies"] or kw.get("membership", False)
    if kw["status"] is None or (kw["status"] == "qualifying") != kw["qualifies"]:
        raise ValueError(f"relation {kw['relation_type']}: status {kw['status']} with qualifies={kw['qualifies']}")
    temporal, order = _context(anchor, occ, enc)
    ids = tuple(sorted(f.fact_id for f in occ))
    return RelationRecord(
        relation_id=_rid(anchor.patient_id, anchor.key, kind, key, kw["relation_type"], kw["direction"],
                         kw.get("ingredient") or "", *kw["source_ids"], *ids),
        patient_id=anchor.patient_id, disease_key=anchor.key, attribute_kind=kind, attribute_key=key,
        attribute_fact_ids=ids, diagnosis_fact_ids=tuple(sorted(f.fact_id for f in anchor.facts)),
        disease_mapping=anchor.mapping, temporal=temporal, order=order, **kw)


# --- R1 ------------------------------------------------------------------------------------------------------------
def phenotype_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    if src.kg is None or anchor.kg_id is None:
        return []
    pol = src.policy.section("phenotype_relation")
    qualifying, descend = set(pol["qualifying_applicability"]), bool(pol["hpo_descendant_matching"])
    rows: dict[str, list] = {}
    for r in src.kg.phenotypes_of(anchor.kg_id):
        rows.setdefault(r.phenotype, []).append(r)
    grouped: dict[tuple[AttributeKind, str], list[Fact]] = {}
    for f, res, b in a.findings:
        if res.accepted and res.kg_id and b in OUT_OF_RANGE:
            grouped.setdefault(("measurement_phenotype", res.kg_id), []).append(f)
    own = {f.fact_id for f in anchor.facts}
    for f, cls, res in a.conditions:
        if res.accepted and res.kg_id and f.fact_id not in own:
            grouped.setdefault(("symptom" if cls == "symptom" else "condition_phenotype", res.kg_id), []).append(f)
    out = []
    for (kind, ph), occ in sorted(grouped.items()):
        cands: list[tuple[str, str, tuple[str, ...]]] = [(ph, "exact", (ph,))]
        if descend:
            cands += [(anc, "hpo_descendant", path) for anc, path in sorted(src.kg.phenotype_ancestors(ph).items())]
        found = []
        for target, match, path in cands:
            rs = rows.get(target)
            if not rs:
                continue
            classes = sorted({r.applicability for r in rs})
            ok = any(c in qualifying for c in classes) and "rejected" not in classes
            found.append((target, match, path, rs, classes, ok))
        if any(x[5] and x[1] == "exact" for x in found):
            found = [x for x in found if x[1] == "exact"]   # an exact qualifying match makes ancestor matches moot
        for target, match, path, rs, classes, ok in found:
            reason = "" if ok else ("negated or zero-frequency row present" if "rejected" in classes
                                    else f"row applicability {', '.join(classes)}")
            status: Status = ("qualifying" if ok else "rejected" if "rejected" in classes
                              else "unresolved" if set(classes) == {"unresolved"} else "contextual")
            ev = tuple(f"OptimusKG DIS-PHE row {r.row}: {r.applicability}; references {', '.join(r.references) or 'none'}; "
                       f"evidence {', '.join(r.evidence_type) or 'none'}; frequency {', '.join(r.frequency) or 'none'}"
                       for r in rs)
            out.append(_record(anchor, kind, ph, occ, a.encounters, relation_type="PHENOTYPE_PRESENT", evidence=ev,
                               direction="disease->phenotype", match=match if match == "exact" else
                               f"hpo_descendant via {' > '.join(path)}", source="OptimusKG",
                               source_ids=tuple(f"dis_phe_row:{r.row}:{r.applicability}" for r in rs),
                               evidence_class="applicable_external" if ok else "not_qualifying",
                               frequency=tuple(sorted({v for r in rs if r.applicability in qualifying
                                                       for v in r.frequency})),
                               qualifies=ok, status=status, reason=reason))
    return out


# --- R2 ------------------------------------------------------------------------------------------------------------
def approved_indication(assoc, policy: MotifPolicy, kg: OptimusKG | None = None,
                        product_drugs: frozenset[str] = frozenset()) -> tuple[bool, str]:
    """Whether one DRG-DIS row carries a source's own approved-indication evidence for this ingredient (or for a
    combination the patient's product contains), and why (not)."""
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


def _indication_status(relation: str, ok: bool, why: str) -> Status:
    """A contraindication, or a label that belongs to a combination the patient's product is not, is ``rejected``
    (it does not say the drug is used for the disease); trial-phase and off-label rows are ``contextual``; a row no
    source asserts as an indication is ``unresolved``."""
    if ok:
        return "qualifying"
    if relation == "CONTRAINDICATION" or "combination products" in why:
        return "rejected"
    if why.startswith("no source asserts"):
        return "unresolved"
    return "contextual"


def indication_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    if src.kg is None or anchor.kg_id is None:
        return []
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        drugs = frozenset(i.kg_id for i in product.ingredients if i.accepted and i.kg_id)
        for ing in product.ingredients:
            if not (ing.accepted and ing.kg_id and ing.code):
                continue
            for assoc in src.kg.drug_disease(ing.kg_id, anchor.kg_id):
                ok, why = (approved_indication(assoc, src.policy, src.kg, drugs) if assoc.relation == "INDICATION"
                           else (False, f"relation {assoc.relation}"))
                status = _indication_status(assoc.relation, ok, why)
                member = not ok and _established_use(assoc, why, src.policy)
                ev = (f"OptimusKG DRG-DIS row {assoc.row} {assoc.drug}->{assoc.disease}: "
                      f"{', '.join(f'{x.source}:{x.relation}' for x in assoc.relation_assertions)}; phase "
                      f"{assoc.highest_clinical_trial_phase}; references {', '.join(assoc.reference_ids[:5]) or 'none'}"
                      f"{' ...' if len(assoc.reference_ids) > 5 else ''}; decision: {why}",)
                out.append(_record(anchor, "medication", key, occ, a.encounters,
                                   relation_type=assoc.relation, direction="drug->disease",
                                   match=f"base_of_modification:{ing.base_code}" if ing.relation == "modification_of_base"
                                   else "exact",
                                   source="OptimusKG", source_ids=(f"drug_disease_row:{assoc.row}", f"kg_drug:{ing.kg_id}"),
                                   evidence_class="applicable_external" if ok else "not_qualifying", ingredient=ing.code,
                                   ingredient_scope=product.scope, evidence=ev, qualifies=ok, status=status,
                                   membership=member,
                                   reason="" if ok else why + ("; an established use: the medication joins a motif "
                                                               "that holds the disease, without qualifying it"
                                                               if member else "")))
    return out


def _established_use(assoc, why: str, policy: MotifPolicy) -> bool:
    """A DRG-DIS row that is not an approved-indication assertion but states an established use: an Open Targets
    indication at the approved phase without a regulatory label reference, or a source's off-label use. It admits the
    medication to a motif holding the disease; it never qualifies the disease (no anchor, no group, no new motif)."""
    pol = policy.section("indication_relation")
    if assoc.relation in pol["membership_relations"]:
        return True
    phase = assoc.highest_clinical_trial_phase
    return (assoc.relation == "INDICATION" and why.endswith("without a label reference") and phase is not None
            and phase >= pol["open_targets_approved_phase"])


# --- R3 ------------------------------------------------------------------------------------------------------------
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


def _medrt_hits(diseases: set[str], ing: Resolution, a: Attributes, src: Sources,
                relas: set[str]) -> tuple[set[tuple[str, str, str]], str]:
    """(rela, ingredient concept, disease concept) for the ingredient itself, else for its permitted base."""
    assert src.umls is not None
    for label, concepts in _ingredient_concepts(ing, a, src):
        hits = {(r, i, d) for d in diseases for i in concepts for r in src.umls.medrt(d, i) if r in relas}
        if hits:   # MRREL rows (CUI1 = disease, CUI2 = drug): RELA names the drug's relation
            return hits, label
    return set(), "exact"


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


def medrt_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    if src.umls is None:
        return []
    diseases = disease_concepts(anchor, src)
    if not diseases:
        return []
    relas = set(src.policy.section("medrt_relation")["relas"])
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        for ing in product.ingredients:
            if not ing.code:   # MED-RT is read through the ingredient's concepts (``_ingredient_concepts``)
                continue
            hits, via = _medrt_hits(diseases, ing, a, src, relas)
            for rela, i, d in sorted(hits):
                out.append(_record(anchor, "medication", key, occ, a.encounters, relation_type=f"MEDRT_{rela}",
                                   direction="drug->disease", match=via, source="UMLS MED-RT",
                                   source_ids=(f"mrrel:{i}->{d}:{rela}",), evidence_class="applicable_external",
                                   ingredient=ing.code, ingredient_scope=product.scope,
                                   evidence=(f"MED-RT {rela}: drug concept {i} -> disease concept {d} (curated VA "
                                             "knowledge, not a regulatory approval)",), qualifies=True))
    return out


# --- R4 / R5 ---------------------------------------------------------------------------------------------------------
def stays_before(dependent: list[Fact], cause: list[Fact], starts: dict[str, str | None]) -> bool:
    """Whether every recorded stay of the dependent disease begins before every stay of its cause (the record then
    shows it before its cause). False when either has no dated stay."""
    d = [s for f in dependent if f.stay_id and (s := starts.get(f.stay_id))]
    c = [s for f in cause if f.stay_id and (s := starts.get(f.stay_id))]
    return bool(d and c and max(d) < min(c))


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
    cm = src.concept_model
    if cm is None or not anchor.snomed:
        return []
    attrs = src.policy.section("snomed_disease_disease")["attributes"]
    starts = {k: e.start for k, e in a.encounters.items()}
    out = []
    for oc, occ in sorted(_other_diseases(anchor, a).items()):
        for attr_id, name in sorted(attrs.items()):
            fwd = sorted((s, oc) for s in anchor.snomed if oc in cm.values(s, attr_id))
            rev = sorted((oc, s) for s in anchor.snomed if s in cm.values(oc, attr_id))
            for (s, o), direction in [(x, "disease->other_disease") for x in fwd] + [(x, "other_disease->disease")
                                                                                       for x in rev]:
                # the disease whose definition carries the attribute depends on the value: its record must not
                # precede its cause's record (compared by stay start; undated stays are not compared)
                early = name != "associated_with" and (    # an association assigns no order
                    stays_before(anchor.facts, occ, starts) if direction == "disease->other_disease"
                    else stays_before(occ, anchor.facts, starts))
                out.append(_record(anchor, "disease", oc, occ, a.encounters, relation_type=f"SNOMED_{name}",
                                   direction=direction, match="exact", source="SNOMED CT",
                                   source_ids=(f"{s} {attr_id} {o}",),
                                   evidence_class="not_qualifying" if early else "terminology_definition",
                                   evidence=(f"SNOMED CT: {_fsn(src, s)} --{name}--> {_fsn(src, o)} "
                                             "(definition of the concept, not a statement about this patient)",),
                                   qualifies=not early, status="contextual" if early else "qualifying",
                                   reason="the dependent disease is recorded only in stays that begin before its "
                                          "cause's" if early else ""))
    return out


def disease_hierarchy_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """Between two recorded diseases of the patient's whole history: the same SNOMED CT concept under two keys
    (``SNOMED_same_concept``), or one a subtype of the other in the inferred is-a hierarchy (``SNOMED_is_a``: any
    ancestor, not only the parent). Both diagnoses must be recorded; a shared ancestor alone, or a shared drug /
    phenotype / gene, relates nothing. The relation is semantic, not an episode statement: the diagnoses keep their own
    stays and times, and the record states whether they share a stay (``temporal``)."""
    h = src.hierarchy
    if h is None or not (anchor.snomed or anchor.broader):
        return []
    mine = {f.stay_id for f in anchor.facts if f.stay_id}
    cc = src.policy.section("condition_classes")
    condition_tags = {*cc["disease_tags"], *cc["finding_tags"]}   # the semantic tags of a clinical condition
    out = []
    for oc, occ in sorted(_other_diseases(anchor, a).items()):
        if h.semantic_tag(oc) not in condition_tags:
            continue
        theirs = {f.stay_id for f in occ if f.stay_id}
        for s in sorted(anchor.snomed | anchor.broader):
            upward_only = s not in anchor.snomed         # a broader code: the disease is a kind of it, nothing more
            if s == oc and not upward_only:
                kind, direction, text = "same_concept", "equivalent", "the same SNOMED CT concept"
            elif oc in h.ancestors(s) or (upward_only and s == oc):
                kind, direction, text = "is_a", "disease->other_disease", "a subtype of"
            elif not upward_only and s in h.ancestors(oc):
                kind, direction, text = "is_a", "other_disease->disease", "a supertype of"
            else:
                continue
            subtype, supertype = (s, oc) if direction != "other_disease->disease" else (oc, s)
            shared = "in a common stay" if mine & theirs else "in different stays or without a stay"
            out.append(_record(
                anchor, "disease", oc, occ, a.encounters, relation_type=f"SNOMED_{kind}", direction=direction,
                match="exact", source="SNOMED CT", source_ids=(f"{subtype} is_a {supertype}" if kind == "is_a"
                                                                else f"{s} = {oc}",),
                evidence_class="terminology_definition",
                evidence=((f"the HDS code {_fsn(src, s)} names the concept of the accepted node "
                           f"{anchor.broader_by_node[s]}, which UMLS states broader than the record's diagnosis "
                           f"(kg_broader), so the diagnosis is a kind of it; " if s in anchor.broader_by_node else
                           f"the record's diagnosis is narrower than the HDS code {_fsn(src, s)} (UMLS), so it is a kind of "
                           f"it; " if upward_only else "") +
                          f"SNOMED CT (inferred hierarchy): {_fsn(src, s)} is {text} {_fsn(src, oc)}; both recorded for "
                          f"the patient ({shared}; the diagnoses keep their own stays and times)",),
                qualifies=True))
    return out


def procedure_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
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
                                           evidence_class="terminology_definition",
                                           evidence=(f"SNOMED CT: {_fsn(src, code)} --{name}--> {_fsn(src, focus)}; "
                                                     f"recorded disease {_fsn(src, s)} ({match})",), qualifies=True))
    pol = src.policy.section("snomed_procedure")
    sites = {v for s in anchor.snomed for v in cm.values(s, pol["disease_site"])}
    morphs = {v for s in anchor.snomed for v in cm.values(s, pol["disease_morphology"])}
    if not (sites and morphs):
        return out
    focused = {r.attribute_key for r in out}
    for code, occ in sorted(a.procedures.items()):
        if code in focused:
            continue
        psite = {v for at in pol["site_attributes"] for v in cm.values(code, at)}
        pmorph = {v for at in pol["morphology_attributes"] for v in cm.values(code, at)}
        site = sorted((x, d) for x in psite for d in sites if x == d or x in h.ancestors(d))
        morph = sorted((x, d) for x in pmorph for d in morphs if x == d or x in h.ancestors(d))
        if not (site and morph):
            continue     # a shared site alone is anatomical compatibility, never a relation
        (ps, ds), (pm, dmo) = site[0], morph[0]
        out.append(_record(anchor, "procedure", code, occ, a.encounters, relation_type="SNOMED_site_and_morphology",
                           direction="procedure->disease", match=f"site:{'exact' if ps == ds else 'procedure_broader'};"
                           f"morphology:{'exact' if pm == dmo else 'procedure_broader'}", source="SNOMED CT",
                           source_ids=(f"{code} site {ps} >= {ds}", f"{code} morphology {pm} >= {dmo}"),
                           evidence_class="terminology_definition",
                           evidence=(f"SNOMED CT: {_fsn(src, code)} acts on {_fsn(src, pm)} at {_fsn(src, ps)}; the "
                                     f"recorded disease's definition states {_fsn(src, dmo)} at {_fsn(src, ds)} (the "
                                     "procedure's site and morphology, not an indication)",), qualifies=True))
    return out


# --- R6: SNOMED CT measurement definitions -------------------------------------------------------------------------
def _interpretations(cm: ConceptModel, code: str, interprets: str, has_interp: str) -> set[tuple[str, str]]:
    """(observable, interpretation) pairs stated in the same relationship group of ``code``'s definition. Pairs from
    different groups are never combined."""
    groups: dict[str, dict[str, set[str]]] = {}
    for t, v, g in cm.defining(code):
        if t in (interprets, has_interp):
            groups.setdefault(g, {}).setdefault(t, set()).add(v)
    return {(i, x) for d in groups.values() for i in d.get(interprets, ()) for x in d.get(has_interp, ())}


def measurement_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """A recorded disease defined (SNOMED CT) as an interpretation of an observable, and a recorded Observation whose
    HDS SNOMED CT reading interprets the same observable with an interpretation that agrees with the Observation's own
    normative bucket. Exact observable: qualifying (``terminology_definition``); the reading's observable a
    descendant of the disease's: contextual. Says nothing about why the value was abnormal."""
    cm, h = src.concept_model, src.hierarchy
    if cm is None or h is None or not anchor.snomed:
        return []
    pol = src.policy.section("snomed_measurement")
    it, hi, dirs = pol["interprets"], pol["has_interpretation"], pol["bucket_interpretations"]
    dpairs = {(c, i, x) for c in anchor.snomed for i, x in _interpretations(cm, c, it, hi)}
    if not dpairs:
        return []
    found: dict[tuple[str, str], tuple[list[Fact], set[str]]] = {}
    stated = {(i, x) for _, i, x in dpairs}
    partial: set[tuple[str, str]] = set()   # readings that say more than the disease's definition does
    for f, res, b in a.findings:
        add = f.added[0]
        if b not in dirs or add.system != SNOMED_SYSTEM:
            continue
        reading = _interpretations(cm, add.code, it, hi)
        for i, x in reading:
            if x not in dirs[b]:
                continue   # the reading's interpretation does not agree with the bucket: not used
            for c, di, dx in dpairs:
                if dx not in dirs[b]:
                    continue
                match = "exact_observable" if i == di else ("observable_descendant" if di in h.ancestors(i) else None)
                if match is None:
                    continue
                key = res.kg_id if res.accepted and res.kg_id else add.code
                if not reading <= stated:
                    partial.add((key, match))
                occ, ev = found.setdefault((key, match), ([], set()))
                if f not in occ:
                    occ.append(f)
                ev.add(f"{c}|{di}|{dx} ~ {add.code}|{i}|{x}")
    out = []
    keys_exact = {k for k, m in found if m == "exact_observable"}
    for (key, match), (occ, ev) in sorted(found.items()):
        if match != "exact_observable" and key in keys_exact:
            continue   # an exact match of the same reading makes the descendant match moot
        ok = match == "exact_observable"
        out.append(_record(anchor, "measurement_phenotype", key, occ, a.encounters, relation_type="SNOMED_interprets",
                           direction="disease->measurement", match=match, source="SNOMED CT",
                           source_ids=tuple(sorted(ev)),
                           evidence_class="terminology_definition" if ok else "not_qualifying",
                           evidence=tuple(f"SNOMED CT: disease {_fsn(src, e.split('|')[0])} interprets "
                                          f"{_fsn(src, e.split('|')[1])} as {_fsn(src, e.split('|')[2].split(' ')[0])}; "
                                          f"reading {_fsn(src, e.split(' ~ ')[1].split('|')[0])} of the recorded value "
                                          "agrees with its normative bucket" for e in sorted(ev)),
                           qualifies=ok, status="qualifying" if ok else "contextual",
                           definitional=ok and (key, match) not in partial,
                           reason="" if ok else "observable of the reading is a descendant of the disease's observable"))
    return out


# --- R8: HPO reading that names the recorded disease's own concept -------------------------------------------------
def hpo_equivalent_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """An out-of-range Observation whose HDS HPO reading names exactly one UMLS concept, that concept being the
    recorded disease's own (exact synonymy: no descendants, no ambiguous concept). Qualifies only when a SNOMED CT
    definition of the disease or of that concept states an interpretation in the bucket's direction and none states the
    opposite; otherwise contextual (direction not verifiable) or rejected (contradicted)."""
    cm, U = src.concept_model, src.umls
    if U is None or cm is None or not anchor.record_cuis:
        return []
    pol = src.policy.section("snomed_measurement")
    it, hi, dirs = pol["interprets"], pol["has_interpretation"], pol["bucket_interpretations"]
    directional = {x for v in dirs.values() for x in v}
    grouped: dict[tuple[str, str, str], list[Fact]] = {}
    for f, res, b in a.findings:
        add = f.added[0]
        if b is None or b not in dirs or add.system != HPO_SYSTEM:
            continue
        concepts = U.cuis("HPO", add.code.replace("_", ":"))
        if len(concepts) != 1 or not concepts <= anchor.record_cuis:
            continue
        cui = next(iter(concepts))
        grouped.setdefault((res.kg_id if res.accepted and res.kg_id else add.code, cui, b), []).append(f)
    out = []
    for (key, cui, b), occ in sorted(grouped.items()):
        codes = set(anchor.snomed) | set(U.snomed_codes(cui))
        stated = {x for c in codes for _, x in _interpretations(cm, c, it, hi)} & directional
        agree = bool(stated & set(dirs[b]))
        against = bool(stated - set(dirs[b]))
        status: Status = "qualifying" if agree and not against else "rejected" if against else "contextual"
        reason = "" if status == "qualifying" else ("a definition states the opposite direction" if against else
                                                    "no definition states a direction to verify the reading against")
        out.append(_record(anchor, "measurement_phenotype", key, occ, a.encounters,
                           relation_type="HPO_equivalent_reading", direction="disease=reading",
                           match=f"same_concept:{cui}", source="UMLS / HPO / SNOMED CT",
                           source_ids=(f"{cui}|{b}",),
                           evidence_class="terminology_definition" if status == "qualifying" else "not_qualifying",
                           evidence=(f"the reading's HPO term and the recorded disease are UMLS concept {cui}; bucket "
                                     f"{b}; definitional interpretations {sorted(stated) or 'none'}",),
                           qualifies=status == "qualifying", status=status, reason=reason,
                           definitional=status == "qualifying"))
    return out


READING_WORDS = {"same_concept": "is", "disease_is_a_reading": "is a kind of",
                 "reading_is_a_disease": "is a supertype of"}


# --- SNOMED CT reading of a recorded measurement that is the recorded disease, or that the disease is a kind of ----------
def reading_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """An out-of-range Observation whose HDS SNOMED CT reading is the recorded disease's own concept, a concept the
    disease is a kind of (the disease's definition entails the reading: ``Thrombocytopenic disorder`` is a ``Platelet
    count below reference range``), or a kind of the disease, the reading agreeing with the Observation's own bucket
    (``finding_checks``). Qualifies through the terminology (no particular defining attribute needed); never confirms
    the disease, which is recorded."""
    h = src.hierarchy
    if h is None or not anchor.snomed:
        return []
    accepted = set(src.policy.section("snomed_reading")["accepted_checks"])
    found: dict[tuple[str, str], tuple[list[Fact], set[str]]] = {}
    for f, res, b in a.findings:
        add = f.added[0]
        if b not in OUT_OF_RANGE or add.system != SNOMED_SYSTEM or a.finding_checks.get(f.fact_id) not in accepted:
            continue
        for s in sorted(anchor.snomed):
            match = ("same_concept" if add.code == s else "disease_is_a_reading" if add.code in h.ancestors(s)
                     else "reading_is_a_disease" if s in h.ancestors(add.code) else None)
            if match is None:
                continue
            occ, ev = found.setdefault((res.kg_id if res.accepted and res.kg_id else add.code, match), ([], set()))
            if f not in occ:
                occ.append(f)
            ev.add(f"{s}|{add.code}")
            break
    return [_record(anchor, "measurement_phenotype", key, occ, a.encounters, relation_type="SNOMED_reading",
                    direction="disease->measurement", match=match, source="SNOMED CT", source_ids=tuple(sorted(ev)),
                    evidence_class="terminology_definition",
                    evidence=tuple(f"SNOMED CT: recorded disease {_fsn(src, e.split('|')[0])} "
                                   f"{READING_WORDS[match]} "
                                   f"the reading {_fsn(src, e.split('|')[1])} of the recorded value, which agrees with its "
                                   "normative bucket" for e in sorted(ev)),
                    qualifies=True, definitional=match != "reading_is_a_disease")
            for (key, match), (occ, ev) in sorted(found.items())]


def finding_condition_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """A recorded symptom or finding Condition related to the recorded disease by SNOMED CT: a defining attribute of
    either concept naming the other exactly (``due to``, ``after``, ``associated with``, ``has definitional
    manifestation``), or one a kind of the other in the inferred hierarchy. A ``due to`` / ``after`` whose dependent is
    recorded only in stays before its cause is contextual (as for two diseases)."""
    cm, h = src.concept_model, src.hierarchy
    if cm is None or h is None or not anchor.snomed:
        return []
    attrs = src.policy.section("snomed_finding_condition")["attributes"]
    starts = {k: e.start for k, e in a.encounters.items()}
    own = {f.fact_id for f in anchor.facts}
    grouped: dict[tuple[AttributeKind, str], tuple[list[Fact], list[tuple]]] = {}
    for f, cls, res in a.conditions:
        if cls not in ("symptom", "finding") or f.fact_id in own:
            continue
        kind: AttributeKind = "symptom" if cls == "symptom" else "condition_phenotype"
        for o in sorted({c for c, _ in src_codes(f, a)}):
            for s in sorted(anchor.snomed):
                hits = [(f"SNOMED_{n}", "disease->finding", f"{s} {t} {o}") for t, n in sorted(attrs.items())
                        if o in cm.values(s, t)]
                hits += [(f"SNOMED_{n}", "finding->disease", f"{o} {t} {s}") for t, n in sorted(attrs.items())
                         if s in cm.values(o, t)]
                if o in h.ancestors(s):
                    hits.append(("SNOMED_is_a", "disease->finding", f"{s} is_a {o}"))
                elif s in h.ancestors(o):
                    hits.append(("SNOMED_is_a", "finding->disease", f"{o} is_a {s}"))
                for hit in hits:
                    occ, found = grouped.setdefault((kind, res.kg_id if res.accepted and res.kg_id else o), ([], []))
                    if f not in occ:
                        occ.append(f)
                    if hit not in found:
                        found.append(hit)
    out = []
    for (kind, key), (occ, found) in sorted(grouped.items()):
        for rtype, direction, sid in found:
            dependent_first = rtype in ("SNOMED_due_to", "SNOMED_after") and (
                stays_before(anchor.facts, occ, starts) if direction == "disease->finding"
                else stays_before(occ, anchor.facts, starts))
            a_, t_, b_ = sid.split(" ")
            out.append(_record(anchor, kind, key, occ, a.encounters, relation_type=rtype, direction=direction,
                               match="exact", source="SNOMED CT", source_ids=(sid,),
                               evidence_class="not_qualifying" if dependent_first else "terminology_definition",
                               evidence=(f"SNOMED CT: {_fsn(src, a_)} {t_} {_fsn(src, b_)} (definition of the concepts, "
                                         "not a statement about this patient)",),
                               qualifies=not dependent_first, status="contextual" if dependent_first else "qualifying",
                               reason="the dependent is recorded only in stays that begin before its cause"
                               if dependent_first else ""))
    return out


def src_codes(f: Fact, a: Attributes) -> tuple[tuple[str, str], ...]:
    """The SNOMED CT codes that stand for a recorded symptom / finding Condition in reasoning."""
    return a.condition_codes.get(f.fact_id, ())


# --- contextual: SNOMED CT causative agent, KG parent indications, subsumed disease-disease definitions -------------
def causative_agent_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """The disease's SNOMED CT definition names a recorded medication ingredient as its causative agent (exact
    concept). Always contextual: a recorded medication is never read as a confirmed cause."""
    cm = src.concept_model
    if cm is None or not anchor.snomed:
        return []
    attr = src.policy.section("snomed_causative_agent")["attribute"]
    agents = {(c, v) for c in anchor.snomed for v in cm.values(c, attr)}
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        for ing in product.ingredients:
            for c, v in sorted(agents):
                if ing.code == v:
                    out.append(_record(anchor, "medication", key, occ, a.encounters,
                                       relation_type="SNOMED_causative_agent", direction="substance->disease",
                                       match="exact", source="SNOMED CT", source_ids=(f"{c} {attr} {v}",),
                                       evidence_class="not_qualifying", ingredient=ing.code,
                                       ingredient_scope=product.scope,
                                       evidence=(f"SNOMED CT: {_fsn(src, c)} --causative agent--> {_fsn(src, v)}",),
                                       qualifies=False, status="contextual",
                                       reason="definitional causative agent; the recorded medication is not a "
                                              "confirmed cause"))
    return out


def _anatomical_grouping(code: str, src: Sources) -> bool:
    """Sufficiently defined by a finding site (and nothing else): "disorder of <place>", not a clinical condition."""
    cm = src.concept_model
    if cm is None or code in cm.primitive:
        return False
    site = set(src.policy.section("broader_parent_relation")["anatomical_grouping"]["attributes"])
    kinds = {t for t, _, _ in cm.defining(code)}
    return bool(kinds) and kinds <= site


def _unstated_etiology(code: str, parent: str, src: Sources) -> bool:
    """Whether ``code``'s definition names a causative organism that ``parent``'s definition does not."""
    cm, h = src.concept_model, src.hierarchy
    if cm is None or h is None:
        return False
    pol = src.policy.section("broader_parent_relation")["etiology"]
    tags = set(pol["semantic_tags"])
    agents = {v for v in cm.values(code, pol["attribute"]) if h.semantic_tag(v) in tags}
    return bool(agents - cm.values(parent, pol["attribute"]))


def _direct_parents(anchor: Anchor, src: Sources) -> tuple[frozenset[str], dict[str, str]]:
    """UMLS concepts of the SNOMED CT direct is-a parents of the disease's own SNOMED CT codes (RF2 inferred
    hierarchy; ICD classification hierarchies are never used): (concepts whose statements may apply, concept -> why
    not, for the others)."""
    h, U = src.hierarchy, src.umls
    if h is None or U is None:
        return frozenset(), {}
    clinical: set[str] = set()
    blocked: dict[str, str] = {}
    for code in sorted(anchor.snomed):
        for p in sorted(h.parents(code)):
            why = (GROUPING_REASON if _anatomical_grouping(p, src)
                   else ETIOLOGY_REASON if _unstated_etiology(code, p, src) else "")
            for cui in U.cuis("SNOMEDCT_US", p):
                if why:
                    blocked[cui] = why
                else:
                    clinical.add(cui)
    return frozenset(clinical), {c: w for c, w in blocked.items() if c not in clinical}


GROUPING_REASON = "the SNOMED CT parent is an anatomical grouping, not a clinical condition"
ETIOLOGY_REASON = "the recorded disease names a causative organism that the SNOMED CT parent does not"


def _contraindicated(anchor: Anchor, product: Product, a: Attributes, src: Sources) -> str:
    """Why a broader statement must not be applied: some ingredient is contraindicated for the recorded disease
    itself (knowledge graph row on its node, or MED-RT on its concepts). "" when nothing says so."""
    relation = src.policy.section("broader_parent_relation")["contraindication_relation"]
    relas = set(src.policy.section("medrt_relation")["contraindication_relas"])
    for ing in product.ingredients:
        if src.kg is not None and anchor.kg_id and ing.kg_id and ing.accepted:
            if any(r.relation == relation for r in src.kg.drug_disease(ing.kg_id, anchor.kg_id)):
                return f"{ing.kg_id} is contraindicated for {anchor.kg_id}"
        if src.umls is not None and ing.code and _medrt_hits(disease_concepts(anchor, src), ing, a, src, relas)[0]:
            return f"MED-RT contraindicates {ing.code} for the recorded disease"
    return ""


def _kg_node_concepts(src: Sources, node_id: str) -> frozenset[str]:
    node = src.kg.node(node_id) if src.kg is not None else None
    return frozenset(node.umls_cuis) if node is not None else frozenset()


def parent_indication_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """An approved indication stated for a direct KG parent of the disease's node. Qualifies as broader support only
    when SNOMED CT states that same parent is a direct is-a parent of the recorded disease and no ingredient is
    contraindicated for the disease itself; otherwise contextual (``kidney disease``, ``genetic disorder``)."""
    if src.kg is None or anchor.kg_id is None:
        return []
    ups, blocked = _direct_parents(anchor, src)
    parents = src.kg.disease_parents(anchor.kg_id)
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        drugs = frozenset(i.kg_id for i in product.ingredients if i.accepted and i.kg_id)
        against = None
        for ing in product.ingredients:
            if not (ing.accepted and ing.kg_id and ing.code):
                continue
            for par in parents:
                for assoc in src.kg.drug_disease(ing.kg_id, par):
                    if assoc.relation != "INDICATION" or not approved_indication(assoc, src.policy, src.kg, drugs)[0]:
                        continue
                    concepts = _kg_node_concepts(src, par)
                    verified = bool(concepts & ups)
                    if against is None:
                        against = _contraindicated(anchor, product, a, src)
                    status: Status = "rejected" if against else "qualifying" if verified else "contextual"
                    why = next((blocked[c] for c in sorted(concepts & set(blocked))), None)
                    reason = (against if against else "" if verified else why or
                              "SNOMED CT does not state the parent as a direct is-a parent of the recorded disease")
                    name = getattr(src.kg.node(par), "name", None) or par
                    out.append(_record(
                        anchor, "medication", key, occ, a.encounters,
                        relation_type="INDICATION_broader_parent" if verified else "INDICATION_kg_parent",
                        direction="drug->parent_disease", match=f"kg_parent:{par}", source="OptimusKG",
                        source_ids=(f"drug_disease_row:{assoc.row}", f"dis_dis_parent:{par}->{anchor.kg_id}"),
                        evidence_class="broader_external" if status == "qualifying" else "not_qualifying",
                        ingredient=ing.code, ingredient_scope=product.scope,
                        evidence=(f"approved indication of {ing.kg_id} for {par} ({name}), a broader parent of "
                                  f"{anchor.kg_id}" + ("; SNOMED CT direct is-a parent" if verified else ""),),
                        qualifies=status == "qualifying", status=status, reason=reason))
    return out


def parent_medrt_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """MED-RT may_treat / may_prevent stated for a SNOMED CT direct is-a parent of the recorded disease: broader
    support, unless the ingredient is contraindicated for the recorded disease itself."""
    if src.umls is None:
        return []
    clinical, blocked = _direct_parents(anchor, src)
    ups = set(clinical | set(blocked)) - anchor.cuis
    if not ups:
        return []
    relas = set(src.policy.section("medrt_relation")["relas"])
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        for ing in product.ingredients:
            if not ing.code:
                continue
            hits, via = _medrt_hits(ups, ing, a, src, relas)
            if not hits:
                continue
            against = _contraindicated(anchor, product, a, src)
            for rela, i, d in sorted(hits):
                why = blocked.get(d, "")
                status: Status = "rejected" if against else "contextual" if why else "qualifying"
                out.append(_record(
                    anchor, "medication", key, occ, a.encounters, relation_type=f"MEDRT_{rela}_broader_parent",
                    direction="drug->parent_disease", match=f"snomed_direct_parent:{d};{via}", source="UMLS MED-RT",
                    source_ids=(f"mrrel:{i}->{d}:{rela}",),
                    evidence_class="broader_external" if status == "qualifying" else "not_qualifying", ingredient=ing.code,
                    ingredient_scope=product.scope,
                    evidence=(f"MED-RT {rela}: drug concept {i} -> {d}, a SNOMED CT direct is-a parent of the "
                              "recorded disease (broader than the diagnosis)",),
                    qualifies=status == "qualifying", status=status,
                    reason=against or why))
    return out


def snomed_parent_node_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """A disease with no node of its own, but a SNOMED CT direct is-a parent that has one: that node's approved
    indications are kept as **contextual** evidence only. A disease is never resolved to an ancestor for
    qualification."""
    if src.kg is None or anchor.kg_id is not None:
        return []
    clinical, blocked = _direct_parents(anchor, src)
    nodes = sorted({n for c in clinical | set(blocked) for n in src.kg.nodes_by_cui(c)
                    if "disease" in getattr(src.kg.node(n), "kinds", ())})
    out = []
    for key, (product, occ) in sorted(a.products.items()):
        drugs = frozenset(i.kg_id for i in product.ingredients if i.accepted and i.kg_id)
        for ing in product.ingredients:
            if not (ing.accepted and ing.kg_id and ing.code):
                continue
            for n in nodes:
                for assoc in src.kg.drug_disease(ing.kg_id, n):
                    if assoc.relation != "INDICATION" or not approved_indication(assoc, src.policy, src.kg, drugs)[0]:
                        continue
                    out.append(_record(
                        anchor, "medication", key, occ, a.encounters, relation_type="INDICATION_snomed_parent_node",
                        direction="drug->parent_disease", match=f"snomed_parent_node:{n}", source="OptimusKG",
                        source_ids=(f"drug_disease_row:{assoc.row}",), evidence_class="not_qualifying",
                        ingredient=ing.code, ingredient_scope=product.scope,
                        evidence=(f"approved indication of {ing.kg_id} for {n}, the node of a SNOMED CT parent",),
                        qualifies=False, status="contextual",
                        reason="the recorded disease has no node of its own; an ancestor's evidence never qualifies"))
    return out


def subsumed_disease_relations(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """R4 attributes whose value subsumes another recorded disease (the other disease is a descendant of the value,
    not the value itself). Contextual: compatible with the definition, not a statement about this patient."""
    cm, h = src.concept_model, src.hierarchy
    if cm is None or h is None or not anchor.snomed:
        return []
    attrs = src.policy.section("snomed_disease_disease")["attributes"]
    out = []
    for oc, occ in sorted(_other_diseases(anchor, a).items()):
        for attr_id, name in sorted(attrs.items()):
            hits = sorted({(s, v, oc) for s in anchor.snomed for v in cm.values(s, attr_id)
                           if oc != v and v in h.ancestors(oc)})
            for s_, v, o in hits:
                out.append(_record(anchor, "disease", oc, occ, a.encounters, relation_type=f"SNOMED_{name}_subsumed",
                                   direction="disease->other_disease", match="other_disease_descendant_of_value",
                                   source="SNOMED CT", source_ids=(f"{s_} {attr_id} {v} >= {o}",),
                                   evidence_class="not_qualifying",
                                   evidence=(f"SNOMED CT: {_fsn(src, s_)} --{name}--> {_fsn(src, v)}, which subsumes "
                                             f"recorded {_fsn(src, o)}",),
                                   qualifies=False, status="contextual",
                                   reason="definition-compatible only: the value subsumes the recorded disease"))
    return out


EXTRACTORS = (phenotype_relations, indication_relations, medrt_relations, disease_disease_relations,
              disease_hierarchy_relations, procedure_relations, measurement_relations, hpo_equivalent_relations,
              reading_relations, finding_condition_relations, parent_indication_relations,
              parent_medrt_relations, causative_agent_relations, snomed_parent_node_relations,
              subsumed_disease_relations)


def relations_for(anchor: Anchor, a: Attributes, src: Sources) -> list[RelationRecord]:
    """Every R1-R5 relation record of one anchor, in a deterministic order; duplicates (same id) dropped."""
    seen: dict[str, RelationRecord] = {}
    for extract in EXTRACTORS:
        for r in extract(anchor, a, src):
            seen.setdefault(r.relation_id, r)
    return sorted(seen.values(), key=lambda r: (r.attribute_kind, r.attribute_key, r.relation_type, r.relation_id))

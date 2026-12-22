"""Stage 3, motif identification over one patient's longitudinal record, by relationship matching.

Steps, for one patient, all stays together (the patient is the unit, not the stay):

1. **Evidence.** Every numeric Observation is bucketed (``semgen.bucketing.normative``: below / within / above its
   reference interval, nothing more); every Condition is classified and resolved
   (``semgen.terminology.reconciliation``); every derived finding and every medication ingredient is resolved. Only an
   ``exact`` or ``equivalent`` mapping identifies a recorded concept with a knowledge node.
2. **Anchors.** Every Condition classed ``disease`` is a recorded disease. Diagnosis facts that resolve to the same
   accepted KG disease node form one anchor (``KG:<node>``); a disease without an accepted node keeps its own concept
   (``UMLS:<cuis>``, else ``CODE:<codes>``) and is still an anchor: it may match through record-code relations.
3. **Relationship matching.** ``semgen.identification.relations`` matches each anchor with the patient's other recorded
   attributes through the eligible knowledge relationships. A relation is ``matched`` or kept unmatched with a concise
   reason.
4. **Coverage.** An anchor with at least one matched attribute (phenotype, medication, measurement, procedure) is
   matched and becomes one motif; every other anchor is reported as unmatched with its coverage reason. Nothing is
   ranked, judged or grouped.

Every Condition gets one ``DiagnosisAssessment`` with exactly one outcome.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Literal

from semgen.bucketing.normative import Bucket, bucket
from semgen.bucketing.refrange import MayoSource
from semgen.identification.motif_id import motif_id_of
from semgen.identification.relations import (
    Anchor,
    Attributes,
    Product,
    RelationRecord,
    Sources,
    anchor_label,
    relations_for,
)
from semgen.ingestion.derived import DerivedStatus, resolve
from semgen.ingestion.fhir import Fact, Record
from semgen.model import Subject, _Frozen
from semgen.terminology.finding_check import reconcile_findings
from semgen.terminology.reconciliation import ClassifiedCondition, Resolution, Terminology

PHENOTYPE_CONDITION_CLASSES = ("disease", "symptom", "finding")


class DiagnosisAssessment(_Frozen):
    patient_id: str
    fact_id: str
    stay_id: str | None
    condition_class: str
    class_evidence: tuple[str, ...]
    disease: Resolution
    phenotype: Resolution | None = None
    disease_key: str | None = None
    outcome: Literal["matched", "unmatched", "not_a_disease"]
    reason: str = ""


CandidateStatus = Literal["matched", "unmatched"]


class Candidate(_Frozen):
    """One recorded disease of one patient (every diagnosis fact resolved to it) and its coverage: matched when at
    least one recorded attribute is related to it by an eligible knowledge relationship (it is then one motif)."""

    patient_id: str
    disease_key: str
    disease_kg_id: str | None
    disease_label: str                    # the KG node's name, else the recorded diagnosis wording
    disease_mapping: str
    diagnosis_fact_ids: tuple[str, ...]
    status: CandidateStatus
    matched_by_kind: dict[str, int]       # attribute kind -> matched relation records
    unsupported: dict[str, int]           # reason -> unmatched relation records (knowledge that does not support)
    coverage_reason: str = ""             # why an unmatched anchor has no motif
    motif_id: str | None = None


@dataclass(frozen=True)
class IdentificationResult:
    patient_id: str
    anchors: tuple[Anchor, ...]
    candidates: tuple[Candidate, ...]           # one per anchor, same order
    finding_checks: dict[str, str]              # HDS finding fact id -> agreement with the normative bucket
    derived: tuple[DerivedStatus, ...]          # every derived statement with its status and support
    relations: tuple[RelationRecord, ...]
    diagnoses: tuple[DiagnosisAssessment, ...]
    mappings: tuple[Resolution, ...]            # conditions, distinct findings and distinct ingredients
    buckets: dict[str, Bucket]
    attributes: Attributes
    record: Record

    @property
    def matched(self) -> tuple[str, ...]:
        """The disease keys that anchor a motif."""
        return tuple(c.disease_key for c in self.candidates if c.status == "matched")


def _record_key(t: Terminology, f: Fact) -> str:
    """A disease without an accepted KG node: its one UMLS concept, else (none, or several candidate concepts) the
    recorded clinical code itself."""
    codes = t.record_codes(f)
    if (one := t.concept(codes)) is not None:
        return f"UMLS:{one}"
    return "CODE:" + "+".join(f"{s}|{c}" for s, c in codes) if codes else f"FACT:{f.fact_id}"


def _one_ingredient(found: list[Resolution]) -> Resolution:
    """The resolution that stands for one canonical ingredient across its recorded occurrences: the accepted one when
    every accepted occurrence names the same drug node; none when they disagree (never picked)."""
    ordered = sorted(found, key=lambda r: (not r.accepted, r.code or "", r.kg_id or ""))
    accepted = {r.kg_id for r in found if r.accepted}
    if len(accepted) > 1:
        return ordered[0].model_copy(update={"kg_id": None, "accepted": False, "relation": "ambiguous",
                                             "reason": "occurrences name different drug nodes"})
    return ordered[0]


def _ingredient_sets(medications: list[tuple[Fact, tuple[Resolution, ...]]], ing_cuis: dict[str, frozenset[str]],
                     terms: Terminology) -> dict[str, tuple[Product, list[Fact]]]:
    """Record normalization (not aggregation): medication records with the same canonical ingredient set are one
    attribute. An ingredient's identity is the UMLS concept of its SNOMED CT substance (verified synonymy), else the
    code; salts, esters and combinations with another set stay apart. Every product representation and event is kept."""
    def identity(code: str) -> str:
        cuis = ing_cuis.get(code, frozenset())
        return next(iter(cuis)) if cuis else code

    groups: dict[str, list[tuple[Fact, tuple[Resolution, ...]]]] = defaultdict(list)
    for f, ings in medications:
        groups["ing:" + "+".join(sorted({identity(r.code or "") for r in ings}))].append((f, ings))
    out: dict[str, tuple[Product, list[Fact]]] = {}
    for key, members in sorted(groups.items()):
        by_identity: dict[str, list[Resolution]] = defaultdict(list)
        reps: dict[tuple, dict] = {}
        for f, ings in members:
            for r in ings:
                by_identity[identity(r.code or "")].append(r)
            codes = tuple(sorted(f"{c.system}|{c.code}" for c in f.raw_codings))
            text = f.text or next((c.display for c in f.raw_codings if c.display), None)
            rep = reps.setdefault((codes, text or ""), {"codes": list(codes), "text": text,
                                                        "ingredient_codes": set(), "events": 0})
            rep["ingredient_codes"] |= {r.code for r in ings if r.code}
            rep["events"] += 1
        ingredients = tuple(sorted((_one_ingredient(v) for v in by_identity.values()), key=lambda r: r.code or ""))
        representations = tuple({**v, "ingredient_codes": sorted(v["ingredient_codes"])} for _, v in sorted(reps.items()))
        label = " + ".join(terms.name(r.code) or r.code or "?" for r in ingredients)
        codes = tuple(sorted({c for rep in representations for c in rep["codes"]}))
        out[key] = (Product(key, label, codes, ingredients, representations), [f for f, _ in members])
    return out


def identify(record: Record, terms: Terminology, src: Sources, *, mayo: MayoSource | None = None,
             subject: Subject | None = None) -> IdentificationResult:
    facts = record.facts
    buckets = {f.fact_id: bucket(f, subject=subject, mayo=mayo) for f in facts
               if f.kind == "observation" and f.value is not None}
    classes: dict[str, ClassifiedCondition] = {}
    disease_res: dict[str, Resolution] = {}
    phen_res: dict[str, Resolution] = {}
    for f in facts:
        if f.kind == "condition":
            classes[f.fact_id] = terms.classify(f)
            disease_res[f.fact_id] = terms.resolve_condition(f, "disease")
            phen_res[f.fact_id] = terms.resolve_condition(f, "phenotype")
    findings: list[tuple[Fact, Resolution, str | None]] = []
    mappings: dict[tuple[str, str], Resolution] = {}
    checks = reconcile_findings(record, buckets, src.concept_model, src.policy)
    for f in facts:
        if f.kind == "finding":
            res = terms.resolve_finding(f)
            b = buckets.get(f.source_ref)
            # a finding whose direction contradicts the observation's own bucket supports nothing (kept, marked)
            findings.append((f, res, b.bucket if b and checks[f.fact_id] != "conflicts_direction" else None))
            mappings.setdefault(("phenotype", res.code or f.fact_id), res)
    medications: list[tuple[Fact, tuple[Resolution, ...]]] = []
    ing_cuis: dict[str, frozenset[str]] = {}
    for f in facts:
        if f.kind != "medication":
            continue
        ings = terms.resolve_ingredients(f)
        if not ings:
            continue
        medications.append((f, ings))
        for r in ings:
            mappings.setdefault(("drug", r.code or ""), r)
            if r.code and r.code not in ing_cuis:   # every ingredient: MED-RT does not need the KG drug node
                one = terms.concept((("SNOMEDCT_US", r.code),))
                ing_cuis[r.code] = frozenset({one}) if one else frozenset()
    products = _ingredient_sets(medications, ing_cuis, terms)
    procedures: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        if f.kind == "procedure":
            for code, _rel in terms.snomed_codes(f):
                procedures[code].append(f)
    conditions = [f for f in facts if f.kind == "condition"]
    attrs = Attributes(
        findings=findings,
        conditions=[(f, classes[f.fact_id].condition_class, phen_res[f.fact_id]) for f in conditions
                    if classes[f.fact_id].condition_class in PHENOTYPE_CONDITION_CLASSES],
        diseases=[(f, tuple(c for c, _ in terms.snomed_codes(f))) for f in conditions
                  if classes[f.fact_id].condition_class == "disease"],
        products=products, ingredient_cuis=ing_cuis, procedures=dict(procedures),
        encounters=record.encounters, finding_checks=checks,
        disease_nodes={f.fact_id: r.kg_id for f in conditions if classes[f.fact_id].condition_class == "disease"
                       if (r := disease_res[f.fact_id]).accepted and r.kg_id})

    diseases_ = [f for f in conditions if classes[f.fact_id].condition_class == "disease"]
    groups: dict[str, list[Fact]] = defaultdict(list)
    keys: dict[str, str] = {}
    for f in diseases_:
        r = disease_res[f.fact_id]
        keys[f.fact_id] = f"KG:{r.kg_id}" if r.accepted and r.kg_id else _record_key(terms, f)
        groups[keys[f.fact_id]].append(f)
    anchors = []
    for key, fs in sorted(groups.items()):
        kg_id = key[3:].split("|", 1)[0] if key.startswith("KG:") else None
        maps = sorted({disease_res[f.fact_id].relation for f in fs}) if kg_id else ["record_code"]
        record_cuis = {cui for f in fs if (cui := terms.concept(terms.record_codes(f))) is not None}
        cuis = set(record_cuis)
        if kg_id and terms.kg is not None:
            node = terms.kg.node(kg_id)
            cuis |= set(node.umls_cuis if node else ())
        snomed = {c for f in fs for c, _ in terms.snomed_codes(f)}
        anchors.append(Anchor(record.patient_id, key, kg_id, "+".join(maps), sorted(fs, key=lambda f: f.fact_id),
                              snomed, cuis, record_cuis))
    relations = [r for a in anchors for r in relations_for(a, attrs, src)]
    matched_kinds: dict[str, Counter[str]] = defaultdict(Counter)
    unsupported: dict[str, Counter[str]] = defaultdict(Counter)
    for rel in relations:
        if rel.matched and rel.attribute_kind != "disease":
            matched_kinds[rel.disease_key][rel.attribute_kind] += 1
        elif not rel.matched:
            unsupported[rel.disease_key][rel.reason] += 1
    broader = {f.fact_id for f in diseases_ if disease_res[f.fact_id].relation == "kg_broader"}

    def coverage(a: Anchor) -> str:
        if matched_kinds.get(a.key):
            return ""
        if unsupported.get(a.key):
            return "knowledge relations exist but none supports a match"
        if any(f.fact_id in broader for f in a.facts):
            return "mapped only to a broader disease node, which is not an identity"
        if a.kg_id is None and not a.snomed and not a.cuis:
            return "no concept resolution for the recorded diagnosis"
        return "no recorded attribute is related to it by an eligible knowledge relationship"
    label_of = {a.key: anchor_label(a, terms) for a in anchors}
    candidates = tuple(Candidate(
        patient_id=record.patient_id, disease_key=a.key, disease_kg_id=a.kg_id, disease_label=label_of[a.key],
        disease_mapping=a.mapping, diagnosis_fact_ids=tuple(f.fact_id for f in a.facts),
        status="matched" if matched_kinds.get(a.key) else "unmatched",
        matched_by_kind=dict(sorted(matched_kinds.get(a.key, {}).items())),
        unsupported=dict(sorted(unsupported.get(a.key, {}).items())), coverage_reason=coverage(a),
        motif_id=motif_id_of(record.patient_id, a.key) if matched_kinds.get(a.key) else None) for a in anchors)
    status_of = {c.disease_key: c.status for c in candidates}
    diagnoses = []
    for f in conditions:
        c, dk = classes[f.fact_id], keys.get(f.fact_id)
        outcome: Literal["matched", "unmatched", "not_a_disease"]
        if dk is None:
            outcome, reason = "not_a_disease", f"condition class {c.condition_class}"
        else:
            outcome = status_of[dk]
            reason = next(x.coverage_reason for x in candidates if x.disease_key == dk)
        diagnoses.append(DiagnosisAssessment(
            patient_id=record.patient_id, fact_id=f.fact_id, stay_id=f.stay_id, condition_class=c.condition_class,
            class_evidence=c.evidence, disease=disease_res[f.fact_id], phenotype=phen_res[f.fact_id],
            disease_key=dk, outcome=outcome, reason=reason))
        mappings.setdefault(("disease", f.fact_id), disease_res[f.fact_id])
        if phen_res[f.fact_id].kg_id:
            mappings.setdefault(("phenotype_condition", f.fact_id), phen_res[f.fact_id])
    return IdentificationResult(
        patient_id=record.patient_id, anchors=tuple(anchors), candidates=candidates, finding_checks=checks,
        derived=resolve(record), relations=tuple(relations),
        diagnoses=tuple(sorted(diagnoses, key=lambda d: d.fact_id)),
        mappings=tuple(v for _, v in sorted(mappings.items())), buckets=buckets, attributes=attrs, record=record)

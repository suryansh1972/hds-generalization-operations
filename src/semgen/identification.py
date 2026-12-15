"""Disease-centred motif identification over one patient's longitudinal record.

Steps, for one patient, all stays together (the patient is the unit, not the stay):

1. **Evidence.** Every numeric Observation is bucketed (``semgen.bucketing``); every Condition is classified and
   resolved (``semgen.terminology``); every derived finding and every medication ingredient is resolved.
2. **Anchors.** Every Condition classed ``disease`` is a recorded disease. Diagnosis facts that resolve to the same
   accepted KG disease node form one anchor (``KG:<node>``); a disease without an accepted node keeps its own concept
   (``UMLS:<cuis>``, else ``CODE:<codes>``) and is still an anchor: it may qualify through record-code relations.
3. **Relations.** ``semgen.relations`` extracts the R1-R5 relations of each anchor with the patient's other attributes.
4. **Qualification.** Every anchor is a candidate with one status: ``qualified`` (at least one qualifying relation
   with patient-recorded evidence), ``contextual_only`` (contextual relations only) or ``isolated`` (no qualifying or
   contextual relation; rejected and unresolved records are kept with their reasons). There is no ranking and no
   primary disease.
5. **Grouping** (``semgen.grouping``). Directed SNOMED CT dependencies between recorded diseases decide which
   qualified candidates share a motif: a dependent disease is represented in the motifs of its causes; every qualified
   candidate is in at least one motif (``Candidate.anchor_of`` / ``related_in``).

Every Condition gets one ``DiagnosisAssessment`` with exactly one outcome.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from semgen.bucketing import Bucket, bucket
from semgen.derived import DerivedStatus, reconcile_findings, resolve
from semgen.fhir import Fact, Record
from semgen.grouping import Dependency, Plan, dependencies, motif_id_of, plan, unsupported_links
from semgen.model import Subject, _Frozen
from semgen.refrange import OUT_OF_RANGE, MayoSource
from semgen.relations import (
    Anchor,
    Attributes,
    Product,
    RelationRecord,
    Sources,
    anchor_label,
    relations_for,
)
from semgen.terminology import ClassifiedCondition, Resolution, Terminology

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
    outcome: Literal["qualified", "contextual_only", "isolated", "not_a_disease"]
    reason: str = ""


CandidateStatus = Literal["qualified", "contextual_only", "isolated"]


class Candidate(_Frozen):
    """One recorded disease of one patient (every diagnosis fact resolved to it) and its qualification status."""

    patient_id: str
    disease_key: str
    disease_kg_id: str | None
    disease_label: str                    # the KG node's name, else the recorded diagnosis wording
    disease_mapping: str
    diagnosis_fact_ids: tuple[str, ...]
    status: CandidateStatus
    relations_by_status: dict[str, int]
    anchor_of: tuple[str, ...] = ()       # motif ids this disease anchors
    related_in: tuple[str, ...] = ()      # motif ids that hold it as a related (dependent) disease


@dataclass(frozen=True)
class IdentificationResult:
    patient_id: str
    anchors: tuple[Anchor, ...]
    qualifying: tuple[str, ...]                 # disease keys with at least one qualifying relation
    candidates: tuple[Candidate, ...]           # one per anchor, same order
    plans: tuple[Plan, ...]                     # the motifs: anchor, related diseases, dependencies
    dependencies: tuple[Dependency, ...]        # every directed dependency among the recorded diseases
    recorded: dict[str, dict[str, tuple[str, ...]]]   # KG concepts recorded for the patient: kind -> id -> labels
    recorded_stays: dict[str, dict[str, tuple[str, ...]]]   # the same concepts -> the stays that record them
    finding_checks: dict[str, str]                          # HDS finding fact id -> agreement with the normative bucket
    derived: tuple[DerivedStatus, ...]                      # every derived statement with its status and support
    held_by: dict[str, dict[str, tuple[str, ...]]]          # the same concepts -> the motifs that hold them as members
    recorded_cuis: dict[str, tuple[str, ...]]               # UMLS concept of a recorded disease -> its labels
    recorded_cui_stays: dict[str, tuple[str, ...]]          # the same concepts -> the stays that record them
    exposures: dict[str, tuple[tuple[str, str | None, str | None], ...]]   # drug -> administrations (start, end, stay)
    medication_records: dict[str, dict[str, int]]           # drug -> record counts by FHIR resource type
    relations: tuple[RelationRecord, ...]
    diagnoses: tuple[DiagnosisAssessment, ...]
    mappings: tuple[Resolution, ...]            # conditions, distinct findings and distinct ingredients
    buckets: dict[str, Bucket]
    attributes: Attributes
    record: Record


def _record_key(t: Terminology, f: Fact) -> str:
    """A disease without an accepted KG node: its one UMLS concept, else (none, or several candidate concepts) the
    recorded clinical code itself."""
    codes = t.record_codes(f)
    if (one := t.concept(codes)) is not None:
        return f"UMLS:{one}"
    return "CODE:" + "+".join(f"{s}|{c}" for s, c in codes) if codes else f"FACT:{f.fact_id}"


def _broader_by_node(terms: Terminology, f: Fact, res: Resolution) -> dict[str, str]:
    """HDS codes of a diagnosis that UMLS could not compare with the record concept (``unconfirmed``: UMLS lists no
    SNOMED CT code for it) but that name the concept of the disease node already accepted as ``kg_broader`` (UMLS
    states that node's concept a parent / broader concept of the record's). Such a code is verified broader by the same
    evidence that accepted the node: the diagnosis is a kind of it, nothing more (never equivalence or definitions)."""
    if not (res.accepted and res.relation == "kg_broader" and res.kg_id and terms.kg is not None):
        return {}
    node = terms.kg.node(res.kg_id)
    concepts = set(node.umls_cuis if node else ())
    return {a.code: res.kg_id for a in terms.assess_codes(f) if a.relation == "unconfirmed"
            and (named := terms.cuis((("SNOMEDCT_US", a.code),))) and named <= concepts}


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
        condition_codes={f.fact_id: terms.snomed_codes(f) for f in conditions
                         if classes[f.fact_id].condition_class in ("symptom", "finding")})

    diseases_ = [f for f in conditions if classes[f.fact_id].condition_class == "disease"]
    concepts_of: dict[str, set[str]] = defaultdict(set)        # KG node -> the record concepts mapped to it
    for f in diseases_:
        r = disease_res[f.fact_id]
        if r.accepted and r.kg_id:
            concepts_of[r.kg_id].add(_record_key(terms, f))
    groups: dict[str, list[Fact]] = defaultdict(list)
    keys: dict[str, str] = {}
    for f in diseases_:
        r = disease_res[f.fact_id]
        if not r.accepted:
            keys[f.fact_id] = _record_key(terms, f)
        elif r.relation == "kg_broader" and len(concepts_of[r.kg_id or ""]) > 1:
            # a broader node never makes two different diagnoses one: each keeps its own identity under the node
            keys[f.fact_id] = f"KG:{r.kg_id}|{_record_key(terms, f)}"
        else:
            keys[f.fact_id] = f"KG:{r.kg_id}"
        groups[keys[f.fact_id]].append(f)
    anchors = []
    for key, fs in sorted(groups.items()):
        kg_id = key[3:].split("|", 1)[0] if key.startswith("KG:") else None
        maps = sorted({disease_res[f.fact_id].relation for f in fs}) if kg_id else ["record_code"]
        cuis = {cui for f in fs if (cui := terms.concept(terms.record_codes(f))) is not None}
        if kg_id and terms.kg is not None and {"exact", "equivalent"} & set(maps):
            node = terms.kg.node(kg_id)
            cuis |= set(node.umls_cuis if node else ())
        snomed = {c for f in fs for c, _ in terms.snomed_codes(f)}
        record_cuis = {cui for f in fs if (cui := terms.concept(terms.record_codes(f))) is not None}
        by_node = {c: n for f in fs for c, n in _broader_by_node(terms, f, disease_res[f.fact_id]).items()
                   if c not in snomed}
        anchors.append(Anchor(record.patient_id, key, kg_id, "+".join(maps), sorted(fs, key=lambda f: f.fact_id),
                              snomed, cuis, record_cuis,
                              broader=({c for f in fs for c in terms.broader_codes(f)} | set(by_node)) - snomed,
                              broader_by_node=by_node))
    relations = [r for a in anchors for r in relations_for(a, attrs, src)]
    qualifying = sorted({r.disease_key for r in relations if r.qualifies})
    supported = {r.disease_key for r in relations if r.qualifies and r.attribute_kind != "disease"}
    # A subtype / equivalence link alone, with nothing recorded behind it, is no pattern. Demoting one link can leave
    # another bare, so repeat to a fixpoint: every pass that continues demotes at least one relation, hence the bound.
    for _ in range(len(relations) + 1):
        deps = dependencies(anchors, relations)
        plans = plan(anchors, deps, supported)
        bare = unsupported_links(plans, supported)
        if not bare:
            break
        relations = [r.model_copy(update={
            "qualifies": False, "membership": False, "status": "contextual", "evidence_class": "not_qualifying",
            "reason": "no patient-grounded support in the group: a hierarchy alone is not a pattern"})
            if r.relation_id in bare else r for r in relations]
    by_status: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for rel in relations:
        by_status[rel.disease_key][rel.status] += 1

    def status_of(key: str) -> CandidateStatus:
        st = by_status.get(key, {})
        return "qualified" if st.get("qualifying") else "contextual_only" if st.get("contextual") else "isolated"
    anchor_of = {p.anchor: motif_id_of(record.patient_id, p.anchor) for p in plans}
    related_in: dict[str, list[str]] = defaultdict(list)
    for p in plans:
        for k in p.related:
            related_in[k].append(motif_id_of(record.patient_id, p.anchor))
    label_of = {a.key: anchor_label(a, terms) for a in anchors}
    candidates = tuple(Candidate(patient_id=record.patient_id, disease_key=a.key, disease_kg_id=a.kg_id,
                                 disease_label=label_of[a.key],
                                 disease_mapping=a.mapping, diagnosis_fact_ids=tuple(f.fact_id for f in a.facts),
                                 status=status_of(a.key), relations_by_status=dict(sorted(by_status[a.key].items())),
                                 anchor_of=(anchor_of[a.key],) if a.key in anchor_of else (),
                                 related_in=tuple(sorted(related_in.get(a.key, ()))))
                       for a in anchors)
    recorded: dict[str, dict[str, set[str]]] = {"disease": {}, "drug": {}, "phenotype": {}}
    stays_of: dict[str, dict[str, set[str]]] = {"disease": {}, "drug": {}, "phenotype": {}}

    def note(kind: str, kg_id: str, label: str, facts_: Iterable[Fact]) -> None:
        recorded[kind].setdefault(kg_id, set()).add(label)
        stays_of[kind].setdefault(kg_id, set()).update(f.stay_id for f in facts_ if f.stay_id)
    for a in anchors:
        if a.kg_id:
            note("disease", a.kg_id, label_of[a.key], a.facts)
    for _prod, (product, occ) in products.items():
        for i in product.ingredients:
            if i.accepted and i.kg_id:
                note("drug", i.kg_id, product.label, occ)
    for ff, res, bkt in findings:
        if res.accepted and res.kg_id and bkt in OUT_OF_RANGE:
            note("phenotype", res.kg_id, terms.name(res.kg_id) or res.kg_id, [ff])
    for cf, _cls, res in attrs.conditions:
        if res.accepted and res.kg_id:
            note("phenotype", res.kg_id, terms.fact_label(cf), [cf])
    cui_labels: dict[str, set[str]] = defaultdict(set)
    cui_stays: dict[str, set[str]] = defaultdict(set)
    for ca in anchors:                      # a recorded disease is also known by every UMLS concept it is verified to be
        for cui in ca.cuis:
            cui_labels[cui].add(label_of[ca.key])
            cui_stays[cui].update(f.stay_id for f in ca.facts if f.stay_id)
    exposure_of: dict[str, list[tuple[str, str | None, str | None]]] = defaultdict(list)
    records_of: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for _prod, (product, occ) in products.items():
        for ing_ in product.ingredients:
            if not (ing_.accepted and ing_.kg_id):
                continue
            for mf in occ:
                records_of[ing_.kg_id][mf.resource_type] += 1
                if mf.resource_type == "MedicationAdministration" and mf.time and mf.status not in (
                        "not-done", "entered-in-error"):          # only an actual administration is exposure
                    exposure_of[ing_.kg_id].append((mf.time, mf.end_time, mf.stay_id))
    held: dict[str, dict[str, set[str]]] = {"disease": {}, "drug": {}, "phenotype": {}}
    by_key = {a.key: a for a in anchors}
    for gp in plans:
        mid = motif_id_of(record.patient_id, gp.anchor)
        for k in gp.diseases:
            if by_key[k].kg_id:
                held["disease"].setdefault(by_key[k].kg_id or "", set()).add(mid)
        for rel in relations:
            if rel.disease_key not in gp.diseases or not rel.membership or rel.attribute_kind == "disease":
                continue
            if rel.attribute_kind == "medication" and rel.attribute_key in products:
                for ing in products[rel.attribute_key][0].ingredients:
                    if ing.accepted and ing.kg_id:
                        held["drug"].setdefault(ing.kg_id, set()).add(mid)
            elif rel.attribute_kind != "medication":
                held["phenotype"].setdefault(rel.attribute_key, set()).add(mid)
    diagnoses = []
    for f in conditions:
        c, dk = classes[f.fact_id], keys.get(f.fact_id)
        outcome: Literal["qualified", "contextual_only", "isolated", "not_a_disease"]
        if dk is None:
            outcome, reason = "not_a_disease", f"condition class {c.condition_class}"
        else:
            outcome = status_of(dk)
            st = by_status.get(dk, {})
            reason = "" if outcome == "qualified" else (
                ", ".join(f"{v} {n}" for n, v in sorted(st.items())) + " relation record(s)" if st
                else "no relation to any recorded attribute")
        diagnoses.append(DiagnosisAssessment(
            patient_id=record.patient_id, fact_id=f.fact_id, stay_id=f.stay_id, condition_class=c.condition_class,
            class_evidence=c.evidence, disease=disease_res[f.fact_id], phenotype=phen_res[f.fact_id],
            disease_key=dk, outcome=outcome, reason=reason))
        mappings.setdefault(("disease", f.fact_id), disease_res[f.fact_id])
        if phen_res[f.fact_id].kg_id:
            mappings.setdefault(("phenotype_condition", f.fact_id), phen_res[f.fact_id])
    return IdentificationResult(
        patient_id=record.patient_id, anchors=tuple(anchors), qualifying=tuple(qualifying), candidates=candidates,
        plans=tuple(plans), dependencies=tuple(deps),
        recorded={k: {i: tuple(sorted(v)) for i, v in d.items()} for k, d in recorded.items()},
        recorded_stays={k: {i: tuple(sorted(v)) for i, v in d.items()} for k, d in stays_of.items()},
        held_by={k: {i: tuple(sorted(v)) for i, v in d.items()} for k, d in held.items()},
        finding_checks=checks, derived=resolve(record),
        recorded_cuis={c: tuple(sorted(v)) for c, v in cui_labels.items()},
        recorded_cui_stays={c: tuple(sorted(v)) for c, v in cui_stays.items()},
        exposures={k: tuple(sorted(v, key=lambda e: (e[0], e[1] or "", e[2] or ""))) for k, v in exposure_of.items()},
        medication_records={k: dict(sorted(v.items())) for k, v in records_of.items()},
        relations=tuple(relations), diagnoses=tuple(sorted(diagnoses, key=lambda d: d.fact_id)),
        mappings=tuple(v for _, v in sorted(mappings.items())), buckets=buckets, attributes=attrs, record=record)

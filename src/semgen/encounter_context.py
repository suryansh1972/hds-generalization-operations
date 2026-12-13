"""Stage 5, recorded encounter context: what the record states in the encounters of a disease's diagnoses.

A supported motif (``semgen.construction``) holds only knowledge-supported members. The record also states what else
happened in the encounters where those diagnoses were made: other diagnoses, procedures, medication events,
measurements and the HDS readings of them. That is **recorded encounter membership**, never a clinical relationship:
it does not say that a drug treated, a procedure was for or a measurement confirmed the disease.

- **Scope.** For each diagnosis occurrence of the motif's diseases, its own encounter (``Condition.encounter``) and
  every encounter below it (``Encounter.partOf``, followed down). A diagnosis on a hospital admission therefore
  reaches its ICU and ward encounters; one on an emergency-department child encounter reaches only that encounter. An
  occurrence without an encounter, or whose encounter is not in the bundle, has no scope (listed, never inferred from
  time). A motif whose diagnoses are recorded in several stays has one scope per stay; stays stay distinct.
- **Once per patient.** The patient's events are listed once, by stay and encounter (``patient_context``,
  ``encounter_context.jsonl``). A motif or pattern names its scope encounters and counts what they hold
  (``scope_context``); it never copies the events.
- **Attribution classes** of an event in scope, in this order: ``motif_diagnosis`` (a diagnosis of the motif's own
  diseases), ``supported`` (the event is a knowledge-supported member of the motif), ``compatible`` (a contextual relation
  record of the motif's diseases names it: semantic compatibility without confirmed attribution), ``unresolved`` (an
  unresolved relation record names it), ``encounter_membership`` (recorded in the encounter, nothing more).
- **Context-only disease patterns** (``context_patterns``): a recorded disease that no supported motif holds keeps its
  identity, every diagnosis occurrence, its encounter context and why knowledge-supported qualification was
  unavailable. It is not a motif. A Condition that is not a disease (finding, symptom, situation ...), a disease
  recorded only with history / status codes, or one without a clinical code is an **unresolved clinical record**, never
  an anchor.

Nothing here changes identification, grouping, enrichment or attribute removal: the context is read after the motifs
are built, and no context event becomes a member, an edge or an enrichment seed.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from semgen.construction import PatientMotif
from semgen.fhir import Encounter, Fact
from semgen.grouping import _h
from semgen.identification import Candidate, IdentificationResult
from semgen.relations import Anchor, RelationRecord, anchor_label
from semgen.terminology import Terminology

CONTEXT_VERSION = "encounter-context-1"
KINDS = ("diagnosis", "procedure", "medication", "observation", "finding")
ATTRIBUTION = ("motif_diagnosis", "supported", "compatible", "unresolved", "encounter_membership")
BASIS = ("the encounters of the diagnosis occurrences (Condition.encounter) and every encounter below them "
         "(Encounter.partOf); recorded encounter membership, not a clinical relationship")
_KIND = {"condition": "diagnosis", "procedure": "procedure", "medication": "medication", "observation": "observation",
         "finding": "finding"}
_SUPPORTED_ROLES = ("attribute", "observation")      # knowledge-supported members and the observations behind them


def scopes(encounters: dict[str, Encounter]) -> dict[str, tuple[str, ...]]:
    """Encounter id -> itself and every encounter below it (``partOf`` followed down; a cycle is not followed)."""
    children: dict[str, list[str]] = defaultdict(list)
    for e in encounters.values():
        if e.parent is not None and e.parent in encounters and e.parent != e.id:
            children[e.parent].append(e.id)
    out = {}
    for root in encounters:
        seen, stack = {root}, [root]
        while stack:
            for c in children.get(stack.pop(), ()):
                if c not in seen:
                    seen.add(c)
                    stack.append(c)
        out[root] = tuple(sorted(seen))
    return out


@dataclass(frozen=True)
class PatientContext:
    """A patient's recorded events, once each: the exported row and the lookups scopes read."""

    row: dict
    by_encounter: dict[str, tuple[tuple[str, str, str], ...]]   # encounter -> (fact id, kind, item key)
    scope_of: dict[str, tuple[str, ...]]
    stay_of: dict[str, str]                                       # encounter -> stay
    derived_by_stay: dict[str, tuple[str, ...]]
    encounter_of: dict[str, str | None]                           # fact id -> its encounter when in the bundle


def _codes(f: Fact) -> list[str]:
    return [f"{c.system}|{c.code}" for c in f.raw_codings]


def _item(f: Fact) -> str:
    c = f.raw_codings[0] if f.raw_codings else None
    return f"{c.system}|{c.code}" if c else f"text|{f.text or ''}"


def patient_context(ident: IdentificationResult, terms: Terminology) -> PatientContext:
    """Every recorded event of the patient by stay and encounter (the ``encounter_context.jsonl`` row)."""
    record = ident.record
    enc = record.encounters
    dx = {d.fact_id: d for d in ident.diagnoses}
    product_of = {f.fact_id: key for key, (_, occ) in ident.attributes.products.items() for f in occ}
    product_label = {key: p.label for key, (p, _) in ident.attributes.products.items()}
    finding_res = {f.fact_id: (res, b) for f, res, b in ident.attributes.findings}
    by_encounter: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    stays: dict[str, dict] = {}
    for e in sorted(enc.values(), key=lambda e: (e.start or "~", e.id)):
        s = stays.setdefault(e.stay_id, {"stay_id": e.stay_id, "start": None, "end": None, "class": None,
                                         "encounters": [], "diagnoses": [], "procedures": [], "medications": {},
                                         "observations": {}, "findings": {}, "derived": []})
        s["encounters"].append({"encounter_id": e.id, "parent": e.parent, "class": e.klass, "start": e.start,
                                "end": e.end})
        if e.id == e.stay_id:
            s["start"], s["end"], s["class"] = e.start, e.end, e.klass
    without: Counter[str] = Counter()
    without_ids: dict[str, list[str]] = defaultdict(list)
    encounter_of: dict[str, str | None] = {}
    for f in sorted(record.facts, key=lambda f: (f.time or "", f.fact_id)):
        kind = _KIND[f.kind]
        fe = enc.get(f.encounter_id) if f.encounter_id else None
        encounter_of[f.fact_id] = fe.id if fe else None
        if fe is None:
            without[kind] += 1
            if kind in ("diagnosis", "procedure"):
                without_ids[kind].append(f.fact_id)
            continue
        e = fe
        s = stays[e.stay_id]
        if kind == "diagnosis":
            d = dx.get(f.fact_id)
            key = d.disease_key if d and d.disease_key else _item(f)
            s["diagnoses"].append({"fact_id": f.fact_id, "encounter_id": e.id, "time": f.time,
                                   "label": terms.fact_label(f), "codes": _codes(f),
                                   "condition_class": d.condition_class if d else None,
                                   "disease_key": d.disease_key if d else None, "outcome": d.outcome if d else None})
        elif kind == "procedure":
            key = _item(f)
            s["procedures"].append({"fact_id": f.fact_id, "encounter_id": e.id, "time": f.time,
                                    "end_time": f.end_time, "label": terms.fact_label(f), "codes": _codes(f),
                                    "snomed": [c for c, _ in terms.snomed_codes(f)]})
        elif kind == "medication":
            key = product_of.get(f.fact_id) or f"record|{terms.fact_label(f)}"
            g = s["medications"].setdefault((e.id, key), {
                "key": key, "label": product_label.get(key) or terms.fact_label(f), "encounter_id": e.id,
                "ingredient_set": key in product_label, "events": []})
            g["events"].append([f.fact_id, f.time, f.resource_type, f.status])
        elif kind == "observation":
            key = _item(f)
            b = ident.buckets.get(f.fact_id)
            g = s["observations"].setdefault((e.id, key), {
                "key": key, "label": terms.fact_label(f), "encounter_id": e.id, "units": set(), "numeric": 0,
                "min": None, "max": None, "buckets": Counter(), "events": []})
            if f.value is not None:
                v = f.value.value
                g["numeric"] += 1
                g["units"].add(f.value.unit or "")
                g["min"] = v if g["min"] is None else min(g["min"], v)
                g["max"] = v if g["max"] is None else max(g["max"], v)
            g["buckets"][b.bucket if b and b.bucket else (b.status if b else "not_numeric")] += 1
            g["events"].append([f.fact_id, f.time])
        else:   # an HDS reading of an Observation (derived, not a patient assertion)
            a = f.added[0]
            key = f"{a.system}|{a.code}"
            res, bkt = finding_res.get(f.fact_id, (None, None))
            g = s["findings"].setdefault((e.id, key), {
                "key": key, "label": (terms.name(res.kg_id) if res and res.kg_id else None) or terms.name(a.code) or key,
                "kg_id": res.kg_id if res and res.accepted else None, "encounter_id": e.id, "buckets": Counter(),
                "checks": Counter(), "events": []})
            g["buckets"][bkt or "none"] += 1
            g["checks"][ident.finding_checks.get(f.fact_id) or "none"] += 1
            g["events"].append([f.fact_id, f.time])
        by_encounter[e.id].append((f.fact_id, kind, key))
    derived_by_stay: dict[str, list[str]] = defaultdict(list)
    for st in ident.derived:
        if st.stay_id in stays:
            stays[st.stay_id]["derived"].append({"derived_id": st.derived_id, "kind": st.kind, "concept": st.concept,
                                                 "status": st.status})
            derived_by_stay[st.stay_id].append(st.derived_id)
        else:
            without["derived"] += 1

    def grouped(groups: dict) -> list[dict]:
        rows = []
        for g in groups.values():
            g = dict(g)
            if "units" in g:
                g["units"] = sorted(g["units"])
            for k in ("buckets", "checks"):
                if k in g:
                    g[k] = dict(sorted(g[k].items()))
            rows.append(g)
        return sorted(rows, key=lambda g: (g["encounter_id"], g["label"], g["key"]))

    stay_rows = []
    for s in sorted(stays.values(), key=lambda s: (s["start"] or "~", s["stay_id"])):
        stay_rows.append({**s, "medications": grouped(s["medications"]), "observations": grouped(s["observations"]),
                          "findings": grouped(s["findings"])})
    events = Counter(kind for v in by_encounter.values() for _, kind, _ in v)
    row = {"patient_id": record.patient_id, "context_version": CONTEXT_VERSION,
           "events_by_kind": dict(sorted(events.items())), "stays": stay_rows,
           "without_encounter": {"events_by_kind": dict(sorted(without.items())),
                                 "diagnosis_fact_ids": without_ids["diagnosis"],
                                 "procedure_fact_ids": without_ids["procedure"]}}
    return PatientContext(row, {k: tuple(v) for k, v in by_encounter.items()}, scopes(enc),
                          {e.id: e.stay_id for e in enc.values()},
                          {k: tuple(v) for k, v in derived_by_stay.items()}, encounter_of)


def scope_context(diagnoses: Sequence[Fact], ctx: PatientContext, *, supported: Iterable[str] = (),
                  own_diagnoses: Iterable[str] = (), relations: Iterable[RelationRecord] = ()) -> dict:
    """What the encounters of ``diagnoses`` hold, counted by kind and attribution class (references only)."""
    by_enc: dict[str, list[str]] = defaultdict(list)
    no_scope = []
    for f in diagnoses:
        e = ctx.encounter_of.get(f.fact_id)
        (by_enc[e].append(f.fact_id) if e else no_scope.append(f.fact_id))
    scope_rows: list[dict[str, Any]] = []
    union: set[str] = set()
    for e, ids in sorted(by_enc.items()):
        encs = ctx.scope_of[e]
        union |= set(encs)
        scope_rows.append({"encounter_id": e, "stay_id": ctx.stay_of[e], "whole_stay": e == ctx.stay_of[e],
                           "encounter_ids": list(encs), "diagnosis_fact_ids": sorted(ids)})
    rels = list(relations)
    compatible = {i for r in rels if r.status == "contextual" for i in r.attribute_fact_ids}
    unresolved = {i for r in rels if r.status == "unresolved" for i in r.attribute_fact_ids}
    supported, own = set(supported), set(own_diagnoses)
    events: Counter[str] = Counter()
    concepts: dict[str, set[str]] = defaultdict(set)
    attribution: dict[str, Counter[str]] = {a: Counter() for a in ATTRIBUTION}
    in_scope: set[str] = set()
    for e in sorted(union):
        for fid, kind, key in ctx.by_encounter.get(e, ()):
            in_scope.add(fid)
            events[kind] += 1
            concepts[kind].add(key)
            cls = ("motif_diagnosis" if fid in own else "supported" if fid in supported else
                   "compatible" if fid in compatible else "unresolved" if fid in unresolved else "encounter_membership")
            attribution[cls][kind] += 1
    kind_of = {fid: kind for v in ctx.by_encounter.values() for fid, kind, _ in v}
    outside: Counter[str] = Counter(kind_of.get(fid, "no_encounter") for fid in supported - in_scope)
    whole = sorted({str(r["stay_id"]) for r in scope_rows if r["whole_stay"]})
    return {
        "version": CONTEXT_VERSION, "basis": BASIS,
        "scopes": scope_rows, "stay_ids": sorted({r["stay_id"] for r in scope_rows}),
        "diagnosis_occurrences_without_encounter": sorted(no_scope),
        "events_by_kind": dict(sorted(events.items())),
        "concepts_by_kind": {k: len(v) for k, v in sorted(concepts.items())},
        "events_by_attribution": {a: dict(sorted(c.items())) for a, c in attribution.items() if c},
        "supported_events_outside_scope": dict(sorted(outside.items())),
        "derived_statement_ids": sorted(d for s in whole for d in ctx.derived_by_stay.get(s, ())),
        "context_relation_ids": {st: sorted(r.relation_id for r in rels if r.status == st)
                                 for st in ("contextual", "unresolved") if any(r.status == st for r in rels)},
    }


def motif_context(m: PatientMotif, ident: IdentificationResult, ctx: PatientContext) -> dict:
    keys = {d["key"] for d in m.diseases}
    facts = {f.fact_id: f for f in ident.record.facts}
    dx = [facts[i] for i in m.diagnosis_fact_ids if i in facts]
    supported = {fid for x in m.members if x.role in _SUPPORTED_ROLES for fid in x.source_fact_ids}
    return scope_context(dx, ctx, supported=supported, own_diagnoses={f.fact_id for f in dx},
                         relations=[r for r in ident.relations if r.disease_key in keys])


def _unavailable(c: Candidate, a: Anchor, rels: list[RelationRecord]) -> dict:
    reasons = Counter(f"{r.status}: {r.relation_type}: {r.reason.split(' (')[0] or r.status}" for r in rels
                      if not r.qualifies)
    if c.status == "contextual_only":
        summary = "only contextual relation records: the knowledge found does not establish support"
    elif rels:
        summary = "relation records found, none qualifying"
    elif a.kg_id is None:
        summary = "no accepted knowledge-graph identity and no terminology relation to a recorded attribute"
    else:
        summary = "no relation record links the disease to a recorded attribute"
    if c.status == "qualified":   # qualified only through another disease that no motif holds (not expected)
        summary = "qualifying disease-disease records only, not held by a motif"
    return {"candidate_status": c.status, "kg_identity": a.kg_id, "disease_mapping": a.mapping,
            "relations_by_status": c.relations_by_status, "summary": summary,
            "non_qualifying_by_reason": dict(sorted(reasons.items()))}


def context_patterns(ident: IdentificationResult, terms: Terminology, ctx: PatientContext,
                     motifs: Sequence[PatientMotif]) -> list[dict]:
    """Context-only disease patterns and unresolved clinical records of one patient (``context_patterns.jsonl``)."""
    pid = ident.patient_id
    anchors = {a.key: a for a in ident.anchors}
    rels: dict[str, list[RelationRecord]] = defaultdict(list)
    for r in ident.relations:
        rels[r.disease_key].append(r)
    held = {d["key"] for m in motifs for d in m.diseases}
    scopes_of: dict[str, list[str]] = defaultdict(list)       # encounter -> motif / pattern ids whose scope holds it
    for m in motifs:
        for s in m.recorded_context.get("scopes", ()):
            for e in s["encounter_ids"]:
                scopes_of[e].append(m.motif_id)
    out = []
    unresolved_facts: dict[str, list[Fact]] = defaultdict(list)
    reason_of: dict[str, str] = {}
    for c in ident.candidates:
        a = anchors[c.disease_key]
        if c.disease_key in held:
            continue
        if c.disease_key.startswith("FACT:"):
            why = "no clinical code: the disease cannot be identified"
        elif all(terms.status_record(f) for f in a.facts):
            why = "recorded only with history / status codes: not an active disease anchor"
        else:
            why = ""
        if why:
            for f in a.facts:
                unresolved_facts[_record_key(f)].append(f)
                reason_of[_record_key(f)] = why
            continue
        pattern_id = _h(pid, c.disease_key, CONTEXT_VERSION)
        rc = scope_context(a.facts, ctx, own_diagnoses={f.fact_id for f in a.facts}, relations=rels[c.disease_key])
        for s in rc["scopes"]:
            for e in s["encounter_ids"]:
                scopes_of[e].append(pattern_id)
        out.append({
            "pattern_id": pattern_id, "category": "context_only_disease_pattern", "patient_id": pid,
            "disease_key": c.disease_key, "disease_label": anchor_label(a, terms), "disease_kg_id": a.kg_id,
            "disease_mapping": a.mapping, "codes": sorted({x for f in a.facts for x in _codes(f)}),
            "qualification_unavailable": _unavailable(c, a, rels[c.disease_key]),
            "diagnosis_occurrences": [{"fact_id": f.fact_id, "stay_id": f.stay_id, "encounter_id": f.encounter_id,
                                       "time": f.time, "label": terms.fact_label(f)} for f in a.facts],
            "recorded_context": rc, "claim": "recorded context only: not a knowledge-supported motif"})
    facts = {f.fact_id: f for f in ident.record.facts}
    for d in ident.diagnoses:
        if d.outcome == "not_a_disease":
            f = facts[d.fact_id]
            unresolved_facts[_record_key(f)].append(f)
            reason_of.setdefault(_record_key(f), f"condition class {d.condition_class}: a recorded clinical record, "
                                                 "not a disease anchor")
    classes = {d.fact_id: (d.condition_class, d.class_evidence) for d in ident.diagnoses}
    for key, fs in sorted(unresolved_facts.items()):
        fs = sorted(fs, key=lambda f: f.fact_id)
        accessible = sorted({i for f in fs if (e := ctx.encounter_of.get(f.fact_id)) for i in scopes_of.get(e, ())})
        out.append({
            "pattern_id": _h(pid, "record", key, CONTEXT_VERSION), "category": "unresolved_clinical_record",
            "patient_id": pid, "label": terms.fact_label(fs[0]), "codes": _codes(fs[0]),
            "condition_class": classes[fs[0].fact_id][0], "class_evidence": list(classes[fs[0].fact_id][1]),
            "reason": reason_of[key],
            "occurrences": [{"fact_id": f.fact_id, "stay_id": f.stay_id, "encounter_id": f.encounter_id,
                             "time": f.time} for f in fs],
            "in_recorded_context_of": accessible})
    return out


def row_events(row: dict) -> dict[str, list[tuple[str, str]]]:
    """Encounter -> (fact id, kind) of a patient context row (the exported form, read back)."""
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for s in row.get("stays", ()):
        for kind, section in (("diagnosis", "diagnoses"), ("procedure", "procedures")):
            for x in s[section]:
                out[x["encounter_id"]].append((x["fact_id"], kind))
        for kind, section in (("medication", "medications"), ("observation", "observations"), ("finding", "findings")):
            for g in s[section]:
                out[g["encounter_id"]] += [(ev[0], kind) for ev in g["events"]]
    return out


def _record_key(f: Fact) -> str:
    return "+".join(sorted(_codes(f))) or f.fact_id


def attach(motifs: Sequence[PatientMotif], ident: IdentificationResult,
           terms: Terminology) -> tuple[tuple[PatientMotif, ...], dict, list[dict]]:
    """Stage 5, after construction: each motif with its recorded context, the patient's context row and the patient's
    context-only patterns and unresolved records."""
    ctx = patient_context(ident, terms)
    out = tuple(m.model_copy(update={"recorded_context": motif_context(m, ident, ctx)}) for m in motifs)
    return out, ctx.row, context_patterns(ident, terms, ctx, out)

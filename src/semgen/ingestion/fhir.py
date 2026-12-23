"""FHIR ingestion: one patient of the HDS coded FHIR build -> a longitudinal ``Record``.

No clinical logic lives here: nothing is classified, bucketed, mapped or related. The module only reads what the
build states and keeps where every value came from.

- **Bundle** (``bundles/<patient>.json.gz``, a FHIR R4 ``collection`` Bundle): the patient record. Every Condition,
  Observation, Medication{Request,Administration,Dispense,Statement} and Procedure becomes one ``Fact`` (however many
  codings it carries) with its values, units, reference range, category, status, time, encounter and resource
  reference. A medication's codes are read from ``medicationCodeableConcept`` or the referenced ``Medication``.
- **Three coding layers**, never merged: the record's **original** codings (the ``urn:hds:fhir:replaced-codings``
  extension where HDS replaced them, else the codings HDS did not add) are ``raw_codings``; the codings marked
  ``urn:hds:fhir:coding-added`` (with their ``rule`` and ``stage1-id``) are ``added``; each
  ``urn:hds:fhir:derived-finding`` of an Observation is its own ``finding`` fact (a derived interpretation, not a
  patient assertion).
- **Derived facts** (``derived/<patient>.json.gz``): summary statements that no resource carries. Read verbatim into
  ``Record.derived``; ``semgen.ingestion.derived`` resolves what supports them.
- **Stays**: a stay is a top-level Encounter (``Encounter.partOf`` followed to the root). A fact whose encounter
  reference is absent has no stay (``stay_id=None``); one whose encounter is not in the bundle keeps the reference,
  has no stay and is listed in ``Record.unresolved``. No encounter is ever inferred.
- **Attribution**: a resource whose ``subject`` is not the bundle's Patient is not a fact; it is listed in
  ``Record.unresolved`` (``subject``).
- **References**: every FHIR ``Reference`` element of a fact's resource (an object holding a ``reference`` string and
  only Reference elements), wherever it sits, is kept on the fact as ``(path, target)``: the element path as the
  resource states it (``MedicationAdministration.request``) and the target resource (``Type/id``), resolved against the
  bundle by its ``Type/id`` or the entry's ``fullUrl``. Nothing is interpreted. A reference inside an HDS extension
  (``urn:hds:``) is the coded build's, not the record's, and is not kept; a contained reference (``#id``) is part of its
  own resource. A target not in the bundle is never guessed: it is listed in ``Record.unresolved``.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from semgen.ingestion.coded_build import CodedBuild, FhirError

ADDED = "urn:hds:fhir:coding-added"
REPLACED = "urn:hds:fhir:replaced-codings"
FINDING = "urn:hds:fhir:derived-finding"
HDS_EXTENSION = "urn:hds:"     # the coded build's own extensions: never the record's references
REFERENCE_ELEMENTS = frozenset({"reference", "type", "identifier", "display", "id", "extension"})   # FHIR Reference
__all__ = ["AddedCoding", "CodedBuild", "Coding", "DerivedFact", "Encounter", "Fact", "FhirError", "Quantity", "Range",
           "Record", "load_record"]
MEDICATION_TYPES = ("MedicationRequest", "MedicationAdministration", "MedicationDispense", "MedicationStatement")
FACT_TYPES = ("Condition", "Observation", "Procedure", *MEDICATION_TYPES)
FactKind = Literal["condition", "observation", "finding", "medication", "procedure"]
NO_STAY = "record (no stay named)"


@dataclass(frozen=True)
class Coding:
    system: str
    code: str
    display: str | None = None


@dataclass(frozen=True)
class AddedCoding:
    """A coding HDS added: an HDS reading, never a patient assertion."""

    system: str
    code: str
    rule: str | None
    stage1_ids: tuple[str, ...]


@dataclass(frozen=True)
class Quantity:
    value: float
    unit: str | None


@dataclass(frozen=True)
class Range:
    low: float | None
    high: float | None
    low_unit: str | None
    high_unit: str | None


@dataclass(frozen=True)
class Fact:
    fact_id: str                    # the resource reference; a finding: "<reference>#finding/<system>|<code>"
    patient_id: str
    kind: FactKind
    resource_type: str
    source_ref: str                 # the FHIR resource the fact comes from
    profile: str | None
    encounter_id: str | None        # the resource's own encounter / context reference (id only)
    stay_id: str | None             # top-level encounter, or None (no encounter, or one not in the bundle)
    time: str | None
    raw_codings: tuple[Coding, ...] = ()
    added: tuple[AddedCoding, ...] = ()
    value: Quantity | None = None
    value_text: str | None = None
    reference_range: Range | None = None
    category: tuple[str, ...] = ()
    status: str | None = None
    text: str | None = None
    dose: Quantity | None = None    # medication: the recorded dose (dosage.dose or the first doseAndRate.doseQuantity)
    route: str | None = None        # medication: the recorded route code
    dose_text: str | None = None    # medication: the recorded dosage wording (often strength and form)
    layer: Literal["record", "hds_derived"] = "record"
    end_time: str | None = None     # the end of a recorded effective / performed period (None for a point in time)
    references: tuple[tuple[str, str], ...] = ()   # (FHIR element path, target "Type/id") of every resolved Reference


@dataclass(frozen=True)
class DerivedFact:
    """One statement of ``derived/<patient>.json.gz``, verbatim. It names no resource and no time."""

    derived_id: str                 # "derived/<patient>#<position>"
    kind: str                       # "given on more than one day", "dose raised", ...
    concept: str                    # the text after "|" in the statement
    words_only: bool
    system: str | None
    code: str | None
    rule: str | None
    stage1_ids: tuple[str, ...]
    stay_id: str | None             # None when the statement names no stay


@dataclass(frozen=True)
class Encounter:
    id: str
    parent: str | None
    stay_id: str
    start: str | None
    end: str | None
    klass: str | None


@dataclass(frozen=True)
class Record:
    patient_id: str
    gender: str | None
    birth_date: str | None
    encounters: dict[str, Encounter]
    facts: tuple[Fact, ...]
    unresolved: tuple[tuple[str, str, str], ...]     # (resource reference, field, target or reason)
    source_sha256: dict[str, str] = field(default_factory=dict)   # file kind -> sha256
    derived: tuple[DerivedFact, ...] = ()
    patient_ref: str | None = None                   # the bundle's Patient ("Patient/<id>")

    def of_kind(self, kind: FactKind) -> tuple[Fact, ...]:
        return tuple(f for f in self.facts if f.kind == kind)


def _read_json(build: CodedBuild, rel: str) -> tuple[Any, str]:
    data = build.read(rel)
    try:
        return json.loads(gzip.decompress(data)), hashlib.sha256(data).hexdigest()
    except (OSError, ValueError, EOFError) as e:
        raise FhirError(f"unreadable: {rel} ({e})") from e


def _derived(build: CodedBuild, patient_id: str) -> tuple[tuple[DerivedFact, ...], str | None]:
    rel = build.member("derived", patient_id)
    if not build.has(rel):
        return (), None
    doc, sha = _read_json(build, rel)
    if not isinstance(doc, dict) or doc.get("patient") != patient_id or not isinstance(doc.get("facts"), list):
        raise FhirError(f"{rel}: not the derived facts of {patient_id}")
    out = []
    for n, f in enumerate(doc["facts"]):
        kind, _, concept = str(f.get("fact", "")).partition("|")
        code = f.get("code") or {}
        stay = f.get("stay")
        out.append(DerivedFact(
            derived_id=f"derived/{patient_id}#{n}", kind=kind, concept=concept, words_only=bool(f.get("words_only")),
            system=code.get("system"), code=str(code["code"]) if code.get("code") is not None else None,
            rule=f.get("rule"), stage1_ids=tuple(f.get("stage1_ids") or ()), stay_id=None if stay == NO_STAY else stay))
    return tuple(out), sha


def _codings(cc: Any) -> tuple[Coding, ...]:
    if not isinstance(cc, dict):
        return ()
    return tuple(Coding(c["system"], str(c["code"]), c.get("display")) for c in cc.get("coding") or ()
                 if isinstance(c, dict) and c.get("system") and c.get("code") is not None)


def _ext(o: dict, url: str) -> list[dict]:
    return [e for e in o.get("extension") or () if isinstance(e, dict) and e.get("url") == url]


def _original(cc: Any) -> tuple[Coding, ...]:
    """The record's own codings of a CodeableConcept: those HDS replaced (kept in the extension), plus any coding it
    left in place. HDS codings are never among them."""
    if not isinstance(cc, dict):
        return ()
    kept = tuple(c for e in _ext(cc, REPLACED) for c in _codings(e.get("valueCodeableConcept")))
    added = {(c.get("system"), str(c.get("code"))) for c in cc.get("coding") or () if isinstance(c, dict)
             and _ext(c, ADDED)}
    return kept + tuple(c for c in _codings(cc) if (c.system, c.code) not in added and c not in kept)


def _added(cc: Any) -> tuple[AddedCoding, ...]:
    out = []
    for c in (cc or {}).get("coding") or ():
        for e in _ext(c, ADDED):
            sub = {s.get("url"): s.get("valueString") for s in e.get("extension") or ()}
            ids = tuple(s.get("valueString") for s in e.get("extension") or () if s.get("url") == "stage1-id")
            out.append(AddedCoding(c["system"], str(c["code"]), sub.get("rule"), tuple(i for i in ids if i)))
    return tuple(out)


def _as_list(v: Any) -> list:
    return v if isinstance(v, list) else [v] if v else []


def _ref_id(ref: Any, kind: str) -> str | None:
    r = (ref or {}).get("reference") if isinstance(ref, dict) else None
    return r.split("/", 1)[1] if isinstance(r, str) and r.startswith(kind + "/") else None


def _references(r: dict) -> list[tuple[str, str]]:
    """Every FHIR Reference element of a resource as ``(path, reference)``, in document order. An object is a Reference
    when it holds a ``reference`` string and no element a Reference does not have. HDS extensions and contained
    resources are not walked."""
    out: list[tuple[str, str]] = []

    def walk(o: Any, path: str) -> None:
        if isinstance(o, dict):
            if isinstance(o.get("reference"), str) and o.keys() <= REFERENCE_ELEMENTS:
                out.append((path, o["reference"]))
                return
            for k, v in o.items():
                if k in ("extension", "modifierExtension"):
                    for e in _as_list(v):
                        if isinstance(e, dict) and not str(e.get("url", "")).startswith(HDS_EXTENSION):
                            walk(e, f"{path}.{k}({e.get('url')})")
                elif k not in ("resourceType", "id", "meta", "text", "contained"):
                    walk(v, f"{path}.{k}")
        elif isinstance(o, list):
            for v in o:
                walk(v, path)
    walk(r, r["resourceType"])
    return out


def _time(r: dict) -> str | None:
    for k in ("effectiveDateTime", "authoredOn", "whenHandedOver", "dateAsserted", "performedDateTime", "issued"):
        if r.get(k):
            return r[k]
    for k in ("effectivePeriod", "performedPeriod"):
        if isinstance(r.get(k), dict) and r[k].get("start"):
            return r[k]["start"]
    return None


def _end(r: dict) -> str | None:
    for k in ("effectivePeriod", "performedPeriod"):
        if isinstance(r.get(k), dict) and r[k].get("end"):
            return r[k]["end"]
    return None


def _range(r: dict) -> Range | None:
    rr = (r.get("referenceRange") or [None])[0]
    if not isinstance(rr, dict):
        return None
    lo, hi = rr.get("low") or {}, rr.get("high") or {}
    if lo.get("value") is None and hi.get("value") is None:
        return None
    return Range(lo.get("value"), hi.get("value"), lo.get("unit"), hi.get("unit"))


def _dosage(r: dict) -> tuple[Quantity | None, str | None, str | None]:
    """The recorded dose, route and dosage wording of a medication resource, as stated (never converted)."""
    d = r.get("dosage") if isinstance(r.get("dosage"), dict) else None
    if d is None:
        di = r.get("dosageInstruction")
        d = di[0] if isinstance(di, list) and di and isinstance(di[0], dict) else {}
    q = d.get("dose") if isinstance(d.get("dose"), dict) else None
    if q is None:
        dr = d.get("doseAndRate")
        q = (dr[0].get("doseQuantity") if isinstance(dr, list) and dr and isinstance(dr[0], dict) else None)
    dose = Quantity(float(q["value"]), q.get("unit")) if isinstance(q, dict) and isinstance(q.get("value"), int | float) else None
    route = next((c.code for c in _codings(d.get("route"))), None)
    text = d.get("text") if isinstance(d.get("text"), str) else None
    return dose, route, text


def load_record(build: CodedBuild, patient_id: str) -> Record:
    """The longitudinal record of one patient of the coded build."""
    rel = build.member("bundles", patient_id)
    bundle, sha = _read_json(build, rel)
    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle" or not isinstance(bundle.get("entry"), list):
        raise FhirError(f"{rel}: not a FHIR Bundle with entries")
    derived, derived_sha = _derived(build, patient_id)
    shas = {"bundle": sha, **({"derived": derived_sha} if derived_sha else {})}
    entries = [e.get("resource") for e in bundle["entry"]]
    by_ref = {f"{r['resourceType']}/{r['id']}": i for i, r in enumerate(entries) if isinstance(r, dict) and r.get("id")}
    by_url = {e["fullUrl"]: f"{r['resourceType']}/{r['id']}" for e in bundle["entry"]
              if isinstance(e, dict) and isinstance(e.get("fullUrl"), str) and isinstance(r := e.get("resource"), dict)
              and r.get("id")}

    def resolve(raw: str) -> str | None:
        return raw if raw in by_ref else by_url.get(raw)
    patients = [r for r in entries if isinstance(r, dict) and r.get("resourceType") == "Patient"]
    if len(patients) != 1:
        raise FhirError(f"{patient_id}: expected exactly one Patient resource, found {len(patients)}")
    pat = patients[0]
    pat_ref = f"Patient/{pat['id']}"
    parents = {r["id"]: _ref_id(r.get("partOf"), "Encounter") for r in entries
               if isinstance(r, dict) and r.get("resourceType") == "Encounter"}

    def root(e: str) -> str:
        seen = {e}
        while (p := parents.get(e)) is not None and p in parents and p not in seen:
            e = p
            seen.add(e)
        return e

    encounters = {}
    for r in entries:
        if isinstance(r, dict) and r.get("resourceType") == "Encounter":
            per = r.get("period") or {}
            encounters[r["id"]] = Encounter(r["id"], parents[r["id"]], root(r["id"]), per.get("start"), per.get("end"),
                                            (r.get("class") or {}).get("code"))
    unresolved: list[tuple[str, str, str]] = []
    facts: list[Fact] = []

    def refs_of(r: dict, ref: str) -> tuple[tuple[str, str], ...]:
        kept = []
        for path, raw in _references(r):
            if raw.startswith("#"):
                continue
            if (target := resolve(raw)) is not None:
                kept.append((path, target))
            elif not any(u[0] == ref and u[2] == f"{raw} not in bundle" for u in unresolved):   # once per target
                unresolved.append((ref, path, f"{raw} not in bundle"))
        return tuple(kept)
    for r in entries:
        if not isinstance(r, dict) or r.get("resourceType") not in FACT_TYPES:
            continue
        t, ref = r["resourceType"], f"{r['resourceType']}/{r['id']}"
        if (r.get("subject") or {}).get("reference") != pat_ref:
            unresolved.append((ref, "subject", "not the bundle's Patient"))
            continue
        enc = _ref_id(r.get("encounter"), "Encounter") or _ref_id(r.get("context"), "Encounter")
        if enc is not None and enc not in encounters:
            unresolved.append((ref, "encounter", f"Encounter/{enc} not in bundle"))
        stay = encounters[enc].stay_id if enc in encounters else None
        common: dict[str, Any] = {"patient_id": patient_id, "resource_type": t, "source_ref": ref,
                                  "profile": ((r.get("meta") or {}).get("profile") or [None])[0],
                                  "encounter_id": enc, "stay_id": stay, "time": _time(r), "end_time": _end(r),
                                  "category": tuple(c.code for k in _as_list(r.get("category")) for c in _codings(k)),
                                  "status": r.get("status")}
        if t in MEDICATION_TYPES:
            cc = r.get("medicationCodeableConcept")
            med = _ref_id(r.get("medicationReference"), "Medication")
            if cc is None and med is not None:
                j = by_ref.get(f"Medication/{med}")
                if j is None:
                    unresolved.append((ref, "medicationReference", f"Medication/{med} not in bundle"))
                else:
                    cc = entries[j].get("code")
            dose, route, dose_text = _dosage(r)
            facts.append(Fact(fact_id=ref, kind="medication", raw_codings=_original(cc), added=_added(cc),
                              text=(cc or {}).get("text"), dose=dose, route=route, dose_text=dose_text,
                              references=refs_of(r, ref), **common))
            continue
        cc = r.get("code")
        kind: FactKind = "condition" if t == "Condition" else "observation" if t == "Observation" else "procedure"
        q = r.get("valueQuantity") or {}
        value = Quantity(float(q["value"]), q.get("unit")) if isinstance(q.get("value"), int | float) else None
        facts.append(Fact(fact_id=ref, kind=kind, raw_codings=_original(cc), added=_added(cc), value=value,
                          value_text=r.get("valueString"), reference_range=_range(r) if kind == "observation" else None,
                          references=refs_of(r, ref), **common))
        if kind == "observation":
            for e in _ext(r, FINDING):
                for a in _added(e.get("valueCodeableConcept")):
                    facts.append(Fact(fact_id=f"{ref}#finding/{a.system}|{a.code}", kind="finding", added=(a,),
                                      layer="hds_derived", **{**common, "category": ()}))
    return Record(patient_id=patient_id, gender=pat.get("gender"), birth_date=pat.get("birthDate"),
                  encounters=encounters, facts=tuple(facts), unresolved=tuple(unresolved), source_sha256=shas,
                  derived=derived, patient_ref=pat_ref)

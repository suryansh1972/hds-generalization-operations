"""FHIR ingestion: one patient's raw MIMIC-IV FHIR bundle plus the coded overlay -> a longitudinal ``Record``.

No clinical logic lives here: nothing is classified, bucketed, mapped or related. The module only reads what the
bundles state and keeps where every value came from.

- **Raw bundle** (``<raw dir>/<patient>.json.gz``, a FHIR R4 ``collection`` Bundle): the patient record and the
  source of truth. Every Condition, Observation, Medication{Request,Administration,Dispense,Statement} and
  Procedure becomes a ``Fact`` with its codings, values, units, reference range, category, status, time, encounter
  and resource reference. A medication's codes are read from ``medicationCodeableConcept`` or the referenced
  ``Medication`` resource.
- **Coded overlay** (``<coded dir>/bundles/<patient>.json.gz``, the HDS coded build): the same entries in the same
  order. From it only the codings marked ``urn:hds:fhir:coding-added`` (with their ``rule`` and ``stage1-id``) are
  read, never in place of the raw codings, and each ``urn:hds:fhir:derived-finding`` becomes its own ``finding`` fact
  (a derived interpretation of the Observation, not a patient assertion). The overlay must list exactly the raw
  bundle's resources in the same order; otherwise ingestion fails.
- **Stays**: a stay is a top-level Encounter (``Encounter.partOf`` followed to the root). A fact whose encounter
  reference is absent has no stay (``stay_id=None``); one whose encounter is not in the bundle keeps the reference,
  has no stay and is listed in ``Record.unresolved``. No encounter is ever inferred.
- **Attribution**: a resource whose ``subject`` is not the bundle's Patient is not a fact; it is listed in
  ``Record.unresolved`` (``subject``).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

ADDED = "urn:hds:fhir:coding-added"
FINDING = "urn:hds:fhir:derived-finding"
MEDICATION_TYPES = ("MedicationRequest", "MedicationAdministration", "MedicationDispense", "MedicationStatement")
FACT_TYPES = ("Condition", "Observation", "Procedure", *MEDICATION_TYPES)
FactKind = Literal["condition", "observation", "finding", "medication", "procedure"]
_PATIENT_ID = re.compile(r"[A-Za-z0-9._-]+")


class FhirError(Exception):
    """A bundle is missing, unreadable or inconsistent with its overlay."""


@dataclass(frozen=True)
class Coding:
    system: str
    code: str
    display: str | None = None


@dataclass(frozen=True)
class AddedCoding:
    """A coding the coded overlay added: an HDS reading, never a patient assertion."""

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
    layer: Literal["raw", "coded"] = "raw"
    end_time: str | None = None     # the end of a recorded effective / performed period (None for a point in time)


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
    source_sha256: dict[str, str] = field(default_factory=dict)   # layer -> sha256 of the bundle file

    def of_kind(self, kind: FactKind) -> tuple[Fact, ...]:
        return tuple(f for f in self.facts if f.kind == kind)


def _load(p: Path) -> tuple[dict, str]:
    try:
        data = p.read_bytes()
        bundle = json.loads(gzip.decompress(data) if p.suffix == ".gz" else data)
    except (OSError, ValueError, EOFError) as e:
        raise FhirError(f"bundle unreadable: {p.name} ({e})") from e
    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle" or not isinstance(bundle.get("entry"), list):
        raise FhirError(f"{p.name}: not a FHIR Bundle with entries")
    return bundle, hashlib.sha256(data).hexdigest()


def bundle_path(directory: Path, patient_id: str) -> Path:
    if not _PATIENT_ID.fullmatch(patient_id):
        raise FhirError(f"invalid patient id: {patient_id!r}")
    return directory / f"{patient_id}.json.gz"


def patient_ids(raw_dir: str | Path) -> list[str]:
    """Every patient id with a raw bundle (``<id>.json.gz``), sorted."""
    d = Path(raw_dir)
    if not d.is_dir():
        raise FhirError(f"raw FHIR directory not found: {d.name}")
    return sorted(p.name.removesuffix(".json.gz") for p in d.glob("*.json.gz"))


def verify_coded_build(coded_dir: str | Path) -> dict:
    """Check every file listed in the coded build's ``SHA256SUMS.txt``; return its manifest summary."""
    d = Path(coded_dir)
    sums = d / "SHA256SUMS.txt"
    if not sums.is_file():
        raise FhirError(f"coded build {d.name}: SHA256SUMS.txt missing")
    n = 0
    for line in sums.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, name = line.split(maxsplit=1)
        p = d / name.lstrip("*").strip()
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != digest:
            raise FhirError(f"coded build {d.name}: checksum mismatch for {p.name}")
        n += 1
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8")) if (d / "manifest.json").is_file() else {}
    return {"name": manifest.get("name"), "created_utc": manifest.get("created_utc"), "files_verified": n,
            "sha256sums": hashlib.sha256(sums.read_bytes()).hexdigest()}


def _codings(cc: Any) -> tuple[Coding, ...]:
    if not isinstance(cc, dict):
        return ()
    return tuple(Coding(c["system"], str(c["code"]), c.get("display")) for c in cc.get("coding") or ()
                 if isinstance(c, dict) and c.get("system") and c.get("code") is not None)


def _ext(o: dict, url: str) -> list[dict]:
    return [e for e in o.get("extension") or () if isinstance(e, dict) and e.get("url") == url]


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


def load_record(raw_dir: str | Path, patient_id: str, coded_dir: str | Path | None = None) -> Record:
    """The longitudinal record of one patient (raw bundle, plus the coded overlay when ``coded_dir`` is given)."""
    raw, raw_sha = _load(bundle_path(Path(raw_dir), patient_id))
    shas = {"raw": raw_sha}
    entries = [e.get("resource") for e in raw["entry"]]
    overlay: list[dict | None] = [None] * len(entries)
    if coded_dir is not None:
        coded, shas["coded"] = _load(bundle_path(Path(coded_dir) / "bundles", patient_id))
        overlay = [e.get("resource") for e in coded["entry"]]
        ids = lambda rs: [(r or {}).get("resourceType", "") + "/" + str((r or {}).get("id")) for r in rs]  # noqa: E731
        if ids(overlay) != ids(entries):
            raise FhirError(f"{patient_id}: the coded overlay does not list the raw bundle's resources in order")
    by_ref = {f"{r['resourceType']}/{r['id']}": i for i, r in enumerate(entries) if isinstance(r, dict) and r.get("id")}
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
    for i, r in enumerate(entries):
        if not isinstance(r, dict) or r.get("resourceType") not in FACT_TYPES:
            continue
        t, ref, y = r["resourceType"], f"{r['resourceType']}/{r['id']}", overlay[i] or {}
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
            cc, ycc = r.get("medicationCodeableConcept"), y.get("medicationCodeableConcept")
            med = _ref_id(r.get("medicationReference"), "Medication")
            if cc is None and med is not None:
                j = by_ref.get(f"Medication/{med}")
                if j is None:
                    unresolved.append((ref, "medicationReference", f"Medication/{med} not in bundle"))
                else:
                    cc, ycc = entries[j].get("code"), (overlay[j] or {}).get("code")
            dose, route, dose_text = _dosage(r)
            facts.append(Fact(fact_id=ref, kind="medication", raw_codings=_codings(cc), added=_added(ycc),
                              text=(cc or {}).get("text"), dose=dose, route=route, dose_text=dose_text,
                              **common))
            continue
        cc, ycc = r.get("code"), y.get("code")
        kind: FactKind = "condition" if t == "Condition" else "observation" if t == "Observation" else "procedure"
        q = r.get("valueQuantity") or {}
        value = Quantity(float(q["value"]), q.get("unit")) if isinstance(q.get("value"), int | float) else None
        facts.append(Fact(fact_id=ref, kind=kind, raw_codings=_codings(cc), added=_added(ycc), value=value,
                          value_text=r.get("valueString"), reference_range=_range(r) if kind == "observation" else None,
                          **common))
        if kind == "observation":
            for e in _ext(y, FINDING):
                for a in _added(e.get("valueCodeableConcept")):
                    facts.append(Fact(fact_id=f"{ref}#finding/{a.system}|{a.code}", kind="finding", added=(a,),
                                      layer="coded", **{**common, "category": ()}))
    return Record(patient_id=patient_id, gender=pat.get("gender"), birth_date=pat.get("birthDate"),
                  encounters=encounters, facts=tuple(facts), unresolved=tuple(unresolved), source_sha256=shas)

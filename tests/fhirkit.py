"""Builders for small synthetic FHIR bundles (no patient data)."""
from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path

PID = "pat-1"
LOINC = "http://loinc.org"
LOCAL = "urn:local:lab"
UCUM = "http://unitsofmeasure.org"


def patient(pid=PID):
    return {"resourceType": "Patient", "id": pid}


def encounter(eid, part_of=None, system="urn:enc:hosp", klass="IMP", start="2100-01-01T00:00:00+00:00"):
    r = {"resourceType": "Encounter", "id": eid, "status": "finished",
         "identifier": [{"system": system, "value": eid}], "class": {"code": klass},
         "period": {"start": start, "end": "2100-01-05T00:00:00+00:00"}, "subject": {"reference": f"Patient/{PID}"}}
    if part_of:
        r["partOf"] = {"reference": f"Encounter/{part_of}"}
    return r


def specimen(sid, type_code=None):
    r = {"resourceType": "Specimen", "id": sid, "subject": {"reference": f"Patient/{PID}"},
         "collection": {"collectedDateTime": "2100-01-01T08:00:00+00:00"}}
    if type_code:
        r["type"] = {"coding": [{"system": "urn:spec", "code": type_code, "display": type_code}]}
    return r


def qty(value, unit="mmol/L", system=UCUM):
    q = {"value": value}
    if unit:
        q.update(system=system, unit=unit, code=unit)
    return q


def obs(oid, code="k", *, value=None, time="2100-01-01T08:00:00+00:00", enc="e1", spec=None, rr=None,
        status="final", system=LOCAL, display=None, identifier=None, subject=PID, **extra):
    r = {"resourceType": "Observation", "id": oid, "status": status,
         "meta": {"profile": ["urn:profile:test-observation"]},
         "code": {"coding": [{"system": system, "code": code, "display": display or code}]},
         "subject": {"reference": f"Patient/{subject}"}}
    if time is not None:
        r["effectiveDateTime"] = time
    if enc:
        r["encounter"] = {"reference": f"Encounter/{enc}"}
    if spec:
        r["specimen"] = {"reference": f"Specimen/{spec}"}
    if value is not None:
        r.update(value)
    if rr:
        r["referenceRange"] = rr
    if identifier:
        r["identifier"] = [{"system": "urn:id", "value": identifier}]
    r.update(extra)
    return r


def hds_coded(code_cc: dict, new_system=LOINC, new_code="1-1", rule="test rule", stage1="X:1") -> dict:
    """Return the CodeableConcept as the HDS build writes it: added coding, original in replaced-codings."""
    return {"coding": [{"system": new_system, "code": new_code, "extension": [
                {"url": "urn:hds:fhir:coding-added", "extension": [
                    {"url": "rule", "valueString": rule}, {"url": "stage1-id", "valueString": stage1}]}]}],
            "extension": [{"url": "urn:hds:fhir:replaced-codings", "valueCodeableConcept": code_cc}]}


def bundle(*resources, pid=PID):
    return {"resourceType": "Bundle", "type": "collection",
            "entry": [{"resource": r} for r in (patient(pid), *resources)]}


def write_zip(path: Path, bundles: dict[str, dict], folder="bundles", with_sums=True) -> Path:
    import hashlib
    with zipfile.ZipFile(path, "w") as z:
        sums = []
        for pid, b in bundles.items():
            data = gzip.compress(json.dumps(b).encode())
            z.writestr(f"build/{folder}/{pid}.json.gz", data)
            sums.append(f"{hashlib.sha256(data).hexdigest()}  {folder}/{pid}.json.gz")
        z.writestr("__MACOSX/build/._junk", b"x")
        if with_sums:
            z.writestr("build/SHA256SUMS.txt", "\n".join(sums) + "\n")
    return path

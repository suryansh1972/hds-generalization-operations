"""Index one patient Bundle by resource type and id, and resolve references against the same Bundle only."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class BundleIndex:
    patient_key: str                                  # the bundle's file id, e.g. MIMIC-00001
    by_ref: dict[str, dict] = field(default_factory=dict)          # "Type/id" -> resource
    by_full_url: dict[str, dict] = field(default_factory=dict)     # entry.fullUrl -> resource
    by_type: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    duplicate_refs: list[str] = field(default_factory=list)        # "Type/id" seen more than once (kept: first)
    patient_ref: str | None = None
    patient_issue: str | None = None

    def resolve(self, reference: dict | str | None) -> tuple[str | None, dict | None]:
        """(normalised "Type/id" or the literal reference, resource or None). Only this bundle is searched."""
        ref = reference.get("reference") if isinstance(reference, dict) else reference
        if not ref:
            return None, None
        if ref in self.by_ref:
            return ref, self.by_ref[ref]
        if ref in self.by_full_url:
            r = self.by_full_url[ref]
            return f"{r['resourceType']}/{r['id']}", r
        parts = ref.rstrip("/").split("/")
        if len(parts) >= 2 and "/".join(parts[-2:]) in self.by_ref:   # absolute URL ending in Type/id
            key = "/".join(parts[-2:])
            return key, self.by_ref[key]
        return ref, None


def ref_id(ref: str | None) -> str | None:
    return ref.rsplit("/", 1)[-1] if ref else None


def index_bundle(patient_key: str, bundle: dict) -> BundleIndex:
    idx = BundleIndex(patient_key=patient_key)
    for entry in bundle.get("entry", []) or []:
        r = entry.get("resource")
        if not isinstance(r, dict) or "resourceType" not in r or "id" not in r:
            continue
        key = f"{r['resourceType']}/{r['id']}"
        if key in idx.by_ref:
            idx.duplicate_refs.append(key)
            continue
        idx.by_ref[key] = r
        idx.by_type[r["resourceType"]].append(r)
        if entry.get("fullUrl"):
            idx.by_full_url[entry["fullUrl"]] = r
    patients = idx.by_type.get("Patient", [])
    if len(patients) == 1:
        idx.patient_ref = f"Patient/{patients[0]['id']}"
    else:
        idx.patient_issue = f"{len(patients)} Patient resources in bundle"
    return idx

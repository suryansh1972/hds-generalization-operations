"""Patient bundle sources: a directory or a ``.zip`` of ``<patient>.json.gz`` FHIR Bundles.

Adapted from the old ``semgen.ingestion.coded_build`` (integrity check against ``SHA256SUMS.txt``), generalised so the
same class reads the HDS coded build (``bundles/`` folder, checksummed) and the original export (any folder, no
checksums). Nothing is extracted to disk and nothing is written. Members that are not patient bundles (``__MACOSX``
entries, ``.DS_Store``, uncompressed duplicates) are listed in ``ignored`` and never read.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

PATIENT_FILE = re.compile(r"(?:^|/)([A-Za-z0-9._-]+)\.json\.gz$")
SUMS = "SHA256SUMS.txt"


class SourceError(Exception):
    """The source is missing, unreadable, ambiguous or fails its integrity check."""


@dataclass
class BundleSource:
    path: Path
    folder: str | None = None          # only members whose parent folder has this name; None = any folder
    label: str = "bundles"
    ignored: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self._zip: zipfile.ZipFile | None = None
        self._members: dict[str, str] = {}   # patient id -> member name / relative path
        if self.path.is_file() and self.path.suffix == ".zip":
            try:
                self._zip = zipfile.ZipFile(self.path)
            except (OSError, zipfile.BadZipFile) as e:
                raise SourceError(f"{self.label}: archive unreadable: {self.path.name} ({e})") from e
            names = [n for n in self._zip.namelist() if not n.endswith("/")]
        elif self.path.is_dir():
            names = [str(p.relative_to(self.path)) for p in self.path.rglob("*") if p.is_file()]
        else:
            raise SourceError(f"{self.label}: not found (a directory or a .zip): {self.path}")
        for name in sorted(names):
            parts = name.split("/")
            m = PATIENT_FILE.search(name)
            in_folder = self.folder is None or (len(parts) >= 2 and parts[-2] == self.folder)
            if "__MACOSX" in parts or m is None or not in_folder:
                self.ignored.append(name)
                continue
            pid = m.group(1)
            if pid in self._members:
                raise SourceError(f"{self.label}: two bundles for patient {pid}: {self._members[pid]}, {name}")
            self._members[pid] = name
        if not self._members:
            raise SourceError(f"{self.label}: no <patient>.json.gz bundles in {self.path.name}")

    @property
    def name(self) -> str:
        return self.path.name

    def patient_ids(self) -> list[str]:
        return sorted(self._members)

    def member(self, patient_id: str) -> str:
        try:
            return self._members[patient_id]
        except KeyError as e:
            raise SourceError(f"{self.label}: no bundle for patient {patient_id!r}") from e

    def _read(self, name: str) -> bytes:
        try:
            if self._zip is not None:
                return self._zip.read(name)
            return (self.path / name).read_bytes()
        except (OSError, KeyError, zipfile.BadZipFile) as e:
            raise SourceError(f"{self.label}: cannot read {name} ({type(e).__name__})") from e

    def read_raw(self, patient_id: str) -> bytes:
        return self._read(self.member(patient_id))

    def load(self, patient_id: str) -> tuple[dict, str]:
        """The patient's Bundle and the sha256 of its stored (gzipped) bytes."""
        raw = self.read_raw(patient_id)
        try:
            bundle = json.loads(gzip.decompress(raw))
        except (OSError, ValueError) as e:
            raise SourceError(f"{self.label}: {self.member(patient_id)} is not gzipped JSON ({e})") from e
        if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle":
            raise SourceError(f"{self.label}: {self.member(patient_id)} is not a FHIR Bundle")
        return bundle, hashlib.sha256(raw).hexdigest()

    def verify_checksums(self) -> dict:
        """Check every file listed in a ``SHA256SUMS.txt`` beside the bundle folder, and that every bundle is listed."""
        if self._zip is not None:
            sums_names = [n for n in self._zip.namelist() if n.rsplit("/", 1)[-1] == SUMS and "__MACOSX" not in n]
        else:
            sums_names = [str(p.relative_to(self.path)) for p in self.path.rglob(SUMS)]
        if len(sums_names) != 1:
            raise SourceError(f"{self.label}: expected one {SUMS}, found {len(sums_names)}")
        prefix = sums_names[0][: -len(SUMS)]
        sums = self._read(sums_names[0])
        listed: set[str] = set()
        bad: list[str] = []
        for line in sums.decode("utf-8").splitlines():
            if not line.strip():
                continue
            digest, rel = line.split(maxsplit=1)
            rel = rel.strip().lstrip("*")
            listed.add(prefix + rel)
            try:
                if hashlib.sha256(self._read(prefix + rel)).hexdigest() != digest:
                    bad.append(f"{rel} (checksum mismatch)")
            except SourceError:
                bad.append(f"{rel} (missing)")
        bad += [f"{m} (not listed)" for m in self._members.values() if m not in listed]
        if bad:
            raise SourceError(f"{self.label}: integrity failure: {', '.join(sorted(bad)[:10])}")
        return {"files_verified": len(listed), "sha256sums_sha256": hashlib.sha256(sums).hexdigest()}

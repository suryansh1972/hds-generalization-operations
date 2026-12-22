"""The HDS coded FHIR build, the one patient data input: an extracted directory or the ``.zip`` archive.

Layout: ``SHA256SUMS.txt``, ``manifest.json``, ``bundles/<patient>.json.gz`` and ``derived/<patient>.json.gz``. Every
file listed in ``SHA256SUMS.txt`` must match; a bundle or derived file that is not listed is an integrity failure too.
Nothing is extracted to disk and nothing is written.
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

_PATIENT_ID = re.compile(r"[A-Za-z0-9._-]+")
SUMS = "SHA256SUMS.txt"


class FhirError(Exception):
    """The coded build is missing, unreadable, fails its integrity check, or a file is not what its layout says."""


class CodedBuild:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._zip: zipfile.ZipFile | None = None
        self._prefix = ""
        if self.path.is_dir():
            if not (self.path / "bundles").is_dir():
                raise FhirError(f"coded FHIR build has no bundles/ directory: {self.path.name}")
        elif self.path.is_file() and self.path.suffix == ".zip":
            try:
                self._zip = zipfile.ZipFile(self.path)
            except (OSError, zipfile.BadZipFile) as e:
                raise FhirError(f"coded FHIR archive unreadable: {self.path.name} ({e})") from e
            found = [n for n in self._zip.namelist() if n.rsplit("/", 1)[-1] == SUMS and not n.startswith("__MACOSX")]
            if len(found) != 1:
                raise FhirError(f"{self.path.name}: expected one {SUMS} in the archive, found {len(found)}")
            self._prefix = found[0][: -len(SUMS)]
        else:
            raise FhirError(f"coded FHIR build not found (a directory or a .zip): {self.path.name}")

    @property
    def name(self) -> str:
        return self.path.name

    def read(self, rel: str) -> bytes:
        try:
            if self._zip is not None:
                return self._zip.read(self._prefix + rel)
            return (self.path / rel).read_bytes()
        except (OSError, KeyError, zipfile.BadZipFile) as e:
            raise FhirError(f"coded build {self.name}: cannot read {rel} ({type(e).__name__})") from e

    def files(self, folder: str) -> list[str]:
        """``<folder>/<name>.json.gz`` members, sorted (empty when the folder is absent)."""
        if self._zip is not None:
            start = f"{self._prefix}{folder}/"
            return sorted(n[len(self._prefix):] for n in self._zip.namelist()
                          if n.startswith(start) and n.endswith(".json.gz"))
        d = self.path / folder
        return sorted(f"{folder}/{p.name}" for p in d.glob("*.json.gz")) if d.is_dir() else []

    def patient_ids(self) -> list[str]:
        """Every patient id with a bundle, sorted."""
        return [n.split("/", 1)[1].removesuffix(".json.gz") for n in self.files("bundles")]

    @staticmethod
    def member(folder: str, patient_id: str) -> str:
        if not _PATIENT_ID.fullmatch(patient_id):
            raise FhirError(f"invalid patient id: {patient_id!r}")
        return f"{folder}/{patient_id}.json.gz"

    def has(self, rel: str) -> bool:
        if self._zip is not None:
            return self._prefix + rel in self._zip.NameToInfo
        return (self.path / rel).is_file()

    def verify(self) -> dict:
        """Check every file listed in ``SHA256SUMS.txt`` and that every patient file is listed; every failure is
        reported together. Returns the build's manifest summary."""
        if not self.has(SUMS):
            raise FhirError(f"coded build {self.name}: {SUMS} missing")
        sums = self.read(SUMS)
        listed: set[str] = set()
        bad: list[str] = []
        for line in sums.decode("utf-8").splitlines():
            if not line.strip():
                continue
            digest, name = line.split(maxsplit=1)
            rel = name.strip().lstrip("*")
            listed.add(rel)
            if not self.has(rel):
                bad.append(f"{rel} (missing)")
            elif hashlib.sha256(self.read(rel)).hexdigest() != digest:
                bad.append(f"{rel} (checksum mismatch)")
        bad += [f"{rel} (not listed)" for folder in ("bundles", "derived") for rel in self.files(folder) if rel not in listed]
        if bad:
            raise FhirError(f"coded build {self.name}: integrity failure: {', '.join(sorted(bad)[:10])}"
                                  + (f" and {len(bad) - 10} more" if len(bad) > 10 else ""))
        manifest = json.loads(self.read("manifest.json")) if self.has("manifest.json") else {}
        return {"name": manifest.get("name"), "created_utc": manifest.get("created_utc"), "files_verified": len(listed),
                "sha256sums": hashlib.sha256(sums).hexdigest()}

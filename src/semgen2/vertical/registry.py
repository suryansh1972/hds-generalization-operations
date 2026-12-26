"""Load and validate the declarative observable registry, its terminology dictionaries and the codified Mayo ranges.

Nothing patient-specific lives here. The registry JSON is the only place clinical definitions are written.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from semgen2.vertical.intervals import validate_buckets

DEFAULT_REGISTRY = Path(__file__).resolve().parents[1] / "resources" / "observable_registry_v1.json"

# Documented reason-code vocabulary (unknown / unsupported results).
REASONS = {
    "unsupported_observable": "no registry entry and no terminology rule establishes what the observable is",
    "unknown_measurement_semantics": "the source definition does not establish measurement semantics",
    "not_applicable_for_semantics": "ordinal, encoded or categorical values have no reference interval or magnitude bucket",
    "invalid_measurement": "value outside the observable's defined domain, non-finite, or an unsupported comparator",
    "missing_required_unit": "the observable requires a unit and the record has none",
    "incompatible_unit": "the recorded unit is not accepted for the observable or cannot be converted",
    "unit_unverifiable": "the source documents that individual values may carry the wrong unit",
    "missing_reference_interval": "no applicable reference interval exists in any permitted source",
    "recorded_range_not_population_interval": "the recorded range is a source item constant, not a population interval",
    "recorded_range_type_unestablished": "the recorded range's meaning is not established for this observation category",
    "invalid_reference_interval": "the interval has no bounds or low > high",
    "incomplete_reference_interval": "only one bound is known and the other is not defined as open by the source",
    "ambiguous_reference_interval": "more than one different interval is equally applicable",
    "incompatible_specimen": "the interval's specimen differs from the observable's specimen",
    "unestablished_specimen": "the observable's specimen is not stated by its source definition",
    "insufficient_population_context": "a required population attribute (age, sex, pregnancy, smoking, elevation) is not recorded",
    "not_applicable_population": "the patient is outside the population the rule is defined for",
    "incompatible_method": "the rule is defined for a different measurement method",
    "ambiguous_censored_value": "a censored value (comparator) spans more than one state or bucket",
    "value_between_source_bands": "the value falls between two bands written at a coarser resolution",
    "value_outside_defined_buckets": "the value lies outside every defined bucket",
    "missing_measurement_context": "the rule requires a measurement condition (e.g. resting state) that no recorded element establishes",
    "unverified_reference_rule": "the external reference row has not been verified against its original source",
    "no_magnitude_definition": "no clinically justified bucket definition exists for the observable",
}


class RegistryError(Exception):
    pass


@dataclass
class Registry:
    raw: dict
    path: Path
    sha256: str
    observables: dict[str, dict] = field(default_factory=dict)
    dictionaries: dict[str, dict[str, dict]] = field(default_factory=dict)   # name -> itemid -> row
    code_system_dictionary: dict[str, str] = field(default_factory=dict)     # code system -> dictionary name
    mayo_rows: dict[tuple[str, str], list[dict]] = field(default_factory=dict)
    mayo_tests: dict[str, dict] = field(default_factory=dict)

    @property
    def version(self) -> str:
        return self.raw["version"]

    @property
    def bucket_sets(self) -> dict[str, dict]:
        return self.raw["bucket_sets"]

    @property
    def sources(self) -> dict[str, dict]:
        return self.raw["sources"]

    def conversion(self, from_ucum: str, to_ucum: str, scope: list[str]) -> dict | None:
        for c in self.raw["conversions"]:
            if c["from_ucum"] == from_ucum and c["to_ucum"] == to_ucum and set(c["scope"]) & set(scope):
                return c
        return None


def _read_dictionary(path: Path, key: str) -> dict[str, dict]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return {row[key]: row for row in csv.DictReader(f)}


def validate(raw: dict) -> list[str]:
    errors = []
    sources = raw.get("sources", {})
    for sid, bs in raw.get("bucket_sets", {}).items():
        errors += [f"{sid}: {e}" for e in validate_buckets(bs["buckets"])]
        if bs.get("source") not in sources:
            errors.append(f"{sid}: unknown source {bs.get('source')}")
    ctx_sources = raw.get("measurement_context_sources", {})
    for name, c in ctx_sources.items():
        if c.get("sources"):
            errors.append(f"measurement context {name}: recorded context sources are not supported in this version")
    seen = set()
    for o in raw.get("observables", []):
        k = o["observable_key"]
        if k in seen:
            errors.append(f"duplicate observable {k}")
        seen.add(k)
        for s in o.get("bucket_sets", []):
            if s not in raw.get("bucket_sets", {}):
                errors.append(f"{k}: unknown bucket set {s}")
        for ri in o.get("reference_intervals", []):
            if ri.get("source") not in sources:
                errors.append(f"{k}: interval {ri.get('interval_id')} unknown source")
            for ctx in ri.get("required_measurement_context", []):
                if ctx not in ctx_sources:
                    errors.append(f"{k}: interval {ri.get('interval_id')} requires undefined context {ctx}")
            if ri.get("low") is not None and ri.get("high") is not None and ri["low"] > ri["high"]:
                errors.append(f"{k}: interval {ri.get('interval_id')} low > high")
    return errors


def load_registry(path: Path | None = None, *, dict_dir: Path | None = None, refrange_db: Path | None = None) -> Registry:
    path = Path(path or DEFAULT_REGISTRY)
    data = path.read_bytes()
    raw = json.loads(data)
    errors = validate(raw)
    if errors:
        raise RegistryError("; ".join(errors))
    reg = Registry(raw=raw, path=path, sha256=hashlib.sha256(data).hexdigest(),
                   observables={o["observable_key"]: o for o in raw["observables"]})
    for name, d in raw.get("dictionaries", {}).items():
        for cs in d["code_systems"]:
            reg.code_system_dictionary[cs] = name
        if dict_dir is not None:
            reg.dictionaries[name] = _read_dictionary(Path(dict_dir) / d["file"], d["key"])
    if refrange_db is not None:
        _load_mayo(reg, Path(refrange_db))
    return reg


def _load_mayo(reg: Registry, db: Path) -> None:
    sel = reg.raw["mayo_selection"]
    wanted = {(m["mnemonic"], m["analyte"]) for o in reg.observables.values() for m in o.get("mayo", [])}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        for mn, an in sorted(wanted):
            q = ("SELECT * FROM ranges WHERE mnemonic=? AND analyte=? AND category=? AND source_section=? "
                 "AND (condition IS NULL OR condition='') ORDER BY rowid")
            rows = [dict(r) for r in con.execute(q, (mn, an, sel["category"], sel["source_section"]))]
            reg.mayo_rows[(mn, an)] = rows
            t = con.execute("SELECT mnemonic, test_id, name, specimen, result_kind, pdf_page FROM tests WHERE mnemonic=?",
                            (mn,)).fetchone()
            reg.mayo_tests[mn] = dict(t) if t else {}
    finally:
        con.close()

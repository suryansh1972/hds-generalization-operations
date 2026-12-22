"""Applicability of one disease–phenotype annotation to the KG disease it is attached to: deterministic, from the
release's own metadata, never a clinical judgement and never a score.

A DIS-PHE row of OptimusKG states that a disease *record* has a phenotype. HPO curates those rows against a specific
record (an OMIM, Orphanet or DECIPHER entry) or against literature; Open Targets then attaches them to an EFO / MONDO
node that may be broader than that record (a rare inherited form filed under a common disease). Only the metadata can
say which, so the rule reads only the row's ``references``, ``frequency``, ``qualifier_not`` and ``relation_conflict``
and the disease node's own cross-references:

| outcome      | rule (first that applies) |
|--------------|---------------------------|
| ``rejected`` | ``qualifier_not`` is true, or every stated frequency is explicitly zero (``0/N``, ``0%``, HPO ``Excluded``) |
| ``unresolved`` | sources conflict on the relation; or the row cites nothing at all; or the KG disease lists no OMIM / Orphanet / DECIPHER cross-reference to compare with |
| ``source_mapped`` | the row cites no disease record but cites a publication or other reference: the annotation was curated for a disease record the release does not name, and the knowledge source mapped it to this disease (OptimusKG 3.2: Open Targets' mapping of HPO annotations; 96,732 rows) |
| ``contextual`` (mapped Mendelian record) | as ``source_mapped``, but the rows of this disease citing the same references include a mode-of-inheritance term (HPO ``Mode of inheritance`` branch): they describe a Mendelian disease record, and the KG disease lists no OMIM / Orphanet / DECIPHER record, so the source mapped a narrower record onto it |
| ``applicable`` | a disease record the row cites is a cross-reference of the KG disease itself |
| ``contextual`` | the row cites disease records, none of which the KG disease lists: it was curated for another (possibly narrower) record |

Only ``applicable`` can support a primary motif. Nothing is inferred from a PMID, a disease name, an inheritance mode
or a positive frequency, and no frequency threshold exists: a positive frequency is kept as metadata only. A missing
frequency is unknown, never zero; a malformed one is reported ``invalid`` and is never read as support or as zero.
``applicable`` is an automated provenance check, not clinical validation.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

Applicability = Literal["applicable", "source_mapped", "contextual", "unresolved", "rejected"]
FrequencyStatus = Literal["missing", "positive", "zero", "invalid"]

RULE_ID = "semgen.annotation.applicability"
RULE_VERSION = "3"   # 2: source_mapped split from unresolved; 3: Mendelian curation units on non-record nodes
MODE_OF_INHERITANCE = "HP_0000005"   # HPO structural root "Mode of inheritance" (an ontology branch, not a finding)

# reference / xref prefix -> the canonical prefix used to compare a cited record with the node's cross-references
_RECORD_PREFIXES = {"OMIM": "OMIM", "ORPHA": "Orphanet", "Orphanet": "Orphanet", "ORPHANET": "Orphanet",
                    "DECIPHER": "DECIPHER"}
_FRACTION = re.compile(r"(\d+)/(\d+)")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")
_HPO_FREQUENCY = re.compile(r"HP[:_](00402\d\d)")
_HPO_ZERO = "0040285"                 # "Excluded (0%)"
_HPO_POSITIVE = {"0040280", "0040281", "0040282", "0040283", "0040284"}   # obligate ... very rare


def disease_records(ids: Iterable[str]) -> tuple[str, ...]:
    """The OMIM / Orphanet / DECIPHER record ids among ``ids``, prefix-normalised, sorted and de-duplicated."""
    out = set()
    for i in ids:
        prefix, sep, local = i.partition(":")
        if sep and local and prefix in _RECORD_PREFIXES:
            out.add(f"{_RECORD_PREFIXES[prefix]}:{local}")
    return tuple(sorted(out))


def _one(value: str) -> FrequencyStatus:
    v = value.strip()
    if m := _FRACTION.fullmatch(v):
        n, d = int(m.group(1)), int(m.group(2))
        return "invalid" if d == 0 or n > d else "zero" if n == 0 else "positive"
    if m := _PERCENT.fullmatch(v):
        p = float(m.group(1))
        return "invalid" if p > 100 else "zero" if p == 0 else "positive"
    if m := _HPO_FREQUENCY.fullmatch(v):
        return "zero" if m.group(1) == _HPO_ZERO else "positive" if m.group(1) in _HPO_POSITIVE else "invalid"
    return "invalid"


def frequency_status(values: Iterable[str]) -> FrequencyStatus:
    """``missing`` (none stated), ``zero`` (every value explicitly zero), ``invalid`` (a value is malformed) or
    ``positive``. A mix of zero and positive values is ``positive``: not every statement is zero."""
    found = [_one(v) for v in values]
    if not found:
        return "missing"
    if "invalid" in found:
        return "invalid"
    return "zero" if all(s == "zero" for s in found) else "positive"


def assess(*, disease: str, references: Iterable[str], frequency: Iterable[str], qualifier_not: bool | None,
           relation_conflict: bool | None, node_records: Iterable[str],
           unit_mendelian: bool = False) -> tuple[Applicability, str]:
    """The applicability of one annotation of ``disease`` and the reason, by the table in the module docstring."""
    freq = tuple(frequency)
    if qualifier_not is True:
        return "rejected", "the row is negated (qualifier_not)"
    if frequency_status(freq) == "zero":
        return "rejected", f"explicit zero frequency ({', '.join(freq)}): observed in none of the cases"
    if relation_conflict is True:
        return "unresolved", "the sources conflict on the relation"
    cited = disease_records(references)
    if not cited:
        refs = sorted(set(references))
        if not refs:
            return "unresolved", "cites no reference at all"
        if unit_mendelian and not disease_records(node_records):
            return "contextual", (f"cites no disease record (references: {', '.join(refs)}) and its curation unit carries "
                                  f"a mode-of-inheritance term: a Mendelian disease record mapped onto {disease}, which "
                                  "lists no OMIM / Orphanet / DECIPHER record (another, narrower disease)")
        return "source_mapped", (f"cites no disease record (references: {', '.join(refs)}); the knowledge source "
                                 "mapped the annotation to this disease")
    own = set(disease_records(node_records))
    if not own:
        return "unresolved", (f"curated for {', '.join(cited)}; {disease} lists no OMIM / Orphanet / DECIPHER "
                              "cross-reference to compare with")
    if hit := sorted(own.intersection(cited)):
        return "applicable", f"curated for {', '.join(hit)}, a cross-reference of {disease}"
    return "contextual", (f"curated for {', '.join(cited)}, which {disease} does not list as a cross-reference "
                          "(another, possibly narrower, disease record)")

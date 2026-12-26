"""Separate a CodeableConcept's codings into what the record said (source) and what HDS wrote (canonical).

The HDS coded build marks every coding it wrote with the ``urn:hds:fhir:coding-added`` extension (``rule``,
``stage1-id``) and keeps the codings it replaced in the ``urn:hds:fhir:replaced-codings`` extension of the same
CodeableConcept. Source codings are therefore: the unmarked codings plus the replaced ones. An HDS coding is never
assumed to be an exact equivalent of the source: it is carried as a *candidate* canonical code with its provenance.

``restore_original`` reverses the build (replaced codings back, added codings and derived findings removed) so a
coded resource can be checked against the original export.
"""
from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass

HDS_ADDED = "urn:hds:fhir:coding-added"
HDS_REPLACED = "urn:hds:fhir:replaced-codings"
HDS_DERIVED_FINDING = "urn:hds:fhir:derived-finding"
HDS_URLS = (HDS_ADDED, HDS_REPLACED, HDS_DERIVED_FINDING)

# mapping_status values
HDS_REPLACED_SOURCE = "hds_replaced_source"        # HDS coding written; source codings recovered from replaced-codings
HDS_ADDED_ALONGSIDE = "hds_added_alongside_source"  # HDS coding written next to unmarked source codings
HDS_ADDED_NO_SOURCE = "hds_added_no_source"        # HDS coding, but no source coding recoverable (traceability gap)
SOURCE_ONLY = "source_only"                        # no HDS coding: the record's own codes only
NO_CODING = "no_coding"                            # no coding at all (text only or empty)


@dataclass(frozen=True)
class SourceCoding:
    system: str | None
    code: str | None
    display: str | None
    version: str | None
    origin: str            # "record" (unmarked coding) | "replaced_codings" (recovered from the HDS extension)


@dataclass(frozen=True)
class CanonicalCoding:
    system: str | None
    code: str | None
    rule: str | None
    stage1_ids: tuple[str, ...]


@dataclass(frozen=True)
class CodeSplit:
    source: tuple[SourceCoding, ...]
    canonical: tuple[CanonicalCoding, ...]
    mapping_status: str
    text: str | None

    @property
    def observable_key(self) -> str | None:
        """Identity of the observable: every source coding, sorted. Never the HDS coding."""
        keys = sorted({f"{c.system or ''}|{c.code or ''}" for c in self.source if c.code})
        if keys:
            return " + ".join(keys)
        return f"text|{self.text}" if self.text else None

    @property
    def label(self) -> str | None:
        for c in self.source:
            if c.display:
                return c.display
        return self.text

    def source_json(self) -> str:
        return json.dumps([asdict(c) for c in self.source], ensure_ascii=False)

    def canonical_json(self) -> str | None:
        return json.dumps([asdict(c) for c in self.canonical], ensure_ascii=False) if self.canonical else None


def _ext(element: dict, url: str) -> list[dict]:
    return [x for x in element.get("extension", []) or [] if x.get("url") == url]


def _added_meta(coding: dict) -> tuple[bool, str | None, tuple[str, ...]]:
    marks = _ext(coding, HDS_ADDED)
    if not marks:
        return False, None, ()
    rule, ids = None, []
    for mark in marks:
        for sub in mark.get("extension", []) or []:
            if sub.get("url") == "rule":
                rule = sub.get("valueString")
            elif sub.get("url") == "stage1-id":
                ids.append(sub.get("valueString"))
    return True, rule, tuple(i for i in ids if i)


def split_concept(cc: dict | None) -> CodeSplit:
    if not isinstance(cc, dict):
        return CodeSplit((), (), NO_CODING, None)
    source: list[SourceCoding] = []
    canonical: list[CanonicalCoding] = []
    for c in cc.get("coding", []) or []:
        added, rule, ids = _added_meta(c)
        if added:
            canonical.append(CanonicalCoding(c.get("system"), c.get("code"), rule, ids))
        else:
            source.append(SourceCoding(c.get("system"), c.get("code"), c.get("display"), c.get("version"), "record"))
    replaced: list[SourceCoding] = []
    for x in _ext(cc, HDS_REPLACED):
        for c in (x.get("valueCodeableConcept") or {}).get("coding", []) or []:
            replaced.append(SourceCoding(c.get("system"), c.get("code"), c.get("display"), c.get("version"),
                                         "replaced_codings"))
    if canonical and replaced:
        status = HDS_REPLACED_SOURCE
    elif canonical and source:
        status = HDS_ADDED_ALONGSIDE
    elif canonical:
        status = HDS_ADDED_NO_SOURCE
    elif source or replaced:
        status = SOURCE_ONLY
    else:
        status = NO_CODING
    return CodeSplit(tuple(source + replaced), tuple(canonical), status, cc.get("text"))


def restore_original(resource: dict) -> dict:
    """A copy of ``resource`` with the HDS build reversed (see module docstring). Coding order is not restored, so
    compare with ``canonical_form``."""
    def walk(node):
        if isinstance(node, list):
            return [walk(v) for v in node]
        if not isinstance(node, dict):
            return node
        out = {}
        replaced = [c for x in _ext(node, HDS_REPLACED) for c in (x.get("valueCodeableConcept") or {}).get("coding", [])]
        for k, v in node.items():
            if k == "extension":
                kept = [walk(x) for x in v if x.get("url") not in HDS_URLS]
                if kept:
                    out[k] = kept
            elif k == "coding" and isinstance(v, list):
                kept = [walk(c) for c in v if not _ext(c, HDS_ADDED)] + [copy.deepcopy(c) for c in replaced]
                if kept:
                    out[k] = kept
            else:
                out[k] = walk(v)
        if "coding" not in node and replaced:
            out["coding"] = copy.deepcopy(replaced)
        return out
    return walk(resource)


def canonical_form(node):
    """JSON-comparable form with every ``coding`` list sorted."""
    if isinstance(node, list):
        return [canonical_form(v) for v in node]
    if isinstance(node, dict):
        out = {k: canonical_form(v) for k, v in node.items()}
        if isinstance(out.get("coding"), list):
            out["coding"] = sorted(out["coding"], key=lambda c: json.dumps(c, sort_keys=True))
        return out
    return node

"""Annotation applicability and frequency rules (semgen.knowledge.annotation). Their effect on motifs: tests/test_motifs.py."""
from __future__ import annotations

import pytest

from semgen.knowledge import annotation
from semgen.knowledge.optimuskg import PhenotypeAssociation


@pytest.mark.parametrize("values,status", [
    ((), "missing"), (("0/4",), "zero"), (("1/8",), "positive"), (("6/6",), "positive"),
    (("0/4", "0/9"), "zero"), (("0/4", "3/5"), "positive"), (("0%",), "zero"), (("12%",), "positive"),
    (("HP:0040285",), "zero"), (("HP:0040283",), "positive"), (("HP_0040282",), "positive"),
    (("1/0",), "invalid"), (("5/3",), "invalid"), (("often",), "invalid"), (("HP:0040299",), "invalid"),
    (("120%",), "invalid"), (("0/4", "x"), "invalid"),
])
def test_frequency_status(values, status):
    assert annotation.frequency_status(values) == status


def _assess(**kw):
    base = {"disease": "D", "references": ("OMIM:1",), "frequency": (), "qualifier_not": False,
            "relation_conflict": False, "node_records": ("OMIM:1",)}
    return annotation.assess(**{**base, **kw})


@pytest.mark.parametrize("kw,expected", [
    ({}, "applicable"),
    ({"frequency": ("1/8",)}, "applicable"),                       # positive frequency: metadata, no threshold
    ({"frequency": ("0/4",)}, "rejected"),
    ({"frequency": ("6/6",)}, "applicable"),
    ({"frequency": ("bad",)}, "applicable"),                       # malformed: never read as zero or as support
    ({"qualifier_not": True}, "rejected"),
    ({"relation_conflict": True}, "unresolved"),
    ({"references": ("PMID:123",)}, "source_mapped"),              # literature only: the source mapped the record
    ({"references": ()}, "unresolved"),                            # nothing cited at all
    ({"node_records": ()}, "unresolved"),                          # nothing to compare with
    ({"node_records": ("UMLS:C1", "SCTID:9")}, "unresolved"),      # not disease-record cross-references
    ({"references": ("OMIM:2", "PMID:1")}, "contextual"),          # curated for another record
    ({"references": ("ORPHA:7",), "node_records": ("Orphanet:7",)}, "applicable"),   # prefix normalised
    ({"references": ("DECIPHER:3",), "node_records": ("DECIPHER:3",)}, "applicable"),
])
def test_applicability_rule(kw, expected):
    got, reason = _assess(**kw)
    assert got == expected and reason


def test_applicability_never_reads_names_or_pmids_as_disease_records():
    # a PMID and a disease name are never read as a disease record: the row stays source_mapped, never applicable
    assert _assess(references=("PMID:1",), disease="coronary artery disease (general)")[0] == "source_mapped"
    assert _assess(references=("PMID:1",), qualifier_not=True)[0] == "rejected"   # negation still wins


def test_association_exports_applicability_and_frequency():
    a = PhenotypeAssociation(release_digest="x", disease="D", phenotype="P", relation="PHENOTYPE_PRESENT", row=3,
                             references=("OMIM:1",), frequency=("0/4",), disease_records=("OMIM:1",))
    dumped = a.model_dump(mode="json")
    assert (dumped["applicability"], dumped["frequency_status"], dumped["frequency"]) == ("rejected", "zero", ["0/4"])
    assert "zero frequency" in dumped["applicability_reason"]
    assert PhenotypeAssociation.model_validate(dumped) == a     # round trip: computed fields are not inputs
    assert not set(dumped) & {"score", "confidence", "weight", "strength", "probability"}

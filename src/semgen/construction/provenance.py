"""Stage 5 additions read from the record, never from external knowledge: the codings behind every clinical member
(the record's own, HDS's, with how each relates to the record and whether reasoning may use it) and the longitudinal
derived statements of the member whose own events support them.

Neither changes membership, relations or qualification.
"""
from __future__ import annotations

from collections.abc import Iterable

from semgen.identification.identify import IdentificationResult
from semgen.ingestion.derived import FINDING_KINDS, MEDICATION_KINDS
from semgen.ingestion.fhir import Fact
from semgen.terminology.finding_check import CONFLICTING_CHECKS
from semgen.terminology.reconciliation import SNOMED, Terminology


def codings_of(facts: Iterable[Fact], ident: IdentificationResult, terms: Terminology) -> tuple[dict, ...]:
    """Every distinct coding of ``facts`` with its source, relation to the record, eligibility and HDS provenance;
    ``events`` counts the facts that carry it."""
    drugs = {m.code: m.accepted for m in ident.mappings if m.target == "drug"}
    out: dict[tuple, dict] = {}

    def add(system: str, code: str, source: str, relation: str, eligibility: str, **extra) -> None:
        row = out.setdefault((system, code, source, relation), {
            "system": system, "code": code, "source": source, "relation": relation, "eligibility": eligibility,
            "events": 0, **{k: v for k, v in extra.items() if v}})
        row["events"] += 1

    for f in facts:
        for c in f.raw_codings:
            add(c.system, c.code, "record", "original", "record", display=c.display)
        if f.kind == "finding":
            check = ident.finding_checks.get(f.fact_id, "not_verifiable_no_bucket")
            use = "excluded" if check in CONFLICTING_CHECKS else "reasoning" if check.startswith("agrees") else "exploratory"
            for a in f.added:
                add(a.system, a.code, "hds_derived_finding", check, use, rule=a.rule, stage1_ids=list(a.stage1_ids))
            continue
        assessed = {x.code: x for x in terms.assess_codes(f)} if f.kind in ("condition", "procedure") else {}
        for a in f.added:
            provenance = {"rule": a.rule, "stage1_ids": list(a.stage1_ids)}
            if f.kind in ("condition", "procedure") and a.system == SNOMED:
                x = assessed[a.code]
                add(a.system, a.code, "hds_added", x.relation, x.eligibility, verification=list(x.evidence), **provenance)
            elif f.kind == "medication":
                add(a.system, a.code, "hds_added", "ingredient_reading",
                    "reasoning" if drugs.get(a.code) else "exploratory", **provenance)
            elif f.kind == "observation":
                add(a.system, a.code, "hds_added", "test_code", "not_used", **provenance)
            else:
                add(a.system, a.code, "hds_added", "hds_reading", "exploratory", **provenance)
    return tuple(v for _, v in sorted(out.items()))


def longitudinal_of(member: dict, ident: IdentificationResult) -> tuple[dict, ...]:
    """The derived statements about this attribute: its type, its concept and its own events must all agree (a
    statement is never attached to another concept because it shares a stay)."""
    kinds = {"medication": MEDICATION_KINDS, "measurement_phenotype": FINDING_KINDS}.get(member.get("kind", ""))
    if member.get("role") != "attribute" or kinds is None:
        return ()
    facts = set(member.get("source_fact_ids", ()))
    codes = {c.get("code") for c in member.get("components") or ()}
    drugs = {c.get("kg_drug") for c in member.get("components") or ()} - {None}
    out = []
    for d in ident.derived:
        if d.kind not in kinds or not (own := facts.intersection(d.supporting_fact_ids)):
            continue
        if member["kind"] == "medication" and not (d.words_only or d.code in codes or drugs.intersection(d.stage1_ids)):
            continue
        out.append({**d.model_dump(mode="json", exclude={"patient_id", "supporting_fact_ids"}),
                    "supporting_fact_ids": sorted(own)})
    return tuple(out)


def annotate(members: Iterable[dict], disease_facts: dict[str, list[Fact]], ident: IdentificationResult,
             terms: Terminology) -> None:
    """Add ``codings`` and ``longitudinal`` to the motif's clinical members (context concepts are external knowledge
    and have neither)."""
    by_id = {f.fact_id: f for f in ident.record.facts}
    for m in members:
        if m.get("role") == "disease_concept":
            m["codings"] = codings_of(disease_facts.get(m.get("disease_key", ""), ()), ident, terms)
        elif m.get("role") in ("diagnosis", "attribute", "observation", "context_measurement"):
            m["codings"] = codings_of([by_id[i] for i in m.get("source_fact_ids", ()) if i in by_id], ident, terms)
            m["longitudinal"] = longitudinal_of(m, ident)

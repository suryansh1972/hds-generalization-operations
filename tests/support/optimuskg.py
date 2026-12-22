"""A tiny synthetic OptimusKG release (invented ids) with the column names and struct fields of OptimusKG 3.2.

The default rows cite ``OMIM:1`` and the default diseases list it as a cross-reference, so their annotations are
``applicable`` (``semgen.knowledge.annotation``); tests of the other outcomes override ``references`` or ``xrefs``."""
from __future__ import annotations

import json
from pathlib import Path

import polars as pl


def dp_row(disease: str, phenotype: str, **props) -> dict:
    """One DIS-PHE edge row; ``props`` override the property struct's fields."""
    p = {"aspect": ["P"], "bio_curation": ["HPO:x"], "evidence_type": ["PCS"], "frequency": [], "modifiers": [],
         "onset": [], "qualifier_not": False, "references": ["OMIM:1"], "sexes": [],
         "sources": {"direct": ["OPEN_TARGETS"], "indirect": ["HPO"]},
         "relation_assertions": [{"source": "OPEN_TARGETS", "relation": "PHENOTYPE_PRESENT"}],
         "relation_conflict": False}
    p.update(props)
    return {"from": disease, "to": phenotype, "label": "DIS-PHE", "relation": "PHENOTYPE_PRESENT", "undirected": True,
            "properties": p}


def default_disease_phenotype() -> list[dict]:
    return [
        dp_row("MONDO_1", "HP_1", evidence_type=["IEA"], frequency=["HP:0040283"]),
        dp_row("MONDO_1", "HP_2", qualifier_not=True),
        dp_row("MONDO_2", "HP_1"),
        dp_row("MONDO_2", "HP_1", sources={"direct": ["HPO", "OPEN_TARGETS"], "indirect": []}),
    ]


def _dd_row(drug: str, disease: str) -> dict:
    return {"from": drug, "to": disease, "label": "DRG-DIS", "relation": "INDICATION", "undirected": True,
            "properties": {"sources": {"direct": ["DRUG_CENTRAL", "OPEN_TARGETS"], "indirect": []},
                           "structure_id": "1", "drug_disease_id": "11", "reference_ids": ["NCT1"],
                           "highest_clinical_trial_phase": 3.0,
                           "relation_assertions": [{"source": "DRUG_CENTRAL", "relation": "OFF_LABEL_USE"},
                                                   {"source": "OPEN_TARGETS", "relation": "INDICATION"}],
                           "relation_conflict": True}}


def _node(i: dict, label: str, **props) -> dict:
    return {"id": i["id"], "label": label, "properties": {"name": i.get("name", i["id"]), **props}}


def _parent_edge(f: str, t: str, label: str, relation: str, undirected: bool = False) -> dict:
    return {"from": f, "to": t, "label": label, "relation": relation, "undirected": undirected, "properties": "{}"}


def write_release(root: Path, *, disease_phenotype: list[dict] | None = None, drug_disease: list[dict] | None = None,
                  diseases: list[dict] | None = None, phenotypes: list[dict] | None = None,
                  drugs: list[dict] | None = None, phe_parents: list[tuple[str, str]] | None = None,
                  context_edges: list[dict] | None = None, disease_genes: list[dict] | None = None,
                  genes: list[dict] | None = None, exposures: list[dict] | None = None) -> Path:
    """Write ``edges/`` and ``nodes/`` Parquet files under ``root`` (created) and return it. ``phe_parents``
    (parent, child) pairs go to the combined ``edges.parquet`` (always written), with distractor rows that must not be
    read as HPO parents (other labels, another relation, an undirected PHE-PHE PARENT row, a PARENT row whose ends are
    not phenotype nodes). The enrichment-only tables are optional: ``context_edges`` (``DIS-DIS`` / ``DRG-GEN`` /
    ``EXP-DIS`` rows, JSON-string properties as in the release) join ``edges.parquet``; ``disease_genes`` writes
    ``edges/disease_gene.parquet``, ``genes`` ``nodes/gene.parquet`` and ``exposures`` the ``EXP`` rows of
    ``nodes.parquet``."""
    diseases = diseases if diseases is not None else [
        {"id": "MONDO_1", "xrefs": ["SCTID:111", "UMLS:C1", "OMIM:1"]},
        {"id": "MONDO_2", "xrefs": ["OMIM:1"], "snomed_concept_ids": ["111.0"]},
        {"id": "EFO_3"}]
    phenotypes = phenotypes if phenotypes is not None else [
        {"id": "HP_1", "version": "2025-05-06"}, {"id": "HP_2", "version": "2025-05-06"},
        {"id": "EFO_3", "version": "2025-05-06"}]
    drugs = drugs if drugs is not None else [{"id": "CHEMBL1"}, {"id": "DRUGBANK:DB1"}]
    tables = {
        "edges/disease_phenotype.parquet": disease_phenotype if disease_phenotype is not None
        else default_disease_phenotype(),
        "edges/drug_disease.parquet": drug_disease if drug_disease is not None else [_dd_row("CHEMBL1", "MONDO_1")],
        "nodes/disease.parquet": [_node(d, "DIS", xrefs=d.get("xrefs", []), umls_cui=d.get("umls_cui"),
                                        therapeutic_areas=d.get("therapeutic_areas", [])) for d in diseases],
        "nodes/phenotype.parquet": [_node(p, "PHE", ontology={"version": p.get("version")}, xrefs=p.get("xrefs", []),
                                          umls_cui=p.get("umls_cui")) for p in phenotypes],
        "nodes/drug.parquet": [_node(d, "DRG", source_ids=d.get("source_ids", [])) for d in drugs],
    }
    tables["edges.parquet"] = [_parent_edge(f, t, "PHE-PHE", "PARENT") for f, t in phe_parents or []] + [
        _parent_edge("MONDO_0", "MONDO_1", "DIS-DIS", "PARENT"), _parent_edge("GENE_1", "HP_1", "PHE-GEN", "PARENT"),
        _parent_edge("HP_9", "HP_1", "PHE-PHE", "RELATED"),
        _parent_edge("HP_8", "HP_1", "PHE-PHE", "PARENT", undirected=True),
        _parent_edge("MONDO_1", "HP_1", "PHE-PHE", "PARENT")] + list(context_edges or [])
    if disease_genes is not None:
        tables["edges/disease_gene.parquet"] = disease_genes
    if genes is not None:
        tables["nodes/gene.parquet"] = [{"id": g["id"], "label": "GEN",
                                         "properties": {"symbol": g.get("symbol"), "name": g.get("name")}}
                                        for g in genes]
    if exposures is not None:
        tables["nodes.parquet"] = [{"id": e["id"], "label": "EXP", "properties": json.dumps({"name": e.get("name")})}
                                   for e in exposures]
    for rel, rows in tables.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows).write_parquet(root / rel)
    return root


def drug_disease_row(drug: str, disease: str, relation: str = "INDICATION", conflict: bool = False,
                     sources: tuple[str, ...] = ("DRUG_CENTRAL", "OPEN_TARGETS"),
                     indirect: tuple[str, ...] = ()) -> dict:
    row = _dd_row(drug, disease)
    row["relation"] = relation
    row["properties"]["relation_conflict"] = conflict
    row["properties"]["sources"] = {"direct": list(sources), "indirect": list(indirect)}
    return row


def context_edge(f: str, t: str, label: str, relation: str, **props) -> dict:
    """One enrichment-only row of ``edges.parquet`` (properties are a JSON string there)."""
    return {"from": f, "to": t, "label": label, "relation": relation, "undirected": False,
            "properties": json.dumps(props)}


def disease_gene_row(disease: str, gene: str, sources: list[str], score: float = 0.5) -> dict:
    return {"from": disease, "to": gene, "label": "DIS-GEN", "relation": "ASSOCIATED_WITH", "undirected": True,
            "properties": {"evidence_score": score, "disgenet_score": score if "DISGENET" in sources else None,
                           "number_of_pmids": 2, "sources": {"direct": sources, "indirect": []}}}

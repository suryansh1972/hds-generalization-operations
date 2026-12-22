"""OptimusKG knowledge adapter: node facts, disease–phenotype and drug–disease rows, HPO parents. Read-only.

Everything this module returns is external knowledge (``prov="context"``), never a patient assertion. It decides
nothing about a patient: terminology reconciliation (``semgen.terminology.reconciliation``) and relation extraction
(``semgen.identification.relations``) read it.

What is read, per release directory:

- ``nodes/{disease,phenotype,drug}.parquet``: each node's kind and name; disease and phenotype ``xrefs``,
  ``umls_cui``; disease ``therapeutic_areas``; drug ``source_ids`` (DrugBank ids of ChEMBL-keyed drugs).
  ``snomed_concept_ids`` is not read: in 3.2 it is float-serialised, some values in lossy scientific notation;
  SNOMED CT ids come from the string ``xrefs`` (``SCTID:``, ``SNOMEDCT_US:``, ``SNOMEDCT:``) only;
- ``edges/disease_phenotype.parquet``: every DIS-PHE row verbatim, with its ``semgen.knowledge.annotation`` applicability;
- ``edges/drug_disease.parquet``: every DRG-DIS row verbatim, with each source's own relation
  (``relation_assertions``), the references and the highest clinical-trial phase. The merged edge label is never
  read as a source's statement: 1,088 INDICATION edges of 3.2 carry a DrugCentral OFF_LABEL_USE assertion;
- ``edges.parquet``: the directed ``PHE-PHE`` ``PARENT`` rows (``from`` is the parent), kept only when both ends are
  phenotype nodes with ``HP_`` ids (the release also has 142 ``DIS-DIS`` ``PARENT`` rows that start at a ``PHE`` node);
  and, by endpoints, any row between given nodes (``edges_between``: every label and relation, verbatim).

``KnowledgeSnapshot`` makes a run reproducible: every file read with its sha256 and size, the pinned HPO version
against the versions the phenotype nodes state, and the adapter's rules; ``digest`` hashes all of it.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import polars as pl
from pydantic import computed_field

import semgen.knowledge.annotation as annotation
from semgen.model import _Frozen

DEFAULT_HPO_VERSION = "2025-05-06"
FILES = ("edges.parquet", "edges/disease_phenotype.parquet", "edges/drug_disease.parquet", "nodes/disease.parquet",
         "nodes/drug.parquet", "nodes/phenotype.parquet")
# Read only by motif enrichment (``context_*`` lookups), lazily; a missing one makes that category unavailable.
CONTEXT_FILES = ("edges/disease_gene.parquet", "nodes/gene.parquet", "nodes.parquet")
# Disease-gene rows used for enrichment: those a second, independent source asserts as well (see ``disease_genes``).
DISEASE_GENE_CORROBORATING_SOURCE = "DISGENET"
_COLUMNS = {"edges": ("from", "to", "relation", "properties"), "nodes": ("id", "properties")}
# Fields of the ``properties`` struct this adapter reads: a release without one is refused, never read as empty.
_FIELDS = {
    "edges/disease_phenotype.parquet": ("aspect", "bio_curation", "evidence_type", "frequency", "modifiers", "onset",
                                        "qualifier_not", "references", "sexes", "sources", "relation_assertions",
                                        "relation_conflict"),
    "edges/drug_disease.parquet": ("sources", "drug_disease_id", "reference_ids", "highest_clinical_trial_phase",
                                   "relation_assertions", "relation_conflict"),
    "nodes/disease.parquet": ("name", "xrefs", "umls_cui", "therapeutic_areas"),
    "nodes/phenotype.parquet": ("name", "xrefs", "umls_cui", "ontology"),
    "nodes/drug.parquet": ("name", "source_ids"),
}
_KINDS = (("disease", "nodes/disease.parquet"), ("phenotype", "nodes/phenotype.parquet"), ("drug", "nodes/drug.parquet"))
ONTOLOGY_FILE = "edges.parquet"
_ONTOLOGY_COLUMNS = ("from", "to", "label", "relation", "undirected")
# xref prefix -> code system of the patient record it can be compared with (exact code identity only)
XREF_SYSTEMS = {"SCTID": "SNOMEDCT_US", "SNOMEDCT_US": "SNOMEDCT_US", "SNOMEDCT": "SNOMEDCT_US",
                "ICD9": "ICD9CM", "ICD9CM": "ICD9CM", "ICD10CM": "ICD10CM"}
_CUI = re.compile(r"C\d{7}")
_DRUGBANK = re.compile(r"DB\d{5}")


def norm_code(code: str) -> str:
    """Comparable form of a classification code: punctuation removed, upper case (``E11.9`` == ``E119``)."""
    return re.sub(r"[^0-9A-Za-z]", "", code).upper()


class KnowledgeUnavailable(Exception):
    """The knowledge release is missing, incomplete or unreadable."""


class SourceFile(_Frozen):
    path: str   # relative to the release directory
    sha256: str
    bytes: int


class KnowledgeSnapshot(_Frozen):
    source: str = "OptimusKG"
    release: str   # a label (the release directory's name); the file hashes are the identity
    files: tuple[SourceFile, ...]
    hpo_version_pinned: str
    hpo_versions_observed: tuple[tuple[str, int], ...]
    hpo_version_matches: bool
    context_files: tuple[SourceFile, ...] = ()   # enrichment-only files present in the release
    annotation_rule: str = f"{annotation.RULE_ID}/{annotation.RULE_VERSION}"
    snomed_ids_from: Literal["string_xrefs_only"] = "string_xrefs_only"
    phenotype_parents: Literal["PHE-PHE PARENT, both ends HP_ phenotype nodes"] = (
        "PHE-PHE PARENT, both ends HP_ phenotype nodes")

    @property
    def digest(self) -> str:
        """sha256 of everything above except the ``release`` label, canonically serialised."""
        text = json.dumps(self.model_dump(mode="json", exclude={"release"}), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


class KGNode(_Frozen):
    id: str
    kinds: tuple[str, ...]            # disease / phenotype / drug (a release id may be in two node files)
    name: str | None = None
    xrefs: tuple[str, ...] = ()
    umls_cuis: tuple[str, ...] = ()   # ``umls_cui`` plus ``UMLS:`` / ``MEDGEN:`` xrefs that are CUIs
    therapeutic_areas: tuple[str, ...] = ()
    drugbank_ids: tuple[str, ...] = ()


class RelationAssertion(_Frozen):
    source: str
    relation: str


class PhenotypeAssociation(_Frozen):
    """A DIS-PHE edge of the release, verbatim: what the knowledge source states, not what the patient has."""

    release_digest: str
    disease: str
    phenotype: str
    relation: str
    row: int   # 0-based row of this association in edges/disease_phenotype.parquet: its identity in the release
    evidence_type: tuple[str, ...] = ()
    frequency: tuple[str, ...] = ()
    onset: tuple[str, ...] = ()
    modifiers: tuple[str, ...] = ()
    sexes: tuple[str, ...] = ()
    aspect: tuple[str, ...] = ()
    bio_curation: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    qualifier_not: bool | None = None
    sources_direct: tuple[str, ...] = ()
    sources_indirect: tuple[str, ...] = ()
    relation_assertions: tuple[RelationAssertion, ...] = ()
    relation_conflict: bool | None = None
    disease_records: tuple[str, ...] = ()   # the disease node's OMIM / Orphanet / DECIPHER cross-references
    curation_unit_mendelian: bool = False   # rows of this disease with the same references hold a mode-of-inheritance term
    prov: Literal["context"] = "context"

    def _assessed(self) -> tuple[annotation.Applicability, str]:
        return annotation.assess(disease=self.disease, references=self.references, frequency=self.frequency,
                                 qualifier_not=self.qualifier_not, relation_conflict=self.relation_conflict,
                                 node_records=self.disease_records, unit_mendelian=self.curation_unit_mendelian)

    @computed_field   # type: ignore[prop-decorator]
    @property
    def applicability(self) -> annotation.Applicability:
        return self._assessed()[0]

    @computed_field   # type: ignore[prop-decorator]
    @property
    def applicability_reason(self) -> str:
        return self._assessed()[1]

    @computed_field   # type: ignore[prop-decorator]
    @property
    def frequency_status(self) -> annotation.FrequencyStatus:
        return annotation.frequency_status(self.frequency)


class DrugDiseaseAssociation(_Frozen):
    """A DRG-DIS edge of the release, verbatim. An INDICATION here never means the patient was treated for it."""

    release_digest: str
    drug: str
    disease: str
    relation: str          # the merged edge label; each source's own statement is in ``relation_assertions``
    row: int
    drug_disease_id: str | None = None
    sources_direct: tuple[str, ...] = ()
    sources_indirect: tuple[str, ...] = ()
    reference_ids: tuple[str, ...] = ()
    highest_clinical_trial_phase: float | None = None
    relation_assertions: tuple[RelationAssertion, ...] = ()
    relation_conflict: bool | None = None
    prov: Literal["context"] = "context"


def _t(v: Any) -> tuple:
    return tuple(v or ())


def _common(p: dict) -> dict[str, Any]:
    """The provenance fields DIS-PHE and DRG-DIS share."""
    src = p.get("sources") or {}
    return {"sources_direct": _t(src.get("direct")), "sources_indirect": _t(src.get("indirect")),
            "relation_assertions": tuple(RelationAssertion(**a) for a in p.get("relation_assertions") or ()),
            "relation_conflict": p.get("relation_conflict")}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_PASS_THROUGH = (KeyboardInterrupt, SystemExit, GeneratorExit)


def _read(directory: Path, rel: str, columns: tuple[str, ...]) -> pl.DataFrame:
    p = directory / rel
    if not p.is_file():
        raise KnowledgeUnavailable(f"OptimusKG file missing: {rel} (in {directory.name})")
    try:
        schema = pl.read_parquet_schema(p)
    except BaseException as e:   # a damaged file: polars errors, or a Rust panic (PanicException is a BaseException)
        if isinstance(e, _PASS_THROUGH):
            raise
        raise KnowledgeUnavailable(f"OptimusKG file unreadable: {rel} ({e})") from e
    if missing := [c for c in _COLUMNS[rel.split("/")[0]] if c not in schema]:
        raise KnowledgeUnavailable(f"OptimusKG file {rel}: missing column(s) {missing}")
    props = schema["properties"]
    have = {f.name for f in props.fields} if isinstance(props, pl.Struct) else set()
    if missing := [f for f in _FIELDS[rel] if f not in have]:
        raise KnowledgeUnavailable(f"OptimusKG file {rel}: missing properties field(s) {missing}")
    try:
        return pl.read_parquet(p, columns=list(columns))
    except BaseException as e:
        if isinstance(e, _PASS_THROUGH):
            raise
        raise KnowledgeUnavailable(f"OptimusKG file unreadable: {rel} ({e})") from e


def _read_parent_rows(directory: Path) -> list[tuple[str, str]]:
    """(parent, child) pairs of the directed PHE-PHE PARENT rows of ``edges.parquet`` (``properties`` not read)."""
    p = directory / ONTOLOGY_FILE
    if not p.is_file():
        raise KnowledgeUnavailable(f"OptimusKG file missing: {ONTOLOGY_FILE} (in {directory.name})")
    try:
        schema = pl.read_parquet_schema(p)
        if missing := [c for c in _ONTOLOGY_COLUMNS if c not in schema]:
            raise KnowledgeUnavailable(f"OptimusKG file {ONTOLOGY_FILE}: missing column(s) {missing}")
        rows = (pl.scan_parquet(p)
                .filter((pl.col("label") == "PHE-PHE") & (pl.col("relation") == "PARENT") & ~pl.col("undirected"))
                .select("from", "to").collect())
    except KnowledgeUnavailable:
        raise
    except BaseException as e:   # a damaged file, as in _read
        if isinstance(e, _PASS_THROUGH):
            raise
        raise KnowledgeUnavailable(f"OptimusKG file unreadable: {ONTOLOGY_FILE} ({e})") from e
    return list(rows.iter_rows())


class ContextEdge(_Frozen):
    """One typed OptimusKG edge used to enrich a motif with external knowledge, verbatim (``prov="context"``)."""

    label: str                      # the release's edge label (DIS-GEN, DRG-GEN, EXP-DIS, DIS-DIS)
    relation: str
    source_id: str                  # the edge's ``from``
    target_id: str                  # the edge's ``to``
    sources: tuple[str, ...] = ()   # direct sources
    references: tuple[str, ...] = ()
    scores: tuple[tuple[str, float], ...] = ()   # evidence scores the row states (never thresholded)
    assertions: tuple[str, ...] = ()             # "SOURCE:RELATION" each source states
    detail: tuple[str, ...] = ()                 # readable extra statements (mechanism, outcome relationship)
    undirected: bool = False                     # the release's own ``undirected`` flag
    conflict: bool = False                       # ``relation_conflict``: the sources disagree on the relation
    negated: bool = False                        # ``qualifier_not``: the row states the relation does not hold
    prov: Literal["context"] = "context"


class _ContextIndex:
    """The enrichment-only rows of a release, loaded once on first use."""

    def __init__(self, d: Path, diseases: set[str]) -> None:
        self.available: dict[str, bool] = {}
        self.parents: dict[str, list[str]] = {}
        self.targets: dict[str, list[ContextEdge]] = {}
        self.exposures: dict[str, list[ContextEdge]] = {}
        self.genes: dict[str, list[ContextEdge]] = {}
        self.gene_rows_all: dict[str, int] = {}
        self.names: dict[str, tuple[str, str | None]] = {}   # id -> (entity type, name)
        p = d / ONTOLOGY_FILE
        pg = (pl.scan_parquet(p).filter(pl.col("label") == "PHE-GEN").select("from", "to").collect()
              .group_by("from").agg(pl.col("to")))
        self.phe_genes: dict[str, frozenset[str]] = {a: frozenset(b) for a, b in pg.iter_rows()}
        self.drug_phe: dict[str, list[DrugPhenotypeRow]] = {}
        self.phe_drug: dict[str, list[DrugPhenotypeRow]] = {}
        dpe = (pl.scan_parquet(p).filter(pl.col("label") == "DRG-PHE").select("from", "to", "relation", "properties")
               .collect())
        for row, (a, b, rel, props) in enumerate(dpe.iter_rows()):
            pr = json.loads(props) if props else {}
            x = DrugPhenotypeRow(drug=a, phenotype=b, relation=rel, row=row,
                                 sources=tuple((pr.get("sources") or {}).get("direct") or ()),
                                 references=tuple(pr.get("reference_ids") or ()),
                                 phase=pr.get("highest_clinical_trial_phase"), conflict=pr.get("relation_conflict"))
            self.drug_phe.setdefault(a, []).append(x)
            self.phe_drug.setdefault(b, []).append(x)
        ddr = (pl.scan_parquet(p).filter((pl.col("label") == "DRG-DRG") & (pl.col("relation") == "SYNERGISTIC_INTERACTION"))
               .select("from", "to").collect())
        self.interactions = ddr
        rows = (pl.scan_parquet(p).filter(pl.col("label").is_in(["DIS-DIS", "DRG-GEN", "EXP-DIS"]))
                .select("from", "to", "label", "relation", "properties").collect())
        for a, b, label, rel, props in rows.iter_rows():
            pr = json.loads(props) if props else {}
            if label == "DIS-DIS":
                if rel == "PARENT" and a in diseases and b in diseases:   # from = parent (release direction)
                    self.parents.setdefault(b, []).append(a)
                continue
            srcs = tuple((pr.get("sources") or {}).get("direct") or ())
            asserts = tuple(f"{x.get('source')}:{x.get('relation')}" for x in pr.get("relation_assertions") or ())
            if label == "DRG-GEN":
                self.targets.setdefault(a, []).append(ContextEdge(
                    label=label, relation=rel, source_id=a, target_id=b, sources=srcs, assertions=asserts,
                    references=tuple(pr.get("source_ids") or ()), detail=tuple(pr.get("mechanisms_of_action") or ())))
            else:
                self.exposures.setdefault(b, []).append(ContextEdge(
                    label=label, relation=rel, source_id=a, target_id=b, sources=srcs,
                    references=tuple(f"PMID:{r}" for r in pr.get("references") or ()),
                    detail=tuple(f"outcome relationship: {o}" for o in pr.get("outcome_relationships") or ())))
        self.available.update({"DIS-DIS": True, "DRG-GEN": True, "EXP-DIS": True})
        dg = d / "edges/disease_gene.parquet"
        self.available["DIS-GEN"] = dg.is_file()
        if dg.is_file():
            src = pl.col("properties").struct.field("sources").struct.field("direct")
            counts = pl.scan_parquet(dg).group_by("from").len().collect()
            self.gene_rows_all = dict(counts.iter_rows())
            kept = (pl.scan_parquet(dg).filter(src.list.contains(DISEASE_GENE_CORROBORATING_SOURCE))
                    .select("from", "to", "relation", src.alias("src"),
                            pl.col("properties").struct.field("evidence_score").alias("evidence_score"),
                            pl.col("properties").struct.field("disgenet_score").alias("disgenet_score"),
                            pl.col("properties").struct.field("number_of_pmids").alias("number_of_pmids"))
                    .collect())
            for a, b, rel, srcs, ev, dgs, npm in kept.iter_rows():
                scores = tuple((k, float(v)) for k, v in (("open_targets_evidence_score", ev),
                                                          ("disgenet_score", dgs), ("number_of_pmids", npm))
                               if v is not None)
                self.genes.setdefault(a, []).append(ContextEdge(label="DIS-GEN", relation=rel, source_id=a,
                                                                target_id=b, sources=tuple(srcs or ()), scores=scores))
        gn = d / "nodes/gene.parquet"
        self.available["genes_named"] = gn.is_file()
        if gn.is_file():
            g = pl.read_parquet(gn, columns=["id", "properties"]).select(
                "id", pl.col("properties").struct.field("symbol"), pl.col("properties").struct.field("name"))
            for i, sym, name in g.iter_rows():
                self.names[i] = ("gene", f"{sym} ({name})" if sym and name else sym or name)
        nn = d / "nodes.parquet"
        if nn.is_file():
            ex = pl.scan_parquet(nn).filter(pl.col("label") == "EXP").select("id", "properties").collect()
            for i, props in ex.iter_rows():
                self.names[i] = ("exposure", (json.loads(props) if props else {}).get("name"))
        for v in (*self.targets.values(), *self.exposures.values(), *self.genes.values()):
            v.sort(key=lambda e: (e.source_id, e.target_id, e.relation))


class DrugPhenotypeRow(_Frozen):
    """A DRG-PHE edge of the release, verbatim (indication, off-label use, adverse reaction, association,
    contraindication). It states a statement of the knowledge source, not that a patient had the effect."""

    drug: str
    phenotype: str
    relation: str
    row: int                 # 0-based row among the release's DRG-PHE rows: its identity
    sources: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    phase: float | None = None
    conflict: bool | None = None
    prov: Literal["context"] = "context"


class OptimusKG:
    """One OptimusKG release directory (``edges/`` and ``nodes/`` Parquet files plus ``edges.parquet``), read-only."""

    def __init__(self, snapshot: KnowledgeSnapshot, nodes: dict[str, KGNode],
                 phenotypes: dict[str, tuple[PhenotypeAssociation, ...]],
                 drug_disease: dict[tuple[str, str], tuple[DrugDiseaseAssociation, ...]],
                 parents: dict[str, tuple[str, ...]], directory: Path | None = None) -> None:
        self.snapshot = snapshot
        self._dir = directory
        self._ctx: _ContextIndex | None = None
        self._dd_by_disease: dict[str, tuple[DrugDiseaseAssociation, ...]] | None = None
        self._drugs_with_rows: frozenset[str] | None = None
        self._dd_by_drug: dict[str, tuple[DrugDiseaseAssociation, ...]] | None = None
        self._phe_rev: dict[str, tuple[PhenotypeAssociation, ...]] | None = None
        self.digest = snapshot.digest
        self._nodes = nodes
        self._phenotypes = phenotypes
        self._dd = drug_disease
        self._parents = parents
        self._xref: dict[tuple[str, str], set[str]] = {}
        self._by_cui: dict[str, set[str]] = {}
        self._by_drugbank: dict[str, set[str]] = {}
        for n in nodes.values():
            for x in n.xrefs:
                prefix, _, code = x.partition(":")
                if prefix in XREF_SYSTEMS and code:
                    self._xref.setdefault((XREF_SYSTEMS[prefix], norm_code(code)), set()).add(n.id)
            for c in n.umls_cuis:
                self._by_cui.setdefault(c, set()).add(n.id)
            for d in n.drugbank_ids:
                self._by_drugbank.setdefault(d, set()).add(n.id)
        self._anc: dict[str, dict[str, tuple[str, ...]]] = {}
        self._label_drugs: dict[tuple[str, str], set[str]] = {}
        for (drug, disease), rows in drug_disease.items():
            for a in rows:
                for ref in a.reference_ids:
                    self._label_drugs.setdefault((disease, ref), set()).add(drug)

    @classmethod
    def open(cls, directory: str | Path, *, hpo_version: str = DEFAULT_HPO_VERSION) -> OptimusKG:
        d = Path(directory)
        if not d.is_dir():
            raise KnowledgeUnavailable(f"OptimusKG directory not found: {d.name}")
        edges = ("from", "to", "relation", "properties")
        dp = _read(d, "edges/disease_phenotype.parquet", edges)
        dd = _read(d, "edges/drug_disease.parquet", edges)
        parent_rows = _read_parent_rows(d)
        frames = {rel: _read(d, rel, ("id", "properties")) for _, rel in _KINDS}
        raw: dict[str, dict[str, Any]] = {}
        for kind, rel in _KINDS:
            for i, p in zip(frames[rel]["id"].to_list(), frames[rel]["properties"].to_list(), strict=True):
                p = p or {}
                n = raw.setdefault(i, {"id": i, "kinds": (), "name": None, "xrefs": set(), "umls_cuis": set(),
                                       "therapeutic_areas": set(), "drugbank_ids": set()})
                n["kinds"] = (*n["kinds"], kind)
                n["name"] = n["name"] or p.get("name")
                xrefs = [x for x in p.get("xrefs") or () if isinstance(x, str)]
                n["xrefs"].update(xrefs)
                cuis = [p.get("umls_cui")] + [x.split(":", 1)[1] for x in xrefs if x.startswith(("UMLS:", "MEDGEN:"))]
                n["umls_cuis"].update(c for c in cuis if c and _CUI.fullmatch(c))
                n["therapeutic_areas"].update(p.get("therapeutic_areas") or ())
                n["drugbank_ids"].update(x for x in p.get("source_ids") or () if _DRUGBANK.fullmatch(x))
                if i.startswith("DRUGBANK:") and _DRUGBANK.fullmatch(i[9:]):
                    n["drugbank_ids"].add(i[9:])
        nodes = {i: KGNode.model_validate({k: tuple(sorted(v)) if isinstance(v, set) else v for k, v in n.items()})
                 for i, n in raw.items()}
        phe_props = frames["nodes/phenotype.parquet"]["properties"].to_list()
        observed = Counter(((p or {}).get("ontology") or {}).get("version") or "none" for p in phe_props)
        matches = any(v != "none" for v in observed) and all(v == hpo_version for v in observed if v != "none")
        if not matches:
            raise KnowledgeUnavailable(f"HPO hierarchy refused: the phenotype nodes do not all state the pinned HPO "
                                       f"version {hpo_version} (observed {sorted(observed.items())})")
        snapshot = KnowledgeSnapshot(
            release=d.name,
            files=tuple(SourceFile(path=rel, sha256=_sha256(d / rel), bytes=(d / rel).stat().st_size)
                        for rel in sorted(FILES)),
            hpo_version_pinned=hpo_version, hpo_versions_observed=tuple(sorted(observed.items())),
            hpo_version_matches=matches,
            context_files=tuple(SourceFile(path=rel, sha256=_sha256(d / rel), bytes=(d / rel).stat().st_size)
                                for rel in sorted(CONTEXT_FILES) if (d / rel).is_file()))
        digest = snapshot.digest
        records = {i: annotation.disease_records(n.xrefs) for i, n in nodes.items() if "disease" in n.kinds}
        parents: dict[str, set[str]] = {}
        for parent, child in parent_rows:
            ok = all(x in nodes and "phenotype" in nodes[x].kinds and x.startswith("HP_") for x in (parent, child))
            if ok:
                parents.setdefault(child, set()).add(parent)
        inherit: dict[str, bool] = {}

        def is_inheritance(p: str) -> bool:
            if p not in inherit:
                seen, stack = {p}, [p]
                while stack:
                    n = stack.pop()
                    if n == annotation.MODE_OF_INHERITANCE:
                        break
                    for q in parents.get(n, ()):
                        if q not in seen:
                            seen.add(q)
                            stack.append(q)
                inherit[p] = annotation.MODE_OF_INHERITANCE in seen
            return inherit[p]
        dp_rows = dp.to_dicts()
        mendelian_units = {(r["from"], tuple(sorted((r["properties"] or {}).get("references") or ())))
                           for r in dp_rows if is_inheritance(r["to"])}
        phen: dict[str, list[PhenotypeAssociation]] = {}
        for row, r in enumerate(dp_rows):
            p = r["properties"] or {}
            lists: dict[str, Any] = {f: _t(p.get(f)) for f in ("evidence_type", "frequency", "onset", "modifiers", "sexes", "aspect",
                                               "bio_curation", "references")}
            phen.setdefault(r["from"], []).append(PhenotypeAssociation(
                release_digest=digest, disease=r["from"], phenotype=r["to"], relation=r["relation"], row=row,
                qualifier_not=p.get("qualifier_not"), disease_records=records.get(r["from"], ()),
                curation_unit_mendelian=(r["from"], tuple(sorted(p.get("references") or ()))) in mendelian_units,
                **lists, **_common(p)))
        ddi: dict[tuple[str, str], list[DrugDiseaseAssociation]] = {}
        for row, r in enumerate(dd.to_dicts()):
            p = r["properties"] or {}
            ddi.setdefault((r["from"], r["to"]), []).append(DrugDiseaseAssociation(
                release_digest=digest, drug=r["from"], disease=r["to"], relation=r["relation"], row=row,
                drug_disease_id=p.get("drug_disease_id"), reference_ids=_t(p.get("reference_ids")),
                highest_clinical_trial_phase=p.get("highest_clinical_trial_phase"), **_common(p)))
        return cls(snapshot, nodes,
                   {k: tuple(sorted(v, key=lambda a: (a.phenotype, a.relation, a.row))) for k, v in phen.items()},
                   {k: tuple(sorted(v, key=lambda a: (a.relation, a.row))) for k, v in ddi.items()},
                   {c: tuple(sorted(ps)) for c, ps in parents.items()}, directory=d)

    # --- lookups -------------------------------------------------------------------------------------------------
    def node(self, node_id: str) -> KGNode | None:
        return self._nodes.get(node_id)

    def umls_cuis_of(self, kinds: tuple[str, ...]) -> frozenset[str]:
        """Every UMLS CUI stated on a node of one of ``kinds``."""
        return frozenset(c for n in self._nodes.values() if set(n.kinds) & set(kinds) for c in n.umls_cuis)

    def nodes_by_xref(self, system: str, code: str) -> frozenset[str]:
        """Nodes whose own source-ontology xrefs name exactly this code (``system`` as in ``XREF_SYSTEMS`` values)."""
        return frozenset(self._xref.get((system, norm_code(code)), ()))

    def nodes_by_cui(self, cui: str) -> frozenset[str]:
        return frozenset(self._by_cui.get(cui, ()))

    def drugs_by_drugbank(self, drugbank_id: str) -> frozenset[str]:
        return frozenset(self._by_drugbank.get(drugbank_id, ()))

    def phenotypes_of(self, disease: str) -> tuple[PhenotypeAssociation, ...]:
        """Every DIS-PHE row from ``disease``, by phenotype and relation, file order breaking ties."""
        return self._phenotypes.get(disease, ())

    def drug_disease(self, drug: str, disease: str) -> tuple[DrugDiseaseAssociation, ...]:
        """Every DRG-DIS row between ``drug`` and ``disease``, by relation, file order breaking ties."""
        return self._dd.get((drug, disease), ())

    def drug_rows_for_disease(self, disease: str) -> tuple[DrugDiseaseAssociation, ...]:
        """Every DRG-DIS row ending at ``disease``, by drug, relation and row."""
        if self._dd_by_disease is None:
            idx: dict[str, list[DrugDiseaseAssociation]] = {}
            for (_, dis), rows in self._dd.items():
                idx.setdefault(dis, []).extend(rows)
            self._dd_by_disease = {k: tuple(sorted(v, key=lambda r: (r.drug, r.relation, r.row))) for k, v in idx.items()}
        return self._dd_by_disease.get(disease, ())

    def drugs_citing(self, disease: str, reference: str) -> frozenset[str]:
        """Every drug whose DRG-DIS row for ``disease`` cites ``reference`` (several: a combination product's label)."""
        return frozenset(self._label_drugs.get((disease, reference), ()))

    def phenotype_parents(self, phenotype: str) -> tuple[str, ...]:
        """The HPO parents of ``phenotype`` (validated endpoints; ``()`` when none or unknown)."""
        return self._parents.get(phenotype, ())

    def phenotype_ancestors(self, phenotype: str) -> dict[str, tuple[str, ...]]:
        """Every strict HPO ancestor of ``phenotype`` with one shortest path to it (``(parent, ..., ancestor)``),
        the release's own parent direction. Deterministic: parents are visited in sorted order."""
        if phenotype not in self._anc:
            out: dict[str, tuple[str, ...]] = {}
            frontier: list[tuple[str, tuple[str, ...]]] = [(phenotype, ())]
            while frontier:
                nxt = []
                for n, path in frontier:
                    for p in self.phenotype_parents(n):
                        if p not in out and p != phenotype:
                            out[p] = (*path, p)
                            nxt.append((p, out[p]))
                frontier = nxt
            self._anc[phenotype] = out
        return self._anc[phenotype]

    def edges_between(self, nodes: frozenset[str]) -> tuple[ContextEdge, ...]:
        """Every ``edges.parquet`` row whose two ends are both in ``nodes``, whatever its label or relation, verbatim:
        ``from`` -> ``to`` as the release states it, with its sources, references, assertions and flags. Generic
        endpoint lookup (no relation is named here): what a row means is the caller's to read."""
        if len(nodes) < 2:
            return ()
        if self._dir is None:
            raise KnowledgeUnavailable("OptimusKG opened without a directory: edges.parquet unavailable")
        ids = sorted(nodes)
        rows = (pl.scan_parquet(self._dir / ONTOLOGY_FILE)
                .filter(pl.col("from").is_in(ids) & pl.col("to").is_in(ids) & (pl.col("from") != pl.col("to")))
                .select("from", "to", "label", "relation", "undirected", "properties").collect())
        out = []
        for a, b, label, rel, undirected, props in rows.iter_rows():
            pr = (json.loads(props) if isinstance(props, str) else props) or {}
            refs = pr.get("reference_ids") or pr.get("references") or pr.get("source_ids") or ()
            detail = pr.get("interaction_description") or pr.get("mechanisms_of_action") or ()
            out.append(ContextEdge(
                label=label, relation=rel, source_id=a, target_id=b,
                sources=tuple((pr.get("sources") or {}).get("direct") or ()), references=_t(refs),
                assertions=tuple(f"{x.get('source')}:{x.get('relation')}" for x in pr.get("relation_assertions") or ()),
                detail=(detail,) if isinstance(detail, str) else _t(detail), undirected=bool(undirected),
                conflict=bool(pr.get("relation_conflict")), negated=bool(pr.get("qualifier_not"))))
        return tuple(sorted(out, key=lambda e: (e.label, e.relation, e.source_id, e.target_id)))

    # --- enrichment context (lazy) ---------------------------------------------------------------------------
    def _context(self) -> _ContextIndex:
        if self._ctx is None:
            if self._dir is None:
                raise KnowledgeUnavailable("OptimusKG opened without a directory: enrichment context unavailable")
            diseases = {i for i, n in self._nodes.items() if "disease" in n.kinds}
            self._ctx = _ContextIndex(self._dir, diseases)
        return self._ctx

    def context_available(self) -> dict[str, bool]:
        """Which enrichment categories the release supports (a missing optional file: False)."""
        return dict(self._context().available)

    def disease_parents(self, disease: str) -> tuple[str, ...]:
        """Direct parents of ``disease`` (``DIS-DIS PARENT``, both ends disease nodes; ``from`` is the parent)."""
        return tuple(sorted(self._context().parents.get(disease, ())))

    def disease_ancestors(self, disease: str) -> frozenset[str]:
        """Every strict ancestor of ``disease`` in the release's own ``DIS-DIS PARENT`` hierarchy."""
        out: set[str] = set()
        stack = [disease]
        while stack:
            for p in self.disease_parents(stack.pop()):
                if p not in out and p != disease:
                    out.add(p)
                    stack.append(p)
        return frozenset(out)

    def has_drug_disease_rows(self, drug: str) -> bool:
        """Whether the release states any DRG-DIS row for ``drug``."""
        if self._drugs_with_rows is None:
            self._drugs_with_rows = frozenset(d for d, _ in self._dd)
        return drug in self._drugs_with_rows

    def phenotype_genes(self, phenotype: str) -> frozenset[str]:
        """Genes of the ``PHE-GEN ASSOCIATED_WITH`` rows of ``phenotype`` (an index for set intersection)."""
        return self._context().phe_genes.get(phenotype, frozenset())

    def all_drug_disease_rows(self) -> Iterator[DrugDiseaseAssociation]:
        """Every DRG-DIS row of the release, once (read-only; the corpus of the experimental specificity measure)."""
        for rows in self._dd.values():
            yield from rows

    def all_phenotype_rows(self) -> Iterator[PhenotypeAssociation]:
        """Every DIS-PHE row of the release, once (read-only; the corpus of the experimental specificity measure)."""
        for rows in self._phenotypes.values():
            yield from rows

    def drug_disease_rows_of(self, drug: str) -> tuple[DrugDiseaseAssociation, ...]:
        """Every DRG-DIS row of ``drug`` (any disease), by disease, relation and row."""
        if self._dd_by_drug is None:
            idx: dict[str, list[DrugDiseaseAssociation]] = {}
            for (dr, _), rows in self._dd.items():
                idx.setdefault(dr, []).extend(rows)
            self._dd_by_drug = {k: tuple(sorted(v, key=lambda r: (r.disease, r.relation, r.row))) for k, v in idx.items()}
        return self._dd_by_drug.get(drug, ())

    def phenotype_disease_rows(self, phenotype: str) -> tuple[PhenotypeAssociation, ...]:
        """Every DIS-PHE row that ends at ``phenotype`` (the diseases it is associated with)."""
        if self._phe_rev is None:
            rev: dict[str, list[PhenotypeAssociation]] = {}
            for rows in self._phenotypes.values():
                for r in rows:
                    rev.setdefault(r.phenotype, []).append(r)
            self._phe_rev = {k: tuple(sorted(v, key=lambda r: (r.disease, r.row))) for k, v in rev.items()}
        return self._phe_rev.get(phenotype, ())

    def drug_phenotype_rows(self, drug: str) -> tuple[DrugPhenotypeRow, ...]:
        return tuple(self._context().drug_phe.get(drug, ()))

    def phenotype_drug_rows(self, phenotype: str) -> tuple[DrugPhenotypeRow, ...]:
        return tuple(self._context().phe_drug.get(phenotype, ()))

    def drug_interactions(self, drugs: frozenset[str]) -> tuple[ContextEdge, ...]:
        """The ``DRG-DRG SYNERGISTIC_INTERACTION`` rows between two of ``drugs`` (DrugBank's statement of the effect,
        in ``detail``). Only pairs of the given drugs: the neighbours of one drug number in the thousands."""
        if len(drugs) < 2:
            return ()
        ix = self._context().interactions
        hit = ix.filter(pl.col("from").is_in(list(drugs)) & pl.col("to").is_in(list(drugs)))
        if hit.is_empty():
            return ()
        assert self._dir is not None
        rows = (pl.scan_parquet(self._dir / ONTOLOGY_FILE)
                .filter((pl.col("label") == "DRG-DRG") & (pl.col("relation") == "SYNERGISTIC_INTERACTION")
                        & pl.col("from").is_in(list(drugs)) & pl.col("to").is_in(list(drugs)))
                .select("from", "to", "properties").collect())
        out = []
        for a, b, props in rows.iter_rows():
            pr = json.loads(props) if props else {}
            out.append(ContextEdge(
                label="DRG-DRG", relation="SYNERGISTIC_INTERACTION", source_id=a, target_id=b,
                sources=tuple((pr.get("sources") or {}).get("direct") or ()),
                assertions=tuple(f"{x.get('source')}:{x.get('relation')}" for x in pr.get("relation_assertions") or ()),
                detail=(pr.get("interaction_description") or "",)))
        return tuple(sorted(out, key=lambda e: (e.source_id, e.target_id)))

    def drug_interaction_partners(self, drug: str) -> frozenset[str]:
        """Every drug the release lists as interacting with ``drug`` (``DRG-DRG``, either direction)."""
        ix = self._context().interactions
        return frozenset(ix.filter(pl.col("from") == drug)["to"].to_list()) | frozenset(
            ix.filter(pl.col("to") == drug)["from"].to_list())

    def drug_targets(self, drug: str) -> tuple[ContextEdge, ...]:
        """Every ``DRG-GEN`` row of ``drug`` (targets, enzymes, transporters, carriers), verbatim."""
        return tuple(self._context().targets.get(drug, ()))

    def disease_exposures(self, disease: str) -> tuple[ContextEdge, ...]:
        """Every ``EXP-DIS`` row ending at ``disease`` (CTD exposure studies), verbatim."""
        return tuple(self._context().exposures.get(disease, ()))

    def disease_genes(self, disease: str) -> tuple[ContextEdge, ...]:
        """``DIS-GEN`` rows of ``disease`` that DisGeNET asserts as well as Open Targets (two independent sources).
        Open Targets alone associates a median of ~900 genes with each common disease of the MIMIC demo (largely
        literature co-mention and ontology propagation), which would bury the motif; those rows are counted
        (``disease_gene_rows``) but not used."""
        return tuple(self._context().genes.get(disease, ()))

    def disease_gene_rows(self, disease: str) -> int:
        """Every ``DIS-GEN`` row of ``disease`` in the release, used or not."""
        return self._context().gene_rows_all.get(disease, 0)

    def entity(self, node_id: str) -> tuple[str, str | None]:
        """(entity type, readable name) of any node an enrichment edge reaches."""
        if (n := self._nodes.get(node_id)) is not None:
            return n.kinds[0], n.name
        return self._context().names.get(node_id, ("unknown", None))

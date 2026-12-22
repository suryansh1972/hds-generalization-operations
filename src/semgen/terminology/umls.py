"""UMLS Metathesaurus: a small local index built once from the release, then read-only lookups.

UMLS is a terminology reconciliation resource here, never an equivalence engine: a shared CUI is evidence that UMLS
editors judged two codes synonymous, a hierarchical relation is evidence of direction, and nothing more. Callers
(``semgen.terminology.reconciliation``) decide what a combination of evidence means.

Build (``semgen umls-index``) reads the three ``.nlm`` containers of a UMLS release, which must first be extracted from
the downloaded archive (they are deflated inside it, so they cannot be read in place). The ``.nlm`` files are zip
archives of gzipped, pipe-delimited RRF tables; large tables are split into ``.aa.gz``, ``.ab.gz`` ... parts whose
lines may cross part boundaries, so the parts are decompressed in order and joined before splitting lines. Kept:

- ``conso.parquet``: MRCONSO rows of the vocabularies the pipeline compares (``SABS``): CUI, SAB, CODE, TTY, SUPPRESS;
- ``sty.parquet``: every MRSTY row (CUI, TUI);
- ``rel.parquet``: MRREL rows whose second concept is a CUI of an OptimusKG disease or phenotype node (any REL), and
  the MED-RT rows (any RELA). ``REL`` is the relationship of the second concept to the first (UMLS Reference
  Manual, MRREL); ``RELA`` is the source's own relationship name;
- ``srstre1.parquet``: the Semantic Network ``isa`` pairs (T186) from ``NET/SRSTRE1``;
- ``manifest.json``: sha256 of the three ``.nlm`` files, the OptimusKG digest, the row counts and the index version.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path

import polars as pl

INDEX_VERSION = "umls-index-1"
# The atom that states what a source code means: its preferred term type, not suppressible. A code's other atoms
# (entry terms ET, hierarchical terms HT, abbreviations AB, synonyms SY) can sit in other concepts (ICD-10-CM J45.909:
# PT "Unspecified asthma, uncomplicated" in one CUI, ET "Asthma NOS" in another), so they are never read as its meaning.
PREFERRED_TTYS = {"SNOMEDCT_US": ("FN", "PT"), "ICD9CM": ("PT",), "ICD10CM": ("PT",), "ICD10PCS": ("PT",),
                  "HPO": ("PT",), "DRUGBANK": ("IN",)}
NOT_SUPPRESSED = "N"
SABS = ("SNOMEDCT_US", "ICD9CM", "ICD10CM", "ICD10PCS", "HPO", "DRUGBANK")
MEDRT = "MED-RT"
NLM = ("{release}-1-meta.nlm", "{release}-2-meta.nlm", "{release}-otherks.nlm")
ISA_RL = "T186"


class UmlsUnavailable(Exception):
    """The UMLS release or index is missing, incomplete or unreadable."""


def _rrf(nlm: Path, table: str) -> Iterator[list[str]]:
    """The rows of one RRF table inside a ``.nlm`` zip, split parts joined in order."""
    with zipfile.ZipFile(nlm) as z:
        names = sorted(n for n in z.namelist() if re.search(rf"/{table}\.RRF(\.[a-z]{{2}})?\.gz$", n))
        if not names:
            raise UmlsUnavailable(f"{table}.RRF not found in {nlm.name}")
        buf = ""
        for n in names:
            with z.open(n) as f, gzip.open(f, "rt", encoding="utf-8") as g:
                for line in g:
                    if not line.endswith("\n"):
                        buf += line
                        continue
                    yield (buf + line).rstrip("\n").split("|")
                    buf = ""
        if buf:
            yield buf.split("|")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _containers(umls_dir: Path) -> tuple[str, list[Path]]:
    found = sorted(umls_dir.glob("*-1-meta.nlm"))
    if len(found) != 1:
        raise UmlsUnavailable(f"expected one *-1-meta.nlm in {umls_dir.name} (extract it from the UMLS archive first)")
    release = found[0].name.removesuffix("-1-meta.nlm")
    paths = [umls_dir / t.format(release=release) for t in NLM]
    if missing := [p.name for p in paths if not p.is_file()]:
        raise UmlsUnavailable(f"UMLS release {release}: missing {missing}")
    return release, paths


def build_index(umls_dir: str | Path, node_cuis: Iterable[str], kg_digest: str, out: str | Path) -> dict:
    """Write the index under ``out`` (created; must be new or empty) and return its manifest."""
    release, (meta1, meta2, other) = _containers(Path(umls_dir))
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise UmlsUnavailable(f"index directory {out.name} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    targets = set(node_cuis)
    conso = [(r[0], r[11], r[13], r[12], r[16]) for r in _rrf(meta1, "MRCONSO") if r[11] in SABS]
    sty = [(r[0], r[1]) for r in _rrf(meta1, "MRSTY")]
    rel = [(r[0], r[4], r[3], r[7], r[10]) for r in _rrf(meta2, "MRREL") if r[4] in targets or r[10] == MEDRT]
    with zipfile.ZipFile(other) as z:
        name = next((n for n in z.namelist() if n.endswith("/NET/SRSTRE1")), None)
        if name is None:
            raise UmlsUnavailable(f"NET/SRSTRE1 not found in {other.name}")
        isa = [tuple(line.split("|")[:3]) for line in io.TextIOWrapper(z.open(name), encoding="utf-8") if line.strip()]
    frames = {
        "conso": pl.DataFrame(conso, schema=["cui", "sab", "code", "tty", "suppress"], orient="row"),
        "sty": pl.DataFrame(sty, schema=["cui", "tui"], orient="row"),
        "rel": pl.DataFrame(rel, schema=["cui1", "cui2", "rel", "rela", "sab"], orient="row"),
        "srstre1": pl.DataFrame([(a, b) for a, r, b in isa if r == ISA_RL], schema=["tui", "parent"], orient="row"),
    }
    for k, f in frames.items():
        f.sort(f.columns).write_parquet(out / f"{k}.parquet")
    manifest = {"index_version": INDEX_VERSION, "release": release, "sabs": list(SABS), "medrt_sab": MEDRT,
                "nlm_sha256": {p.name: _sha256(p) for p in (meta1, meta2, other)}, "optimuskg_digest": kg_digest,
                "rows": {k: f.height for k, f in frames.items()}}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


class UmlsIndex:
    """Lookups over a built index. ``prepare`` loads the rows of the codes a run will ask about (one join each), so
    each later lookup is a dictionary read; an unprepared code is looked up directly."""

    def __init__(self, directory: str | Path) -> None:
        d = Path(directory)
        try:
            self.manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            conso = pl.read_parquet(d / "conso.parquet")
            self._sty = pl.read_parquet(d / "sty.parquet")
            rel = pl.read_parquet(d / "rel.parquet")
            isa = pl.read_parquet(d / "srstre1.parquet")
        except (OSError, ValueError, pl.exceptions.PolarsError) as e:
            raise UmlsUnavailable(f"UMLS index unreadable ({d.name}): {e}") from e
        preferred = pl.DataFrame([(s, t) for s, ts in PREFERRED_TTYS.items() for t in ts], schema=["sab", "tty"],
                                 orient="row")
        self._conso = conso.filter(pl.col("suppress") == NOT_SUPPRESSED).join(preferred, on=["sab", "tty"])
        if self.manifest.get("index_version") != INDEX_VERSION:
            raise UmlsUnavailable(f"UMLS index version {self.manifest.get('index_version')} != {INDEX_VERSION}")
        self.digest = hashlib.sha256(json.dumps(self.manifest, sort_keys=True).encode()).hexdigest()
        self.release = self.manifest["release"]
        self._medrt: dict[tuple[str, str], set[str]] = {}
        self._rel = rel.filter(pl.col("sab") != MEDRT)
        for c1, c2, rela in rel.filter(pl.col("sab") == MEDRT).select("cui1", "cui2", "rela").iter_rows():
            if rela:
                self._medrt.setdefault((c1, c2), set()).add(rela)
        self._isa: dict[str, set[str]] = {}
        for t, p in isa.iter_rows():
            self._isa.setdefault(t, set()).add(p)
        small = self._conso.filter(pl.col("sab").is_in(["HPO", "DRUGBANK", "SNOMEDCT_US"]))
        self._small_by_code: dict[tuple[str, str], set[str]] = {}
        self._hpo_by_cui: dict[str, set[str]] = {}
        self._snomed_by_cui: dict[str, set[str]] = {}
        self._drugbank_by_cui: dict[str, set[str]] = {}
        for cui, sab, code in small.select("cui", "sab", "code").iter_rows():
            self._small_by_code.setdefault((sab, code), set()).add(cui)
            if sab == "HPO":
                self._hpo_by_cui.setdefault(cui, set()).add(code)
            elif sab == "SNOMEDCT_US":
                self._snomed_by_cui.setdefault(cui, set()).add(code)
            else:
                self._drugbank_by_cui.setdefault(cui, set()).add(code)
        self._cuis: dict[tuple[str, str], frozenset[str]] = {}
        self._tuis: dict[str, frozenset[str]] = {}
        self._rels: dict[str, dict[str, set[str]]] = {}

    def prepare(self, codes: Iterable[tuple[str, str]], extra_cuis: Iterable[str] = ()) -> None:
        """Load the CUIs of ``(sab, code)`` pairs, then the semantic types and relations of those CUIs and of
        ``extra_cuis`` (for example KG node CUIs)."""
        want = pl.DataFrame(sorted(set(codes)), schema={"sab": pl.String, "code": pl.String}, orient="row")
        hit = self._conso.join(want, on=["sab", "code"], how="inner").select("sab", "code", "cui")
        found: dict[tuple[str, str], set[str]] = {k: set() for k in want.iter_rows()}
        for sab, code, cui in hit.iter_rows():
            found[(sab, code)].add(cui)
        self._cuis.update({k: frozenset(v) for k, v in found.items()})
        cuis = {c for v in found.values() for c in v} | set(extra_cuis)
        frame = pl.DataFrame({"cui": sorted(cuis)}, schema={"cui": pl.String})
        tuis: dict[str, set[str]] = {c: set() for c in cuis}
        for cui, tui in self._sty.join(frame, on="cui", how="inner").iter_rows():
            tuis[cui].add(tui)
        self._tuis.update({k: frozenset(v) for k, v in tuis.items()})
        rels = self._rel.join(frame.rename({"cui": "cui1"}), on="cui1", how="inner")
        for c1, c2, r in rels.select("cui1", "cui2", "rel").iter_rows():
            self._rels.setdefault(c1, {}).setdefault(c2, set()).add(r)

    def cuis(self, sab: str, code: str) -> frozenset[str]:
        """The concept(s) of a code's preferred, non-suppressed atom (normally one; several means ambiguous)."""
        if (sab, code) in self._small_by_code:
            return frozenset(self._small_by_code[(sab, code)])
        if (sab, code) not in self._cuis:
            hit = self._conso.filter((pl.col("sab") == sab) & (pl.col("code") == code))["cui"].to_list()
            self._cuis[(sab, code)] = frozenset(hit)
        return self._cuis[(sab, code)]

    def tuis(self, cui: str) -> frozenset[str]:
        if cui not in self._tuis:
            self._tuis[cui] = frozenset(self._sty.filter(pl.col("cui") == cui)["tui"].to_list())
        return self._tuis[cui]

    def relations(self, cui1: str, cui2: str) -> frozenset[str]:
        """MRREL ``REL`` values of ``cui2`` relative to ``cui1`` (``PAR``: ``cui2`` is a parent of ``cui1``).
        Only rows whose second concept is a KG node CUI are indexed."""
        if cui1 not in self._rels:
            rows = self._rel.filter(pl.col("cui1") == cui1).select("cui2", "rel").iter_rows()
            self._rels[cui1] = {}
            for c2, r in rows:
                self._rels[cui1].setdefault(c2, set()).add(r)
        return frozenset(self._rels[cui1].get(cui2, ()))

    def medrt(self, cui1: str, cui2: str) -> frozenset[str]:
        """MED-RT relationship names (``RELA``) of ``cui2`` relative to ``cui1``."""
        return frozenset(self._medrt.get((cui1, cui2), ()))

    def snomed_codes(self, cui: str) -> frozenset[str]:
        """SNOMED CT codes whose preferred atom names ``cui``."""
        return frozenset(self._snomed_by_cui.get(cui, ()))

    def drugbank_codes(self, cui: str) -> frozenset[str]:
        return frozenset(self._drugbank_by_cui.get(cui, ()))

    def hpo_codes(self, cui: str) -> frozenset[str]:
        return frozenset(self._hpo_by_cui.get(cui, ()))

    def tui_ancestors_or_self(self, tui: str) -> frozenset[str]:
        out, stack = {tui}, [tui]
        while stack:
            for p in self._isa.get(stack.pop(), ()):
                if p not in out:
                    out.add(p)
                    stack.append(p)
        return frozenset(out)

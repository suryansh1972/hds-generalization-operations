"""Build a small RxNorm index from a UMLS release (the RXNORM source inside the Metathesaurus).

Reads the extracted ``<release>-1-meta.nlm`` (MRCONSO, verbatim) and ``<release>-2-meta.nlm`` (MRREL, field-compressed).
MRREL decoding follows the MetamorphoSys .nlm field compression used by the existing UMLS index v2 (its manifest):
an empty CUI1, AUI1, STYPE1, STYPE2 or SAB inherits the previous row's value, and an empty SL equals SAB. Inheritance
is applied to every row in file order before any filtering.

Writes (new directory only): ``rx_conso.parquet`` (RXNORM atoms: cui, aui, rxcui, tty, str, suppress),
``rx_rel.parquet`` (RXNORM relations among atoms whose RELA concerns ingredients, trade names or packs), and
``manifest.json`` with the sha256 of the two containers. UMLS REL/RELA state the relationship of the second
concept/atom to the first (UMLS Reference Manual, MRREL).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
import time
import zipfile
from pathlib import Path

import polars as pl

INDEX_VERSION = "rxnorm-index-1"
RELAS = {"has_ingredient", "ingredient_of", "has_precise_ingredient", "precise_ingredient_of", "tradename_of",
         "has_tradename", "consists_of", "constitutes", "has_ingredients", "ingredients_of", "contains", "contained_in",
         "has_dose_form", "dose_form_of", "form_of", "has_form", "isa", "inverse_isa"}


def _rrf(nlm: Path, table: str):
    with zipfile.ZipFile(nlm) as z:
        names = sorted(n for n in z.namelist() if re.search(rf"/{table}\.RRF(\.[a-z]{{2}})?\.gz$", n))
        if not names:
            raise FileNotFoundError(f"{table}.RRF not in {nlm.name}")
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


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for c in iter(lambda: f.read(1 << 22), b""):
            h.update(c)
    return h.hexdigest()


def build(nlm_dir: Path, out: Path, log=print) -> dict:
    meta1 = next(nlm_dir.glob("*-1-meta.nlm"))
    meta2 = next(nlm_dir.glob("*-2-meta.nlm"))
    release = meta1.name.removesuffix("-1-meta.nlm")
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    t = time.time()
    conso = [(r[0], r[7], r[13], r[12], r[14], r[16]) for r in _rrf(meta1, "MRCONSO") if r[11] == "RXNORM"]
    log(f"MRCONSO RXNORM atoms {len(conso):,} ({time.time() - t:.0f}s)")
    rel, prev, n = [], ["", "", "", "", "", ""], 0
    for r in _rrf(meta2, "MRREL"):
        n += 1
        cui1, aui1, st1, st2, sab = (r[0] or prev[0]), (r[1] or prev[1]), (r[2] or prev[2]), (r[6] or prev[3]), (r[10] or prev[4])
        prev = [cui1, aui1, st1, st2, sab]
        if sab == "RXNORM" and r[7] in RELAS:
            rel.append((cui1, aui1, st1, r[3], r[4], r[5], st2, r[7], r[14]))
    log(f"MRREL rows {n:,}; RXNORM kept {len(rel):,} ({time.time() - t:.0f}s)")
    c = pl.DataFrame(conso, schema=["cui", "aui", "rxcui", "tty", "str", "suppress"], orient="row").sort("aui")
    r = pl.DataFrame(rel, schema=["cui1", "aui1", "stype1", "rel", "cui2", "aui2", "stype2", "rela", "suppress"], orient="row").sort(["aui1", "aui2", "rela"])
    c.write_parquet(out / "rx_conso.parquet")
    r.write_parquet(out / "rx_rel.parquet")
    man = {"index_version": INDEX_VERSION, "release": release, "sab": "RXNORM", "relas": sorted(RELAS),
           "decoding": "MRREL: empty CUI1, AUI1, STYPE1, STYPE2, SAB inherit the previous row; empty SL = SAB; MRCONSO verbatim",
           "nlm_sha256": {meta1.name: _sha(meta1), meta2.name: _sha(meta2)},
           "rows": {"rx_conso": c.height, "rx_rel": r.height, "mrrel_total": n}}
    (out / "manifest.json").write_text(json.dumps(man, indent=2, sort_keys=True) + "\n")
    return man


if __name__ == "__main__":
    print(json.dumps(build(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))

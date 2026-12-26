"""Extract MRCONSO atoms (with strings) for given CUIs and ICD-10-CM child codes from a UMLS full-release zip.

The local UMLS index carries no strings; this reads only the rows needed for human review of mappings. The
``*-1-meta.nlm`` member is itself a zip whose MRCONSO is split across gzipped parts that break mid-line.
"""
from __future__ import annotations

import gzip
import zipfile
from pathlib import Path

import polars as pl


def extract(umls_zip: Path, cuis: set[str], codes: set[str], out: Path) -> pl.DataFrame:
    rows = []
    with zipfile.ZipFile(umls_zip) as outer:
        meta1 = next(n for n in outer.namelist() if n.endswith("-1-meta.nlm"))
        with outer.open(meta1) as f, zipfile.ZipFile(f) as z:
            names = sorted(n for n in z.namelist() if "MRCONSO" in n)
            buf = ""
            for n in names:
                with z.open(n) as g, gzip.open(g, "rt", encoding="utf-8") as h:
                    while chunk := h.read(1 << 22):
                        buf += chunk
                        lines = buf.split("\n")
                        buf = lines.pop()
                        for line in lines:
                            p = line.split("|")
                            if len(p) < 17 or p[1] != "ENG":
                                continue
                            code = p[13]
                            if p[0] in cuis or (p[11] == "ICD10CM" and len(code) > 3 and (code[:-1] in codes or code[:-2] in codes)):
                                rows.append((p[0], p[11], p[12], code, p[14], p[16]))
    df = pl.DataFrame(rows, schema=["cui", "sab", "tty", "code", "str", "suppress"], orient="row")
    out.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(out)
    return df

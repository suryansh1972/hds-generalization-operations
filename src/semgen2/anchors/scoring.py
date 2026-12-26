"""Anchor scoring (spec 4.1-4.2): Eq. 11 support, Eq. 12 informativeness, Eq. 15 type-wise normalised score.

Pure functions over plain Python values so every step can be checked by hand. Query relevance (Eq. 13) and
evidence connectivity (Eq. 14) enter only when a caller supplies them; an unavailable component is ``None`` and is
never treated as zero.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

COMPONENTS = ("informativeness", "support", "query_relevance", "evidence_connectivity")


def support_bitsets(pairs, patient_index: dict[str, int]) -> dict[str, int]:
    """Eq. 11 via patient bitsets: anchor -> int whose bit i is h_i(a). Repeated (anchor, patient) pairs set the
    same bit, so a patient contributes at most one unit however many instances or encounters record the anchor."""
    bits: dict[str, int] = {}
    for anchor, patient in pairs:
        bits[anchor] = bits.get(anchor, 0) | (1 << patient_index[patient])
    return bits


def support(bitset: int) -> int:
    return bin(bitset).count("1")


def informativeness(k: int, n: int) -> float:
    """Eq. 12: I_A(a) = -log2(K(a)/N), defined only for observed concepts (K >= 1)."""
    if not (1 <= k <= n):
        raise ValueError(f"support {k} outside [1, {n}]")
    v = -math.log2(k / n)
    return 0.0 if v == 0 else v


def percentile_ranks(values: list[float]) -> list[float] | None:
    """(average 1-based ascending rank - 1) / (n - 1). None when fewer than two distinct values (constant)."""
    n = len(values)
    if n < 2 or len(set(values)) < 2:
        return None
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for t in range(i, j + 1):
            ranks[order[t]] = avg
        i = j + 1
    return [(r - 1) / (n - 1) for r in ranks]


@dataclass
class Scored:
    anchor_key: str
    raw: dict[str, float | None]
    normalized: dict[str, float | None] = field(default_factory=dict)
    status: dict[str, str] = field(default_factory=dict)        # component -> available | unavailable | constant_within_type
    weights: dict[str, float] = field(default_factory=dict)
    score: float | None = None


def score_type(rows: list[Scored], unavailable: dict[str, str]) -> dict:
    """Eq. 15 within one anchor type. ``unavailable`` maps component -> reason for components with no valid input.
    Returns a per-type summary; mutates rows with normalised values, statuses, weights and score."""
    summary = {"n": len(rows), "components": {}}
    usable = []
    for comp in COMPONENTS:
        if comp in unavailable:
            for r in rows:
                r.normalized[comp] = None
                r.status[comp] = "unavailable"
            summary["components"][comp] = {"status": "unavailable", "reason": unavailable[comp]}
            continue
        vals = [r.raw[comp] for r in rows]
        if any(v is None for v in vals):
            raise ValueError(f"{comp}: a missing raw value inside an available component")
        pr = percentile_ranks(vals)
        if pr is None:
            for r in rows:
                r.normalized[comp] = None
                r.status[comp] = "constant_within_type"
            summary["components"][comp] = {"status": "constant_within_type"}
            continue
        for r, v in zip(rows, pr):
            r.normalized[comp] = v
            r.status[comp] = "available"
        summary["components"][comp] = {"status": "available"}
        usable.append(comp)
    w = 1 / len(usable) if usable else 0.0
    for r in rows:
        r.weights = {c: (w if c in usable else None if c in unavailable else 0.0) for c in COMPONENTS}
        r.score = round(sum(w * r.normalized[c] for c in usable), 12) if usable else None
    scores = {r.score for r in rows}
    summary["effective_weights"] = {c: (w if c in usable else None if c in unavailable else 0.0) for c in COMPONENTS}
    summary["score_distinct_values"] = len(scores)
    summary["score_discriminative"] = len(scores) > 1
    return summary


def rank_and_select(rows: list[dict], k_t: int | None, tie_break: list[str]) -> list[dict]:
    """Deterministic ranking within one type, then top-k_t selection (k_t None = all). Rows need anchor_key,
    support and score (score None sorts last)."""
    def key(r):
        out = []
        for t in tie_break:
            if t == "score_desc":
                out += [r["score"] is None, -(r["score"] or 0.0)]
            elif t == "support_desc":
                out.append(-r["support"])
            elif t == "support_asc":
                out.append(r["support"])
            elif t == "anchor_key_asc":
                out.append(r["anchor_key"])
            else:
                raise ValueError(f"unknown tie-break {t!r}")
        out.append(r["anchor_key"])
        return out
    ranked = sorted(rows, key=key)
    for i, r in enumerate(ranked, 1):
        r["rank_in_type"] = i
        r["selected"] = k_t is None or i <= k_t
    return ranked

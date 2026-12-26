"""Corrected Stage 5, increment 3: empirical relevance (spec Eq. 18, R_emp) from patient records.

Statistical unit: the patient. Each patient contributes one predefined reference context (the root episode chosen by
an outcome-independent rule, see ``reference_contexts``); an item is present for a patient when it is recorded in that
episode. Repeated measurements, encounters or instances never add patients.

For a pair (a, b) the eligible population E is every patient with a reference context; when an item is a KBTA
feature, E is restricted to patients whose reference context measured the feature's observable with a known normative
state (unmeasured and measured-but-unknown are reported separately, never treated as normal). Absence of a recorded
diagnosis means 'not recorded', not 'absent'.

2x2 table over E: n11 = |A and B|, n1. = |A|, n.1 = |B|, n = |E|.
  expected   = n1. * n.1 / n
  lift       = n11 * n / (n1. * n.1)
  smoothed   = Haldane-Anscombe: +0.5 to each cell -> (n11+.5)(n+2) / ((n1.+1)(n.1+1))
  NPMI       = log(p11 / (p1. p.1)) / -log(p11) on the smoothed table
  p-value    = one-sided Fisher exact (hypergeometric upper tail, positive association)
  q-value    = Benjamini-Hochberg over every pair tested
  CI         = percentile interval of the smoothed lift over B patient-level bootstrap resamples (fixed seed)
Everything is integer bitset arithmetic over the 100 patients, so every value is reproducible from the raw counts.
"""
from __future__ import annotations

import math
import random

import polars as pl


def reference_contexts(items: pl.DataFrame, encounters: pl.DataFrame) -> pl.DataFrame:
    """One root episode per patient: the earliest-starting root episode (min encounter period_start in it; ties by
    root id) among those recording at least one eligible item of any kind. The rule never looks at which items."""
    eps = items.filter(pl.col("root_episode_id").is_not_null()).select("patient_id", "root_episode_id").unique()
    st = encounters.group_by("patient_id", pl.col("root_id").alias("root_episode_id")).agg(pl.col("period_start").min().alias("episode_start"))
    x = eps.join(st, on=["patient_id", "root_episode_id"], how="left").sort("patient_id", "episode_start", "root_episode_id", nulls_last=True)
    return x.group_by("patient_id", maintain_order=True).first().rename({"root_episode_id": "reference_episode_id"})


def bitsets(df: pl.DataFrame, key: str, pidx: dict[str, int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for k, p in df.select(key, "patient_id").unique().iter_rows():
        out[k] = out.get(k, 0) | (1 << pidx[p])
    return out


def fisher_greater(n11: int, n1: int, m1: int, n: int) -> float:
    """P(X >= n11) for X ~ Hypergeometric(n, n1, m1)."""
    lo, hi = max(0, n1 + m1 - n), min(n1, m1)
    if n11 <= lo:
        return 1.0
    den = math.lgamma(n + 1) - math.lgamma(n1 + 1) - math.lgamma(n - n1 + 1)
    tot = 0.0
    for k in range(n11, hi + 1):
        tot += math.exp(math.lgamma(m1 + 1) - math.lgamma(k + 1) - math.lgamma(m1 - k + 1)
                        + math.lgamma(n - m1 + 1) - math.lgamma(n1 - k + 1) - math.lgamma(n - m1 - n1 + k + 1) - den)
    return min(1.0, tot)


def bh(pvals: list[float]) -> list[float]:
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    q = [0.0] * m
    prev = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        prev = min(prev, pvals[i] * m / rank)
        q[i] = prev
    return q


def by_from_bh(q_bh: list[float]) -> list[float]:
    """Benjamini-Yekutieli adjusted values: BH values times c(m) = sum_{i<=m} 1/i (valid under arbitrary dependence)."""
    m = len(q_bh)
    cm = sum(1.0 / i for i in range(1, m + 1)) if m else 1.0
    return [min(1.0, q * cm) for q in q_bh]


def table(a: int, b: int, e: int) -> tuple[int, int, int, int]:
    return (a & b & e).bit_count(), (a & e).bit_count(), (b & e).bit_count(), e.bit_count()


def stats(n11: int, n1: int, m1: int, n: int) -> dict:
    exp = n1 * m1 / n if n else None
    lift = (n11 * n / (n1 * m1)) if n1 and m1 else None
    s11, s1, sm, sn = n11 + 0.5, n1 + 1.0, m1 + 1.0, n + 2.0
    slift = s11 * sn / (s1 * sm)
    p11 = s11 / sn
    npmi = math.log(slift) / -math.log(p11) if p11 < 1 else 0.0
    return {"n11": n11, "n_a": n1, "n_b": m1, "n_eligible": n, "expected": exp, "lift": lift, "smoothed_lift": slift, "npmi_smoothed": npmi}


class Bootstrap:
    """Patient-level resampling with replacement, stored as per-replicate multiplicity bit-planes."""

    def __init__(self, n_patients: int, reps: int, seed: int):
        rng = random.Random(seed)
        self.planes = []
        for _ in range(reps):
            cnt = [0] * n_patients
            for _ in range(n_patients):
                cnt[rng.randrange(n_patients)] += 1
            if max(cnt) >= 16:
                raise ValueError("bootstrap multiplicity >= 16 (4 bit-planes)")
            self.planes.append([sum(1 << i for i, c in enumerate(cnt) if c >> k & 1) for k in range(4)])

    @staticmethod
    def _w(x: int, planes) -> int:
        return sum((x & pl_).bit_count() << k for k, pl_ in enumerate(planes))

    def smoothed_lift_ci(self, a: int, b: int, e: int, alpha: float = 0.05, with_stability: bool = False):
        vals = []
        for planes in self.planes:
            n = self._w(e, planes)
            n11, n1, m1 = self._w(a & b & e, planes), self._w(a & e, planes), self._w(b & e, planes)
            vals.append((n11 + 0.5) * (n + 2) / ((n1 + 1) * (m1 + 1)))
        stab = sum(v > 1.0 for v in vals) / len(vals)
        vals.sort()
        lo = vals[max(0, int(math.floor(alpha / 2 * len(vals))))]
        hi = vals[min(len(vals) - 1, int(math.ceil((1 - alpha / 2) * len(vals))) - 1)]
        return (lo, hi, stab) if with_stability else (lo, hi)


def classify(s: dict, cfg: dict, definitional: bool, q: float | None, ci_lo: float | None) -> str:
    if s["n_eligible"] < cfg["min_eligible_population"]:
        return "unavailable_insufficient_population"
    if s["n_a"] == 0 or s["n_b"] == 0:
        return "unavailable_not_in_reference_context"
    if definitional:
        return "definitionally_dependent"
    if max(s["n_a"], s["n_b"]) >= cfg["near_universal_fraction"] * s["n_eligible"]:
        return "near_universal"
    if s["n11"] < cfg["min_joint_support"]:
        return "sparse"
    if q is not None and q <= cfg["fdr_q"] and ci_lo is not None and ci_lo > 1.0:
        return "supported"
    return "weak"

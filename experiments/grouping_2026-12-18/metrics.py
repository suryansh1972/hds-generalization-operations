"""Evaluation metrics for overlapping groupings (pure Python; no new dependency).

* pairwise precision / recall / F1, false-merge rate, false-split rate over the pairs two groupings place together;
* omega index (Collins & Dent 1988): chance-adjusted agreement of how many groups each pair shares, valid for overlaps;
* extended BCubed precision / recall (Amigo et al. 2009): per item, multiplicity-aware, valid for overlaps;
* AUC with ties (Mann-Whitney) for a score against a binary proxy label.
They need reference labels to mean anything clinically. Without independently reviewed labels they only describe
agreement between two groupings.
"""
from __future__ import annotations

from collections import Counter
from itertools import combinations


def pairs_of(groups, min_size=2):
    return {frozenset(p) for g in groups if len(g) >= min_size for p in combinations(sorted(g), 2)}


def pairwise_prf(pred, ref):
    p, r = pairs_of(pred), pairs_of(ref)
    tp = len(p & r)
    prec = tp / len(p) if p else None
    rec = tp / len(r) if r else None
    f1 = 2 * prec * rec / (prec + rec) if prec and rec else (0.0 if prec is not None and rec is not None else None)
    return {"precision": prec, "recall": rec, "f1": f1,
            "false_merge_rate": 1 - prec if prec is not None else None,    # predicted together, not together in the reference
            "false_split_rate": 1 - rec if rec is not None else None}       # together in the reference, not predicted


def omega_index(a, b, items):
    """Omega index of two (possibly overlapping) groupings over ``items``; singletons are the items in no group."""
    items = sorted(items)
    pairs = list(combinations(items, 2))
    if not pairs:
        return None
    ca, cb = Counter(), Counter()
    for g in a:
        for p in combinations(sorted(g), 2):
            ca[frozenset(p)] += 1
    for g in b:
        for p in combinations(sorted(g), 2):
            cb[frozenset(p)] += 1
    total = len(pairs)
    obs = sum(1 for p in pairs if ca[frozenset(p)] == cb[frozenset(p)]) / total
    ma, mb = Counter(ca[frozenset(p)] for p in pairs), Counter(cb[frozenset(p)] for p in pairs)
    exp = sum(ma[k] * mb[k] for k in set(ma) | set(mb)) / total ** 2
    return None if exp == 1 else (obs - exp) / (1 - exp)


def bcubed_overlap(pred, ref, items):
    """Extended BCubed (Amigo et al. 2009): precision and recall averaged over items that belong to a group."""
    def memb(groups):
        m: dict[str, set[int]] = {i: set() for i in items}
        for gi, g in enumerate(groups):
            for i in g:
                m[i].add(gi)
        return m
    mp, mr = memb(pred), memb(ref)
    def mult(x, y, mx, my):          # multiplicity of the pair (x, y)
        return len(mx[x] & mx[y]), len(my[x] & my[y])
    ps, rs = [], []
    for e in items:
        if not mp[e] and not mr[e]:
            continue
        pe = [(e2, *mult(e, e2, mp, mr)) for e2 in items if mp[e] & mp[e2]]
        re_ = [(e2, *mult(e, e2, mr, mp)) for e2 in items if mr[e] & mr[e2]]
        ps.append(sum(min(a, b) / a for _, a, b in pe) / len(pe) if pe else 0.0)
        rs.append(sum(min(a, b) / a for _, a, b in re_) / len(re_) if re_ else 0.0)
    return (sum(ps) / len(ps) if ps else None, sum(rs) / len(rs) if rs else None)


def auc(nonzero, zero_pos, zero_neg):
    """AUC with ties. ``nonzero``: iterable of (score>0, label); the rest of the pairs score 0 (``zero_pos`` /
    ``zero_neg`` of them positive / negative)."""
    nz = sorted(nonzero)
    pos = sum(1 for _, y in nz if y) + zero_pos
    neg = sum(1 for _, y in nz if not y) + zero_neg
    if not pos or not neg:
        return None
    score = 0.0
    # positives at score 0 beat nothing but tie with the zero negatives
    score += zero_pos * 0.5 * zero_neg
    neg_below = zero_neg                      # negatives with strictly lower score than the current group
    i = 0
    while i < len(nz):
        j = i
        while j < len(nz) and nz[j][0] == nz[i][0]:
            j += 1
        grp = nz[i:j]
        gp = sum(1 for _, y in grp if y)
        gn = len(grp) - gp
        score += gp * (neg_below + 0.5 * gn)
        neg_below += gn
        i = j
    # positives with a nonzero score beat the zero positives' ... handled above; zero-score positives lose to nonzero negatives
    return score / (pos * neg)

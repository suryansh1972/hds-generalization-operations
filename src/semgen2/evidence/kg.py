"""Typed OptimusKG evidence: admitted edges, bounded typed-path index, Eq. 17 path relevance, pairwise relevance.

Read-only over the OptimusKG release. Every path is a sequence of real edges of ``edges.parquet``; an edge id is
``okg:edges.parquet#<row>`` in the release file whose sha256 the run records. Nothing here is a patient assertion.

Path grammar (relation_registry_v1.json): for a family F with endpoint types (from, to)
  direct  : from --F--> X                     (|pi| = 1)
  bridged : from --F--> X', X' --PARENT--> X  (parent_of_target)   or   X --PARENT--> X' (child_of_target)   (|pi| = 2)
where X is the mapped node of the other clinical concept and X' is an intermediate class that is not a generic hub
(more than ``hub_max_children`` direct children). Subsumption is direct PARENT only. Enumeration inside this space
is exhaustive unless the per-node bridge budget is exceeded, which is recorded.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

DRUG_FAMILIES = ("therapeutic_indication", "investigational_indication", "off_label_use", "contraindication", "adverse_drug_reaction")
ASSERTION_OF = {"therapeutic_indication": "INDICATION", "investigational_indication": "INDICATION", "off_label_use": "OFF_LABEL_USE",
                "contraindication": "CONTRAINDICATION", "adverse_drug_reaction": "ADVERSE_DRUG_REACTION"}
_ZERO = re.compile(r"^0/\d+$")


def eq17(lengths_weights: list[tuple[int, list[float]]], rho: float) -> float | None:
    """R_path = max over paths of rho^(|pi|-1) * prod w(e). None when there is no path (unknown, not zero)."""
    best = None
    for n, ws in lengths_weights:
        if n < 1 or len(ws) != n:
            raise ValueError("path length must equal the number of edge weights")
        if any(w is None or not 0.0 <= w <= 1.0 for w in ws):
            raise ValueError("edge reliability must be in [0, 1]")
        v = rho ** (n - 1)
        for w in ws:
            v *= w
        best = v if best is None or v > best else best
    return best


def _zero_frequency(freq: list[str]) -> bool:
    return bool(freq) and all(_ZERO.match(f) or f == "HP_0040285" for f in freq)


def source_applicability(refs: list[str], node_records: set[str]) -> str:
    """Whether an HPO annotation filed under a disease node was made on that disease's own record. HPO annotates
    OMIM / ORPHA / DECIPHER records; OptimusKG keeps the annotation's references but not the record id.
      own_record_cited      : a cited OMIM/ORPHA/DECIPHER record is an identifier of the node
      foreign_record_cited  : the annotation cites only records the node does not carry (transferred from another record)
      literature_only_node_is_record : PMID-only citation; the node itself carries an OMIM/ORPHA/DECIPHER identity
      literature_only_no_record      : PMID-only citation on a node with no such identity (the source record is another)"""
    recs = {("ORPHA:" + r.split(":", 1)[1]) if r.startswith(("Orphanet:", "ORPHANET:")) else r for r in refs
            if r.split(":", 1)[0] in ("OMIM", "ORPHA", "Orphanet", "ORPHANET", "DECIPHER")}
    if recs:
        return "own_record_cited" if recs & node_records else "foreign_record_cited"
    return "literature_only_node_is_record" if node_records else "literature_only_no_record"


def load_edges(edges_path: Path, node_label: dict[str, str], log=print, policy: dict | None = None,
               node_records: dict[str, set[str]] | None = None) -> tuple[pl.DataFrame, dict]:
    """Admitted evidence edges (one row per edge and family) plus rejection counts. Columns: edge_id, from, to,
    label, relation, family, sources, assertions, phase, references, evidence_type, frequency, onset, aspect,
    source_applicability. ``policy`` (corrected Stage 5 only) may set ``manifestation_aspects`` (HPO aspects admitted
    as manifestation; others rejected) and, with ``node_records``, the DIS-PHE source-applicability class is recorded.
    Without ``policy`` the admission is exactly the original Stage 5 rule."""
    labels = ["DRG-DIS", "DRG-PHE", "DIS-PHE", "DIS-DIS", "PHE-PHE"]
    raw = (pl.scan_parquet(edges_path).with_row_index("row").filter(pl.col("label").is_in(labels)).collect())
    log(f"  OptimusKG candidate evidence rows: {raw.height:,}")
    out, rej = [], {}

    def reject(why):
        rej[why] = rej.get(why, 0) + 1
    for row, f, t, lab, rel, props in raw.select("row", "from", "to", "label", "relation", "properties").iter_rows():
        p = json.loads(props) if props else {}
        eid = f"okg:edges.parquet#{row}"
        fl, tl = node_label.get(f), node_label.get(t)
        if f"{fl}-{tl}" != lab:
            reject(f"{lab}:endpoint_type_mismatch")
            continue
        src = (p.get("sources") or {}).get("direct") or []
        base = {"edge_id": eid, "from": f, "to": t, "label": lab, "relation": rel, "sources": ";".join(sorted(src)),
                "phase": p.get("highest_clinical_trial_phase"), "references": ";".join(sorted(p.get("references") or p.get("reference_ids") or [])),
                "evidence_type": ";".join(p.get("evidence_type") or []), "frequency": ";".join(p.get("frequency") or []),
                "onset": ";".join(p.get("onset") or []), "aspect": ";".join(p.get("aspect") or []), "source_applicability": None}
        if p.get("relation_conflict") is True:
            reject(f"{lab}:relation_conflict")
            continue
        if lab in ("DRG-DIS", "DRG-PHE"):
            asserted = sorted({a.get("relation") for a in p.get("relation_assertions") or []})
            base["assertions"] = ";".join(f"{a.get('source')}:{a.get('relation')}" for a in p.get("relation_assertions") or [])
            fams = [fam for fam in DRUG_FAMILIES if ASSERTION_OF[fam] in asserted and fam != "investigational_indication"]
            if "therapeutic_indication" in fams:
                # approved: a DrugCentral label indication, or an Open Targets (ChEMBL) indication at max phase 4
                srcs = {a.get("source") for a in p.get("relation_assertions") or [] if a.get("relation") == "INDICATION"}
                approved = "DRUG_CENTRAL" in srcs or p.get("highest_clinical_trial_phase") == 4.0
                if not approved:
                    fams = [("investigational_indication" if f == "therapeutic_indication" else f) for f in fams]
            if not fams:
                reject(f"{lab}:{'/'.join(asserted) or rel}:family_not_admissible")
                continue
            for fam in fams:
                out.append({**base, "family": fam})
        elif lab == "DIS-PHE":
            base["assertions"] = rel
            if rel != "PHENOTYPE_PRESENT" or p.get("qualifier_not") is True:
                reject("DIS-PHE:negated")
                continue
            if _zero_frequency(p.get("frequency") or []):
                reject("DIS-PHE:zero_frequency")
                continue
            if policy and policy.get("manifestation_aspects"):
                asp = set(p.get("aspect") or [])
                if not asp & set(policy["manifestation_aspects"]):
                    reject(f"DIS-PHE:non_manifestation_aspect:{'/'.join(sorted(asp)) or 'none'}")
                    continue
            if node_records is not None:
                base["source_applicability"] = source_applicability(p.get("references") or [], node_records.get(f, set()))
            out.append({**base, "family": "disease_manifestation"})
        else:
            base["assertions"] = rel
            if rel != "PARENT":
                reject(f"{lab}:{rel}:not_parent")
                continue
            out.append({**base, "family": "ontological_subsumption"})
    schema = {k: pl.Utf8 for k in ("edge_id", "from", "to", "label", "relation", "sources", "references", "evidence_type", "frequency",
                                   "onset", "assertions", "family", "aspect", "source_applicability")} | {"phase": pl.Float64}
    df = pl.DataFrame(out, schema=schema) if out else pl.DataFrame(schema=schema)
    counts = df.group_by("label", "family").len().sort("label", "family").to_dicts()
    return df, {"admitted_edge_family_rows": counts, "rejected": dict(sorted(rej.items()))}


@dataclass
class PathIndex:
    """Node-pair -> admissible paths in canonical direction (drug -> condition node; disease -> phenotype;
    parent -> child for subsumption)."""
    paths: dict[tuple[str, str], list[dict]]
    exhausted: dict[tuple[str, str], bool]   # (start node, family) whose bridged search hit the budget
    stats: dict = field(default_factory=dict)


def build_path_index(edges: pl.DataFrame, drugs: set[str], conds: set[str], node_label: dict[str, str], cfg: dict,
                     registry: dict, log=print) -> PathIndex:
    ps = cfg["path_search"]
    L, cap, budget = ps["max_path_length"]["value"], max(ps["hub_max_children"]["sensitivity"] + [ps["hub_max_children"]["value"]]), ps["max_bridge_expansions_per_node"]["value"]
    w0 = cfg["edge_reliability"]["value"]
    parent = edges.filter(pl.col("family") == "ontological_subsumption")
    nchild = dict(parent.group_by("from").len().iter_rows())
    cond_dis = {c for c in conds if node_label.get(c) == "DIS"}
    cond_phe = {c for c in conds if node_label.get(c) == "PHE"}
    ecols = ["edge_id", "from", "to", "label", "relation", "family", "sources", "assertions", "phase", "references",
             "evidence_type", "frequency", "onset"]
    edge_rec = {r["edge_id"]: r for r in edges.filter(pl.col("family") != "ontological_subsumption").select(ecols).to_dicts()}
    edge_rec.update({r["edge_id"]: r for r in parent.select(ecols).to_dicts()})
    paths: dict[tuple[str, str], list[dict]] = {}
    exhausted: dict[tuple[str, str], bool] = {}

    def add(start, end, fam, nodes, eids, dirs, hub=None):
        ws = [w0] * len(eids)
        paths.setdefault((start, end), []).append({
            "family": fam, "nodes": nodes, "edge_ids": eids, "directions": dirs,
            "relations": [edge_rec[e]["relation"] if edge_rec[e]["family"] in ("ontological_subsumption", "disease_manifestation") else ASSERTION_OF[edge_rec[e]["family"]] for e in eids],
            "length": len(eids), "weights": ws, "intermediate_children": hub,
            "r_path": eq17([(len(eids), ws)], cfg["rho"]["value"])})
    fams = registry["families"]
    stats = {"direct": {}, "bridged": {}, "bridge_rejected_hub": {}}
    for fam in DRUG_FAMILIES + ("disease_manifestation",):
        fe = edges.filter(pl.col("family") == fam)
        starts, ends = (drugs, conds) if fam in DRUG_FAMILIES else (cond_dis, cond_phe)
        fe = fe.filter(pl.col("from").is_in(list(starts)))
        d = fe.filter(pl.col("to").is_in(list(ends)))
        for eid, f, t in d.select("edge_id", "from", "to").iter_rows():
            add(f, t, fam, [f, t], [eid], ["forward"])
        stats["direct"][fam] = d.height
        if L < 2 or not fams[fam].get("target_bridge"):
            continue
        if fams[fam]["target_bridge"] == "parent_of_target":       # f -F-> X', X' -PARENT-> X
            j = fe.select("edge_id", "from", pl.col("to").alias("mid")).join(
                parent.select(pl.col("edge_id").alias("pid"), pl.col("from").alias("mid"), pl.col("to").alias("end")), on="mid")
            j = j.filter(pl.col("end").is_in(list(ends)) & (pl.col("mid") != pl.col("end")))
            dirs = ["forward", "forward"]
        else:                                                       # f -F-> X', X -PARENT-> X'
            j = fe.select("edge_id", "from", pl.col("to").alias("mid")).join(
                parent.select(pl.col("edge_id").alias("pid"), pl.col("to").alias("mid"), pl.col("from").alias("end")), on="mid")
            j = j.filter(pl.col("end").is_in(list(ends)) & (pl.col("mid") != pl.col("end")))
            dirs = ["forward", "reverse"]
        j = j.with_columns(pl.col("mid").replace_strict(nchild, default=0).alias("hub")).filter(pl.col("hub") <= cap)
        per = j.group_by("from").len()
        over = set(per.filter(pl.col("len") > budget)["from"])
        for s in over:
            exhausted[(s, fam)] = True
        j = j.filter(~pl.col("from").is_in(list(over))).sort("from", "end", "mid", "edge_id", "pid")
        for eid, f, mid, pid, end, hub in j.select("edge_id", "from", "mid", "pid", "end", "hub").iter_rows():
            add(f, end, fam, [f, mid, end], [eid, pid], dirs, hub)
        stats["bridged"][fam] = j.height
    sub = parent.filter(pl.col("from").is_in(list(conds)) & pl.col("to").is_in(list(conds)))
    for eid, f, t in sub.select("edge_id", "from", "to").iter_rows():
        add(f, t, "ontological_subsumption", [f, t], [eid], ["forward"])
    stats["direct"]["ontological_subsumption"] = sub.height
    stats["budget_exhausted_start_nodes"] = len(exhausted)
    stats["node_pairs_with_paths"] = len(paths)
    log(f"  path index: {sum(len(v) for v in paths.values()):,} paths over {len(paths):,} node pairs")
    return PathIndex(paths, exhausted, stats)


class ClinicalRelevance:
    """Pairwise clinical evidence relevance R_KG(a, v) (Eq. 17 baseline), reusable for later grouping (Eq. 18/19 not
    implemented). ``concepts`` maps a CT key to {semantic_type, role, admissibility, endpoints: [(node, type, basis)]}.
    Results are cached per unordered pair; R_KG is symmetric for these families, the stored path keeps its canonical
    biomedical direction and ``path_orientation`` says whether it runs a->v or v->a."""

    def __init__(self, concepts: dict[str, dict], index: PathIndex, registry: dict, cfg: dict):
        self.c, self.ix, self.reg, self.cfg = concepts, index, registry, cfg
        self.rho = cfg["rho"]["value"]
        self.L = cfg["path_search"]["max_path_length"]["value"]
        self.cap = cfg["path_search"]["hub_max_children"]["value"]
        self.kmax = cfg["path_search"]["max_paths_per_pair"]["value"]
        self.counted = set(cfg["connectivity_families"]["value"])
        self.pairs = {}
        for p in registry["semantic_pairs"]:
            self.pairs[tuple(sorted(p["types"]))] = p["families"]
        self.cache: dict[tuple[str, str], dict] = {}
        self.versions = {"registry": registry["version"], "config": cfg["version"]}

    def families_for(self, sa: str, sv: str) -> list[str]:
        return self.pairs.get(tuple(sorted((sa, sv))), [])

    def pair(self, a: str, v: str) -> dict:
        key = (a, v) if a <= v else (v, a)
        if key not in self.cache:
            self.cache[key] = self._compute(*key)
        r = dict(self.cache[key])
        if (a, v) != key:
            r["source_ct"], r["target_ct"] = a, v
            r["source_role"], r["target_role"] = r["target_role"], r["source_role"]
            r["source_endpoints"], r["target_endpoints"] = r["target_endpoints"], r["source_endpoints"]
            r["path_orientation"] = {"a_to_v": "v_to_a", "v_to_a": "a_to_v"}.get(r["path_orientation"], r["path_orientation"])
        return r

    def _compute(self, a: str, v: str) -> dict:
        ca, cv = self.c.get(a), self.c.get(v)
        out = {"source_ct": a, "target_ct": v, "source_role": ca and ca["role"], "target_role": cv and cv["role"],
               "source_mapping": ca and ca["admissibility"], "target_mapping": cv and cv["admissibility"],
               "source_endpoints": ";".join(n for n, _, _ in (ca or {}).get("endpoints", [])) or None,
               "target_endpoints": ";".join(n for n, _, _ in (cv or {}).get("endpoints", [])) or None,
               "allowed_families": None, "paths": [], "n_paths_found": 0, "r_kg": None, "r_by_family": {},
               "min_counted_length": None, "min_bridge_hub_counted": None, "min_bridge_hub_counted_ci": None,
               "direct_counted": False, "direct_counted_ci": False, "path_orientation": None,
               "status": None, "search_complete": None, "reason": None, **{f"{k}_version": x for k, x in self.versions.items()}}
        if ca is None or cv is None:
            out.update(status="missing_concept", reason="concept not in the eligible vocabulary")
            return out
        fams = self.families_for(ca["semantic_type"], cv["semantic_type"])
        out["allowed_families"] = ";".join(fams) or None
        if not fams:
            out.update(status="incompatible_clinical_types", reason=f"no admissible family for {ca['semantic_type']} x {cv['semantic_type']}")
            return out
        for side, cc in (("source", ca), ("target", cv)):
            if cc["admissibility"] != "admissible":
                out.update(status=cc["admissibility"], reason=f"{side} concept mapping is {cc['admissibility']}")
                return out
        found, incomplete = [], False
        for na, _, _ in ca["endpoints"]:
            for nv, _, _ in cv["endpoints"]:
                for (s, e), orient in (((na, nv), "a_to_v"), ((nv, na), "v_to_a")):
                    for p in self.ix.paths.get((s, e), []):
                        if p["family"] in fams and p["length"] <= self.L:
                            found.append({**p, "orientation": orient})
                    for fam in fams:
                        if self.ix.exhausted.get((s, fam)):
                            incomplete = True
        counted = [p for p in found if p["family"] in self.counted]
        ok = [p for p in counted if p["length"] == 1 or (p["intermediate_children"] or 0) <= self.cap]
        ci = [p for p in found if p["family"] in self.counted | {"contraindication"}]
        out["n_paths_found"] = len(found)
        out["direct_counted"] = any(p["length"] == 1 for p in counted)
        out["direct_counted_ci"] = any(p["length"] == 1 for p in ci)
        br = [p["intermediate_children"] for p in counted if p["length"] == 2]
        out["min_bridge_hub_counted"] = min(br) if br else None
        br2 = [p["intermediate_children"] for p in ci if p["length"] == 2]
        out["min_bridge_hub_counted_ci"] = min(br2) if br2 else None
        for fam in sorted({p["family"] for p in found}):
            fp = [p for p in found if p["family"] == fam and (p["length"] == 1 or (p["intermediate_children"] or 0) <= self.cap)]
            if fp:
                out["r_by_family"][fam] = eq17([(p["length"], p["weights"]) for p in fp], self.rho)
        if ok:
            out["r_kg"] = eq17([(p["length"], p["weights"]) for p in ok], self.rho)
            out["min_counted_length"] = min(p["length"] for p in ok)
        keep = sorted([p for p in found if p["length"] == 1 or (p["intermediate_children"] or 0) <= self.cap],
                      key=lambda p: (-p["r_path"], p["length"], p["family"], p["nodes"], p["edge_ids"]))
        out["paths"] = keep[: self.kmax]
        out["path_orientation"] = keep[0]["orientation"] if keep else None
        if ok:
            out.update(status="valid_computed", search_complete=not incomplete, reason=None)
        elif incomplete:
            out.update(status="search_budget_exhausted", search_complete=False, reason="bridged search budget exceeded at an endpoint")
        else:
            out.update(status="no_admissible_path", search_complete=True,
                       reason="completed bounded search: no admissible counted path" + (" (non-counted family evidence only)" if found else ""))
        return out


EVALUATED_V2 = ("applicable_evidence_found", "no_admissible_path", "contextual_evidence_only", "evidence_blocked_by_policy")


class CorrectedRelevance(ClinicalRelevance):
    """Corrected Stage 5 pair relevance over the same path index (no new retrieval algorithm).

    Differences from the original, each demonstrated by the Stage 5 investigation:
      * families are restricted to those feasible for the two concepts' endpoint types (no 'completed search' for an
        impossible family);
      * every path is classified: applicable, hub-blocked, source-applicability-blocked, or contextual (reached through
        a broader retrieval endpoint whose transfer the family's registry rule does not allow);
      * evidence reached through a broader retrieval endpoint is contextual by default (relation-specific applicability
        of the transfer is not established by any available resource); with ``broader_scored`` (sensitivity only) it is
        scored when the family transfers evidence from a parent to the recorded concept on that side (registry
        ``target_bridge == parent_of_target``, concept on the target side), the effective length (path + 1 step) is
        within L and the parent is not a generic class (hub cap);
      * path counts are reported per class, so n_paths_found always equals the sum of its parts.
    Edge reliability stays structural (Eq. 17 baseline, uncalibrated)."""

    def __init__(self, concepts, index, registry, cfg, edge_applicability: dict[str, str], admitted_applicability: set[str],
                 node_label: dict[str, str], nchild: dict[str, int], broader_scored: bool = False):
        super().__init__(concepts, index, registry, cfg)
        self.app, self.app_ok, self.nl, self.nchild = edge_applicability, admitted_applicability, node_label, nchild
        self.broader_scored = broader_scored
        self.fam = registry["families"]

    def _feasible(self, fams, ea, ev):
        out = []
        for f in fams:
            spec = self.fam[f]
            ft, tt = spec["from_type"], spec["to_types"]
            ok = False
            for na, ta, _ in ea:
                for nv, tv, _ in ev:
                    if ft == "same":
                        ok |= ta == tv
                    else:
                        ok |= (ta == ft and tv in tt) or (tv == ft and ta in tt)
            if ok:
                out.append(f)
        return out

    def _compute(self, a: str, v: str) -> dict:
        ca, cv = self.c.get(a), self.c.get(v)
        out = {"source_ct": a, "target_ct": v, "source_role": ca and ca["role"], "target_role": cv and cv["role"],
               "source_mapping": ca and ca["admissibility"], "target_mapping": cv and cv["admissibility"],
               "source_endpoints": ";".join(f"{n}[{b}]" for n, _, b in (ca or {}).get("endpoints", [])) or None,
               "target_endpoints": ";".join(f"{n}[{b}]" for n, _, b in (cv or {}).get("endpoints", [])) or None,
               "allowed_families": None, "feasible_families": None, "paths": [], "n_paths_found": 0, "n_paths_applicable": 0,
               "n_paths_counted_applicable": 0, "n_paths_hub_blocked": 0, "n_paths_applicability_blocked": 0, "n_paths_contextual": 0,
               "r_kg": None, "r_by_family": {}, "min_counted_length": None, "evidence_basis": None, "path_orientation": None,
               "status": None, "search_complete": None, "reason": None, **{f"{k}_version": x for k, x in self.versions.items()}}
        if ca is None or cv is None:
            out.update(status="search_not_performed", reason="concept not in the eligible vocabulary")
            return out
        fams = self.families_for(ca["semantic_type"], cv["semantic_type"])
        out["allowed_families"] = ";".join(fams) or None
        if not fams:
            out.update(status="search_not_performed", reason=f"no admissible family for roles {ca['semantic_type']} x {cv['semantic_type']}")
            return out
        for side, cc in (("source", ca), ("target", cv)):
            if not cc["endpoints"]:
                out.update(status="mapping_unavailable", reason=f"{side} concept mapping is {cc['admissibility']}")
                return out
        feas = self._feasible(fams, ca["endpoints"], cv["endpoints"])
        out["feasible_families"] = ";".join(feas) or None
        if not feas:
            ta = sorted({t for _, t, _ in ca["endpoints"]})
            tv = sorted({t for _, t, _ in cv["endpoints"]})
            out.update(status="endpoint_type_incompatible", search_complete=True,
                       reason=f"endpoint types {ta} x {tv} admit none of {fams}")
            return out
        found, incomplete = [], False
        for na, _, ba in ca["endpoints"]:
            for nv, _, bv in cv["endpoints"]:
                for (s, e, bs, be), orient in (((na, nv, ba, bv), "a_to_v"), ((nv, na, bv, ba), "v_to_a")):
                    for p in self.ix.paths.get((s, e), []):
                        if p["family"] in feas and p["length"] <= self.L:
                            found.append(self._classify({**p, "orientation": orient}, bs, be, s, e))
                    for fam in feas:
                        if self.ix.exhausted.get((s, fam)):
                            incomplete = True
        appl = [p for p in found if p["path_class"] == "applicable"]
        counted = [p for p in appl if p["family"] in self.counted]
        out["n_paths_found"] = len(found)
        out["n_paths_applicable"] = len(appl)
        out["n_paths_counted_applicable"] = len(counted)
        out["n_paths_hub_blocked"] = sum(p["path_class"] == "hub_blocked" for p in found)
        out["n_paths_applicability_blocked"] = sum(p["path_class"] == "applicability_blocked" for p in found)
        out["n_paths_contextual"] = sum(p["path_class"] == "contextual" for p in found)
        for fam in sorted({p["family"] for p in appl}):
            out["r_by_family"][fam] = max(p["r_eff"] for p in appl if p["family"] == fam)
        if counted:
            best = max(counted, key=lambda p: (p["r_eff"], -p["eff_length"]))
            out["r_kg"] = best["r_eff"]
            out["min_counted_length"] = min(p["eff_length"] for p in counted)
            out["evidence_basis"] = "broader_endpoint" if all(p["broader_steps"] for p in counted if p["r_eff"] == best["r_eff"]) else "exact_endpoint"
        keep = sorted([p for p in found if p["path_class"] in ("applicable", "contextual")],
                      key=lambda p: (p["path_class"] != "applicable", -p["r_eff"], p["eff_length"], p["family"], p["nodes"], p["edge_ids"]))
        out["paths"] = keep[: self.kmax]
        out["path_orientation"] = keep[0]["orientation"] if keep else None
        if appl:
            out.update(status="applicable_evidence_found", search_complete=not incomplete,
                       reason=None if counted else "applicable evidence only in non-counted families")
        elif out["n_paths_contextual"]:
            out.update(status="contextual_evidence_only", search_complete=not incomplete, reason="evidence only through a broader endpoint whose transfer is not established")
        elif found:
            out.update(status="evidence_blocked_by_policy", search_complete=not incomplete,
                       reason=f"hub-blocked {out['n_paths_hub_blocked']}, source-applicability-blocked {out['n_paths_applicability_blocked']}")
        elif incomplete:
            out.update(status="search_budget_exhausted", search_complete=False, reason="bridged search budget exceeded at an endpoint")
        else:
            out.update(status="no_admissible_path", search_complete=True, reason="completed bounded search over feasible families")
        return out

    def _classify(self, p: dict, b_start: str, b_end: str, start: str, end: str) -> dict:
        fam = p["family"]
        spec = self.fam.get(fam, {})
        steps, ctx = 0, None
        for basis, node, side in ((b_start, start, "from"), (b_end, end, "to")):
            if basis != "broader":
                continue
            steps += 1
            if not self.broader_scored:
                ctx = f"{fam}: transfer from a broader {side}-side concept is not established for this relation (policy: contextual)"
            elif not (side == "to" and spec.get("target_bridge") == "parent_of_target"):
                ctx = f"{fam}: evidence on a broader {side}-side concept is not transferred by the registry rule"
            elif self.nchild.get(node, 0) > self.cap:
                ctx = f"broader endpoint {node} is a generic class ({self.nchild.get(node)} children > {self.cap})"
        eff = p["length"] + steps
        if ctx is None and eff > self.L:
            ctx = f"effective length {eff} (path {p['length']} + {steps} broader step) exceeds L={self.L}"
        if p["length"] == 2 and (p["intermediate_children"] or 0) > self.cap:
            cls = "hub_blocked"
        elif fam == "disease_manifestation" and any(self.app.get(e) not in self.app_ok for e in p["edge_ids"] if e in self.app):
            cls = "applicability_blocked"
        elif ctx:
            cls = "contextual"
        else:
            cls = "applicable"
        r = (self.rho ** (eff - 1)) * (p["r_path"] / (self.rho ** (p["length"] - 1)) if self.rho else 0.0)
        return {**p, "path_class": cls, "broader_steps": steps, "eff_length": eff, "r_eff": r if cls == "applicable" else 0.0,
                "class_reason": ctx if cls == "contextual" else None,
                "applicability": ";".join(sorted({self.app[e] for e in p["edge_ids"] if e in self.app})) or None}
